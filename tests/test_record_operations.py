from pathlib import Path
import math
import struct
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import ModOperation
from moonanchor.adapters.record import (
    DataTableCodec,
    DataTableError,
    DataTableOperationError,
    DataTableSetCellHandler,
    record_registry,
)
from tests.test_record_datatable import build_fixture, fname, prop

TARGET = "Record/Content/Test/DT_Test.uasset"


def operation(params, *, op="datatable.set_cell", target=TARGET):
    return ModOperation(op, target, params)


class DataTableSetCellHandlerTests(unittest.TestCase):
    def setUp(self):
        fixture = build_fixture()
        self.bundle = fixture["bundle"]
        self.codec = DataTableCodec()
        self.table = self.codec.decode(self.bundle)
        self.handler = DataTableSetCellHandler()

    def apply_and_roundtrip(self, params):
        op = operation(params)
        self.handler.validate(op)
        updated = self.handler.apply(self.table, op)
        rebuilt = self.codec.encode(updated, self.bundle)
        return updated, self.codec.decode(rebuilt)

    def test_edits_scalar_cell_types_and_roundtrips(self):
        cases = [
            ("Level", 42, 42),
            ("Rate", 2.5, 2.5),
            ("Rate", 0.1, struct.unpack("<f", struct.pack("<f", 0.1))[0]),
            ("Enabled", False, False),
            ("Tint", 255, 255),
            ("Kind", "ERecTestEnum::B", "ERecTestEnum::B"),
            ("Label", "ItemB", "ItemB"),
            ("Title", "n\u00e9w text", "n\u00e9w text"),
        ]
        for prop_name, value, expected in cases:
            with self.subTest(property=prop_name):
                updated, decoded = self.apply_and_roundtrip(
                    {"row": "Alpha", "property": prop_name, "value": value}
                )
                self.assertEqual(updated.row("Alpha").get(prop_name).value, expected)
                self.assertEqual(decoded.row("Alpha").get(prop_name).value, expected)
                # Original decoded table is immutable and untouched.
                self.assertNotEqual(
                    self.table.row("Alpha").get(prop_name).value, expected
                )
                # Unedited rows remain intact.
                self.assertEqual(decoded.row("Row_1").get("Title").value, "Second")

    def test_signed_zero_edit_is_not_dropped_by_cached_wire(self):
        fixture = build_fixture(
            raw_rows=[
                (
                    fname("Alpha"),
                    [prop("Rate", "FloatProperty", struct.pack("<f", 0.0))],
                )
            ]
        )
        bundle = fixture["bundle"]
        table = self.codec.decode(bundle)
        updated = self.handler.apply(
            table,
            operation({"row": "Alpha", "property": "Rate", "value": -0.0}),
        )
        decoded = self.codec.decode(self.codec.encode(updated, bundle))
        value = decoded.row("Alpha").get("Rate").value
        self.assertEqual(math.copysign(1.0, value), -1.0)

    def test_sequential_edits_preserve_earlier_changes(self):
        registry = record_registry()
        first = op = operation(
            {"row": "Alpha", "property": "Level", "value": 9}
        )
        second = operation({"row": "Alpha", "property": "Title", "value": "Changed"})
        value = registry.apply_operation(self.table, first)
        value = registry.apply_operation(value, second)
        decoded = self.codec.decode(self.codec.encode(value, self.bundle))
        self.assertEqual(decoded.row("Alpha").get("Level").value, 9)
        self.assertEqual(decoded.row("Alpha").get("Title").value, "Changed")

    def test_validate_rejects_bad_schema_and_params(self):
        invalid = [
            object(),
            operation(
                {"row": "Alpha", "property": "Level", "value": 1},
                op="other.operation",
            ),
            operation({"row": "Alpha", "property": "Level"}),
            operation({"row": "Alpha", "property": "Level", "value": 1, "extra": 1}),
            operation({"row": "", "property": "Level", "value": 1}),
            operation({"row": "Alpha\x00", "property": "Level", "value": 1}),
            operation({"row": 5, "property": "Level", "value": 1}),
            operation({"row": "Alpha", "property": "", "value": 1}),
            operation({"row": "Alpha", "property": "Level", "value": 1, "array_index": True}),
            operation({"row": "Alpha", "property": "Level", "value": 1, "array_index": -1}),
            operation({"row": "Alpha", "property": "Level", "value": 1, "array_index": 2**31}),
            operation({"row": "Alpha", "property": "Level", "value": None}),
            operation({"row": "Alpha", "property": "Level", "value": [1]}),
            operation({"row": "Alpha", "property": "Level", "value": {"x": 1}}),
            operation({"row": "Alpha", "property": "Title", "value": "bad\x00text"}),
        ]
        for item in invalid:
            with self.subTest(operation=getattr(item, "params", item)):
                with self.assertRaises(DataTableOperationError):
                    self.handler.validate(item)

    def test_apply_rejects_missing_cells_and_unsupported_types(self):
        cases = [
            {"row": "Missing", "property": "Level", "value": 1},
            {"row": "Alpha", "property": "Missing", "value": 1},
            {"row": "Alpha", "property": "Level", "value": 1, "array_index": 1},
            {"row": "Alpha", "property": "Caption", "value": "text"},
            {"row": "Alpha", "property": "Numbers", "value": [1]},
        ]
        for params in cases:
            with self.subTest(params=params):
                with self.assertRaises(DataTableOperationError):
                    self.handler.apply(self.table, operation(params))

        for wrong_type in (None, {}, []):
            with self.subTest(table_value=wrong_type):
                with self.assertRaises(DataTableOperationError):
                    self.handler.apply(
                        wrong_type,
                        operation({"row": "Alpha", "property": "Level", "value": 1}),
                    )

    def test_value_types_are_strict_per_property(self):
        invalid = [
            ("Level", True),
            ("Level", 1.5),
            ("Level", "1"),
            ("Level", 2**31),
            ("Level", -(2**31) - 1),
            ("Rate", True),
            ("Rate", "1.5"),
            ("Rate", 10**400),
            ("Rate", 1e40),
            ("Enabled", 1),
            ("Enabled", "true"),
            ("Title", 5),
            ("Title", "bad\x00text"),
            ("Label", ""),
            ("Label", 5),
            ("Kind", ""),
            ("Kind", 5),
            ("Tint", True),
            ("Tint", -1),
            ("Tint", 256),
            ("Tint", "red"),
        ]
        for prop_name, value in invalid:
            with self.subTest(property=prop_name, value=value):
                with self.assertRaises(DataTableOperationError):
                    self.handler.apply(
                        self.table,
                        operation(
                            {"row": "Alpha", "property": prop_name, "value": value}
                        ),
                    )

    def test_registry_includes_handler_and_codec(self):
        registry = record_registry()
        self.assertIn("datatable.set_cell", registry.operation_ids)
        self.assertIn("record.datatable", registry.codec_ids)
        self.assertEqual(registry.operation("datatable.set_cell").codec_id, "record.datatable")

    def test_unknown_name_fails_during_codec_encode(self):
        updated = self.handler.apply(
            self.table,
            operation({"row": "Alpha", "property": "Label", "value": "MissingName"}),
        )
        with self.assertRaises(DataTableError) as ctx:
            self.codec.encode(updated, self.bundle)
        self.assertIn("name map", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
