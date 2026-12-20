from pathlib import Path
import struct
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import moonanchor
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
    DataTableCodec,
    DataTableInsertArrayElementHandler,
    DataTableMoveArrayElementHandler,
    DataTableOperationError,
    DataTableRemoveArrayElementHandler,
    DataTableSetMapEntryHandler,
    DataTableRemoveMapEntryHandler,
    record_registry,
)
from tests.test_pipeline import TARGET, fixture_bundle, write_mod
from tests.test_record_collection_operations import (
    array_prop,
    array_struct_prop,
    custom_bundle,
    custom_mixed_arrays_bundle,
    custom_text_array_bundle,
    map_bundle,
    map_prop,
    mixed_array_map_source,
    read_test_map_pairs,
    operation,
)
from tests.test_record_datatable import (
    build_fixture,
    fname,
    prop,
    struct_body,
)

INSERT_OP = "datatable.insert_array_element"
REMOVE_OP = "datatable.remove_array_element"
MOVE_OP = "datatable.move_array_element"


def two_array_source():
    fixture = build_fixture(
        raw_rows=[
            (
                fname("Alpha"),
                [
                    prop(
                        "Numbers",
                        "ArrayProperty",
                        struct.pack("<i", 3) + struct.pack("<iii", 1, 2, 3),
                        type_specific=fname("IntProperty"),
                    ),
                    prop(
                        "Names",
                        "ArrayProperty",
                        struct.pack("<i", 2)
                        + fname("ItemA")
                        + fname("ItemB"),
                        type_specific=fname("NameProperty"),
                    ),
                ],
            )
        ]
    )
    return MemoryAssetSource(
        {
            TARGET: AssetBundle(
                {
                    "DT_Test.uasset": fixture["uasset"],
                    "DT_Test.uexp": fixture["uexp"],
                }
            )
        }
    )


def byte_map_pairs(map_property):
    body = map_property.value.data
    count = struct.unpack_from("<i", body, 0)[0]
    if len(body) != 4 + count * 2:
        raise AssertionError("malformed byte map test body")
    pairs = []
    position = 4
    for _ in range(count):
        pairs.append((body[position], body[position + 1]))
        position += 2
    return pairs


class ArrayLifecycleHandlerTests(unittest.TestCase):
    def setUp(self):
        self.bundle = fixture_bundle()
        self.codec = DataTableCodec()
        self.table = self.codec.decode(self.bundle)

    def apply_and_roundtrip(self, handler, params, *, table=None, bundle=None):
        op = ModOperation(handler.op, TARGET, params)
        handler.validate(op)
        updated = handler.apply(
            self.table if table is None else table, op
        )
        rebuilt = self.codec.encode(
            updated, self.bundle if bundle is None else bundle
        )
        return updated, self.codec.decode(rebuilt)

    def test_insert_remove_and_move_integer_arrays_roundtrip(self):
        insert = DataTableInsertArrayElementHandler()
        remove = DataTableRemoveArrayElementHandler()
        move = DataTableMoveArrayElementHandler()
        updated, decoded = self.apply_and_roundtrip(
            insert, {"row": "Alpha", "property": "Numbers", "index": 1, "value": 9}
        )
        for table in (updated, decoded):
            self.assertEqual(
                table.row("Alpha").get("Numbers").value, (1, 9, 2, 3)
            )
        self.assertEqual(
            self.table.row("Alpha").get("Numbers").value, (1, 2, 3)
        )
        updated, decoded = self.apply_and_roundtrip(
            insert, {"row": "Alpha", "property": "Numbers", "index": 3, "value": 4}
        )
        for table in (updated, decoded):
            self.assertEqual(
                table.row("Alpha").get("Numbers").value, (1, 2, 3, 4)
            )
        updated, decoded = self.apply_and_roundtrip(
            remove, {"row": "Alpha", "property": "Numbers", "index": 1}
        )
        for table in (updated, decoded):
            self.assertEqual(
                table.row("Alpha").get("Numbers").value, (1, 3)
            )
        updated, decoded = self.apply_and_roundtrip(
            move, {"row": "Alpha", "property": "Numbers", "from_index": 0, "to_index": 2}
        )
        for table in (updated, decoded):
            self.assertEqual(
                table.row("Alpha").get("Numbers").value, (2, 3, 1)
            )
        updated, decoded = self.apply_and_roundtrip(
            move, {"row": "Alpha", "property": "Numbers", "from_index": 2, "to_index": 0}
        )
        for table in (updated, decoded):
            self.assertEqual(
                table.row("Alpha").get("Numbers").value, (3, 1, 2)
            )
        noop_op = ModOperation(
            MOVE_OP,
            TARGET,
            {
                "row": "Alpha",
                "property": "Numbers",
                "from_index": 1,
                "to_index": 1,
            },
        )
        self.assertIs(move.apply(self.table, noop_op), self.table)
        self.assertEqual(
            self.codec.encode(self.table, self.bundle).digest,
            self.bundle.digest,
        )

    def test_insert_supports_all_supported_element_types(self):
        bundle = custom_mixed_arrays_bundle()
        table = self.codec.decode(bundle)
        insert = DataTableInsertArrayElementHandler()
        cases = (
            ("Level", "StrProperty", 0, "z", ("z", "a", "b")),
            ("Rate", "FloatProperty", 1, 0.1, None),
            ("Enabled", "BoolProperty", 2, True, (True, False, True)),
            ("Tint", "ByteProperty", 1, 255, (7, 255, 8)),
            ("Label", "EnumProperty", 0, "ERecTestEnum::B", ("ERecTestEnum::B", "ERecTestEnum::A", "ERecTestEnum::B")),
            ("Kind", "NameProperty", 1, "ItemA", ("ItemA", "ItemA", "ItemB")),
            ("Structs", "StructProperty", 1, {"x": 7, "y": 8, "z": 9}, None),
        )
        for prop_name, _, index, value, expected in cases:
            with self.subTest(property=prop_name):
                updated, decoded = self.apply_and_roundtrip(
                    insert,
                    {
                        "row": "Alpha",
                        "property": prop_name,
                        "index": index,
                        "value": value,
                    },
                    table=table,
                    bundle=bundle,
                )
                for item in (updated, decoded):
                    actual = item.row("Alpha").get(prop_name).value
                    if expected is not None:
                        self.assertEqual(actual, expected)
                if prop_name == "Rate":
                    self.assertEqual(
                        updated.row("Alpha").get("Rate").value[1],
                        struct.unpack("<f", struct.pack("<f", 0.1))[0],
                    )
                if prop_name == "Structs":
                    for item in (updated, decoded):
                        inserted_struct = (
                            item.row("Alpha").get("Structs").value[1]
                        )
                        self.assertEqual(inserted_struct.x, 7.0)
                        self.assertEqual(inserted_struct.y, 8.0)
                        self.assertEqual(inserted_struct.z, 9.0)

    def test_insert_text_and_tagged_struct_arrays(self):
        text_bundle = custom_text_array_bundle()
        text_table = self.codec.decode(text_bundle)
        updated, decoded = self.apply_and_roundtrip(
            DataTableInsertArrayElementHandler(),
            {
                "row": "Alpha",
                "property": "Caption",
                "index": 1,
                "value": {
                    "history": "base",
                    "namespace": "DT_TestNamespace",
                    "key": "TextKey",
                    "source_string": "Inserted",
                    "flags": 12,
                },
            },
            table=text_table,
            bundle=text_bundle,
        )
        for table in (updated, decoded):
            values = table.row("Alpha").get("Caption").value
            self.assertEqual(len(values), 3)
            self.assertEqual(values[1].flags, 12)
            self.assertEqual(values[1].source_string, "Inserted")
            self.assertEqual(values[0].flags, 7)
            self.assertEqual(values[2].flags, 5)

        struct_bundle = custom_bundle(
            [
                array_struct_prop(
                    "Structs",
                    "RecCue",
                    [
                        struct_body(
                            prop("Count", "IntProperty", struct.pack("<i", 1)),
                            prop(
                                "Label",
                                "NameProperty",
                                fname("ItemA"),
                            ),
                        )
                    ],
                )
            ]
        )
        struct_table = self.codec.decode(struct_bundle)
        updated, decoded = self.apply_and_roundtrip(
            DataTableInsertArrayElementHandler(),
            {
                "row": "Alpha",
                "property": "Structs",
                "index": 0,
                "value": {"Count": 9, "Label": "ItemB"},
            },
            table=struct_table,
            bundle=struct_bundle,
        )
        for table in (updated, decoded):
            structs = table.row("Alpha").get("Structs").value
            self.assertEqual(len(structs), 2)
            self.assertEqual(structs[0].get("Count").value, 9)
            self.assertEqual(structs[0].get("Label").value, "ItemB")

    def test_remove_and_move_preserve_untouched_values(self):
        text_bundle = custom_text_array_bundle()
        text_table = self.codec.decode(text_bundle)
        removed, decoded_removed = self.apply_and_roundtrip(
            DataTableRemoveArrayElementHandler(),
            {"row": "Alpha", "property": "Caption", "index": 0},
            table=text_table,
            bundle=text_bundle,
        )
        for table in (removed, decoded_removed):
            values = table.row("Alpha").get("Caption").value
            self.assertEqual(len(values), 1)
            self.assertEqual(values[0].flags, 5)
        moved, decoded_moved = self.apply_and_roundtrip(
            DataTableMoveArrayElementHandler(),
            {
                "row": "Alpha",
                "property": "Caption",
                "from_index": 1,
                "to_index": 0,
            },
            table=text_table,
            bundle=text_bundle,
        )
        for table in (moved, decoded_moved):
            values = table.row("Alpha").get("Caption").value
            self.assertEqual(values[0].flags, 5)
            self.assertEqual(values[1].flags, 7)
            self.assertEqual(values[1].source_string, "First")

    def test_validate_rejects_bad_schema_and_indexes(self):
        insert = DataTableInsertArrayElementHandler()
        remove = DataTableRemoveArrayElementHandler()
        move = DataTableMoveArrayElementHandler()
        bad_insert = (
            {"row": "Alpha", "property": "Numbers", "index": 0},
            {"row": "Alpha", "property": "Numbers", "index": 0, "value": 1, "extra": 1},
            {"row": "Alpha", "property": "Numbers", "index": -1, "value": 1},
            {"row": "Alpha", "property": "Numbers", "index": True, "value": 1},
            {"row": "Alpha", "property": "Numbers", "index": 0, "value": None},
            {"row": "", "property": "Numbers", "index": 0, "value": 1},
        )
        for params in bad_insert:
            with self.subTest(op=INSERT_OP, params=params):
                with self.assertRaises(DataTableOperationError):
                    insert.validate(ModOperation(INSERT_OP, TARGET, params))
        for handler, op_name, params in (
            (remove, REMOVE_OP, {"row": "Alpha", "property": "Numbers"}),
            (remove, REMOVE_OP, {"row": "Alpha", "property": "Numbers", "index": -1}),
            (move, MOVE_OP, {"row": "Alpha", "property": "Numbers", "from_index": 0}),
            (move, MOVE_OP, {"row": "Alpha", "property": "Numbers", "from_index": 0, "to_index": -1}),
            (move, MOVE_OP, {"row": "Alpha", "property": "Numbers", "from_index": 0, "to_index": 0, "x": 1}),
        ):
            with self.subTest(op=op_name, params=params):
                with self.assertRaises(DataTableOperationError):
                    handler.validate(ModOperation(op_name, TARGET, params))

    def test_apply_rejects_out_of_range_wrong_types_and_unsupported_arrays(self):
        insert = DataTableInsertArrayElementHandler()
        remove = DataTableRemoveArrayElementHandler()
        move = DataTableMoveArrayElementHandler()
        for handler, op_name, params in (
            (insert, INSERT_OP, {"row": "Alpha", "property": "Numbers", "index": 4, "value": 1}),
            (insert, INSERT_OP, {"row": "Alpha", "property": "Level", "index": 0, "value": 1}),
            (insert, INSERT_OP, {"row": "Alpha", "property": "Numbers", "index": 0, "value": "x"}),
            (remove, REMOVE_OP, {"row": "Alpha", "property": "Numbers", "index": 3}),
            (remove, REMOVE_OP, {"row": "Alpha", "property": "Level", "index": 0}),
            (move, MOVE_OP, {"row": "Alpha", "property": "Numbers", "from_index": 0, "to_index": 3}),
            (move, MOVE_OP, {"row": "Alpha", "property": "Numbers", "from_index": 3, "to_index": 0}),
        ):
            with self.subTest(op=op_name, params=params):
                with self.assertRaises(DataTableOperationError):
                    handler.apply(
                        self.table, ModOperation(op_name, TARGET, params)
                    )
        unsupported = self.codec.decode(
            custom_bundle([array_prop("Numbers", "MapProperty", [])])
        )
        with self.assertRaisesRegex(
            DataTableOperationError, "ArrayProperty inner type"
        ):
            remove.apply(
                unsupported,
                ModOperation(
                    REMOVE_OP,
                    TARGET,
                    {
                        "row": "Alpha",
                        "property": "Numbers",
                        "index": 0,
                    },
                ),
            )
        empty = self.codec.decode(
            custom_bundle(
                [
                    array_prop("Numbers", "StrProperty", []),
                ]
            )
        )
        with self.assertRaisesRegex(
            DataTableOperationError, "out of range"
        ):
            remove.apply(
                empty,
                ModOperation(
                    REMOVE_OP,
                    TARGET,
                    {"row": "Alpha", "property": "Numbers", "index": 0},
                ),
            )
        with self.assertRaisesRegex(
            DataTableOperationError, "cannot infer the fields"
        ):
            tagged_empty = self.codec.decode(
                custom_bundle(
                    [array_struct_prop("Structs", "RecCue", [])]
                )
            )
            insert.apply(
                tagged_empty,
                ModOperation(
                    INSERT_OP,
                    TARGET,
                    {
                        "row": "Alpha",
                        "property": "Structs",
                        "index": 0,
                        "value": {"Count": 1},
                    },
                ),
            )

    def test_conflict_keys_descriptions_and_protocols(self):
        handlers = (
            DataTableInsertArrayElementHandler(),
            DataTableRemoveArrayElementHandler(),
            DataTableMoveArrayElementHandler(),
        )
        for handler in handlers:
            self.assertEqual(handler.codec_id, "record.datatable")
            self.assertEqual(handler.api_version, API_VERSION)
            self.assertIsInstance(handler, OperationHandler)
            self.assertIsInstance(handler, OperationConflictHandler)
            self.assertIsInstance(handler, OperationDiagnosticHandler)
        self.assertEqual(
            handlers[0].conflict_key(
                ModOperation(
                    INSERT_OP,
                    TARGET,
                    {"row": "Alpha", "property": "Numbers", "index": 0, "value": 1},
                )
            ),
            "row 'Alpha' property 'Numbers' array_index 0",
        )
        self.assertEqual(
            handlers[1].conflict_key(
                ModOperation(
                    REMOVE_OP,
                    TARGET,
                    {"row": "Alpha", "property": "Numbers", "index": 1},
                )
            ),
            "row 'Alpha' property 'Numbers' array_index 0",
        )
        self.assertEqual(
            handlers[2].conflict_key(
                ModOperation(
                    MOVE_OP,
                    TARGET,
                    {
                        "row": "Alpha",
                        "property": "Numbers",
                        "from_index": 0,
                        "to_index": 2,
                    },
                )
            ),
            "row 'Alpha' property 'Numbers' array_index 0",
        )
        op = ModOperation(
            INSERT_OP,
            TARGET,
            {"row": "Alpha", "property": "Numbers", "index": 1, "value": 9},
        )
        after = handlers[0].apply(self.table, op)
        self.assertEqual(
            handlers[0].describe_change(op, self.table, after),
            "row 'Alpha' property 'Numbers' array_index 0 array index 1: "
            "2 -> 9 (length 3 -> 4)",
        )
        remove_op = ModOperation(
            REMOVE_OP,
            TARGET,
            {"row": "Alpha", "property": "Numbers", "index": 1},
        )
        removed = handlers[1].apply(self.table, remove_op)
        self.assertEqual(
            handlers[1].describe_change(remove_op, self.table, removed),
            "row 'Alpha' property 'Numbers' array_index 0 array index 1: "
            "2 -> 3 (length 3 -> 2)",
        )
        move_op = ModOperation(
            MOVE_OP,
            TARGET,
            {
                "row": "Alpha",
                "property": "Numbers",
                "from_index": 0,
                "to_index": 2,
            },
        )
        moved = handlers[2].apply(self.table, move_op)
        self.assertIn(
            "array index 0 -> 2: 1 (length 3 -> 3)",
            handlers[2].describe_change(move_op, self.table, moved),
        )


class ByteMapHandlerTests(unittest.TestCase):
    def setUp(self):
        self.codec = DataTableCodec()
        self.bundle = custom_bundle(
            [
                map_prop(
                    "Tint", "ByteProperty", "ByteProperty", [(1, 2), (3, 4)]
                ),
                map_prop(
                    "Kind", "ByteProperty", "StrProperty", [(7, "a")]
                ),
            ]
        )
        self.table = self.codec.decode(self.bundle)
        self.set_handler = DataTableSetMapEntryHandler()
        self.remove_handler = DataTableRemoveMapEntryHandler()

    def apply(self, handler, params):
        op = ModOperation(handler.op, TARGET, params)
        handler.validate(op)
        updated = handler.apply(self.table, op)
        rebuilt = self.codec.encode(updated, self.bundle)
        return op, updated, self.codec.decode(rebuilt)

    def test_byte_maps_set_add_and_remove(self):
        op, updated, decoded = self.apply(
            self.set_handler,
            {"row": "Alpha", "property": "Tint", "key": 1, "value": 200},
        )
        for table in (updated, decoded):
            prop_value = table.row("Alpha").get("Tint")
            self.assertEqual(
                byte_map_pairs(prop_value), [(1, 200), (3, 4)]
            )
        self.assertIn("map key 1: 2 -> 200", self.set_handler.describe_change(op, self.table, updated))

        _, updated, decoded = self.apply(
            self.set_handler,
            {"row": "Alpha", "property": "Tint", "key": 9, "value": 0},
        )
        for table in (updated, decoded):
            self.assertEqual(
                byte_map_pairs(table.row("Alpha").get("Tint")),
                [(1, 2), (3, 4), (9, 0)],
            )
        op, updated, decoded = self.apply(
            self.remove_handler,
            {"row": "Alpha", "property": "Tint", "key": 3},
        )
        for table in (updated, decoded):
            self.assertEqual(
                byte_map_pairs(table.row("Alpha").get("Tint")),
                [(1, 2)],
            )
        self.assertIn(
            "map key 3: 4 -> None",
            self.remove_handler.describe_change(op, self.table, updated),
        )
        _, updated, decoded = self.apply(
            self.set_handler,
            {"row": "Alpha", "property": "Kind", "key": 8, "value": "b"},
        )
        for table in (updated, decoded):
            self.assertEqual(
                table.row("Alpha").get("Kind").value.data,
                struct.pack("<i", 2)
                + bytes([7])
                + struct.pack("<i", 2)
                + b"a\x00"
                + bytes([8])
                + struct.pack("<i", 2)
                + b"b\x00",
            )

    def test_byte_map_rejects_invalid_values_and_wrong_types(self):
        for value in (None, [1], {"x": 1}):
            with self.subTest(validate_value=value):
                op = ModOperation(
                    self.set_handler.op,
                    TARGET,
                    {
                        "row": "Alpha",
                        "property": "Tint",
                        "key": 1,
                        "value": value,
                    },
                )
                with self.assertRaises(DataTableOperationError):
                    self.set_handler.validate(op)
        for value in (-1, 256, True, 1.5, "1"):
            with self.subTest(apply_value=value):
                op = ModOperation(
                    self.set_handler.op,
                    TARGET,
                    {"row": "Alpha", "property": "Tint", "key": 1, "value": value},
                )
                with self.assertRaises(DataTableOperationError):
                    self.set_handler.apply(self.table, op)
        for key in (-1, 256, True, 1.5, "1", None):
            with self.subTest(key=key):
                op = ModOperation(
                    self.remove_handler.op,
                    TARGET,
                    {"row": "Alpha", "property": "Tint", "key": key},
                )
                with self.assertRaises(DataTableOperationError):
                    self.remove_handler.apply(self.table, op)
        missing = ModOperation(
            self.remove_handler.op,
            TARGET,
            {"row": "Alpha", "property": "Tint", "key": 5},
        )
        with self.assertRaisesRegex(DataTableOperationError, "no entry"):
            self.remove_handler.apply(self.table, missing)
        wrong = ModOperation(
            self.remove_handler.op,
            TARGET,
            {"row": "Alpha", "property": "Level", "key": 1},
        )
        with self.assertRaises(DataTableOperationError):
            self.remove_handler.apply(self.table, wrong)

    def test_byte_map_conflict_keys_and_metadata(self):
        op = ModOperation(
            self.set_handler.op,
            TARGET,
            {"row": "Alpha", "property": "Tint", "key": 1, "value": 9},
        )
        self.assertEqual(
            self.set_handler.conflict_key(op),
            "row 'Alpha' property 'Tint' array_index 0 map key number 1",
        )
        self.assertEqual(self.set_handler.api_version, API_VERSION)


class ArrayLifecycleBuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.source = two_array_source()
        self.registry = record_registry()

    def test_registry_contains_new_handlers(self):
        for op_name in (INSERT_OP, REMOVE_OP, MOVE_OP):
            self.assertIsNotNone(self.registry.operation(op_name))

    def test_build_and_preflight_apply_lifecycle_operations(self):
        manifest = write_mod(
            self.base / "lifecycle",
            [
                {
                    "op": INSERT_OP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Numbers",
                        "index": 1,
                        "value": 9,
                    },
                },
                {
                    "op": MOVE_OP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Names",
                        "from_index": 0,
                        "to_index": 1,
                    },
                },
            ],
            mod_id="lifecycle-mod",
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertTrue(result.outputs[0].changed)
        self.assertEqual(
            [(item.index, item.op, item.changed) for item in result.diagnostics],
            [(1, INSERT_OP, True), (2, MOVE_OP, True)],
        )
        report = result.report()
        self.assertIn(
            "array index 1: 2 -> 9 (length 3 -> 4)", report
        )
        self.assertIn(
            "array index 0 -> 1: 'ItemA' (length 2 -> 2)", report
        )
        preflight = preflight_mod(manifest, self.source, self.registry)
        self.assertTrue(preflight.targets[0].changed)
        self.assertIn("array index 1: 2 -> 9", preflight.report())
        self.assertIn("array index 0 -> 1: 'ItemA'", preflight.report())

    def test_lifecycle_conflicts_on_array_cell(self):
        manifest = write_mod(
            self.base / "conflict",
            [
                {
                    "op": INSERT_OP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Numbers",
                        "index": 0,
                        "value": 9,
                    },
                },
                {
                    "op": MOVE_OP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Numbers",
                        "from_index": 0,
                        "to_index": 2,
                    },
                },
            ],
            mod_id="lifecycle-conflict",
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        self.assertIn("conflicting operations 1 and 2", str(ctx.exception))
        self.assertIn(
            "row 'Alpha' property 'Numbers' array_index 0",
            str(ctx.exception),
        )

    def test_noop_move_is_unchanged(self):
        manifest = write_mod(
            self.base / "noop",
            [
                {
                    "op": MOVE_OP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Numbers",
                        "from_index": 1,
                        "to_index": 1,
                    },
                },
            ],
            mod_id="noop-move",
        )
        result = preflight_mod(manifest, self.source, self.registry)
        self.assertFalse(result.targets[0].changed)
        self.assertFalse(result.diagnostics[0].changed)
        self.assertIn("[unchanged]", result.report())


if __name__ == "__main__":
    unittest.main()
