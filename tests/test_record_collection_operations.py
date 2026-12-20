from pathlib import Path
import struct
import sys
import tempfile
import unittest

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
    DataTableCodec,
    DataTableOperationError,
    DataTableRemoveMapEntryHandler,
    DataTableSetArrayHandler,
    DataTableSetMapEntryHandler,
    DataTableSetStructFieldHandler,
    DataTableSoftObject,
    DataTableStruct,
    DataTableText,
    DataTableVector,
    record_registry,
)
from tests.test_pipeline import TARGET, fixture_bundle, write_mod
from tests import test_record_datatable as tdt
from tests.test_record_datatable import (
    array_struct_prop,
    build_fixture,
    fname,
    fstring,
    name_prop,
    prop,
    struct_body,
    struct_prop,
)

ARRAY_OP = "datatable.set_array"
MAP_SET_OP = "datatable.set_map_entry"
MAP_REMOVE_OP = "datatable.remove_map_entry"


def operation(params, *, op=ARRAY_OP, target=TARGET):
    return ModOperation(op, target, params)


def array_prop(name, inner_type, elements):
    body = struct.pack("<i", len(elements)) + b"".join(elements)
    return prop(
        name,
        "ArrayProperty",
        body,
        type_specific=fname(inner_type),
    )


def native_struct_array_prop(name, struct_type, element_bytes):
    raw_elements = b"".join(element_bytes)
    body = (
        struct.pack("<i", len(element_bytes))
        + fname(name)
        + fname("StructProperty")
        + struct.pack("<q", len(raw_elements))
        + fname(struct_type)
        + b"\x00" * 16
        + b"\x00"
        + raw_elements
    )
    return prop(
        name,
        "ArrayProperty",
        body,
        type_specific=fname("StructProperty"),
    )


def text_base_data(namespace, key, source, flags=0):
    return (
        struct.pack("<IB", flags, 0)
        + fstring(namespace)
        + fstring(key)
        + fstring(source)
    )


def map_scalar_bytes(type_name, value):
    if type_name == "IntProperty":
        return struct.pack("<i", value)
    if type_name == "FloatProperty":
        return struct.pack("<f", value)
    if type_name == "BoolProperty":
        return bytes([1 if value else 0])
    if type_name == "ByteProperty":
        return bytes([value])
    if type_name == "StrProperty":
        return fstring(value)
    if type_name in ("EnumProperty", "NameProperty"):
        return fname(value)
    if type_name == "SoftObjectProperty":
        asset_path, sub_path = value
        return fname(asset_path) + fstring(sub_path)
    if type_name == "ObjectProperty":
        return struct.pack("<i", value)
    raise AssertionError(f"unsupported test map scalar type {type_name!r}")


def raw_map_prop(name, key_type, value_type, body):
    return prop(
        name,
        "MapProperty",
        body,
        type_specific=fname(key_type) + fname(value_type),
    )


def map_prop(name, key_type, value_type, pairs):
    body = struct.pack("<i", len(pairs))
    for key, value in pairs:
        body += map_scalar_bytes(key_type, key)
        body += map_scalar_bytes(value_type, value)
    return raw_map_prop(name, key_type, value_type, body)


def read_test_fstring(body, pos):
    length = struct.unpack_from("<i", body, pos)[0]
    pos += 4
    if length == 0:
        return "", pos
    if length > 0:
        raw = body[pos : pos + length]
        return raw[:-1].decode("utf-8"), pos + length
    units = -length
    raw = body[pos : pos + units * 2]
    return raw[:-2].decode("utf-16-le"), pos + units * 2


def read_test_fname(body, pos):
    index, number = struct.unpack_from("<II", body, pos)
    name = tdt.NAMES[index]
    display = name if number == 0 else f"{name}_{number - 1}"
    return display, pos + 8


def read_test_map_scalar(body, pos, type_name):
    if type_name == "IntProperty":
        return struct.unpack_from("<i", body, pos)[0], pos + 4
    if type_name == "FloatProperty":
        return struct.unpack_from("<f", body, pos)[0], pos + 4
    if type_name == "BoolProperty":
        return bool(body[pos]), pos + 1
    if type_name == "ByteProperty":
        return body[pos], pos + 1
    if type_name == "StrProperty":
        return read_test_fstring(body, pos)
    if type_name in ("EnumProperty", "NameProperty"):
        return read_test_fname(body, pos)
    if type_name == "SoftObjectProperty":
        asset_path, pos = read_test_fname(body, pos)
        sub_path, pos = read_test_fstring(body, pos)
        return DataTableSoftObject(asset_path, sub_path), pos
    if type_name == "ObjectProperty":
        return struct.unpack_from("<i", body, pos)[0], pos + 4
    raise AssertionError(f"unsupported test map scalar type {type_name!r}")


def read_test_map_pairs(map_property):
    body = map_property.value.data
    count = struct.unpack_from("<i", body, 0)[0]
    pos = 4
    pairs = []
    for _ in range(count):
        key, pos = read_test_map_scalar(body, pos, map_property.key_type)
        value, pos = read_test_map_scalar(body, pos, map_property.value_type)
        pairs.append((key, value))
    if pos != len(body):
        raise AssertionError("test map body has trailing bytes")
    return pairs


def custom_bundle(properties):
    fixture = build_fixture(raw_rows=[(fname("Alpha"), list(properties))])
    return fixture["bundle"]


def custom_mixed_arrays_bundle():
    return custom_bundle(
        [
            array_prop(
                "Level", "StrProperty", [fstring("a"), fstring("b")]
            ),
            array_prop(
                "Rate",
                "FloatProperty",
                [struct.pack("<f", 1.5), struct.pack("<f", 2.5)],
            ),
            array_prop(
                "Enabled",
                "BoolProperty",
                [b"\x01", b"\x00"],
            ),
            array_prop(
                "Tint",
                "ByteProperty",
                [bytes([7]), bytes([8])],
            ),
            array_prop(
                "Label",
                "EnumProperty",
                [fname("ERecTestEnum::A"), fname("ERecTestEnum::B")],
            ),
            array_prop(
                "Kind",
                "NameProperty",
                [fname("ItemA"), fname("ItemB")],
            ),
            native_struct_array_prop(
                "Structs",
                "Vector",
                [
                    struct.pack("<fff", 1.0, 2.0, 3.0),
                    struct.pack("<fff", 4.0, 5.0, 6.0),
                ],
            ),
        ]
    )


def custom_text_array_bundle():
    return custom_bundle(
        [
            array_prop(
                "Caption",
                "TextProperty",
                [
                    text_base_data(
                        "DT_TestNamespace", "TextKey", "First", flags=7
                    ),
                    struct.pack("<IB", 5, 13) + fstring("Raw"),
                ],
            )
        ]
    )


def map_bundle():
    return custom_bundle(
        [
            map_prop(
                "Level",
                "BoolProperty",
                "IntProperty",
                [(True, 1), (False, 0)],
            ),
            map_prop(
                "Rate",
                "StrProperty",
                "IntProperty",
                [("A", 1), ("B", 2)],
            ),
            map_prop(
                "Title",
                "StrProperty",
                "StrProperty",
                [("A", "one"), ("B", "two")],
            ),
            map_prop(
                "Label",
                "IntProperty",
                "FloatProperty",
                [(1, 1.5), (2, 2.5)],
            ),
            map_prop(
                "Kind",
                "BoolProperty",
                "StrProperty",
                [(True, "yes")],
            ),
        ]
    )


def mixed_array_map_source():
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
                    map_prop(
                        "Rate",
                        "StrProperty",
                        "IntProperty",
                        [("A", 1), ("B", 2)],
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


class DataTableSetArrayHandlerTests(unittest.TestCase):
    def setUp(self):
        self.bundle = fixture_bundle()
        self.codec = DataTableCodec()
        self.table = self.codec.decode(self.bundle)
        self.handler = DataTableSetArrayHandler()

    def apply_and_roundtrip(self, params, *, table=None, bundle=None):
        op = operation(params)
        self.handler.validate(op)
        updated = self.handler.apply(
            self.table if table is None else table, op
        )
        rebuilt = self.codec.encode(
            updated, self.bundle if bundle is None else bundle
        )
        return updated, self.codec.decode(rebuilt)

    def test_replaces_scalar_arrays_and_resizes(self):
        cases = [
            ("Numbers", [9, 8], (9, 8)),
            ("Numbers", [], ()),
            ("Numbers", [5, 6, 7, 8], (5, 6, 7, 8)),
            (
                "Names",
                ["ItemB", "ItemA", "ItemB"],
                ("ItemB", "ItemA", "ItemB"),
            ),
        ]
        originals = {
            "Numbers": (1, 2, 3),
            "Names": ("ItemA", "ItemB"),
        }
        for prop_name, value, expected in cases:
            with self.subTest(property=prop_name, value=value):
                updated, decoded = self.apply_and_roundtrip(
                    {
                        "row": "Alpha",
                        "property": prop_name,
                        "value": value,
                    }
                )
                for item in (updated, decoded):
                    self.assertEqual(
                        item.row("Alpha").get(prop_name).value, expected
                    )
                self.assertEqual(
                    self.table.row("Alpha").get(prop_name).value,
                    originals[prop_name],
                )
                self.assertEqual(
                    decoded.row("Row_1").get("Title").value, "Second"
                )

    def test_replaces_other_scalar_native_and_text_arrays(self):
        bundle = custom_mixed_arrays_bundle()
        table = self.codec.decode(bundle)
        rate = struct.unpack("<f", struct.pack("<f", 0.1))[0]
        cases = [
            ("Level", ["new", "list"], ("new", "list")),
            ("Rate", [0.1, 2.5], (rate, 2.5)),
            ("Enabled", [False, True, False], (False, True, False)),
            ("Tint", [255, 0], (255, 0)),
            ("Label", ["ERecTestEnum::B"], ("ERecTestEnum::B",)),
            ("Kind", ["ItemB", "ItemA"], ("ItemB", "ItemA")),
            (
                "Structs",
                [
                    {"x": 4, "y": 5, "z": 6},
                    {"x": 7, "y": 8, "z": 9},
                ],
                (
                    DataTableVector(4.0, 5.0, 6.0),
                    DataTableVector(7.0, 8.0, 9.0),
                ),
            ),
        ]
        for prop_name, value, expected in cases:
            with self.subTest(property=prop_name):
                updated, decoded = self.apply_and_roundtrip(
                    {
                        "row": "Alpha",
                        "property": prop_name,
                        "value": value,
                    },
                    table=table,
                    bundle=bundle,
                )
                self.assertEqual(
                    updated.row("Alpha").get(prop_name).value, expected
                )
                self.assertEqual(
                    decoded.row("Alpha").get(prop_name).value, expected
                )
                self.assertNotEqual(
                    table.row("Alpha").get(prop_name).value, expected
                )

        text_bundle = custom_text_array_bundle()
        text_table = self.codec.decode(text_bundle)
        updated, decoded = self.apply_and_roundtrip(
            {
                "row": "Alpha",
                "property": "Caption",
                "value": [
                    {
                        "history": "base",
                        "namespace": "DT_TestNamespace",
                        "key": "TextKey",
                        "source_string": "Changed",
                    },
                    {"history": "none", "culture_invariant_string": "New"},
                    {"history": "raw", "text": "Third"},
                ],
            },
            table=text_table,
            bundle=text_bundle,
        )
        values = updated.row("Alpha").get("Caption").value
        self.assertEqual(len(values), 3)
        self.assertEqual(values[0].source_string, "Changed")
        self.assertEqual(values[0].flags, 7)
        self.assertEqual(
            values[1],
            DataTableText("none", flags=5, culture_invariant_string="New"),
        )
        self.assertEqual(values[2], DataTableText("raw", flags=0, text="Third"))
        self.assertEqual(decoded.row("Alpha").get("Caption").value, values)

    def test_replaces_tagged_struct_array_and_empties(self):
        updated, decoded = self.apply_and_roundtrip(
            {
                "row": "Alpha",
                "property": "Structs",
                "value": [
                    {"Count": 7, "Note": "updated"},
                    {"Count": 9, "Note": "new"},
                ],
            }
        )
        for table in (updated, decoded):
            structs = table.row("Alpha").get("Structs").value
            self.assertEqual(len(structs), 2)
            self.assertIsInstance(structs[0], DataTableStruct)
            self.assertEqual(structs[0].struct_type, "RecCue")
            self.assertEqual(structs[0].get("Count").value, 7)
            self.assertEqual(structs[0].get("Note").value, "updated")
            self.assertEqual(structs[1].get("Count").value, 9)
            self.assertEqual(structs[1].get("Note").value, "new")
        self.assertEqual(
            len(self.table.row("Alpha").get("Structs").value), 1
        )

        emptied, decoded_empty = self.apply_and_roundtrip(
            {"row": "Alpha", "property": "Structs", "value": []}
        )
        self.assertEqual(emptied.row("Alpha").get("Structs").value, ())
        self.assertEqual(decoded_empty.row("Alpha").get("Structs").value, ())

        fixture = build_fixture(
            raw_rows=[
                (
                    fname("Alpha"),
                    [
                        array_struct_prop(
                            "Structs", "RecCue", []
                        )
                    ],
                )
            ]
        )
        empty_bundle = fixture["bundle"]
        empty_table = self.codec.decode(empty_bundle)
        with self.assertRaises(DataTableOperationError) as ctx:
            self.handler.apply(
                empty_table,
                operation(
                    {
                        "row": "Alpha",
                        "property": "Structs",
                        "value": [{"Count": 1, "Note": "x"}],
                    }
                ),
            )
        self.assertIn("cannot infer the fields", str(ctx.exception))
        empty_updated, empty_decoded = self.apply_and_roundtrip(
            {"row": "Alpha", "property": "Structs", "value": []},
            table=empty_table,
            bundle=empty_bundle,
        )
        self.assertEqual(
            empty_decoded.row("Alpha").get("Structs").value, ()
        )
        self.assertIsNotNone(empty_updated)

    def test_replaces_nested_tagged_struct_fields_in_array_elements(self):
        bundle = custom_bundle(
            [
                array_struct_prop(
                    "Structs",
                    "RecCue",
                    [
                        struct_body(
                            prop(
                                "Count",
                                "IntProperty",
                                struct.pack("<i", 1),
                            ),
                            struct_prop(
                                "Tag",
                                "GameplayTag",
                                struct_body(
                                    name_prop("TagName", "ItemA")
                                ),
                            ),
                        )
                    ],
                )
            ]
        )
        table = self.codec.decode(bundle)
        updated, decoded = self.apply_and_roundtrip(
            {
                "row": "Alpha",
                "property": "Structs",
                "value": [
                    {"Count": 2, "Tag": {"TagName": "ItemB"}},
                    {"Count": 3, "Tag": {"TagName": "ItemA"}},
                ],
            },
            table=table,
            bundle=bundle,
        )
        for item in (updated, decoded):
            structs = item.row("Alpha").get("Structs").value
            self.assertEqual(len(structs), 2)
            self.assertEqual(structs[0].get("Count").value, 2)
            self.assertEqual(
                structs[0].get("Tag").value.get("TagName").value, "ItemB"
            )
            self.assertEqual(structs[1].get("Count").value, 3)
            self.assertEqual(
                structs[1].get("Tag").value.get("TagName").value, "ItemA"
            )

    def test_empty_array_cannot_bypass_unsupported_inner_types(self):
        bundle = custom_bundle(
            [
                array_prop("Level", "ArrayProperty", []),
                array_prop("Rate", "MapProperty", []),
            ]
        )
        custom_table = self.codec.decode(bundle)
        for prop_name, inner_type in (
            ("Level", "ArrayProperty"),
            ("Rate", "MapProperty"),
        ):
            with self.subTest(property=prop_name):
                with self.assertRaises(DataTableOperationError) as ctx:
                    self.handler.apply(
                        custom_table,
                        operation(
                            {
                                "row": "Alpha",
                                "property": prop_name,
                                "value": [],
                            }
                        ),
                    )
                self.assertIn(
                    f"does not support ArrayProperty inner type "
                    f"{inner_type!r}",
                    str(ctx.exception),
                )
                existing = custom_table.row("Alpha").get(prop_name).value
                self.assertEqual(existing, ())

        nested_bundle = custom_bundle(
            [
                struct_prop(
                    "Tag",
                    "GameplayTag",
                    struct_body(
                        array_prop(
                            "Numbers",
                            "MapProperty",
                            [],
                        )
                    ),
                )
            ]
        )
        nested_table = self.codec.decode(nested_bundle)
        field_handler = DataTableSetStructFieldHandler()
        op = operation(
            {
                "row": "Alpha",
                "property": "Tag",
                "path": ["Numbers"],
                "value": [],
            },
            op="datatable.set_struct_field",
        )
        with self.assertRaises(DataTableOperationError) as ctx:
            field_handler.apply(nested_table, op)
        self.assertIn(
            "does not support ArrayProperty inner type 'MapProperty'",
            str(ctx.exception),
        )

    def test_zero_field_tagged_struct_array_elements_accept_empty_object(self):
        bundle = custom_bundle(
            [
                array_struct_prop(
                    "Structs",
                    "RecCue",
                    [struct_body()],
                )
            ]
        )
        table = self.codec.decode(bundle)
        updated, decoded = self.apply_and_roundtrip(
            {
                "row": "Alpha",
                "property": "Structs",
                "value": [{}],
            },
            table=table,
            bundle=bundle,
        )
        for item in (updated, decoded):
            structs = item.row("Alpha").get("Structs").value
            self.assertEqual(len(structs), 1)
            self.assertEqual(structs[0], DataTableStruct("RecCue", ()))

    def test_populates_placeholder_empty_native_struct_array(self):
        body = (
            struct.pack("<i", 0)
            + fname("Structs")
            + fname("None")
            + struct.pack("<q", 0)
            + fname("Vector")
            + b"\x00" * 16
            + b"\x00"
        )
        bundle = custom_bundle(
            [
                prop(
                    "Structs",
                    "ArrayProperty",
                    body,
                    type_specific=fname("StructProperty"),
                )
            ]
        )
        table = self.codec.decode(bundle)
        self.assertEqual(table.row("Alpha").get("Structs").value, ())
        updated, decoded = self.apply_and_roundtrip(
            {
                "row": "Alpha",
                "property": "Structs",
                "value": [{"x": 1.0, "y": 2.0, "z": 3.0}],
            },
            table=table,
            bundle=bundle,
        )
        for item in (updated, decoded):
            self.assertEqual(
                item.row("Alpha").get("Structs").value,
                (DataTableVector(1.0, 2.0, 3.0),),
            )

    def test_struct_field_can_replace_array_fields(self):
        bundle = custom_bundle(
            [
                struct_prop(
                    "Tag",
                    "GameplayTag",
                    struct_body(
                        array_prop(
                            "Numbers",
                            "IntProperty",
                            [
                                struct.pack("<i", 1),
                                struct.pack("<i", 2),
                            ],
                        ),
                        name_prop("TagName", "ItemA"),
                    ),
                )
            ]
        )
        table = self.codec.decode(bundle)
        handler = DataTableSetStructFieldHandler()
        op = operation(
            {
                "row": "Alpha",
                "property": "Tag",
                "path": ["Numbers"],
                "value": [7, 8, 9],
            },
            op="datatable.set_struct_field",
        )
        handler.validate(op)
        updated = handler.apply(table, op)
        decoded = self.codec.decode(self.codec.encode(updated, bundle))
        for item in (updated, decoded):
            tag = item.row("Alpha").get("Tag").value
            self.assertEqual(tag.get("Numbers").value, (7, 8, 9))
            self.assertEqual(tag.get("TagName").value, "ItemA")
        with self.assertRaises(DataTableOperationError):
            handler.apply(
                table,
                operation(
                    {
                        "row": "Alpha",
                        "property": "Tag",
                        "path": ["Numbers"],
                        "value": ["bad"],
                    },
                    op="datatable.set_struct_field",
                ),
            )

    def test_validate_rejects_bad_schema_and_values(self):
        nested = {"history": "none", "culture_invariant_string": "x"}
        for _ in range(70):
            nested = [nested]
        invalid = [
            object(),
            operation(
                {"row": "Alpha", "property": "Numbers", "value": [1]},
                op="other.operation",
            ),
            operation({"row": "Alpha", "property": "Numbers"}),
            operation(
                {
                    "row": "Alpha",
                    "property": "Numbers",
                    "value": [1],
                    "extra": 1,
                }
            ),
            operation({"row": "", "property": "Numbers", "value": [1]}),
            operation(
                {"row": "Alpha", "property": "Numbers", "value": 1}
            ),
            operation(
                {"row": "Alpha", "property": "Numbers", "value": "12"}
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Numbers",
                    "value": [1],
                    "array_index": True,
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Numbers",
                    "value": [1],
                    "array_index": -1,
                }
            ),
            operation(
                {"row": "Alpha", "property": "Numbers", "value": None}
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Numbers",
                    "value": [None],
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Numbers",
                    "value": ["bad\x00"],
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Numbers",
                    "value": ["\ud800"],
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Numbers",
                    "value": nested,
                }
            ),
        ]
        for item in invalid:
            with self.subTest(operation=getattr(item, "params", item)):
                with self.assertRaises(DataTableOperationError):
                    self.handler.validate(item)

    def test_apply_rejects_wrong_target_types_and_values(self):
        cases = [
            (
                self.table,
                {"row": "Missing", "property": "Numbers", "value": []},
                "has no row",
            ),
            (
                self.table,
                {"row": "Alpha", "property": "Missing", "value": []},
                "has no property",
            ),
            (
                self.table,
                {
                    "row": "Alpha",
                    "property": "Numbers",
                    "value": [],
                    "array_index": 1,
                },
                "has no property",
            ),
            (
                self.table,
                {"row": "Alpha", "property": "Level", "value": [1]},
                "requires an ArrayProperty cell",
            ),
            (
                self.table,
                {
                    "row": "Alpha",
                    "property": "ObjectRefs",
                    "value": [True],
                },
                "signed 32-bit package-local object index",
            ),
            (
                self.table,
                {
                    "row": "Alpha",
                    "property": "ObjectRefs",
                    "value": [2],
                },
                "outside the package import/export table range",
            ),
            (
                self.table,
                {
                    "row": "Alpha",
                    "property": "Numbers",
                    "value": [True],
                },
                "signed 32-bit integer",
            ),
            (
                self.table,
                {
                    "row": "Alpha",
                    "property": "Numbers",
                    "value": [2**31],
                },
                "signed 32-bit integer",
            ),
            (
                self.table,
                {
                    "row": "Alpha",
                    "property": "Names",
                    "value": [""],
                },
                "non-empty string",
            ),
            (
                self.table,
                {
                    "row": "Alpha",
                    "property": "Structs",
                    "value": [{"Count": 1}],
                },
                "missing field(s): Note",
            ),
            (
                self.table,
                {
                    "row": "Alpha",
                    "property": "Structs",
                    "value": [{}],
                },
                "missing field(s): Count, Note",
            ),
            (
                self.table,
                {
                    "row": "Alpha",
                    "property": "Structs",
                    "value": [{"Count": 1, "Note": "x", "Extra": 2}],
                },
                "unknown field(s): Extra",
            ),
            (
                self.table,
                {
                    "row": "Alpha",
                    "property": "Structs",
                    "value": [{"Count": "1", "Note": "x"}],
                },
                "signed 32-bit integer",
            ),
        ]
        for table, params, needle in cases:
            with self.subTest(params=params):
                with self.assertRaises(DataTableOperationError) as ctx:
                    self.handler.apply(table, operation(params))
                self.assertIn(needle, str(ctx.exception))

        for wrong_model in (None, {}, []):
            with self.assertRaises(DataTableOperationError):
                self.handler.apply(
                    wrong_model,
                    operation(
                        {
                            "row": "Alpha",
                            "property": "Numbers",
                            "value": [1],
                        }
                    ),
                )

    def test_conflict_key_matches_cell_location_and_protocols(self):
        op = operation(
            {"row": "Alpha", "property": "Numbers", "value": [1]}
        )
        self.assertEqual(
            self.handler.conflict_key(op),
            "row 'Alpha' property 'Numbers' array_index 0",
        )
        self.assertIsInstance(self.handler, OperationHandler)
        self.assertIsInstance(self.handler, OperationConflictHandler)
        self.assertIsInstance(self.handler, OperationDiagnosticHandler)
        registry = record_registry()
        self.assertIn(ARRAY_OP, registry.operation_ids)
        self.assertEqual(
            registry.operation(ARRAY_OP).codec_id, "record.datatable"
        )
        self.assertEqual(
            registry.operation(ARRAY_OP).api_version, API_VERSION
        )

    def test_describe_change_resolves_array_values(self):
        op = operation(
            {"row": "Alpha", "property": "Numbers", "value": [9]}
        )
        updated = self.handler.apply(self.table, op)
        description = self.handler.describe_change(op, self.table, updated)
        self.assertEqual(
            description,
            "row 'Alpha' property 'Numbers' array_index 0: (1, 2, 3) -> (9,)",
        )


class DataTableMapHandlerTests(unittest.TestCase):
    def setUp(self):
        self.bundle = map_bundle()
        self.codec = DataTableCodec()
        self.table = self.codec.decode(self.bundle)
        self.set_handler = DataTableSetMapEntryHandler()
        self.remove_handler = DataTableRemoveMapEntryHandler()

    def apply_and_roundtrip(
        self, handler, params, *, op_name, table=None, bundle=None
    ):
        op = operation(params, op=op_name)
        handler.validate(op)
        updated = handler.apply(
            self.table if table is None else table, op
        )
        rebuilt = self.codec.encode(
            updated, self.bundle if bundle is None else bundle
        )
        return updated, self.codec.decode(rebuilt)

    def test_sets_existing_and_new_entries_for_all_scalar_types(self):
        cases = [
            (
                "Level",
                {"key": False, "value": 9},
                [(True, 1), (False, 9)],
            ),
            (
                "Rate",
                {"key": "A", "value": 10},
                [("A", 10), ("B", 2)],
            ),
            (
                "Rate",
                {"key": "C", "value": 3},
                [("A", 1), ("B", 2), ("C", 3)],
            ),
            (
                "Title",
                {"key": "A", "value": "ONE"},
                [("A", "ONE"), ("B", "two")],
            ),
            (
                "Title",
                {"key": "C", "value": "three"},
                [("A", "one"), ("B", "two"), ("C", "three")],
            ),
            (
                "Label",
                {"key": 1, "value": 4.5},
                [(1, 4.5), (2, 2.5)],
            ),
            (
                "Label",
                {"key": 3, "value": 6.5},
                [(1, 1.5), (2, 2.5), (3, 6.5)],
            ),
            (
                "Kind",
                {"key": True, "value": "no"},
                [(True, "no")],
            ),
            (
                "Kind",
                {"key": False, "value": "added"},
                [(True, "yes"), (False, "added")],
            ),
        ]
        for prop_name, params, expected in cases:
            with self.subTest(property=prop_name, params=params):
                updated, decoded = self.apply_and_roundtrip(
                    self.set_handler,
                    {
                        "row": "Alpha",
                        "property": prop_name,
                        **params,
                    },
                    op_name=MAP_SET_OP,
                )
                for item in (updated, decoded):
                    prop_obj = item.row("Alpha").get(prop_name)
                    self.assertEqual(
                        read_test_map_pairs(prop_obj), expected
                    )
                for other in ("Level", "Rate", "Title", "Label", "Kind"):
                    if other != prop_name:
                        self.assertEqual(
                            read_test_map_pairs(
                                updated.row("Alpha").get(other)
                            ),
                            read_test_map_pairs(
                                self.table.row("Alpha").get(other)
                            ),
                        )

    def test_removes_entries_and_allows_empty_map(self):
        op = operation(
            {
                "row": "Alpha",
                "property": "Rate",
                "key": "A",
            },
            op=MAP_REMOVE_OP,
        )
        updated = self.remove_handler.apply(self.table, op)
        decoded = self.codec.decode(self.codec.encode(updated, self.bundle))
        for item in (updated, decoded):
            self.assertEqual(
                read_test_map_pairs(item.row("Alpha").get("Rate")),
                [("B", 2)],
            )
        self.assertEqual(
            read_test_map_pairs(self.table.row("Alpha").get("Rate")),
            [("A", 1), ("B", 2)],
        )
        removed_b = self.remove_handler.apply(
            updated,
            operation(
                {"row": "Alpha", "property": "Rate", "key": "B"},
                op=MAP_REMOVE_OP,
            ),
        )
        decoded_empty = self.codec.decode(
            self.codec.encode(removed_b, self.bundle)
        )
        self.assertEqual(
            read_test_map_pairs(decoded_empty.row("Alpha").get("Rate")),
            [],
        )
        self.assertEqual(
            decoded_empty.row("Alpha").get("Rate").value.data,
            struct.pack("<i", 0),
        )

    def test_sets_into_empty_map_and_updates_float_keys(self):
        bundle = custom_bundle(
            [
                map_prop(
                    "Level",
                    "FloatProperty",
                    "StrProperty",
                    [],
                )
            ]
        )
        table = self.codec.decode(bundle)
        updated, decoded = self.apply_and_roundtrip(
            self.set_handler,
            {
                "row": "Alpha",
                "property": "Level",
                "key": 1,
                "value": "one",
            },
            op_name=MAP_SET_OP,
            table=table,
            bundle=bundle,
        )
        for item in (updated, decoded):
            self.assertEqual(
                read_test_map_pairs(item.row("Alpha").get("Level")),
                [(1.0, "one")],
            )
        updated2, decoded2 = self.apply_and_roundtrip(
            self.set_handler,
            {
                "row": "Alpha",
                "property": "Level",
                "key": 1.0,
                "value": "ONE",
            },
            op_name=MAP_SET_OP,
            table=updated,
            bundle=bundle,
        )
        for item in (updated2, decoded2):
            self.assertEqual(
                read_test_map_pairs(item.row("Alpha").get("Level")),
                [(1.0, "ONE")],
            )

    def test_untouched_map_entry_wire_bytes_stay_exact(self):
        def wide_fstring(value):
            raw = value.encode("utf-16-le") + b"\x00\x00"
            return struct.pack("<i", -(len(raw) // 2)) + raw

        entry_a = wide_fstring("A") + fstring("one")
        entry_b = fstring("B") + wide_fstring("old")
        body = struct.pack("<i", 2) + entry_a + entry_b
        bundle = custom_bundle(
            [
                raw_map_prop(
                    "Rate", "StrProperty", "StrProperty", body
                )
            ]
        )
        table = self.codec.decode(bundle)
        updated = self.set_handler.apply(
            table,
            operation(
                {
                    "row": "Alpha",
                    "property": "Rate",
                    "key": "B",
                    "value": "new",
                },
                op=MAP_SET_OP,
            ),
        )
        decoded = self.codec.decode(self.codec.encode(updated, bundle))
        self.assertEqual(
            decoded.row("Alpha").get("Rate").value.data,
            struct.pack("<i", 2) + entry_a + fstring("B") + fstring("new"),
        )
        removed = self.remove_handler.apply(
            table,
            operation(
                {"row": "Alpha", "property": "Rate", "key": "A"},
                op=MAP_REMOVE_OP,
            ),
        )
        decoded_removed = self.codec.decode(
            self.codec.encode(removed, bundle)
        )
        self.assertEqual(
            decoded_removed.row("Alpha").get("Rate").value.data,
            struct.pack("<i", 1) + entry_b,
        )

    def test_noop_set_returns_original_model_and_bytes(self):
        op = operation(
            {
                "row": "Alpha",
                "property": "Label",
                "key": 1,
                "value": 1.5,
            },
            op=MAP_SET_OP,
        )
        updated = self.set_handler.apply(self.table, op)
        self.assertIs(updated, self.table)
        self.assertEqual(
            self.codec.encode(updated, self.bundle),
            self.codec.encode(self.table, self.bundle),
        )

    def test_signed_zero_float_map_value_is_a_real_edit(self):
        bundle = custom_bundle(
            [
                map_prop(
                    "Label",
                    "IntProperty",
                    "FloatProperty",
                    [(1, 0.0)],
                )
            ]
        )
        table = self.codec.decode(bundle)
        updated = self.set_handler.apply(
            table,
            operation(
                {
                    "row": "Alpha",
                    "property": "Label",
                    "key": 1,
                    "value": -0.0,
                },
                op=MAP_SET_OP,
            ),
        )
        self.assertIsNot(updated, table)
        decoded = self.codec.decode(self.codec.encode(updated, bundle))
        body = decoded.row("Alpha").get("Label").value.data
        self.assertEqual(body, struct.pack("<iif", 1, 1, -0.0))
        self.assertEqual(
            struct.pack("<f", struct.unpack_from("<f", body, 8)[0]),
            struct.pack("<f", -0.0),
        )

    def test_validate_rejects_bad_schema_and_params(self):
        invalid_set = [
            object(),
            operation(
                {
                    "row": "Alpha",
                    "property": "Rate",
                    "key": "A",
                    "value": 1,
                },
                op="other.operation",
            ),
            operation(
                {"row": "Alpha", "property": "Rate", "key": "A"},
                op=MAP_SET_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Rate",
                    "key": "A",
                    "value": 1,
                    "extra": 1,
                },
                op=MAP_SET_OP,
            ),
            operation(
                {"row": "", "property": "Rate", "key": "A", "value": 1},
                op=MAP_SET_OP,
            ),
            operation(
                {"row": "Alpha", "property": "", "key": "A", "value": 1},
                op=MAP_SET_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Rate",
                    "key": "A",
                    "value": 1,
                    "array_index": True,
                },
                op=MAP_SET_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Rate",
                    "key": [],
                    "value": 1,
                },
                op=MAP_SET_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Rate",
                    "key": "A",
                    "value": {"x": 1},
                },
                op=MAP_SET_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Rate",
                    "key": "A",
                    "value": None,
                },
                op=MAP_SET_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Rate",
                    "key": "bad\x00",
                    "value": 1,
                },
                op=MAP_SET_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Rate",
                    "key": "A",
                    "value": "bad\x00",
                },
                op=MAP_SET_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Rate",
                    "key": "\ud800",
                    "value": 1,
                },
                op=MAP_SET_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Rate",
                    "key": "A",
                    "value": "\ud800",
                },
                op=MAP_SET_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Rate",
                    "key": 10**400,
                    "value": 1,
                },
                op=MAP_SET_OP,
            ),
        ]
        for item in invalid_set:
            with self.subTest(operation=getattr(item, "params", item)):
                with self.assertRaises(DataTableOperationError):
                    self.set_handler.validate(item)

        invalid_remove = [
            object(),
            operation(
                {"row": "Alpha", "property": "Rate", "key": "A"},
                op="other.operation",
            ),
            operation(
                {"row": "Alpha", "property": "Rate"},
                op=MAP_REMOVE_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Rate",
                    "key": "A",
                    "value": 1,
                },
                op=MAP_REMOVE_OP,
            ),
            operation(
                {"row": "", "property": "Rate", "key": "A"},
                op=MAP_REMOVE_OP,
            ),
            operation(
                {"row": "Alpha", "property": "Rate", "key": []},
                op=MAP_REMOVE_OP,
            ),
            operation(
                {"row": "Alpha", "property": "Rate", "key": 10**400},
                op=MAP_REMOVE_OP,
            ),
        ]
        for item in invalid_remove:
            with self.subTest(operation=getattr(item, "params", item)):
                with self.assertRaises(DataTableOperationError):
                    self.remove_handler.validate(item)

    def test_apply_rejects_wrong_types_missing_and_unsupported_maps(self):
        default_bundle = fixture_bundle()
        default_table = self.codec.decode(default_bundle)
        cases = [
            (
                self.set_handler,
                default_table,
                {
                    "row": "Alpha",
                    "property": "Missing",
                    "key": "A",
                    "value": 1,
                },
                MAP_SET_OP,
                "has no property",
            ),
            (
                self.set_handler,
                default_table,
                {
                    "row": "Alpha",
                    "property": "Level",
                    "key": "A",
                    "value": 1,
                },
                MAP_SET_OP,
                "requires a MapProperty cell",
            ),
            (
                self.remove_handler,
                default_table,
                {"row": "Alpha", "property": "Level", "key": "A"},
                MAP_REMOVE_OP,
                "requires a MapProperty cell",
            ),
            (
                self.set_handler,
                default_table,
                {
                    "row": "Alpha",
                    "property": "Lookup",
                    "key": "A",
                    "value": "B",
                },
                MAP_SET_OP,
                "well-formed MapProperty body",
            ),
            (
                self.remove_handler,
                default_table,
                {"row": "Alpha", "property": "RefMap", "key": 1},
                MAP_REMOVE_OP,
                "well-formed MapProperty body",
            ),
            (
                self.set_handler,
                self.table,
                {
                    "row": "Alpha",
                    "property": "Rate",
                    "key": 5,
                    "value": 1,
                },
                MAP_SET_OP,
                "must be a string",
            ),
            (
                self.set_handler,
                self.table,
                {
                    "row": "Alpha",
                    "property": "Rate",
                    "key": "A",
                    "value": True,
                },
                MAP_SET_OP,
                "must be a signed 32-bit integer",
            ),
            (
                self.set_handler,
                self.table,
                {
                    "row": "Alpha",
                    "property": "Level",
                    "key": 1,
                    "value": 1,
                },
                MAP_SET_OP,
                "must be a boolean",
            ),
            (
                self.set_handler,
                self.table,
                {
                    "row": "Alpha",
                    "property": "Label",
                    "key": 1.5,
                    "value": 1.0,
                },
                MAP_SET_OP,
                "must be a signed 32-bit integer",
            ),
            (
                self.remove_handler,
                self.table,
                {"row": "Alpha", "property": "Rate", "key": "Missing"},
                MAP_REMOVE_OP,
                "has no entry",
            ),
        ]
        for handler, test_table, params, op_name, needle in cases:
            with self.subTest(op=op_name, params=params):
                with self.assertRaises(DataTableOperationError) as ctx:
                    handler.apply(test_table, operation(params, op=op_name))
                self.assertIn(needle, str(ctx.exception))

        for wrong_model in (None, {}, []):
            with self.assertRaises(DataTableOperationError):
                self.set_handler.apply(
                    wrong_model,
                    operation(
                        {
                            "row": "Alpha",
                            "property": "Rate",
                            "key": "A",
                            "value": 1,
                        },
                        op=MAP_SET_OP,
                    ),
                )

    def test_malformed_and_duplicate_map_bodies_are_rejected(self):
        malformed = {
            "trailing": (
                struct.pack("<i", 1) + struct.pack("<ii", 1, 2) + b"x"
            ),
            "truncated": struct.pack("<i", 1) + struct.pack("<ii", 1, 2)[:-1],
            "negative": struct.pack("<i", -1),
            "bad-count": struct.pack("<i", 10_000_001),
            "duplicate": struct.pack("<i", 2)
            + struct.pack("<iiii", 1, 10, 1, 20),
            "bad-bool": struct.pack("<i", 1) + b"\x02" + struct.pack("<i", 1),
            "nan": struct.pack("<i", 1)
            + struct.pack("<i", 1)
            + struct.pack("<f", float("nan")),
        }
        for name, body in malformed.items():
            with self.subTest(case=name):
                key_type = "BoolProperty" if name == "bad-bool" else "IntProperty"
                value_type = "FloatProperty" if name == "nan" else "IntProperty"
                bundle = custom_bundle(
                    [raw_map_prop("Level", key_type, value_type, body)]
                )
                table = self.codec.decode(bundle)
                for handler, params, op_name in (
                    (
                        self.set_handler,
                        {"row": "Alpha", "property": "Level", "key": 1, "value": 2},
                        MAP_SET_OP,
                    ),
                    (
                        self.remove_handler,
                        {"row": "Alpha", "property": "Level", "key": 1},
                        MAP_REMOVE_OP,
                    ),
                ):
                    with self.assertRaises(DataTableOperationError):
                        handler.apply(table, operation(params, op=op_name))

    def test_large_integer_keys_keep_distinct_conflict_locations(self):
        large_pairs = [
            (100000000, 100000001),
            (16777216, 16777217),
            (2147483646, 2147483647),
            (123456789, 123456790),
        ]
        for first, second in large_pairs:
            with self.subTest(first=first, second=second):
                first_op = operation(
                    {
                        "row": "Alpha",
                        "property": "Label",
                        "key": first,
                        "value": 1,
                    },
                    op=MAP_SET_OP,
                )
                second_op = operation(
                    {
                        "row": "Alpha",
                        "property": "Label",
                        "key": second,
                        "value": 2,
                    },
                    op=MAP_SET_OP,
                )
                self.assertNotEqual(
                    self.set_handler.conflict_key(first_op),
                    self.set_handler.conflict_key(second_op),
                )
                self.assertNotEqual(
                    self.remove_handler.conflict_key(
                        operation(
                            {
                                "row": "Alpha",
                                "property": "Label",
                                "key": first,
                            },
                            op=MAP_REMOVE_OP,
                        )
                    ),
                    self.remove_handler.conflict_key(
                        operation(
                            {
                                "row": "Alpha",
                                "property": "Label",
                                "key": second,
                            },
                            op=MAP_REMOVE_OP,
                        )
                    ),
                )

    def test_large_map_edits_scale_linearly(self):
        entry_count = 20_000
        body = struct.pack("<i", entry_count) + b"".join(
            struct.pack("<ii", index, index * 2)
            for index in range(entry_count)
        )
        bundle = custom_bundle(
            [
                raw_map_prop(
                    "Label", "IntProperty", "IntProperty", body
                )
            ]
        )
        table = self.codec.decode(bundle)
        updated, decoded = self.apply_and_roundtrip(
            self.set_handler,
            {
                "row": "Alpha",
                "property": "Label",
                "key": entry_count - 1,
                "value": 123456,
            },
            op_name=MAP_SET_OP,
            table=table,
            bundle=bundle,
        )
        for item in (updated, decoded):
            pairs = read_test_map_pairs(item.row("Alpha").get("Label"))
            self.assertEqual(len(pairs), entry_count)
            self.assertEqual(pairs[0], (0, 0))
            self.assertEqual(pairs[-1], (entry_count - 1, 123456))

    def test_float_map_rejects_inexact_integer_keys(self):
        bundle = custom_bundle(
            [
                map_prop(
                    "Level",
                    "FloatProperty",
                    "StrProperty",
                    [(1.5, "a")],
                )
            ]
        )
        table = self.codec.decode(bundle)
        with self.assertRaises(DataTableOperationError) as ctx:
            self.set_handler.apply(
                table,
                operation(
                    {
                        "row": "Alpha",
                        "property": "Level",
                        "key": 100000001,
                        "value": "x",
                    },
                    op=MAP_SET_OP,
                ),
            )
        self.assertIn("exactly representable", str(ctx.exception))
        with self.assertRaises(DataTableOperationError) as ctx:
            self.remove_handler.apply(
                table,
                operation(
                    {
                        "row": "Alpha",
                        "property": "Level",
                        "key": 100000001,
                    },
                    op=MAP_REMOVE_OP,
                ),
            )
        self.assertIn("exactly representable", str(ctx.exception))

    def test_conflict_keys_and_protocols(self):
        set_int = operation(
            {
                "row": "Alpha",
                "property": "Label",
                "key": 1,
                "value": 2.0,
            },
            op=MAP_SET_OP,
        )
        set_float = operation(
            {
                "row": "Alpha",
                "property": "Label",
                "key": 1.0,
                "value": 2.0,
            },
            op=MAP_SET_OP,
        )
        remove_float = operation(
            {"row": "Alpha", "property": "Label", "key": 1.0},
            op=MAP_REMOVE_OP,
        )
        remove_other = operation(
            {"row": "Alpha", "property": "Label", "key": 2},
            op=MAP_REMOVE_OP,
        )
        remove_neg_zero = operation(
            {"row": "Alpha", "property": "Label", "key": -0.0},
            op=MAP_REMOVE_OP,
        )
        remove_zero = operation(
            {"row": "Alpha", "property": "Label", "key": 0.0},
            op=MAP_REMOVE_OP,
        )
        self.assertEqual(
            self.set_handler.conflict_key(set_int),
            "row 'Alpha' property 'Label' array_index 0 map key number 1",
        )
        self.assertEqual(
            self.set_handler.conflict_key(set_int),
            self.set_handler.conflict_key(set_float),
        )
        self.assertEqual(
            self.set_handler.conflict_key(set_int),
            self.remove_handler.conflict_key(remove_float),
        )
        self.assertNotEqual(
            self.set_handler.conflict_key(set_int),
            self.remove_handler.conflict_key(remove_other),
        )
        self.assertEqual(
            self.remove_handler.conflict_key(remove_neg_zero),
            self.remove_handler.conflict_key(remove_zero),
        )
        for handler in (self.set_handler, self.remove_handler):
            self.assertIsInstance(handler, OperationHandler)
            self.assertIsInstance(handler, OperationConflictHandler)
            self.assertIsInstance(handler, OperationDiagnosticHandler)
        registry = record_registry()
        for op_name in (MAP_SET_OP, MAP_REMOVE_OP):
            self.assertIn(op_name, registry.operation_ids)
            self.assertEqual(
                registry.operation(op_name).codec_id, "record.datatable"
            )
            self.assertEqual(
                registry.operation(op_name).api_version, API_VERSION
            )

    def test_describe_changes_for_set_add_and_remove(self):
        op = operation(
            {"row": "Alpha", "property": "Rate", "key": "A", "value": 9},
            op=MAP_SET_OP,
        )
        updated = self.set_handler.apply(self.table, op)
        self.assertEqual(
            self.set_handler.describe_change(op, self.table, updated),
            "row 'Alpha' property 'Rate' array_index 0 map key 'A': 1 -> 9",
        )
        add_op = operation(
            {"row": "Alpha", "property": "Rate", "key": "C", "value": 3},
            op=MAP_SET_OP,
        )
        added = self.set_handler.apply(self.table, add_op)
        self.assertEqual(
            self.set_handler.describe_change(add_op, self.table, added),
            "row 'Alpha' property 'Rate' array_index 0 map key 'C': None -> 3",
        )
        remove_op = operation(
            {"row": "Alpha", "property": "Rate", "key": "A"},
            op=MAP_REMOVE_OP,
        )
        removed = self.remove_handler.apply(self.table, remove_op)
        self.assertEqual(
            self.remove_handler.describe_change(
                remove_op, self.table, removed
            ),
            "row 'Alpha' property 'Rate' array_index 0 map key 'A': 1 -> None",
        )


class CollectionOperationsBuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.source = mixed_array_map_source()
        self.registry = record_registry()

    def test_build_and_preflight_apply_array_and_map_operations(self):
        manifest = write_mod(
            self.base / "collections",
            [
                {
                    "op": ARRAY_OP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Numbers",
                        "value": [9, 8],
                    },
                },
                {
                    "op": MAP_SET_OP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Rate",
                        "key": "A",
                        "value": 9,
                    },
                },
            ],
            mod_id="collections-mod",
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertEqual(len(result.outputs), 1)
        self.assertTrue(result.outputs[0].changed)
        self.assertEqual(
            [(item.index, item.op, item.changed) for item in result.diagnostics],
            [(1, ARRAY_OP, True), (2, MAP_SET_OP, True)],
        )
        report = result.report()
        self.assertIn(
            "1. datatable.set_array -> " + TARGET + " [changed]", report
        )
        self.assertIn("(1, 2, 3) -> (9, 8)", report)
        self.assertIn(
            "row 'Alpha' property 'Rate' array_index 0 map key 'A': 1 -> 9",
            report,
        )
        preflight = preflight_mod(manifest, self.source, self.registry)
        self.assertEqual(len(preflight.targets), 1)
        self.assertTrue(preflight.targets[0].changed)
        self.assertEqual(
            [(item.index, item.changed) for item in preflight.diagnostics],
            [(1, True), (2, True)],
        )
        self.assertIn("(1, 2, 3) -> (9, 8)", preflight.report())
        self.assertIn(
            "map key 'A': 1 -> 9", preflight.report()
        )

    def test_preflight_with_remove_reports_removed_value(self):
        manifest = write_mod(
            self.base / "remove-map",
            [
                {
                    "op": MAP_REMOVE_OP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Rate",
                        "key": "B",
                    },
                }
            ],
            mod_id="remove-map-mod",
        )
        result = preflight_mod(manifest, self.source, self.registry)
        self.assertEqual(
            result.diagnostics[0].description,
            "row 'Alpha' property 'Rate' array_index 0 map key 'B': 2 -> None",
        )
        self.assertIn(
            "row 'Alpha' property 'Rate' array_index 0 map key 'B': 2 -> None",
            result.report(),
        )

    def test_array_cell_conflict_is_rejected_before_apply(self):
        manifest = write_mod(
            self.base / "conflicting-arrays",
            [
                {
                    "op": ARRAY_OP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Numbers",
                        "value": [9],
                    },
                },
                {
                    "op": "datatable.set_cell",
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Numbers",
                        "value": 1,
                    },
                },
            ],
            mod_id="conflict-mod",
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        message = str(ctx.exception)
        self.assertIn("conflicting operations 1 and 2", message)
        self.assertIn("row 'Alpha' property 'Numbers' array_index 0", message)

    def test_different_map_keys_do_not_conflict(self):
        manifest = write_mod(
            self.base / "two-keys",
            [
                {
                    "op": MAP_SET_OP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Rate",
                        "key": "A",
                        "value": 10,
                    },
                },
                {
                    "op": MAP_REMOVE_OP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Rate",
                        "key": "B",
                    },
                },
            ],
            mod_id="two-keys-mod",
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertEqual(len(result.diagnostics), 2)
        self.assertTrue(all(item.changed for item in result.diagnostics))
        self.assertEqual(
            result.diagnostics[0].description,
            "row 'Alpha' property 'Rate' array_index 0 map key 'A': 1 -> 10",
        )
        self.assertEqual(
            result.diagnostics[1].description,
            "row 'Alpha' property 'Rate' array_index 0 map key 'B': 2 -> None",
        )

    def test_different_large_integer_map_keys_do_not_conflict(self):
        fixture = build_fixture(
            raw_rows=[
                (
                    fname("Alpha"),
                    [
                        map_prop(
                            "Rate",
                            "IntProperty",
                            "IntProperty",
                            [(100000000, 1), (100000001, 2)],
                        )
                    ],
                )
            ]
        )
        source = MemoryAssetSource(
            {
                TARGET: AssetBundle(
                    {
                        "DT_Test.uasset": fixture["uasset"],
                        "DT_Test.uexp": fixture["uexp"],
                    }
                )
            }
        )
        manifest = write_mod(
            self.base / "large-int-keys",
            [
                {
                    "op": MAP_SET_OP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Rate",
                        "key": 100000000,
                        "value": 10,
                    },
                },
                {
                    "op": MAP_SET_OP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Rate",
                        "key": 100000001,
                        "value": 20,
                    },
                },
            ],
            mod_id="large-int-keys-mod",
        )
        result = build_mod(manifest, source, self.registry)
        self.assertEqual(len(result.diagnostics), 2)
        self.assertTrue(all(item.changed for item in result.diagnostics))
        self.assertEqual(
            result.diagnostics[0].description,
            "row 'Alpha' property 'Rate' array_index 0 map key 100000000: "
            "1 -> 10",
        )
        self.assertEqual(
            result.diagnostics[1].description,
            "row 'Alpha' property 'Rate' array_index 0 map key 100000001: "
            "2 -> 20",
        )

    def test_same_map_key_set_and_remove_conflict(self):
        manifest = write_mod(
            self.base / "conflict-map",
            [
                {
                    "op": MAP_SET_OP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Rate",
                        "key": "A",
                        "value": 10,
                    },
                },
                {
                    "op": MAP_REMOVE_OP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Rate",
                        "key": "A",
                    },
                },
            ],
            mod_id="conflict-map-mod",
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        self.assertIn("conflicting operations 1 and 2", str(ctx.exception))
        self.assertIn(
            "row 'Alpha' property 'Rate' array_index 0 map key string 'A'",
            str(ctx.exception),
        )


if __name__ == "__main__":
    unittest.main()
