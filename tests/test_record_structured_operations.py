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
    ModOperation,
    MemoryAssetSource,
    OperationConflictHandler,
    OperationDiagnosticHandler,
    OperationHandler,
    build_mod,
    preflight_mod,
)
from moonanchor.adapters.record import (
    DataTableCodec,
    DataTableColor,
    DataTableLinearColor,
    DataTableOperationError,
    DataTableQuat,
    DataTableRotator,
    DataTableSetCellHandler,
    DataTableSetStructFieldHandler,
    DataTableSetStructHandler,
    DataTableSetTextHandler,
    DataTableStruct,
    DataTableText,
    DataTableVector,
    OperationConflictHandler as RecordConflictHandler,
    OperationDiagnosticHandler as RecordDiagnosticHandler,
    record_registry,
)
from tests.test_pipeline import TARGET, fixture_bundle, write_mod
from tests.test_record_datatable import (
    build_fixture,
    fname,
    fstring,
    name_prop,
    prop,
    struct_body,
    struct_prop,
    text_base_prop,
    text_none_prop,
    text_table_prop,
)

TEXT_OP = "datatable.set_text"
STRUCT_OP = "datatable.set_struct"
FIELD_OP = "datatable.set_struct_field"


def operation(params, *, op=TEXT_OP, target=TARGET):
    return ModOperation(op, target, params)


def custom_fixture(properties):
    fixture = build_fixture(
        raw_rows=[(fname("Alpha"), list(properties))]
    )
    return fixture["bundle"]


def nested_struct_fixture():
    inner = struct_prop(
        "RefStruct",
        "GameplayTag",
        struct_body(
            name_prop("TagName", "ItemA"),
            text_base_prop(
                "Title",
                "DT_TestNamespace",
                "TextKey",
                "Old source",
                flags=11,
            ),
        ),
    )
    return custom_fixture(
        [
            struct_prop("Tag", "GameplayTag", struct_body(inner)),
            prop("Level", "IntProperty", struct.pack("<i", 5)),
        ]
    )


class DataTableSetTextHandlerTests(unittest.TestCase):
    def setUp(self):
        self.bundle = fixture_bundle()
        self.codec = DataTableCodec()
        self.table = self.codec.decode(self.bundle)
        self.handler = DataTableSetTextHandler()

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

    def test_edits_each_ftext_history_and_roundtrips(self):
        cases = [
            (
                "Caption",
                {
                    "history": "base",
                    "namespace": "DT_TestNamespace",
                    "key": "TextKey",
                    "source_string": "N\u00e9w source \u65b0\u3057\u3044",
                },
                DataTableText(
                    "base",
                    flags=0,
                    namespace="DT_TestNamespace",
                    key="TextKey",
                    source_string="N\u00e9w source \u65b0\u3057\u3044",
                ),
            ),
            (
                "EmptyCaption",
                {
                    "history": "none",
                    "culture_invariant_string": "Updated invariant",
                },
                DataTableText(
                    "none",
                    flags=0,
                    culture_invariant_string="Updated invariant",
                ),
            ),
            (
                "EmptyCaption",
                {"history": "none", "culture_invariant_string": None},
                DataTableText("none", flags=0, culture_invariant_string=None),
            ),
            (
                "Title",
                {"history": "raw", "text": "Raw replacement"},
                DataTableText("raw", flags=3, text="Raw replacement"),
            ),
            (
                "Title",
                {"history": "raw", "text": "Flag override", "flags": 9},
                DataTableText("raw", flags=9, text="Flag override"),
            ),
        ]
        for prop_name, value, expected in cases:
            with self.subTest(property=prop_name, value=value):
                bundle = self.bundle
                table = self.table
                if prop_name == "Title":
                    raw_body = (
                        struct.pack("<IB", 3, 13) + fstring("Raw text")
                    )
                    bundle = custom_fixture(
                        [prop("Title", "TextProperty", raw_body)]
                    )
                    table = self.codec.decode(bundle)
                updated, decoded = self.apply_and_roundtrip(
                    {
                        "row": "Alpha",
                        "property": prop_name,
                        "value": value,
                    },
                    table=table,
                    bundle=bundle,
                )
                original_value = table.row("Alpha").get(prop_name).value
                self.assertEqual(
                    decoded.row("Alpha").get(prop_name).value, expected
                )
                self.assertEqual(
                    updated.row("Alpha").get(prop_name).value, expected
                )
                if bundle is self.bundle:
                    self.assertEqual(
                        decoded.row("Alpha").get("Level").value, 5
                    )
                    self.assertEqual(
                        decoded.row("Row_1").get("Title").value, "Second"
                    )
                self.assertEqual(
                    table.row("Alpha").get(prop_name).value,
                    original_value,
                )

    def test_edits_string_table_ftext(self):
        updated, decoded = self.apply_and_roundtrip(
            {
                "row": "Row_1",
                "property": "Caption",
                "value": {
                    "history": "string_table",
                    "table_id": "ST_Test",
                    "key": "ST_NewKey",
                },
            }
        )
        expected = DataTableText(
            "string_table",
            flags=0,
            table_id="ST_Test",
            key="ST_NewKey",
        )
        self.assertEqual(decoded.row("Row_1").get("Caption").value, expected)
        self.assertEqual(
            updated.row("Row_1").get("Caption").value, expected
        )
        self.assertEqual(decoded.row("Alpha").get("Caption").value.namespace, "DT_TestNamespace")

    def test_base_and_none_flags_are_preserved_by_default(self):
        bundle = custom_fixture(
            [
                text_base_prop(
                    "Tag",
                    "DT_TestNamespace",
                    "TextKey",
                    "Old",
                    flags=7,
                ),
                text_none_prop("Title", "Old", flags=5),
            ]
        )
        table = self.codec.decode(bundle)
        updated, decoded = self.apply_and_roundtrip(
            {
                "row": "Alpha",
                "property": "Tag",
                "value": {
                    "history": "base",
                    "namespace": "DT_TestNamespace",
                    "key": "TextKey",
                    "source_string": "New",
                },
            },
            table=table,
            bundle=bundle,
        )
        self.assertEqual(updated.row("Alpha").get("Tag").value.flags, 7)
        self.assertEqual(decoded.row("Alpha").get("Tag").value.flags, 7)
        self.assertEqual(
            decoded.row("Alpha").get("Tag").value.source_string, "New"
        )
        updated2, decoded2 = self.apply_and_roundtrip(
            {
                "row": "Alpha",
                "property": "Title",
                "value": {
                    "history": "none",
                    "culture_invariant_string": "New",
                    "flags": 6,
                },
            },
            table=table,
            bundle=bundle,
        )
        self.assertEqual(updated2.row("Alpha").get("Title").value.flags, 6)
        self.assertEqual(
            decoded2.row("Alpha").get("Title").value,
            DataTableText("none", flags=6, culture_invariant_string="New"),
        )

    def test_validate_rejects_bad_schema_and_text_values(self):
        invalid = [
            object(),
            operation(
                {"row": "Alpha", "property": "Caption", "value": {}},
                op="other.operation",
            ),
            operation({"row": "Alpha", "property": "Caption"}),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": {
                        "history": "raw",
                        "text": "x",
                    },
                    "extra": 1,
                }
            ),
            operation(
                {
                    "row": "",
                    "property": "Caption",
                    "value": {"history": "none", "culture_invariant_string": "x"},
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption\x00",
                    "value": {"history": "none", "culture_invariant_string": "x"},
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": {"history": "none", "culture_invariant_string": "x"},
                    "array_index": True,
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": [],
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": "plain string",
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": {"history": "unknown"},
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": {"history": 1},
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": {
                        "history": "none",
                        "culture_invariant_string": "x",
                        "key": "extra",
                    },
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": {"history": "none"},
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": {
                        "history": "none",
                        "culture_invariant_string": 5,
                    },
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": {
                        "history": "none",
                        "culture_invariant_string": "bad\x00",
                    },
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": {
                        "history": "base",
                        "namespace": "N",
                        "key": "K",
                    },
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": {
                        "history": "base",
                        "namespace": "N",
                        "key": "K",
                        "source_string": 1,
                    },
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": {
                        "history": "base",
                        "namespace": "N",
                        "key": "K",
                        "source_string": "S",
                        "table_id": "ST_Test",
                    },
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": {
                        "history": "string_table",
                        "table_id": "",
                        "key": "K",
                    },
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": {
                        "history": "string_table",
                        "table_id": "ST_Test",
                        "key": "bad\x00",
                    },
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": {"history": "raw"},
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": {
                        "history": "raw",
                        "text": "x",
                        "flags": True,
                    },
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": {
                        "history": "raw",
                        "text": "x",
                        "flags": -1,
                    },
                }
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "value": {
                        "history": "raw",
                        "text": "x",
                        "flags": 2**32,
                    },
                }
            ),
        ]
        for item in invalid:
            with self.subTest(item=getattr(item, "params", item)):
                with self.assertRaises(DataTableOperationError):
                    self.handler.validate(item)

    def test_apply_rejects_non_text_cells_and_missing_targets(self):
        for params, needle in (
            (
                {
                    "row": "Alpha",
                    "property": "Level",
                    "value": {"history": "raw", "text": "x"},
                },
                "requires a TextProperty cell",
            ),
            (
                {
                    "row": "Missing",
                    "property": "Caption",
                    "value": {"history": "raw", "text": "x"},
                },
                "has no row",
            ),
            (
                {
                    "row": "Alpha",
                    "property": "Missing",
                    "value": {"history": "raw", "text": "x"},
                },
                "has no property",
            ),
            (
                {
                    "row": "Alpha",
                    "property": "Caption",
                    "array_index": 1,
                    "value": {"history": "raw", "text": "x"},
                },
                "has no property",
            ),
        ):
            with self.subTest(params=params):
                op = operation(params)
                with self.assertRaises(DataTableOperationError) as ctx:
                    self.handler.apply(self.table, op)
                self.assertIn(needle, str(ctx.exception))

    def test_unknown_string_table_name_fails_during_encode(self):
        op = operation(
            {
                "row": "Row_1",
                "property": "Caption",
                "value": {
                    "history": "string_table",
                    "table_id": "MissingTable",
                    "key": "ST_NewKey",
                },
            }
        )
        updated = self.handler.apply(self.table, op)
        with self.assertRaises(Exception) as ctx:
            self.codec.encode(updated, self.bundle)
        self.assertIn("name map", str(ctx.exception))

    def test_describe_change_and_conflict_key(self):
        op = operation(
            {
                "row": "Alpha",
                "property": "Caption",
                "value": {
                    "history": "base",
                    "namespace": "DT_TestNamespace",
                    "key": "TextKey",
                    "source_string": "Edited",
                },
            }
        )
        updated = self.handler.apply(self.table, op)
        old = self.table.row("Alpha").get("Caption").value
        new = updated.row("Alpha").get("Caption").value
        self.assertEqual(
            self.handler.describe_change(op, self.table, updated),
            f"row 'Alpha' property 'Caption' array_index 0: {old!r} -> {new!r}",
        )
        self.assertEqual(
            self.handler.conflict_key(op),
            "row 'Alpha' property 'Caption' array_index 0",
        )
        self.assertIsInstance(self.handler, OperationHandler)
        self.assertIsInstance(self.handler, OperationConflictHandler)
        self.assertIsInstance(self.handler, OperationDiagnosticHandler)


class DataTableSetStructHandlerTests(unittest.TestCase):
    def setUp(self):
        self.bundle = fixture_bundle()
        self.codec = DataTableCodec()
        self.table = self.codec.decode(self.bundle)
        self.handler = DataTableSetStructHandler()

    def apply_and_roundtrip(self, params):
        op = operation(params, op=STRUCT_OP)
        self.handler.validate(op)
        updated = self.handler.apply(self.table, op)
        rebuilt = self.codec.encode(updated, self.bundle)
        return updated, self.codec.decode(rebuilt)

    def test_edits_each_native_struct_type_and_roundtrips(self):
        rate = struct.unpack("<f", struct.pack("<f", 0.1))[0]
        cases = [
            ("Vector", {"x": 0.1, "y": 2.5, "z": 3.75}, DataTableVector(rate, 2.5, 3.75)),
            (
                "Spin",
                {"pitch": 1.25, "yaw": 2.5, "roll": 3.75},
                DataTableRotator(1.25, 2.5, 3.75),
            ),
            (
                "Rotation",
                {"x": 0.5, "y": 0.25, "z": 0.125, "w": 1.0},
                DataTableQuat(0.5, 0.25, 0.125, 1.0),
            ),
            (
                "Glow",
                {"r": rate, "g": 0.25, "b": 0.5, "a": 1.0},
                DataTableLinearColor(rate, 0.25, 0.5, 1.0),
            ),
            ("TintColor", {"argb": 0x80402010}, DataTableColor(0x80402010)),
        ]
        for prop_name, value, expected in cases:
            with self.subTest(property=prop_name):
                updated, decoded = self.apply_and_roundtrip(
                    {"row": "Alpha", "property": prop_name, "value": value}
                )
                self.assertEqual(
                    updated.row("Alpha").get(prop_name).value, expected
                )
                self.assertEqual(
                    decoded.row("Alpha").get(prop_name).value, expected
                )
                self.assertEqual(
                    decoded.row("Alpha").get("Level").value, 5
                )
                self.assertEqual(
                    decoded.row("Row_1").get("Title").value, "Second"
                )
                self.assertNotEqual(
                    self.table.row("Alpha").get(prop_name).value, expected
                )

    def test_validate_and_apply_reject_invalid_struct_edits(self):
        invalid_ops = [
            object(),
            operation(
                {"row": "Alpha", "property": "Vector", "value": {}},
                op="other.operation",
            ),
            operation({"row": "Alpha", "property": "Vector"}, op=STRUCT_OP),
            operation(
                {
                    "row": "Alpha",
                    "property": "Vector",
                    "value": {"x": 1, "y": 2, "z": 3},
                    "extra": 1,
                },
                op=STRUCT_OP,
            ),
            operation(
                {"row": "Alpha", "property": "Vector", "value": []},
                op=STRUCT_OP,
            ),
            operation(
                {"row": "Alpha", "property": "Vector", "value": "1,2,3"},
                op=STRUCT_OP,
            ),
            operation(
                {"row": "Alpha", "property": "Vector", "value": {}},
                op=STRUCT_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Vector",
                    "value": {"x": [], "y": {}, "z": None},
                },
                op=STRUCT_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Vector",
                    "value": {"x": True, "y": 2, "z": 3},
                },
                op=STRUCT_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Vector",
                    "value": {"x": 1e39, "y": 2, "z": 3},
                },
                op=STRUCT_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "TintColor",
                    "value": {"argb": "bad"},
                },
                op=STRUCT_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Vector",
                    "value": {"x": 1, "y": 2, "z": 3, "bogus": 4},
                },
                op=STRUCT_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Vector",
                    "value": {"x": 1, "y": 2, "z": 3},
                    "array_index": -1,
                },
                op=STRUCT_OP,
            ),
        ]
        for item in invalid_ops:
            with self.subTest(item=getattr(item, "params", item)):
                with self.assertRaises(DataTableOperationError):
                    self.handler.validate(item)

        invalid_apply = [
            (
                {"row": "Alpha", "property": "Level", "value": {"x": 1}},
                "requires a StructProperty cell",
            ),
            (
                {
                    "row": "Alpha",
                    "property": "Tag",
                    "value": {"x": 1},
                },
                "datatable.set_struct_field",
            ),
            (
                {
                    "row": "Alpha",
                    "property": "Vector",
                    "value": {"x": 1, "y": 2},
                },
                "missing field",
            ),
            (
                {
                    "row": "Alpha",
                    "property": "Vector",
                    "value": {"x": 1, "y": 2, "z": 3, "w": 4},
                },
                "unknown field",
            ),
            (
                {
                    "row": "Alpha",
                    "property": "Vector",
                    "value": {"x": True, "y": 2, "z": 3},
                },
                "finite number",
            ),
            (
                {
                    "row": "Alpha",
                    "property": "Vector",
                    "value": {"x": "1", "y": 2, "z": 3},
                },
                "finite number",
            ),
            (
                {
                    "row": "Alpha",
                    "property": "Vector",
                    "value": {"x": 1e39, "y": 2, "z": 3},
                },
                "32-bit float",
            ),
            (
                {
                    "row": "Alpha",
                    "property": "TintColor",
                    "value": {"argb": 2**32},
                },
                "unsigned 32-bit integer",
            ),
            (
                {
                    "row": "Alpha",
                    "property": "TintColor",
                    "value": {"argb": True},
                },
                "unsigned 32-bit integer",
            ),
        ]
        for params, needle in invalid_apply:
            with self.subTest(params=params):
                op = operation(params, op=STRUCT_OP)
                with self.assertRaises(DataTableOperationError) as ctx:
                    self.handler.apply(self.table, op)
                self.assertIn(needle, str(ctx.exception))

    def test_describe_change_and_conflict_key(self):
        op = operation(
            {
                "row": "Alpha",
                "property": "Vector",
                "value": {"x": 4, "y": 5, "z": 6},
            },
            op=STRUCT_OP,
        )
        updated = self.handler.apply(self.table, op)
        old = self.table.row("Alpha").get("Vector").value
        new = updated.row("Alpha").get("Vector").value
        self.assertEqual(
            self.handler.describe_change(op, self.table, updated),
            f"row 'Alpha' property 'Vector' array_index 0: {old!r} -> {new!r}",
        )
        self.assertEqual(
            self.handler.conflict_key(op),
            "row 'Alpha' property 'Vector' array_index 0",
        )
        self.assertIsInstance(self.handler, OperationHandler)
        self.assertIsInstance(self.handler, OperationConflictHandler)
        self.assertIsInstance(self.handler, OperationDiagnosticHandler)


class DataTableSetStructFieldHandlerTests(unittest.TestCase):
    def setUp(self):
        self.bundle = fixture_bundle()
        self.codec = DataTableCodec()
        self.table = self.codec.decode(self.bundle)
        self.handler = DataTableSetStructFieldHandler()

    def apply_and_roundtrip(self, params, *, table=None, bundle=None):
        op = operation(params, op=FIELD_OP)
        self.handler.validate(op)
        updated = self.handler.apply(
            self.table if table is None else table, op
        )
        rebuilt = self.codec.encode(
            updated, self.bundle if bundle is None else bundle
        )
        return updated, self.codec.decode(rebuilt)

    def test_edits_tagged_struct_scalar_field_and_roundtrips(self):
        updated, decoded = self.apply_and_roundtrip(
            {
                "row": "Alpha",
                "property": "Tag",
                "path": ["TagName"],
                "value": "ItemB",
            }
        )
        for table in (updated, decoded):
            tag = table.row("Alpha").get("Tag").value
            self.assertIsInstance(tag, DataTableStruct)
            self.assertEqual(tag.get("TagName").value, "ItemB")
        self.assertEqual(decoded.row("Alpha").get("Level").value, 5)
        self.assertEqual(decoded.row("Row_1").get("Title").value, "Second")
        self.assertEqual(
            self.table.row("Alpha").get("Tag").value.get("TagName").value,
            "ItemA",
        )

    def test_edits_nested_tagged_struct_fields_and_text(self):
        bundle = nested_struct_fixture()
        table = self.codec.decode(bundle)
        updated, decoded = self.apply_and_roundtrip(
            {
                "row": "Alpha",
                "property": "Tag",
                "path": ["RefStruct", "TagName"],
                "value": "ItemB",
            },
            table=table,
            bundle=bundle,
        )
        for item in (updated, decoded):
            tag = item.row("Alpha").get("Tag").value
            inner = tag.get("RefStruct").value
            self.assertEqual(inner.get("TagName").value, "ItemB")
            self.assertEqual(inner.get("Title").value.source_string, "Old source")
        updated2, decoded2 = self.apply_and_roundtrip(
            {
                "row": "Alpha",
                "property": "Tag",
                "path": ["RefStruct", "Title"],
                "value": {
                    "history": "base",
                    "namespace": "DT_TestNamespace",
                    "key": "TextKey",
                    "source_string": "New source",
                },
            },
            table=table,
            bundle=bundle,
        )
        for item in (updated2, decoded2):
            title = item.row("Alpha").get("Tag").value.get("RefStruct").value.get("Title").value
            self.assertEqual(
                title,
                DataTableText(
                    "base",
                    flags=11,
                    namespace="DT_TestNamespace",
                    key="TextKey",
                    source_string="New source",
                ),
            )
        self.assertEqual(decoded2.row("Alpha").get("Level").value, 5)
        self.assertEqual(
            table.row("Alpha").get("Tag").value.get("RefStruct").value.get("TagName").value,
            "ItemA",
        )

    def test_edits_native_struct_field_inside_tagged_struct(self):
        bundle = custom_fixture(
            [
                struct_prop(
                    "Tag",
                    "GameplayTag",
                    struct_body(
                        struct_prop(
                            "Vector",
                            "Vector",
                            struct.pack("<fff", 1.0, 2.0, 3.0),
                        )
                    ),
                )
            ]
        )
        table = self.codec.decode(bundle)
        updated, decoded = self.apply_and_roundtrip(
            {
                "row": "Alpha",
                "property": "Tag",
                "path": ["Vector"],
                "value": {"x": 4.5, "y": 5.5, "z": 6.5},
            },
            table=table,
            bundle=bundle,
        )
        self.assertEqual(
            updated.row("Alpha").get("Tag").value.get("Vector").value,
            DataTableVector(4.5, 5.5, 6.5),
        )
        self.assertEqual(
            decoded.row("Alpha").get("Tag").value.get("Vector").value,
            DataTableVector(4.5, 5.5, 6.5),
        )

    def test_validate_rejects_bad_schema_and_paths(self):
        invalid = [
            object(),
            operation(
                {
                    "row": "Alpha",
                    "property": "Tag",
                    "path": ["TagName"],
                    "value": "ItemB",
                },
                op="other.operation",
            ),
            operation(
                {"row": "Alpha", "property": "Tag", "value": "ItemB"},
                op=FIELD_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Tag",
                    "path": ["TagName"],
                    "value": "ItemB",
                    "extra": 1,
                },
                op=FIELD_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Tag",
                    "path": "TagName",
                    "value": "ItemB",
                },
                op=FIELD_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Tag",
                    "path": [],
                    "value": "ItemB",
                },
                op=FIELD_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Tag",
                    "path": ["TagName"] * 65,
                    "value": "ItemB",
                },
                op=FIELD_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Tag",
                    "path": [""],
                    "value": "ItemB",
                },
                op=FIELD_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Tag",
                    "path": [5],
                    "value": "ItemB",
                },
                op=FIELD_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Tag",
                    "path": ["TagName"],
                    "value": ["ItemB"],
                },
                op=FIELD_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Tag",
                    "path": ["TagName"],
                    "value": {},
                },
                op=FIELD_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Tag",
                    "path": ["TagName"],
                    "value": "bad\x00",
                },
                op=FIELD_OP,
            ),
            operation(
                {
                    "row": "Alpha",
                    "property": "Tag",
                    "path": ["TagName"],
                    "value": "ItemB",
                    "array_index": 2**31,
                },
                op=FIELD_OP,
            ),
        ]
        for item in invalid:
            with self.subTest(item=getattr(item, "params", item)):
                with self.assertRaises(DataTableOperationError):
                    self.handler.validate(item)

    def test_apply_rejects_invalid_targets_paths_and_values(self):
        cases = [
            (
                self.table,
                {
                    "row": "Alpha",
                    "property": "Level",
                    "path": ["TagName"],
                    "value": 1,
                },
                "requires a StructProperty cell",
            ),
            (
                self.table,
                {
                    "row": "Alpha",
                    "property": "Vector",
                    "path": ["x"],
                    "value": 1.0,
                },
                "native structs are edited with datatable.set_struct",
            ),
            (
                self.table,
                {
                    "row": "Alpha",
                    "property": "Tag",
                    "path": ["MissingField"],
                    "value": "ItemB",
                },
                "has no property 'MissingField'",
            ),
            (
                self.table,
                {
                    "row": "Alpha",
                    "property": "Tag",
                    "path": ["TagName", "Deeper"],
                    "value": "ItemB",
                },
                "is not a tagged struct",
            ),
            (
                self.table,
                {
                    "row": "Alpha",
                    "property": "Tag",
                    "path": ["TagName"],
                    "value": 5,
                },
                "NameProperty cell value",
            ),
            (
                self.table,
                {
                    "row": "Alpha",
                    "property": "RefStruct",
                    "path": ["NestedRef"],
                    "value": 1,
                },
                "does not support editing ObjectProperty properties",
            ),
            (
                self.codec.decode(nested_struct_fixture()),
                {
                    "row": "Alpha",
                    "property": "Tag",
                    "path": ["RefStruct"],
                    "value": {"history": "raw", "text": "x"},
                },
                "only supports editing scalar, FText, and native struct fields",
            ),
        ]
        for table, params, needle in cases:
            with self.subTest(params=params):
                op = operation(params, op=FIELD_OP)
                with self.assertRaises(DataTableOperationError) as ctx:
                    self.handler.apply(table, op)
                self.assertIn(needle, str(ctx.exception))

    def test_apply_rejects_ambiguous_struct_fields(self):
        bundle = custom_fixture(
            [
                struct_prop(
                    "Tag",
                    "GameplayTag",
                    struct_body(
                        name_prop("TagName", "ItemA"),
                        name_prop("TagName", "ItemB"),
                    ),
                )
            ]
        )
        table = self.codec.decode(bundle)
        op = operation(
            {
                "row": "Alpha",
                "property": "Tag",
                "path": ["TagName"],
                "value": "ItemB",
            },
            op=FIELD_OP,
        )
        with self.assertRaises(DataTableOperationError) as ctx:
            self.handler.apply(table, op)
        self.assertIn("refusing an ambiguous edit", str(ctx.exception))

    def test_describe_change_and_conflict_key(self):
        op = operation(
            {
                "row": "Alpha",
                "property": "Tag",
                "path": ["TagName"],
                "value": "ItemB",
            },
            op=FIELD_OP,
        )
        updated = self.handler.apply(self.table, op)
        self.assertEqual(
            self.handler.describe_change(op, self.table, updated),
            "row 'Alpha' property 'Tag' array_index 0 path ('TagName',): "
            "'ItemA' -> 'ItemB'",
        )
        self.assertEqual(
            self.handler.conflict_key(op),
            "row 'Alpha' property 'Tag' array_index 0 path ('TagName',)",
        )
        self.assertIsInstance(self.handler, OperationHandler)
        self.assertIsInstance(self.handler, OperationConflictHandler)
        self.assertIsInstance(self.handler, OperationDiagnosticHandler)


class StructuredOperationsBuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.bundle = fixture_bundle()
        self.source = MemoryAssetSource({TARGET: self.bundle})
        self.registry = record_registry()

    def text_op(self, params=None):
        return {
            "op": TEXT_OP,
            "target": TARGET,
            "params": params
            or {
                "row": "Alpha",
                "property": "Caption",
                "value": {
                    "history": "base",
                    "namespace": "DT_TestNamespace",
                    "key": "TextKey",
                    "source_string": "Build edited",
                },
            },
        }

    def struct_op(self, params=None):
        return {
            "op": STRUCT_OP,
            "target": TARGET,
            "params": params
            or {
                "row": "Alpha",
                "property": "Vector",
                "value": {"x": 4, "y": 5, "z": 6},
            },
        }

    def field_op(self, params=None):
        return {
            "op": FIELD_OP,
            "target": TARGET,
            "params": params
            or {
                "row": "Alpha",
                "property": "Tag",
                "path": ["TagName"],
                "value": "ItemB",
            },
        }

    def test_registry_exposes_new_operations_and_protocols(self):
        self.assertIs(RecordConflictHandler, OperationConflictHandler)
        self.assertIs(RecordDiagnosticHandler, OperationDiagnosticHandler)
        for op in (TEXT_OP, STRUCT_OP, FIELD_OP):
            with self.subTest(op=op):
                handler = self.registry.operation(op)
                self.assertEqual(handler.api_version, API_VERSION)
                self.assertEqual(handler.codec_id, "record.datatable")
                self.assertIsInstance(handler, OperationHandler)
                self.assertIsInstance(handler, OperationConflictHandler)
                self.assertIsInstance(handler, OperationDiagnosticHandler)

    def test_build_and_preflight_report_resolved_structured_changes(self):
        manifest = write_mod(
            self.base / "structured",
            [self.text_op(), self.struct_op(), self.field_op()],
            mod_id="structured-mod",
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertEqual(len(result.outputs), 1)
        self.assertTrue(result.outputs[0].changed)
        self.assertEqual(
            [(item.index, item.op, item.changed) for item in result.diagnostics],
            [(1, TEXT_OP, True), (2, STRUCT_OP, True), (3, FIELD_OP, True)],
        )
        report = result.report()
        self.assertIn("1. datatable.set_text -> " + TARGET + " [changed]", report)
        self.assertIn("     row 'Alpha' property 'Caption' array_index 0: ", report)
        self.assertIn("-> DataTableText(history='base'", report)
        self.assertIn("2. datatable.set_struct -> " + TARGET + " [changed]", report)
        self.assertIn(
            "     row 'Alpha' property 'Vector' array_index 0: "
            "DataTableVector(x=1.0, y=2.0, z=3.0) -> "
            "DataTableVector(x=4.0, y=5.0, z=6.0)",
            report,
        )
        self.assertIn(
            "3. datatable.set_struct_field -> " + TARGET + " [changed]",
            report,
        )
        self.assertIn(
            "     row 'Alpha' property 'Tag' array_index 0 path ('TagName',): "
            "'ItemA' -> 'ItemB'",
            report,
        )
        preflight = preflight_mod(manifest, self.source, self.registry)
        self.assertEqual(
            [(item.index, item.changed) for item in preflight.diagnostics],
            [(1, True), (2, True), (3, True)],
        )
        self.assertEqual(len(preflight.targets), 1)
        self.assertTrue(preflight.targets[0].changed)
        preflight_report = preflight.report()
        self.assertIn("MOON ANCHOR preflight report", preflight_report)
        self.assertIn(
            "     row 'Alpha' property 'Caption' array_index 0: ",
            preflight_report,
        )
        self.assertIn(
            "     row 'Alpha' property 'Tag' array_index 0 path ('TagName',): "
            "'ItemA' -> 'ItemB'",
            preflight_report,
        )

    def test_noop_structured_operations_report_unchanged(self):
        manifest = write_mod(
            self.base / "noop",
            [
                self.text_op(
                    {
                        "row": "Alpha",
                        "property": "Caption",
                        "value": {
                            "history": "base",
                            "namespace": "DT_TestNamespace",
                            "key": "TextKey",
                            "source_string": "TextSource",
                        },
                    }
                ),
                self.struct_op(
                    {
                        "row": "Alpha",
                        "property": "Vector",
                        "value": {"x": 1, "y": 2, "z": 3},
                    }
                ),
                self.field_op(
                    {
                        "row": "Alpha",
                        "property": "Tag",
                        "path": ["TagName"],
                        "value": "ItemA",
                    }
                ),
            ],
            mod_id="noop-structured-mod",
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertFalse(result.outputs[0].changed)
        self.assertEqual(
            [item.changed for item in result.diagnostics],
            [False, False, False],
        )
        report = result.report()
        self.assertIn("     row 'Alpha' property 'Tag' array_index 0 path ('TagName',): 'ItemA' -> 'ItemA'", report)

    def test_conflicting_structured_operations_are_rejected_before_apply(self):
        cases = [
            (
                "text-vs-text",
                [self.text_op(), self.text_op({"row": "Alpha", "property": "Caption", "value": {"history": "raw", "text": "Other"}})],
                "row 'Alpha' property 'Caption' array_index 0",
            ),
            (
                "text-vs-cell",
                [
                    self.text_op(),
                    {
                        "op": "datatable.set_cell",
                        "target": TARGET,
                        "params": {"row": "Alpha", "property": "Caption", "value": "x"},
                    },
                ],
                "row 'Alpha' property 'Caption' array_index 0",
            ),
            (
                "struct-vs-struct",
                [
                    self.struct_op(),
                    self.struct_op({"row": "Alpha", "property": "Vector", "value": {"x": 7, "y": 8, "z": 9}}),
                ],
                "row 'Alpha' property 'Vector' array_index 0",
            ),
            (
                "field-vs-field",
                [
                    self.field_op(),
                    self.field_op({"row": "Alpha", "property": "Tag", "path": ["TagName"], "value": "ItemA"}),
                ],
                "row 'Alpha' property 'Tag' array_index 0 path ('TagName',)",
            ),
        ]
        for label, operations, location in cases:
            with self.subTest(case=label):
                manifest = write_mod(
                    self.base / f"conflict-{label}",
                    operations,
                    mod_id=f"conflict-{label}",
                )
                with self.assertRaises(BuildError) as ctx:
                    build_mod(manifest, self.source, self.registry)
                message = str(ctx.exception)
                self.assertIn("conflicting operations 1 and 2", message)
                self.assertIn(location, message)

    def test_distinct_fields_in_one_tagged_struct_can_be_edited_together(self):
        bundle = nested_struct_fixture()
        source = MemoryAssetSource({TARGET: bundle})
        manifest = write_mod(
            self.base / "distinct-fields",
            [
                {
                    "op": FIELD_OP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Tag",
                        "path": ["RefStruct", "TagName"],
                        "value": "ItemB",
                    },
                },
                {
                    "op": FIELD_OP,
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Tag",
                        "path": ["RefStruct", "Title"],
                        "value": {
                            "history": "base",
                            "namespace": "DT_TestNamespace",
                            "key": "TextKey",
                            "source_string": "Changed",
                        },
                    },
                },
            ],
            mod_id="distinct-fields-mod",
        )
        result = build_mod(manifest, source, self.registry)
        self.assertTrue(result.outputs[0].changed)
        self.assertEqual(
            [(item.index, item.changed) for item in result.diagnostics],
            [(1, True), (2, True)],
        )
        # Verify the built result decodes to both nested edits.
        output = result.outputs[0]
        files = {
            item.path.rsplit("/", 1)[-1]: item.data for item in output.files
        }
        decoded = DataTableCodec().decode(AssetBundle(files))
        tag = decoded.row("Alpha").get("Tag").value
        inner = tag.get("RefStruct").value
        self.assertEqual(inner.get("TagName").value, "ItemB")
        self.assertEqual(inner.get("Title").value.source_string, "Changed")
        self.assertEqual(inner.get("Title").value.flags, 11)


if __name__ == "__main__":
    unittest.main()
