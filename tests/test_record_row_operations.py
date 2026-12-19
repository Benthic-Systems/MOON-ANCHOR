from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import (
    API_VERSION,
    AssetBundle,
    BuildError,
    MemoryAssetSource,
    ModOperation,
    OperationConflictHandler,
    OperationDiagnosticHandler,
    OperationHandler,
    build_mod,
    preflight_mod,
)
from moonanchor.adapters.record import (
    DataTableAddRowHandler,
    DataTableCodec,
    DataTableError,
    DataTableOperationError,
    DataTableRemoveRowHandler,
    DataTableRenameRowHandler,
    DataTableSetCellHandler,
    operations as record_operations,
    record_registry,
)
from tests.test_pipeline import TARGET, fixture_bundle, write_mod
from tests.test_record_datatable import fname

ADD_OP = "datatable.add_row"
REMOVE_OP = "datatable.remove_row"
RENAME_OP = "datatable.rename_row"


def operation(params, *, op=ADD_OP, target=TARGET):
    return ModOperation(op, target, params)


class DataTableRowHandlerTests(unittest.TestCase):
    def setUp(self):
        self.bundle = fixture_bundle()
        self.codec = DataTableCodec()
        self.table = self.codec.decode(self.bundle)
        self.add_handler = DataTableAddRowHandler()
        self.remove_handler = DataTableRemoveRowHandler()
        self.rename_handler = DataTableRenameRowHandler()

    def apply_and_roundtrip(
        self, handler, params, op_name, *, table=None, bundle=None
    ):
        op = operation(params, op=op_name)
        handler.validate(op)
        updated = handler.apply(
            self.table if table is None else table, op
        )
        rebuilt = self.codec.encode(
            updated, self.bundle if bundle is None else bundle
        )
        return updated, self.codec.decode(rebuilt), rebuilt

    def test_add_row_clones_prototype_and_appends(self):
        updated, decoded, _ = self.apply_and_roundtrip(
            self.add_handler,
            {"row": "Beta", "prototype": "Alpha"},
            ADD_OP,
        )
        self.assertEqual(
            [row.name for row in self.table.rows], ["Alpha", "Row_1"]
        )
        for item in (updated, decoded):
            self.assertEqual(
                [row.name for row in item.rows],
                ["Alpha", "Row_1", "Beta"],
            )
            self.assertEqual(
                item.row("Beta").properties,
                self.table.row("Alpha").properties,
            )
            self.assertEqual(item.row("Row_1").get("Title").value, "Second")
            self.assertEqual(
                item.row("Alpha").get("Level").value, 5
            )

        with_suffix, decoded_suffix, _ = self.apply_and_roundtrip(
            self.add_handler,
            {"row": "Row_2", "prototype": "Row_1"},
            ADD_OP,
            table=updated,
            bundle=self.bundle,
        )
        for item in (with_suffix, decoded_suffix):
            self.assertEqual(
                [row.name for row in item.rows],
                ["Alpha", "Row_1", "Beta", "Row_2"],
            )
            self.assertEqual(
                item.row("Row_2").get("Title").value, "Second"
            )
            self.assertEqual(
                item.row("Row_2").get("Caption").value,
                self.table.row("Row_1").get("Caption").value,
            )

    def test_added_row_supports_later_cell_edits(self):
        added = self.add_handler.apply(
            self.table,
            operation({"row": "Beta", "prototype": "Alpha"}),
        )
        cell_handler = DataTableSetCellHandler()
        edited = cell_handler.apply(
            added,
            ModOperation(
                "datatable.set_cell",
                TARGET,
                {"row": "Beta", "property": "Level", "value": 42},
            ),
        )
        decoded = self.codec.decode(self.codec.encode(edited, self.bundle))
        for item in (edited, decoded):
            self.assertEqual(item.row("Beta").get("Level").value, 42)
            self.assertEqual(item.row("Alpha").get("Level").value, 5)
        self.assertIsNone(self.table.row("Beta"))

    def test_remove_row_preserves_order_and_supports_empty_table(self):
        updated, decoded, _ = self.apply_and_roundtrip(
            self.remove_handler, {"row": "Alpha"}, REMOVE_OP
        )
        for item in (updated, decoded):
            self.assertEqual([row.name for row in item.rows], ["Row_1"])
            self.assertEqual(item.row("Row_1").get("Title").value, "Second")
        self.assertEqual(
            [row.name for row in self.table.rows], ["Alpha", "Row_1"]
        )

        empty, decoded_empty, _ = self.apply_and_roundtrip(
            self.remove_handler,
            {"row": "Row_1"},
            REMOVE_OP,
            table=updated,
            bundle=self.bundle,
        )
        self.assertEqual(empty.rows, ())
        self.assertEqual(decoded_empty.rows, ())

        removed_last, decoded_last, _ = self.apply_and_roundtrip(
            self.remove_handler,
            {"row": "Row_1"},
            REMOVE_OP,
        )
        for item in (removed_last, decoded_last):
            self.assertEqual([row.name for row in item.rows], ["Alpha"])
            self.assertEqual(item.row("Alpha").get("Level").value, 5)

    def test_rename_row_keeps_position_properties_and_noop_identity(self):
        updated, decoded, _ = self.apply_and_roundtrip(
            self.rename_handler,
            {"row": "Alpha", "new_name": "Beta"},
            RENAME_OP,
        )
        self.assertEqual(
            [row.name for row in self.table.rows], ["Alpha", "Row_1"]
        )
        for item in (updated, decoded):
            self.assertEqual(
                [row.name for row in item.rows], ["Beta", "Row_1"]
            )
            self.assertIsNone(item.row("Alpha"))
            self.assertEqual(
                item.row("Beta").properties,
                self.table.row("Alpha").properties,
            )
            self.assertEqual(
                item.row("Beta").get("Level").value, 5
            )
            self.assertEqual(
                item.row("Beta").get("Title").value, "Hello"
            )

        noop = operation(
            {"row": "Alpha", "new_name": "Alpha"}, op=RENAME_OP
        )
        same = self.rename_handler.apply(self.table, noop)
        self.assertIs(same, self.table)
        self.assertEqual(
            self.codec.encode(same, self.bundle),
            self.bundle,
        )

        renamed_to_name_in_map, decoded_name, _ = self.apply_and_roundtrip(
            self.rename_handler,
            {"row": "Row_1", "new_name": "Row"},
            RENAME_OP,
        )
        for item in (renamed_to_name_in_map, decoded_name):
            self.assertEqual(
                [row.name for row in item.rows], ["Alpha", "Row"]
            )
            self.assertEqual(item.row("Row").get("Title").value, "Second")

    def test_row_wire_bytes_are_preserved_across_lifecycle(self):
        alpha_level_raw = self.table.row("Alpha").get("Level")._wire.raw
        row1_title_raw = self.table.row("Row_1").get("Title")._wire.raw
        baseline_uexp = self.bundle.files["DT_Test.uexp"]
        self.assertEqual(baseline_uexp.count(alpha_level_raw), 1)
        self.assertEqual(baseline_uexp.count(row1_title_raw), 1)

        _, _, added_bundle = self.apply_and_roundtrip(
            self.add_handler,
            {"row": "Beta", "prototype": "Alpha"},
            ADD_OP,
        )
        added_uexp = added_bundle.files["DT_Test.uexp"]
        self.assertEqual(added_uexp.count(alpha_level_raw), 2)
        self.assertEqual(added_uexp.count(row1_title_raw), 1)

        removed = self.remove_handler.apply(
            self.table, operation({"row": "Alpha"}, op=REMOVE_OP)
        )
        removed_uexp = self.codec.encode(removed, self.bundle).files[
            "DT_Test.uexp"
        ]
        self.assertNotIn(alpha_level_raw, removed_uexp)
        self.assertIn(row1_title_raw, removed_uexp)

        renamed = self.rename_handler.apply(
            self.table,
            operation(
                {"row": "Alpha", "new_name": "Beta"}, op=RENAME_OP
            ),
        )
        renamed_uexp = self.codec.encode(renamed, self.bundle).files[
            "DT_Test.uexp"
        ]
        self.assertIn(alpha_level_raw, renamed_uexp)
        self.assertIn(row1_title_raw, renamed_uexp)
        self.assertIn(fname("Beta"), renamed_uexp)

    def test_add_row_rejects_table_at_row_limit(self):
        with mock.patch(
            "moonanchor.adapters.record.operations._MAX_TABLE_ROWS", 2
        ):
            with self.assertRaises(DataTableOperationError) as ctx:
                self.add_handler.apply(
                    self.table,
                    operation({"row": "Beta", "prototype": "Alpha"}),
                )
        self.assertIn("cannot add more rows", str(ctx.exception))

    def test_new_row_name_must_resolve_in_package_name_map(self):
        added = self.add_handler.apply(
            self.table,
            operation({"row": "NotInNameMap", "prototype": "Alpha"}),
        )
        with self.assertRaises(DataTableError) as ctx:
            self.codec.encode(added, self.bundle)
        self.assertIn("name map", str(ctx.exception))

        renamed = self.rename_handler.apply(
            self.table,
            operation(
                {"row": "Alpha", "new_name": "NotInNameMap"},
                op=RENAME_OP,
            ),
        )
        with self.assertRaises(DataTableError) as ctx:
            self.codec.encode(renamed, self.bundle)
        self.assertIn("name map", str(ctx.exception))

    def test_invalid_fname_suffixes_fail_cleanly_during_encode(self):
        invalid_names = (
            "Row_\u0661",
            "Row_\u00b2",
            "Row_01",
            "Row_2147483647",
            "Row_2147483648",
            "Row_4294967295",
            "Row_" + "9" * 100,
        )
        for new_name in invalid_names:
            with self.subTest(new_name=new_name):
                renamed = self.rename_handler.apply(
                    self.table,
                    operation(
                        {"row": "Alpha", "new_name": new_name},
                        op=RENAME_OP,
                    ),
                )
                with self.assertRaises(DataTableError) as ctx:
                    self.codec.encode(renamed, self.bundle)
                self.assertIn("name map", str(ctx.exception))

                added = self.add_handler.apply(
                    self.table,
                    operation({"row": new_name, "prototype": "Alpha"}),
                )
                with self.assertRaises(DataTableError) as ctx:
                    self.codec.encode(added, self.bundle)
                self.assertIn("name map", str(ctx.exception))

    def test_max_fname_suffix_roundtrips(self):
        updated = self.rename_handler.apply(
            self.table,
            operation(
                {"row": "Alpha", "new_name": "Row_2147483646"},
                op=RENAME_OP,
            ),
        )
        decoded = self.codec.decode(self.codec.encode(updated, self.bundle))
        self.assertEqual(
            [row.name for row in decoded.rows],
            ["Row_2147483646", "Row_1"],
        )

    def test_apply_rejects_bad_models_missing_rows_and_duplicates(self):
        wrong_models = (None, {}, [])
        for handler, params, op_name in (
            (
                self.add_handler,
                {"row": "Beta", "prototype": "Alpha"},
                ADD_OP,
            ),
            (self.remove_handler, {"row": "Alpha"}, REMOVE_OP),
            (
                self.rename_handler,
                {"row": "Alpha", "new_name": "Beta"},
                RENAME_OP,
            ),
        ):
            for model in wrong_models:
                with self.subTest(op=op_name, model=type(model).__name__):
                    with self.assertRaises(DataTableOperationError) as ctx:
                        handler.apply(
                            model, operation(params, op=op_name)
                        )
                    self.assertIn(
                        "requires a decoded DataTable value",
                        str(ctx.exception),
                    )

        cases = [
            (
                self.add_handler,
                {"row": "Alpha", "prototype": "Alpha"},
                ADD_OP,
                "already has a row",
            ),
            (
                self.add_handler,
                {"row": "Beta", "prototype": "Missing"},
                ADD_OP,
                "has no row",
            ),
            (
                self.remove_handler,
                {"row": "Missing"},
                REMOVE_OP,
                "has no row",
            ),
            (
                self.rename_handler,
                {"row": "Missing", "new_name": "Beta"},
                RENAME_OP,
                "has no row",
            ),
            (
                self.rename_handler,
                {"row": "Alpha", "new_name": "Row_1"},
                RENAME_OP,
                "already has a row",
            ),
        ]
        for handler, params, op_name, needle in cases:
            with self.subTest(op=op_name, params=params):
                with self.assertRaises(DataTableOperationError) as ctx:
                    handler.apply(
                        self.table, operation(params, op=op_name)
                    )
                self.assertIn(needle, str(ctx.exception))

    def test_validate_rejects_bad_schema_and_names(self):
        invalid = [
            (self.add_handler, object()),
            (
                self.add_handler,
                operation(
                    {"row": "Beta", "prototype": "Alpha"},
                    op="other.operation",
                ),
            ),
            (
                self.add_handler,
                operation({"row": "Beta"}, op=ADD_OP),
            ),
            (
                self.add_handler,
                operation(
                    {
                        "row": "Beta",
                        "prototype": "Alpha",
                        "extra": 1,
                    },
                    op=ADD_OP,
                ),
            ),
            (
                self.remove_handler,
                operation({}, op=REMOVE_OP),
            ),
            (
                self.remove_handler,
                operation({"row": "Alpha", "extra": 1}, op=REMOVE_OP),
            ),
            (
                self.rename_handler,
                operation({"row": "Alpha"}, op=RENAME_OP),
            ),
            (
                self.rename_handler,
                operation(
                    {"row": "Alpha", "new_name": "Beta", "extra": 1},
                    op=RENAME_OP,
                ),
            ),
        ]
        bad_names = ["", 5, "bad\x00name", "\ud800"]
        for handler, op in (
            (self.add_handler, ADD_OP),
            (self.remove_handler, REMOVE_OP),
            (self.rename_handler, RENAME_OP),
        ):
            if op == ADD_OP:
                keys = ("row", "prototype")
                base = {"row": "Beta", "prototype": "Alpha"}
            elif op == REMOVE_OP:
                keys = ("row",)
                base = {"row": "Alpha"}
            else:
                keys = ("row", "new_name")
                base = {"row": "Alpha", "new_name": "Beta"}
            for key in keys:
                for bad in bad_names:
                    params = dict(base)
                    params[key] = bad
                    invalid.append(
                        (handler, operation(params, op=op))
                    )
        for handler, item in invalid:
            with self.subTest(
                handler=type(handler).__name__,
                operation=getattr(item, "params", item),
            ):
                with self.assertRaises(DataTableOperationError):
                    handler.validate(item)

    def test_conflict_keys_protocols_registry_and_descriptions(self):
        add_op = operation(
            {"row": "Beta", "prototype": "Alpha"}, op=ADD_OP
        )
        remove_op = operation({"row": "Alpha"}, op=REMOVE_OP)
        rename_op = operation(
            {"row": "Alpha", "new_name": "Beta"}, op=RENAME_OP
        )
        self.assertEqual(self.add_handler.conflict_key(add_op), "row 'Beta'")
        self.assertEqual(
            self.remove_handler.conflict_key(remove_op), "row 'Alpha'"
        )
        self.assertEqual(
            self.rename_handler.conflict_key(rename_op), "row 'Alpha'"
        )
        self.assertEqual(
            self.remove_handler.conflict_key(remove_op),
            self.rename_handler.conflict_key(rename_op),
        )
        self.assertNotEqual(
            self.add_handler.conflict_key(add_op),
            self.remove_handler.conflict_key(remove_op),
        )

        handlers = (
            self.add_handler,
            self.remove_handler,
            self.rename_handler,
        )
        for handler in handlers:
            self.assertIsInstance(handler, OperationHandler)
            self.assertIsInstance(handler, OperationConflictHandler)
            self.assertIsInstance(handler, OperationDiagnosticHandler)
        registry = record_registry()
        for handler in handlers:
            self.assertIn(handler.op, registry.operation_ids)
            registered = registry.operation(handler.op)
            self.assertEqual(registered.codec_id, "record.datatable")
            self.assertEqual(registered.api_version, API_VERSION)
            self.assertIn(
                type(handler).__name__, record_operations.__all__
            )

        added = self.add_handler.apply(self.table, add_op)
        self.assertEqual(
            self.add_handler.describe_change(add_op, self.table, added),
            "row 'Beta': absent -> added from prototype 'Alpha'",
        )
        removed = self.remove_handler.apply(self.table, remove_op)
        self.assertEqual(
            self.remove_handler.describe_change(
                remove_op, self.table, removed
            ),
            "row 'Alpha': present -> removed",
        )
        renamed = self.rename_handler.apply(self.table, rename_op)
        self.assertEqual(
            self.rename_handler.describe_change(
                rename_op, self.table, renamed
            ),
            "row 'Alpha': name 'Alpha' -> 'Beta'",
        )
        noop = operation(
            {"row": "Alpha", "new_name": "Alpha"}, op=RENAME_OP
        )
        self.assertEqual(
            self.rename_handler.describe_change(
                noop, self.table, self.table
            ),
            "row 'Alpha': name 'Alpha' -> 'Alpha'",
        )


class RowOperationsBuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.bundle = fixture_bundle()
        self.source = MemoryAssetSource({TARGET: self.bundle})
        self.registry = record_registry()

    def test_build_and_preflight_chain_row_lifecycle_and_cell_edits(self):
        manifest = write_mod(
            self.base / "row-chain",
            [
                {
                    "op": ADD_OP,
                    "target": TARGET,
                    "params": {"row": "Beta", "prototype": "Alpha"},
                },
                {
                    "op": "datatable.set_cell",
                    "target": TARGET,
                    "params": {
                        "row": "Beta",
                        "property": "Level",
                        "value": 42,
                    },
                },
                {
                    "op": RENAME_OP,
                    "target": TARGET,
                    "params": {"row": "Row_1", "new_name": "Row"},
                },
                {
                    "op": "datatable.set_cell",
                    "target": TARGET,
                    "params": {
                        "row": "Row",
                        "property": "Title",
                        "value": "Renamed",
                    },
                },
                {
                    "op": REMOVE_OP,
                    "target": TARGET,
                    "params": {"row": "Alpha"},
                },
            ],
            mod_id="row-chain-mod",
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertEqual(len(result.outputs), 1)
        self.assertTrue(result.outputs[0].changed)
        self.assertEqual(
            [
                (item.index, item.op, item.changed)
                for item in result.diagnostics
            ],
            [
                (1, ADD_OP, True),
                (2, "datatable.set_cell", True),
                (3, RENAME_OP, True),
                (4, "datatable.set_cell", True),
                (5, REMOVE_OP, True),
            ],
        )
        self.assertEqual(
            [item.description for item in result.diagnostics],
            [
                "row 'Beta': absent -> added from prototype 'Alpha'",
                "row 'Beta' property 'Level' array_index 0: 5 -> 42",
                "row 'Row_1': name 'Row_1' -> 'Row'",
                "row 'Row' property 'Title' array_index 0: "
                "'Second' -> 'Renamed'",
                "row 'Alpha': present -> removed",
            ],
        )
        report = result.report()
        self.assertIn(
            "1. datatable.add_row -> " + TARGET + " [changed]", report
        )
        self.assertIn(
            "row 'Beta': absent -> added from prototype 'Alpha'", report
        )
        preflight = preflight_mod(manifest, self.source, self.registry)
        self.assertEqual(len(preflight.targets), 1)
        self.assertTrue(preflight.targets[0].changed)
        self.assertEqual(
            [item.description for item in preflight.diagnostics],
            [item.description for item in result.diagnostics],
        )
        self.assertIs(self.source.read_asset(TARGET), self.bundle)

        files = {
            item.path.rsplit("/", 1)[-1]: item.data
            for item in result.outputs[0].files
        }
        decoded = DataTableCodec().decode(AssetBundle(files))
        self.assertEqual(
            [row.name for row in decoded.rows], ["Row", "Beta"]
        )
        self.assertEqual(decoded.row("Beta").get("Level").value, 42)
        self.assertEqual(decoded.row("Row").get("Title").value, "Renamed")

    def test_noop_rename_reports_unchanged_without_changing_bytes(self):
        manifest = write_mod(
            self.base / "rename-noop",
            [
                {
                    "op": RENAME_OP,
                    "target": TARGET,
                    "params": {"row": "Alpha", "new_name": "Alpha"},
                }
            ],
            mod_id="rename-noop-mod",
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertFalse(result.outputs[0].changed)
        self.assertFalse(result.diagnostics[0].changed)
        self.assertEqual(
            result.diagnostics[0].description,
            "row 'Alpha': name 'Alpha' -> 'Alpha'",
        )
        rebuilt = AssetBundle(
            {
                item.path.rsplit("/", 1)[-1]: item.data
                for item in result.outputs[0].files
            }
        )
        self.assertEqual(rebuilt.files, self.bundle.files)

    def test_row_lifecycle_conflicts_are_rejected_before_apply(self):
        manifest = write_mod(
            self.base / "row-conflict",
            [
                {
                    "op": RENAME_OP,
                    "target": TARGET,
                    "params": {"row": "Alpha", "new_name": "Beta"},
                },
                {
                    "op": REMOVE_OP,
                    "target": TARGET,
                    "params": {"row": "Alpha"},
                },
            ],
            mod_id="row-conflict-mod",
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        message = str(ctx.exception)
        self.assertIn("conflicting operations 1 and 2", message)
        self.assertIn("row 'Alpha'", message)

    def test_add_row_destination_conflict_rejected_before_apply(self):
        manifest = write_mod(
            self.base / "add-conflict",
            [
                {
                    "op": ADD_OP,
                    "target": TARGET,
                    "params": {"row": "Beta", "prototype": "Alpha"},
                },
                {
                    "op": REMOVE_OP,
                    "target": TARGET,
                    "params": {"row": "Beta"},
                },
            ],
            mod_id="add-conflict-mod",
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        message = str(ctx.exception)
        self.assertIn("conflicting operations 1 and 2", message)
        self.assertIn("row 'Beta'", message)

    def test_duplicate_add_row_with_same_params_is_rejected(self):
        manifest = write_mod(
            self.base / "duplicate-add",
            [
                {
                    "op": ADD_OP,
                    "target": TARGET,
                    "params": {"row": "Beta", "prototype": "Alpha"},
                },
                {
                    "op": ADD_OP,
                    "target": TARGET,
                    "params": {"row": "Beta", "prototype": "Alpha"},
                },
            ],
            mod_id="duplicate-add-mod",
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        self.assertIn("duplicate operation", str(ctx.exception))

    def test_rename_destination_collision_fails_during_build(self):
        manifest = write_mod(
            self.base / "rename-collision",
            [
                {
                    "op": RENAME_OP,
                    "target": TARGET,
                    "params": {"row": "Alpha", "new_name": "Row_1"},
                }
            ],
            mod_id="rename-collision-mod",
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        self.assertIn("already has a row", str(ctx.exception))

    def test_invalid_row_name_lookup_failures_are_build_errors(self):
        for mod_id, new_name in (
            ("unicode-suffix", "Row_\u0661"),
            ("overflow-suffix", "Row_4294967295"),
        ):
            manifest = write_mod(
                self.base / mod_id,
                [
                    {
                        "op": RENAME_OP,
                        "target": TARGET,
                        "params": {
                            "row": "Alpha",
                            "new_name": new_name,
                        },
                    }
                ],
                mod_id=mod_id,
            )
            with self.subTest(new_name=new_name):
                with self.assertRaises(BuildError) as ctx:
                    build_mod(manifest, self.source, self.registry)
                self.assertIn("name map", str(ctx.exception))
                with self.assertRaises(BuildError):
                    preflight_mod(manifest, self.source, self.registry)


if __name__ == "__main__":
    unittest.main()
