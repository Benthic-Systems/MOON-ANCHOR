from dataclasses import replace
from pathlib import Path
import struct
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import (
    AssetBundle,
    BuildError,
    MemoryAssetSource,
    ModOperation,
    build_mod,
    preflight_mod,
)
from moonanchor.adapters.record import (
    DataTableCodec,
    DataTableError,
    DataTableInsertArrayElementHandler,
    DataTableMoveArrayElementHandler,
    DataTableOperationError,
    DataTableRemoveArrayElementHandler,
    DataTableRemoveMapEntryHandler,
    DataTableSetArrayHandler,
    DataTableSetMapEntryHandler,
    DataTableSoftObject,
    record_registry,
)
from tests import test_record_datatable as tdt
from tests.test_pipeline import TARGET, write_mod
from tests.test_record_collection_operations import (
    array_prop,
    custom_bundle,
    map_prop,
    operation,
    read_test_map_pairs,
    read_test_fstring,
)
from tests.test_record_datatable import (
    build_fixture,
    fname,
    fstring,
    prop,
)

SET_ARRAY = "datatable.set_array"
INSERT_ARRAY = "datatable.insert_array_element"
REMOVE_ARRAY = "datatable.remove_array_element"
MOVE_ARRAY = "datatable.move_array_element"
SET_MAP = "datatable.set_map_entry"
REMOVE_MAP = "datatable.remove_map_entry"


def op(name, params):
    return ModOperation(name, TARGET, params)


def bundle_from_fixture(fixture):
    return AssetBundle(
        {
            "DT_Test.uasset": fixture["uasset"],
            "DT_Test.uexp": fixture["uexp"],
        }
    )


def custom_source(properties):
    fixture = build_fixture(raw_rows=[(fname("Alpha"), list(properties))])
    return MemoryAssetSource({TARGET: bundle_from_fixture(fixture)})


def make_fixture_bundle(build_rows, names):
    original = tdt.NAMES
    try:
        tdt.NAMES = list(names)
        raw_rows = build_rows()
        return bundle_from_fixture(
            build_fixture(raw_rows=raw_rows)
        )
    finally:
        tdt.NAMES = original


class SoftObjectAndObjectArrayTests(unittest.TestCase):
    def setUp(self):
        self.codec = DataTableCodec()
        self.bundle = custom_bundle(
            [
                array_prop(
                    "Icon",
                    "SoftObjectProperty",
                    [fname("/Game/Test/Asset.Asset") + fstring("")],
                ),
                array_prop(
                    "ObjectRefs",
                    "ObjectProperty",
                    [struct.pack("<i", -2)],
                ),
            ]
        )
        self.table = self.codec.decode(self.bundle)
        self.set_handler = DataTableSetArrayHandler()
        self.insert_handler = DataTableInsertArrayElementHandler()
        self.remove_handler = DataTableRemoveArrayElementHandler()
        self.move_handler = DataTableMoveArrayElementHandler()

    def apply_and_roundtrip(self, handler, name, params, table=None):
        operation_obj = op(name, params)
        handler.validate(operation_obj)
        source_table = self.table if table is None else table
        updated = handler.apply(source_table, operation_obj)
        rebuilt = self.codec.encode(updated, self.bundle)
        return updated, self.codec.decode(rebuilt)

    def test_set_array_roundtrips_soft_object_and_object_references(self):
        updated, decoded = self.apply_and_roundtrip(
            self.set_handler,
            SET_ARRAY,
            {
                "row": "Alpha",
                "property": "Icon",
                "value": [
                    {"asset_path": "ItemA", "sub_path": "Sub/A"},
                    {"asset_path": "ItemB"},
                ],
            },
        )
        expected_soft = (
            DataTableSoftObject("ItemA", "Sub/A"),
            DataTableSoftObject("ItemB", ""),
        )
        for table in (updated, decoded):
            self.assertEqual(table.row("Alpha").get("Icon").value, expected_soft)
            self.assertEqual(
                table.row("Alpha").get("ObjectRefs").value, (-2,)
            )

        updated, decoded = self.apply_and_roundtrip(
            self.set_handler,
            SET_ARRAY,
            {
                "row": "Alpha",
                "property": "ObjectRefs",
                "value": [-1, 0, 1],
            },
        )
        for table in (updated, decoded):
            self.assertEqual(
                table.row("Alpha").get("ObjectRefs").value, (-1, 0, 1)
            )
            self.assertEqual(
                table.row("Alpha").get("Icon").value,
                (DataTableSoftObject("/Game/Test/Asset.Asset", ""),),
            )
        self.assertEqual(
            self.table.row("Alpha").get("ObjectRefs").value, (-2,)
        )

    def test_insert_remove_and_move_support_new_array_element_types(self):
        updated, decoded = self.apply_and_roundtrip(
            self.insert_handler,
            INSERT_ARRAY,
            {
                "row": "Alpha",
                "property": "Icon",
                "index": 0,
                "value": {"asset_path": "ItemB", "sub_path": "Sub/B"},
            },
        )
        expected = (
            DataTableSoftObject("ItemB", "Sub/B"),
            DataTableSoftObject("/Game/Test/Asset.Asset", ""),
        )
        for table in (updated, decoded):
            self.assertEqual(table.row("Alpha").get("Icon").value, expected)

        updated, decoded = self.apply_and_roundtrip(
            self.move_handler,
            MOVE_ARRAY,
            {
                "row": "Alpha",
                "property": "Icon",
                "from_index": 0,
                "to_index": 1,
            },
            table=updated,
        )
        for table in (updated, decoded):
            self.assertEqual(
                table.row("Alpha").get("Icon").value, expected[::-1]
            )

        updated, decoded = self.apply_and_roundtrip(
            self.remove_handler,
            REMOVE_ARRAY,
            {"row": "Alpha", "property": "Icon", "index": 0},
            table=updated,
        )
        for table in (updated, decoded):
            self.assertEqual(
                table.row("Alpha").get("Icon").value,
                (DataTableSoftObject("ItemB", "Sub/B"),),
            )

        updated, decoded = self.apply_and_roundtrip(
            self.insert_handler,
            INSERT_ARRAY,
            {
                "row": "Alpha",
                "property": "ObjectRefs",
                "index": 1,
                "value": 1,
            },
        )
        for table in (updated, decoded):
            self.assertEqual(
                table.row("Alpha").get("ObjectRefs").value, (-2, 1)
            )

        moved = self.move_handler.apply(
            self.table,
            op(
                MOVE_ARRAY,
                {
                    "row": "Alpha",
                    "property": "ObjectRefs",
                    "from_index": 0,
                    "to_index": 0,
                },
            ),
        )
        self.assertIs(moved, self.table)

    def test_empty_reference_arrays_accept_new_elements(self):
        bundle = custom_bundle(
            [
                array_prop("Icon", "SoftObjectProperty", []),
                array_prop("ObjectRefs", "ObjectProperty", []),
            ]
        )
        table = self.codec.decode(bundle)
        operation_obj = op(
            INSERT_ARRAY,
            {
                "row": "Alpha",
                "property": "Icon",
                "index": 0,
                "value": {"asset_path": "ItemA"},
            },
        )
        self.insert_handler.validate(operation_obj)
        updated = self.insert_handler.apply(table, operation_obj)
        decoded = self.codec.decode(self.codec.encode(updated, bundle))
        for item in (updated, decoded):
            self.assertEqual(
                item.row("Alpha").get("Icon").value,
                (DataTableSoftObject("ItemA", ""),),
            )
        operation_obj = op(
            SET_ARRAY,
            {
                "row": "Alpha",
                "property": "ObjectRefs",
                "value": [-1, 0],
            },
        )
        updated = self.set_handler.apply(table, operation_obj)
        decoded = self.codec.decode(self.codec.encode(updated, bundle))
        for item in (updated, decoded):
            self.assertEqual(
                item.row("Alpha").get("ObjectRefs").value, (-1, 0)
            )

    def test_rejects_invalid_soft_object_and_object_reference_values(self):
        invalid_soft = [
            "ItemA",
            {},
            {"asset_path": "ItemA", "extra": 1},
            {"asset_path": ""},
            {"asset_path": "ItemA", "sub_path": 5},
            {"asset_path": "ItemA\x00"},
            {"asset_path": "ItemA\ud800"},
            {"asset_path": "ItemA", "sub_path": "bad\x00"},
            {"asset_path": "MissingName"},
            None,
            [1],
        ]
        for value in invalid_soft:
            for handler, name, extra in (
                (self.set_handler, SET_ARRAY, {"value": [value]}),
                (
                    self.insert_handler,
                    INSERT_ARRAY,
                    {"index": 0, "value": value},
                ),
            ):
                params = {"row": "Alpha", "property": "Icon", **extra}
                with self.subTest(name=name, value=value):
                    with self.assertRaises(DataTableOperationError):
                        operation_obj = op(name, params)
                        handler.validate(operation_obj)
                        handler.apply(self.table, operation_obj)

        invalid_objects = [True, "1", 2**31, -(2**31) - 1, -3, 2, 1.0, None]
        for value in invalid_objects:
            for handler, name, extra in (
                (self.set_handler, SET_ARRAY, {"value": [value]}),
                (
                    self.insert_handler,
                    INSERT_ARRAY,
                    {"index": 0, "value": value},
                ),
            ):
                params = {"row": "Alpha", "property": "ObjectRefs", **extra}
                with self.subTest(name=name, value=value):
                    with self.assertRaises(DataTableOperationError):
                        operation_obj = op(name, params)
                        handler.validate(operation_obj)
                        handler.apply(self.table, operation_obj)

        with self.assertRaisesRegex(
            DataTableOperationError, "name map"
        ):
            self.set_handler.apply(
                self.table,
                op(
                    SET_ARRAY,
                    {
                        "row": "Alpha",
                        "property": "Icon",
                        "value": [{"asset_path": "MissingName"}],
                    },
                ),
            )
        with self.assertRaisesRegex(
            DataTableOperationError, "import/export table range"
        ):
            self.set_handler.apply(
                self.table,
                op(
                    SET_ARRAY,
                    {
                        "row": "Alpha",
                        "property": "ObjectRefs",
                        "value": [2],
                    },
                ),
            )
    def test_reference_map_operations_share_cell_conflicts(self):
        first = op(
            SET_ARRAY,
            {"row": "Alpha", "property": "Icon", "value": []},
        )
        second = op(
            INSERT_ARRAY,
            {
                "row": "Alpha",
                "property": "Icon",
                "index": 0,
                "value": {"asset_path": "ItemA"},
            },
        )
        self.assertEqual(
            self.set_handler.conflict_key(first),
            "row 'Alpha' property 'Icon' array_index 0",
        )
        self.assertEqual(
            self.set_handler.conflict_key(first),
            self.insert_handler.conflict_key(second),
        )


class FNameAndObjectMapTests(unittest.TestCase):
    def setUp(self):
        self.codec = DataTableCodec()
        self.set_handler = DataTableSetMapEntryHandler()
        self.remove_handler = DataTableRemoveMapEntryHandler()

    def roundtrip(self, table, bundle):
        return self.codec.decode(self.codec.encode(table, bundle))

    def apply(self, handler, name, table, bundle, params):
        operation_obj = op(name, params)
        handler.validate(operation_obj)
        updated = handler.apply(table, operation_obj)
        return updated, self.roundtrip(updated, bundle), operation_obj

    def test_fname_keyed_map_sets_updates_appends_removes_and_describes(self):
        bundle = custom_bundle(
            [
                map_prop(
                    "Label",
                    "NameProperty",
                    "StrProperty",
                    [("ItemA", "one"), ("ItemB", "two")],
                )
            ]
        )
        table = self.codec.decode(bundle)
        self.assertEqual(
            read_test_map_pairs(table.row("Alpha").get("Label")),
            [("ItemA", "one"), ("ItemB", "two")],
        )
        untouched_entry = fname("ItemA") + fstring("one")
        noop = op(
            SET_MAP,
            {
                "row": "Alpha",
                "property": "Label",
                "key": "ItemA",
                "value": "one",
            },
        )
        self.set_handler.validate(noop)
        self.assertIs(self.set_handler.apply(table, noop), table)

        updated, decoded, operation_obj = self.apply(
            self.set_handler,
            SET_MAP,
            table,
            bundle,
            {
                "row": "Alpha",
                "property": "Label",
                "key": "ItemB",
                "value": "TWO",
            },
        )
        self.assertEqual(
            self.set_handler.describe_change(operation_obj, table, updated),
            "row 'Alpha' property 'Label' array_index 0 map key 'ItemB': "
            "'two' -> 'TWO'",
        )
        for item in (updated, decoded):
            pairs = read_test_map_pairs(item.row("Alpha").get("Label"))
            self.assertEqual(pairs, [("ItemA", "one"), ("ItemB", "TWO")])
            self.assertTrue(
                item.row("Alpha").get("Label").value.data.startswith(
                    struct.pack("<i", 2) + untouched_entry
                )
            )

        updated2, decoded, operation_obj = self.apply(
            self.set_handler,
            SET_MAP,
            updated,
            bundle,
            {
                "row": "Alpha",
                "property": "Label",
                "key": "Alpha",
                "value": "three",
            },
        )
        self.assertEqual(
            self.set_handler.describe_change(operation_obj, updated, updated2),
            "row 'Alpha' property 'Label' array_index 0 map key 'Alpha': "
            "None -> 'three'",
        )
        for item in (updated2, decoded):
            self.assertEqual(
                read_test_map_pairs(item.row("Alpha").get("Label")),
                [("ItemA", "one"), ("ItemB", "TWO"), ("Alpha", "three")],
            )

        removed, decoded, operation_obj = self.apply(
            self.remove_handler,
            REMOVE_MAP,
            updated2,
            bundle,
            {"row": "Alpha", "property": "Label", "key": "ItemA"},
        )
        self.assertEqual(
            self.remove_handler.describe_change(
                operation_obj, updated2, removed
            ),
            "row 'Alpha' property 'Label' array_index 0 map key 'ItemA': "
            "'one' -> None",
        )
        for item in (removed, decoded):
            self.assertEqual(
                read_test_map_pairs(item.row("Alpha").get("Label")),
                [("ItemB", "TWO"), ("Alpha", "three")],
            )

    def test_fname_keys_resolve_numeric_suffix_and_skip_label_rewrites(self):
        body = (
            struct.pack("<i", 1)
            + fname("ItemA", 3)
            + fstring("one")
        )
        bundle = custom_bundle(
            [
                prop(
                    "Label",
                    "MapProperty",
                    body,
                    type_specific=fname("NameProperty")
                    + fname("StrProperty"),
                )
            ]
        )
        table = self.codec.decode(bundle)
        self.assertEqual(
            read_test_map_pairs(table.row("Alpha").get("Label")),
            [("ItemA_2", "one")],
        )
        updated, decoded, _ = self.apply(
            self.set_handler,
            SET_MAP,
            table,
            bundle,
            {
                "row": "Alpha",
                "property": "Label",
                "key": "ItemA_2",
                "value": "updated",
            },
        )
        for item in (updated, decoded):
            prop_obj = item.row("Alpha").get("Label")
            self.assertEqual(
                read_test_map_pairs(prop_obj), [("ItemA_2", "updated")]
            )
            self.assertEqual(
                prop_obj.value.data,
                struct.pack("<i", 1)
                + fname("ItemA", 3)
                + fstring("updated"),
            )
        removed, decoded, _ = self.apply(
            self.remove_handler,
            REMOVE_MAP,
            updated,
            bundle,
            {"row": "Alpha", "property": "Label", "key": "ItemA_2"},
        )
        for item in (removed, decoded):
            self.assertEqual(
                item.row("Alpha").get("Label").value.data,
                struct.pack("<i", 0),
            )

    def test_enum_and_name_map_values_and_missing_names(self):
        bundle = custom_bundle(
            [
                map_prop(
                    "Label",
                    "EnumProperty",
                    "NameProperty",
                    [
                        ("ERecTestEnum::A", "ItemA"),
                        ("ERecTestEnum::B", "ItemB"),
                    ],
                )
            ]
        )
        table = self.codec.decode(bundle)
        updated, decoded, _ = self.apply(
            self.set_handler,
            SET_MAP,
            table,
            bundle,
            {
                "row": "Alpha",
                "property": "Label",
                "key": "ERecTestEnum::A",
                "value": "ItemB",
            },
        )
        for item in (updated, decoded):
            self.assertEqual(
                read_test_map_pairs(item.row("Alpha").get("Label")),
                [
                    ("ERecTestEnum::A", "ItemB"),
                    ("ERecTestEnum::B", "ItemB"),
                ],
            )
        removed, decoded, _ = self.apply(
            self.remove_handler,
            REMOVE_MAP,
            updated,
            bundle,
            {"row": "Alpha", "property": "Label", "key": "ERecTestEnum::B"},
        )
        for item in (removed, decoded):
            self.assertEqual(
                read_test_map_pairs(item.row("Alpha").get("Label")),
                [("ERecTestEnum::A", "ItemB")],
            )
        for key, value in (
            ("MissingName", "ItemA"),
            ("ERecTestEnum::A", "MissingName"),
        ):
            with self.subTest(key=key, value=value):
                with self.assertRaisesRegex(
                    DataTableOperationError, "name map"
                ):
                    self.set_handler.apply(
                        table,
                        op(
                            SET_MAP,
                            {
                                "row": "Alpha",
                                "property": "Label",
                                "key": key,
                                "value": value,
                            },
                        ),
                    )

    def test_soft_object_map_entries_support_keys_and_values(self):
        bundle = custom_bundle(
            [
                map_prop(
                    "Label",
                    "NameProperty",
                    "SoftObjectProperty",
                    [
                        (
                            "ItemA",
                            ("/Game/Test/Asset.Asset", "Sub"),
                        )
                    ],
                ),
                map_prop(
                    "Icon",
                    "SoftObjectProperty",
                    "IntProperty",
                    [
                        (("/Game/Test/Asset.Asset", ""), 4),
                    ],
                ),
            ]
        )
        table = self.codec.decode(bundle)
        existing_value = DataTableSoftObject("/Game/Test/Asset.Asset", "Sub")
        self.assertEqual(
            read_test_map_pairs(table.row("Alpha").get("Label")),
            [("ItemA", existing_value)],
        )
        noop = op(
            SET_MAP,
            {
                "row": "Alpha",
                "property": "Label",
                "key": "ItemA",
                "value": {"asset_path": "/Game/Test/Asset.Asset",
                          "sub_path": "Sub"},
            },
        )
        self.set_handler.validate(noop)
        self.assertIs(self.set_handler.apply(table, noop), table)

        updated, decoded, operation_obj = self.apply(
            self.set_handler,
            SET_MAP,
            table,
            bundle,
            {
                "row": "Alpha",
                "property": "Label",
                "key": "ItemB",
                "value": {"asset_path": "ItemA", "sub_path": "Sub/B"},
            },
        )
        expected = [
            ("ItemA", existing_value),
            ("ItemB", DataTableSoftObject("ItemA", "Sub/B")),
        ]
        for item in (updated, decoded):
            self.assertEqual(
                read_test_map_pairs(item.row("Alpha").get("Label")), expected
            )
        self.assertIn(
            "map key 'ItemB': None -> "
            "DataTableSoftObject(asset_path='ItemA', sub_path='Sub/B')",
            self.set_handler.describe_change(operation_obj, table, updated),
        )

        updated2, decoded, _ = self.apply(
            self.set_handler,
            SET_MAP,
            updated,
            bundle,
            {
                "row": "Alpha",
                "property": "Label",
                "key": "Alpha",
                "value": {"asset_path": "/Game/Test/Asset.Asset"},
            },
        )
        expected2 = expected + [
            (
                "Alpha",
                DataTableSoftObject(
                    "/Game/Test/Asset.Asset", ""
                ),
            )
        ]
        for item in (updated2, decoded):
            self.assertEqual(
                read_test_map_pairs(item.row("Alpha").get("Label")),
                expected2,
            )

        soft_key = {"asset_path": "/Game/Test/Asset.Asset"}
        icon_value = DataTableSoftObject("/Game/Test/Asset.Asset", "")
        updated3, decoded, operation_obj = self.apply(
            self.set_handler,
            SET_MAP,
            table,
            bundle,
            {
                "row": "Alpha",
                "property": "Icon",
                "key": soft_key,
                "value": 9,
            },
        )
        for item in (updated3, decoded):
            self.assertEqual(
                read_test_map_pairs(item.row("Alpha").get("Icon")),
                [(icon_value, 9)],
            )
        self.assertIn(
            "map key {'asset_path': '/Game/Test/Asset.Asset'}: 4 -> 9",
            self.set_handler.describe_change(operation_obj, table, updated3),
        )
        added, decoded, _ = self.apply(
            self.set_handler,
            SET_MAP,
            updated3,
            bundle,
            {
                "row": "Alpha",
                "property": "Icon",
                "key": {"asset_path": "ItemA", "sub_path": "Other"},
                "value": 7,
            },
        )
        for item in (added, decoded):
            self.assertEqual(
                read_test_map_pairs(item.row("Alpha").get("Icon")),
                [(icon_value, 9), (DataTableSoftObject("ItemA", "Other"), 7)],
            )
        removed, decoded, _ = self.apply(
            self.remove_handler,
            REMOVE_MAP,
            added,
            bundle,
            {
                "row": "Alpha",
                "property": "Icon",
                "key": {"asset_path": "ItemA", "sub_path": "Other"},
            },
        )
        for item in (removed, decoded):
            self.assertEqual(
                read_test_map_pairs(item.row("Alpha").get("Icon")),
                [(icon_value, 9)],
            )

        first = op(
            SET_MAP,
            {
                "row": "Alpha",
                "property": "Icon",
                "key": {"asset_path": "ItemA", "sub_path": "A"},
                "value": 1,
            },
        )
        second = op(
            SET_MAP,
            {
                "row": "Alpha",
                "property": "Icon",
                "key": {"asset_path": "ItemA", "sub_path": "B"},
                "value": 1,
            },
        )
        self.assertNotEqual(
            self.set_handler.conflict_key(first),
            self.set_handler.conflict_key(second),
        )
        self.assertEqual(
            self.set_handler.conflict_key(first),
            "row 'Alpha' property 'Icon' array_index 0 "
            "map key soft object 'ItemA' 'A'",
        )

    def test_object_reference_map_entries_validate_ranges_and_remove(self):
        bundle = custom_bundle(
            [
                map_prop(
                    "Label",
                    "ObjectProperty",
                    "IntProperty",
                    [(-2, 10), (0, 0)],
                ),
                map_prop(
                    "Icon",
                    "StrProperty",
                    "ObjectProperty",
                    [("A", -1)],
                ),
            ]
        )
        table = self.codec.decode(bundle)
        updated, decoded, _ = self.apply(
            self.set_handler,
            SET_MAP,
            table,
            bundle,
            {
                "row": "Alpha",
                "property": "Label",
                "key": -2,
                "value": 11,
            },
        )
        for item in (updated, decoded):
            self.assertEqual(
                read_test_map_pairs(item.row("Alpha").get("Label")),
                [(-2, 11), (0, 0)],
            )
        appended, decoded, _ = self.apply(
            self.set_handler,
            SET_MAP,
            updated,
            bundle,
            {
                "row": "Alpha",
                "property": "Label",
                "key": 1,
                "value": 8,
            },
        )
        for item in (appended, decoded):
            self.assertEqual(
                read_test_map_pairs(item.row("Alpha").get("Label")),
                [(-2, 11), (0, 0), (1, 8)],
            )
        removed, decoded, _ = self.apply(
            self.remove_handler,
            REMOVE_MAP,
            appended,
            bundle,
            {"row": "Alpha", "property": "Label", "key": 0},
        )
        for item in (removed, decoded):
            self.assertEqual(
                read_test_map_pairs(item.row("Alpha").get("Label")),
                [(-2, 11), (1, 8)],
            )

        invalid = [
            ({"row": "Alpha", "property": "Label", "key": -3, "value": 1},
             "import/export table range"),
            ({"row": "Alpha", "property": "Label", "key": 2, "value": 1},
             "import/export table range"),
            ({"row": "Alpha", "property": "Label", "key": True, "value": 1},
             "signed 32-bit"),
            ({"row": "Alpha", "property": "Icon", "key": "A", "value": 2},
             "import/export table range"),
            ({"row": "Alpha", "property": "Icon", "key": "A", "value": "x"},
             "signed 32-bit"),
        ]
        for params, needle in invalid:
            with self.subTest(params=params):
                with self.assertRaises(DataTableOperationError) as ctx:
                    self.set_handler.apply(table, op(SET_MAP, params))
                self.assertIn(needle, str(ctx.exception))

        bad_body = (
            struct.pack("<i", 1)
            + struct.pack("<i", -3)
            + struct.pack("<i", 1)
        )
        bad_bundle = custom_bundle(
            [
                prop(
                    "Label",
                    "MapProperty",
                    bad_body,
                    type_specific=fname("ObjectProperty")
                    + fname("IntProperty"),
                )
            ]
        )
        bad_table = self.codec.decode(bad_bundle)
        with self.assertRaisesRegex(
            DataTableOperationError, "import/export table range"
        ):
            self.set_handler.apply(
                bad_table,
                op(
                    SET_MAP,
                    {
                        "row": "Alpha",
                        "property": "Label",
                        "key": 0,
                        "value": 1,
                    },
                ),
            )

    def test_rejects_duplicate_and_malformed_fname_and_reference_maps(self):
        duplicate_name = (
            struct.pack("<i", 2)
            + fname("ItemA")
            + fstring("one")
            + fname("ItemA", 0)
            + fstring("two")
        )
        duplicate_soft = (
            struct.pack("<i", 2)
            + fname("ItemA")
            + fstring("Sub")
            + struct.pack("<i", 1)
            + fname("ItemA")
            + fstring("Sub")
            + struct.pack("<i", 2)
        )
        malformed_fname = (
            struct.pack("<i", 1)
            + struct.pack("<I", 999999)
            + b"\x00" * 4
            + fstring("x")
        )
        cases = [
            (
                "NameProperty",
                "StrProperty",
                duplicate_name,
                "duplicate keys",
            ),
            (
                "SoftObjectProperty",
                "IntProperty",
                duplicate_soft,
                "duplicate keys",
            ),
            (
                "NameProperty",
                "StrProperty",
                malformed_fname,
                "MapProperty body",
            ),
            (
                "NameProperty",
                "StrProperty",
                struct.pack("<i", 1) + fname("ItemA"),
                "MapProperty body",
            ),
        ]
        for key_type, value_type, body, needle in cases:
            with self.subTest(key_type=key_type, value_type=value_type):
                bundle = custom_bundle(
                    [
                        prop(
                            "Label",
                            "MapProperty",
                            body,
                            type_specific=fname(key_type)
                            + fname(value_type),
                        )
                    ]
                )
                table = self.codec.decode(bundle)
                with self.assertRaises(DataTableOperationError) as ctx:
                    self.set_handler.apply(
                        table,
                        op(
                            SET_MAP,
                            {
                                "row": "Alpha",
                                "property": "Label",
                                "key": "Alpha",
                                "value": "x",
                            }
                            if key_type == "NameProperty"
                            else {
                                "row": "Alpha",
                                "property": "Label",
                                "key": {"asset_path": "Alpha"},
                                "value": 1,
                            },
                        ),
                    )
                self.assertIn(needle, str(ctx.exception))

        unsupported_bundle = custom_bundle(
            [
                prop(
                    "Label",
                    "MapProperty",
                    struct.pack("<i", 0),
                    type_specific=fname("StructProperty")
                    + fname("IntProperty"),
                )
            ]
        )
        unsupported_table = self.codec.decode(unsupported_bundle)
        with self.assertRaisesRegex(
            DataTableOperationError, "only supports MapProperty cells"
        ):
            self.set_handler.apply(
                unsupported_table,
                op(
                    SET_MAP,
                    {
                        "row": "Alpha",
                        "property": "Label",
                        "key": 1,
                        "value": 1,
                    },
                ),
            )

    def test_map_validate_and_errors_cover_new_schemas(self):
        invalid = [
            {"row": "Alpha", "property": "Label", "key": [],
             "value": 1},
            {"row": "Alpha", "property": "Label", "key": 1,
             "value": []},
            {"row": "Alpha", "property": "Label",
             "key": {"asset_path": "ItemA", "extra": 1}, "value": 1},
            {"row": "Alpha", "property": "Label", "key": {},
             "value": 1},
            {"row": "Alpha", "property": "Label",
             "key": {"asset_path": "ItemA", "sub_path": 4}, "value": 1},
        ]
        for params in invalid:
            with self.subTest(params=params):
                with self.assertRaises(DataTableOperationError):
                    self.set_handler.validate(op(SET_MAP, params))
        invalid_remove = [
            {"row": "Alpha", "property": "Label",
             "key": {"asset_path": "ItemA", "extra": 1}},
            {"row": "Alpha", "property": "Label", "key": []},
        ]
        for params in invalid_remove:
            with self.subTest(params=params):
                with self.assertRaises(DataTableOperationError):
                    self.remove_handler.validate(op(REMOVE_MAP, params))

        bundle = custom_bundle(
            [
                map_prop(
                    "Label",
                    "NameProperty",
                    "StrProperty",
                    [("ItemA", "one")],
                )
            ]
        )
        table = self.codec.decode(bundle)
        with self.assertRaises(DataTableOperationError) as ctx:
            self.set_handler.apply(
                table,
                op(
                    SET_MAP,
                    {
                        "row": "Alpha",
                        "property": "Label",
                        "key": "MissingName",
                        "value": "x",
                    },
                ),
            )
        self.assertIn("name map", str(ctx.exception))
        with self.assertRaises(DataTableOperationError) as ctx:
            self.remove_handler.apply(
                table,
                op(
                    REMOVE_MAP,
                    {
                        "row": "Alpha",
                        "property": "Label",
                        "key": "MissingName",
                    },
                ),
            )
        self.assertIn("name map", str(ctx.exception))


class AdvancedCollectionsBuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.registry = record_registry()
        self.source = custom_source(
            [
                array_prop(
                    "Icon",
                    "SoftObjectProperty",
                    [fname("/Game/Test/Asset.Asset") + fstring("")],
                ),
                map_prop(
                    "Label",
                    "NameProperty",
                    "SoftObjectProperty",
                    [
                        (
                            "ItemA",
                            ("/Game/Test/Asset.Asset", ""),
                        )
                    ],
                ),
                array_prop(
                    "ObjectRefs",
                    "ObjectProperty",
                    [struct.pack("<i", -2)],
                ),
            ]
        )

    def test_build_and_preflight_apply_fname_and_reference_operations(self):
        manifest = write_mod(
            self.base / "advanced-collections",
            [
                {
                    "op": SET_ARRAY,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Icon",
                        "value": [
                            {
                                "asset_path": "ItemB",
                                "sub_path": "Sub/B",
                            }
                        ],
                    },
                },
                {
                    "op": SET_MAP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Label",
                        "key": "ItemB",
                        "value": {"asset_path": "ItemA"},
                    },
                },
                {
                    "op": INSERT_ARRAY,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "ObjectRefs",
                        "index": 1,
                        "value": 1,
                    },
                },
            ],
            mod_id="advanced-collections-mod",
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertEqual(len(result.outputs), 1)
        self.assertTrue(result.outputs[0].changed)
        self.assertEqual(
            [(item.index, item.op, item.changed)
             for item in result.diagnostics],
            [(1, SET_ARRAY, True), (2, SET_MAP, True), (3, INSERT_ARRAY, True)],
        )
        report = result.report()
        self.assertIn("row 'Alpha' property 'Icon'", report)
        self.assertIn(
            "map key 'ItemB': None -> "
            "DataTableSoftObject(asset_path='ItemA', sub_path='')",
            report,
        )
        preflight = preflight_mod(manifest, self.source, self.registry)
        self.assertEqual(len(preflight.targets), 1)
        self.assertTrue(preflight.targets[0].changed)
        self.assertEqual(
            [(item.index, item.changed) for item in preflight.diagnostics],
            [(1, True), (2, True), (3, True)],
        )
        self.assertIn("map key 'ItemB'", preflight.report())

    def test_conflicting_fname_map_keys_are_rejected_before_apply(self):
        manifest = write_mod(
            self.base / "conflict-fname-map",
            [
                {
                    "op": SET_MAP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Label",
                        "key": "ItemA",
                        "value": {"asset_path": "ItemA"},
                    },
                },
                {
                    "op": REMOVE_MAP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Label",
                        "key": "ItemA",
                    },
                },
            ],
            mod_id="advanced-conflict-mod",
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        message = str(ctx.exception)
        self.assertIn("conflicting operations 1 and 2", message)
        self.assertIn(
            "row 'Alpha' property 'Label' array_index 0 "
            "map key string 'ItemA'",
            message,
        )


class AdvancedCollectionsCrossPackageTests(unittest.TestCase):
    def setUp(self):
        self.codec = DataTableCodec()
        self.dest_bundle = bundle_from_fixture(build_fixture())
        self.dest_table = self.codec.decode(self.dest_bundle)

    def copy_source_rows(self, source_bundle):
        source_table = self.codec.decode(source_bundle)
        return replace(self.dest_table, rows=source_table.rows)

    def test_cross_package_fname_maps_and_soft_arrays_translate_names(self):
        def build_rows():
            return [
                (
                    fname("Alpha"),
                    [
                        map_prop(
                            "Lookup",
                            "NameProperty",
                            "StrProperty",
                            [("ItemA", "one"), ("ItemB", "two")],
                        ),
                        map_prop(
                            "Label",
                            "NameProperty",
                            "SoftObjectProperty",
                            [("ItemA", ("/Game/Test/Asset.Asset", "Sub"))],
                        ),
                        array_prop(
                            "Icon",
                            "SoftObjectProperty",
                            [
                                fname("/Game/Test/Asset.Asset")
                                + fstring("Sub"),
                                fname("ItemB") + fstring(""),
                            ],
                        ),
                        map_prop(
                            "Rate",
                            "ByteProperty",
                            "IntProperty",
                            [(5, 7)],
                        ),
                    ],
                )
            ]

        source_bundle = make_fixture_bundle(
            build_rows, list(reversed(tdt.NAMES))
        )
        table = self.copy_source_rows(source_bundle)
        rebuilt = self.codec.encode(table, self.dest_bundle)
        decoded = self.codec.decode(rebuilt)
        lookup = decoded.row("Alpha").get("Lookup")
        self.assertEqual(
            read_test_map_pairs(lookup),
            [("ItemA", "one"), ("ItemB", "two")],
        )
        self.assertEqual(
            lookup.value.data,
            struct.pack("<i", 2)
            + fname("ItemA")
            + fstring("one")
            + fname("ItemB")
            + fstring("two"),
        )
        self.assertEqual(
            read_test_map_pairs(decoded.row("Alpha").get("Label")),
            [
                (
                    "ItemA",
                    DataTableSoftObject("/Game/Test/Asset.Asset", "Sub"),
                )
            ],
        )
        self.assertEqual(
            decoded.row("Alpha").get("Icon").value,
            (
                DataTableSoftObject("/Game/Test/Asset.Asset", "Sub"),
                DataTableSoftObject("ItemB", ""),
            ),
        )
        self.assertEqual(
            read_test_map_pairs(decoded.row("Alpha").get("Rate")),
            [(5, 7)],
        )

    def test_cross_package_object_maps_and_arrays_are_rejected(self):
        def build_object_row():
            return [
                (
                    fname("Alpha"),
                    [
                        map_prop(
                            "Lookup",
                            "ObjectProperty",
                            "IntProperty",
                            [(-2, 5)],
                        )
                    ],
                )
            ]

        source_bundle = make_fixture_bundle(
            build_object_row, list(reversed(tdt.NAMES))
        )
        with self.assertRaisesRegex(
            DataTableError, "ObjectProperty map"
        ):
            self.codec.encode(
                self.copy_source_rows(source_bundle), self.dest_bundle
            )

        def build_array_row():
            return [
                (
                    fname("Alpha"),
                    [
                        array_prop(
                            "ObjectRefs",
                            "ObjectProperty",
                            [struct.pack("<i", -2)],
                        )
                    ],
                )
            ]

        source_bundle = make_fixture_bundle(
            build_array_row, list(reversed(tdt.NAMES))
        )
        with self.assertRaisesRegex(
            DataTableError, "ObjectProperty arrays"
        ):
            self.codec.encode(
                self.copy_source_rows(source_bundle), self.dest_bundle
            )

        def build_unsupported_row():
            return [
                (
                    fname("Alpha"),
                    [
                        prop(
                            "Lookup",
                            "MapProperty",
                            struct.pack("<i", 0),
                            type_specific=fname("StructProperty")
                            + fname("IntProperty"),
                        )
                    ],
                )
            ]

        source_bundle = make_fixture_bundle(
            build_unsupported_row, list(reversed(tdt.NAMES))
        )
        with self.assertRaisesRegex(
            DataTableError, "opaque MapProperty"
        ):
            self.codec.encode(
                self.copy_source_rows(source_bundle), self.dest_bundle
            )

    def test_cross_package_fname_map_rejects_missing_destination_name(self):
        source_names = list(tdt.NAMES) + ["SourceOnlyName"]

        def build_rows():
            return [
                (
                    fname("Alpha"),
                    [
                        map_prop(
                            "Lookup",
                            "NameProperty",
                            "StrProperty",
                            [("SourceOnlyName", "x")],
                        )
                    ],
                )
            ]

        source_bundle = make_fixture_bundle(build_rows, source_names)
        with self.assertRaisesRegex(DataTableError, "name map"):
            self.codec.encode(
                self.copy_source_rows(source_bundle), self.dest_bundle
            )


if __name__ == "__main__":
    unittest.main()
