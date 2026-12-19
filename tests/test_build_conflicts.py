from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import (
    API_VERSION,
    AdapterRegistry,
    AssetBundle,
    BuildError,
    ContractError,
    MemoryAssetSource,
    OperationConflictHandler,
    OperationHandler,
    build_mod,
)
from moonanchor.adapters.record import DataTableCodec, DataTableSetCellHandler, record_registry
from tests.test_pipeline import TARGET, fixture_bundle, write_mod


class UnkeyedHandler:
    op = "toy.noop"
    codec_id = "record.datatable"
    api_version = API_VERSION

    def validate(self, operation):
        if operation.op != self.op:
            raise ValueError("wrong operation")

    def apply(self, value, operation):
        return value


class NonCallableKeyHandler(UnkeyedHandler):
    conflict_key = 5


class ConfigurableKeyHandler(UnkeyedHandler):
    result = None
    error = None

    def conflict_key(self, operation):
        if self.error is not None:
            raise self.error
        return self.result


class BuildConflictDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.bundle = fixture_bundle()
        self.source = MemoryAssetSource({TARGET: self.bundle})
        self.registry = record_registry()

    def cell(self, row="Alpha", prop="Level", value=9, target=TARGET, **extra):
        params = {"row": row, "property": prop, "value": value, **extra}
        return {
            "op": "datatable.set_cell",
            "target": target,
            "params": params,
        }

    def test_datatable_conflicting_cell_edits_report_both_operations(self):
        manifest = write_mod(
            self.base / "conflict",
            [self.cell(value=9), self.cell(value=10)],
            mod_id="conflict-mod",
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        message = str(ctx.exception)
        self.assertIn("conflicting operations 1 and 2", message)
        self.assertIn("row 'Alpha' property 'Level' array_index 0", message)
        self.assertIn(TARGET, message)

    def test_conflict_uses_logical_cell_not_raw_json(self):
        manifest = write_mod(
            self.base / "implicit-index-conflict",
            [self.cell(value=9), self.cell(value=9, array_index=0)],
            mod_id="conflict-mod",
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        self.assertIn("conflicting operations 1 and 2", str(ctx.exception))

    def test_different_cells_on_same_target_are_not_conflicting(self):
        manifest = write_mod(
            self.base / "distinct",
            [self.cell(prop="Level", value=9), self.cell(prop="Title", value="Edited")],
            mod_id="distinct-mod",
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertTrue(result.outputs[0].changed)

    def test_same_location_on_different_targets_is_allowed(self):
        target2 = "Record/Content/Test/DT_Test2.uasset"
        bundle2 = AssetBundle({
            "DT_Test2.uasset": self.bundle.files["DT_Test.uasset"],
            "DT_Test2.uexp": self.bundle.files["DT_Test.uexp"],
        })
        source = MemoryAssetSource({TARGET: self.bundle, target2: bundle2})
        manifest = write_mod(
            self.base / "multi-target",
            [self.cell(value=9), self.cell(value=10, target=target2)],
            mod_id="multi-target-mod",
        )
        result = build_mod(manifest, source, self.registry)
        self.assertEqual(len(result.outputs), 2)
        self.assertTrue(all(output.changed for output in result.outputs))

    def test_handler_without_conflict_key_remains_buildable(self):
        handler = UnkeyedHandler()
        self.assertIsInstance(handler, OperationHandler)
        self.assertNotIsInstance(handler, OperationConflictHandler)
        registry = AdapterRegistry()
        registry.register_codec(DataTableCodec())
        registry.register_operation(handler)
        manifest = write_mod(
            self.base / "unkeyed",
            [{"op": "toy.noop", "target": TARGET, "params": {}}],
            mod_id="unkeyed-mod",
        )
        result = build_mod(manifest, self.source, registry)
        self.assertFalse(result.outputs[0].changed)

    def test_invalid_conflict_keys_are_reported_as_build_errors(self):
        cases = [
            ("empty", "", None, "non-empty string"),
            ("non-string", 5, None, "non-empty string"),
            ("value-error", None, ValueError("bad location"), "cannot identify its edit location"),
            ("contract-error", None, ContractError("bad location"), "cannot identify its edit location"),
            ("type-error", None, TypeError("bad location"), "cannot identify its edit location"),
            ("runtime-error", None, RuntimeError("boom"), "cannot identify its edit location"),
        ]
        for label, result, error, needle in cases:
            with self.subTest(case=label):
                handler = ConfigurableKeyHandler()
                handler.result = result
                handler.error = error
                registry = AdapterRegistry()
                registry.register_codec(DataTableCodec())
                registry.register_operation(handler)
                manifest = write_mod(
                    self.base / f"bad-key-{label}",
                    [{"op": "toy.noop", "target": TARGET, "params": {}}],
                    mod_id="bad-key-mod",
                )
                with self.assertRaises(BuildError) as ctx:
                    build_mod(manifest, self.source, registry)
                self.assertIn(needle, str(ctx.exception))

    def test_non_callable_conflict_key_is_reported_as_build_error(self):
        registry = AdapterRegistry()
        registry.register_codec(DataTableCodec())
        registry.register_operation(NonCallableKeyHandler())
        manifest = write_mod(
            self.base / "non-callable-key",
            [{"op": "toy.noop", "target": TARGET, "params": {}}],
            mod_id="bad-key-mod",
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, registry)
        self.assertIn("conflict_key must be callable", str(ctx.exception))

    def test_builtin_handlers_implement_optional_conflict_protocol(self):
        from moonanchor.adapters.record import (
            LocResReplaceStringHandler,
            OperationConflictHandler as RecordOperationConflictHandler,
        )

        self.assertIs(RecordOperationConflictHandler, OperationConflictHandler)
        for handler in (DataTableSetCellHandler(), LocResReplaceStringHandler()):
            with self.subTest(handler=type(handler).__name__):
                self.assertIsInstance(handler, OperationHandler)
                self.assertIsInstance(handler, OperationConflictHandler)


if __name__ == "__main__":
    unittest.main()
