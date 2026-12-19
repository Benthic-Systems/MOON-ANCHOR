from dataclasses import replace
from pathlib import Path
import struct
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import AssetBundle, check_codec_roundtrip
from moonanchor.adapters.record import (
    DataTable,
    DataTableCodec,
    DataTableColor,
    DataTableError,
    DataTableLinearColor,
    DataTableOpaque,
    DataTableProperty,
    DataTableQuat,
    DataTableRotator,
    DataTableRow,
    DataTableSoftObject,
    DataTableStruct,
    DataTableText,
    DataTableVector,
)

UASSET_MAGIC = 0x9E2A83C1
PACKAGE_TAG = bytes.fromhex("c1832a9e")
EDITOR_ONLY = 0x80000000

NAMES = [
    "/Game/Test/DT_Test",
    "/Script/CoreUObject",
    "/Script/Engine",
    "Class",
    "DataTable",
    "ObjectProperty",
    "IntProperty",
    "FloatProperty",
    "BoolProperty",
    "ByteProperty",
    "EnumProperty",
    "NameProperty",
    "StrProperty",
    "TextProperty",
    "SoftObjectProperty",
    "StructProperty",
    "ArrayProperty",
    "MapProperty",
    "RowStruct",
    "RecTestRow",
    "None",
    "DT_Test",
    "ScriptStruct",
    "Alpha",
    "Row",
    "Beta",
    "ItemA",
    "ItemB",
    "ERecTestEnum",
    "ERecTestEnum::A",
    "ERecTestEnum::B",
    "DT_TestNamespace",
    "TextKey",
    "TextSource",
    "/Game/Test/Asset.Asset",
    "Vector",
    "GameplayTag",
    "TagName",
    "Level",
    "Rate",
    "Enabled",
    "Disabled",
    "Tint",
    "Kind",
    "Label",
    "Title",
    "Caption",
    "Icon",
    "Ref",
    "Tag",
    "Numbers",
    "Names",
    "Structs",
    "Lookup",
    "Count",
    "Note",
    "ST_Test",
    "Row_1",
    "ST_Key",
    "Second",
    "Property",
    "RecCue",
    "Color",
    "LinearColor",
    "Quat",
    "Rotator",
    "TintColor",
    "Glow",
    "Spin",
    "Rotation",
    "EmptyCaption",
    "RefStruct",
    "NestedRef",
    "ObjectRefs",
    "RefMap",
    "RefStructArray",
]


def fstring(value):
    assert "\x00" not in value
    if all(ord(char) < 128 for char in value):
        data = value.encode("ascii") + b"\x00"
        return struct.pack("<i", len(data)) + data
    data = value.encode("utf-16-le") + b"\x00\x00"
    return struct.pack("<i", -(len(data) // 2)) + data


def fname(value, number=0):
    if isinstance(value, int):
        index = value
    else:
        index = NAMES.index(value)
    return struct.pack("<II", index, number)


def prop(
    name,
    type_name,
    body,
    *,
    array_index=0,
    type_specific=b"",
    has_guid=False,
):
    guid = b"\x01" + b"\x00" * 16 if has_guid else b"\x00"
    return (
        fname(name)
        + fname(type_name)
        + struct.pack("<ii", len(body), array_index)
        + type_specific
        + guid
        + body
    )


def bool_prop(name, value):
    return prop(name, "BoolProperty", b"", type_specific=bytes([1 if value else 0]))


def struct_prop(name, struct_type, body):
    return prop(
        name,
        "StructProperty",
        body,
        type_specific=fname(struct_type) + b"\x00" * 16,
    )


def enum_prop(name, enum_type, value):
    return prop(
        name,
        "EnumProperty",
        fname(value),
        type_specific=fname(enum_type),
    )


def byte_prop(name, value, enum_type="None"):
    return prop(
        name,
        "ByteProperty",
        bytes([value]),
        type_specific=fname(enum_type),
    )


def name_prop(name, value):
    return prop(name, "NameProperty", fname(value))


def text_base_prop(name, namespace, key, source, flags=0):
    body = (
        struct.pack("<IB", flags, 0)
        + fstring(namespace)
        + fstring(key)
        + fstring(source)
    )
    return prop(name, "TextProperty", body)


def text_table_prop(name, table_id, key):
    body = struct.pack("<IB", 0, 11) + fname(table_id) + fstring(key)
    return prop(name, "TextProperty", body)


def text_none_prop(name, culture_invariant_string, flags=0):
    body = struct.pack("<Ib", flags, -1)
    if culture_invariant_string is None:
        body += struct.pack("<i", 0)
    else:
        body += struct.pack("<i", 1) + fstring(culture_invariant_string)
    return prop(name, "TextProperty", body)


def struct_body(*properties):
    return b"".join(properties) + fname("None")


def array_struct_prop(name, struct_type, element_bodies, *, include_empty_inner=True):
    elements = b"".join(element_bodies)
    count = len(element_bodies)
    body = struct.pack("<i", count)
    if count or include_empty_inner:
        body += (
            fname(name)
            + fname("StructProperty")
            + struct.pack("<q", len(elements))
            + fname(struct_type)
            + b"\x00" * 16
            + b"\x00"
            + elements
        )
    return prop(
        name,
        "ArrayProperty",
        body,
        type_specific=fname("StructProperty"),
    )


def build_fixture(*, duplicate_row=False, raw_rows=None, reverse_imports=False):
    row_struct_import = -1 if reverse_imports else -2
    payload_prefix = (
        prop(
            "RowStruct",
            "ObjectProperty",
            struct.pack("<i", row_struct_import),
        )
        + fname("None")
        + struct.pack("<i", 0)
    )
    if raw_rows is not None:
        row_entries = raw_rows
    else:
        alpha_props = [
            prop("Level", "IntProperty", struct.pack("<i", 5)),
            prop("Rate", "FloatProperty", struct.pack("<f", 1.5)),
            bool_prop("Enabled", True),
            bool_prop("Disabled", False),
            byte_prop("Tint", 7),
            enum_prop("Kind", "ERecTestEnum", "ERecTestEnum::A"),
            name_prop("Label", "ItemA"),
            prop("Title", "StrProperty", fstring("Hello")),
            text_base_prop("Caption", "DT_TestNamespace", "TextKey", "TextSource"),
            text_none_prop("EmptyCaption", "", flags=0),
            prop(
                "Icon",
                "SoftObjectProperty",
                fname("/Game/Test/Asset.Asset") + fstring(""),
            ),
            prop("Ref", "ObjectProperty", struct.pack("<i", -2)),
            struct_prop(
                "RefStruct",
                "GameplayTag",
                struct_body(
                    prop("NestedRef", "ObjectProperty", struct.pack("<i", -2))
                ),
            ),
            prop(
                "ObjectRefs",
                "ArrayProperty",
                struct.pack("<i", 1) + struct.pack("<i", -2),
                type_specific=fname("ObjectProperty"),
            ),
            prop(
                "RefMap",
                "MapProperty",
                b"\x00" * 8,
                type_specific=fname("ObjectProperty") + fname("IntProperty"),
            ),
            array_struct_prop(
                "RefStructArray",
                "GameplayTag",
                [
                    struct_body(
                        prop("NestedRef", "ObjectProperty", struct.pack("<i", -2))
                    )
                ],
            ),
            struct_prop(
                "Vector",
                "Vector",
                struct.pack("<fff", 1.0, 2.0, 3.0),
            ),
            struct_prop(
                "Tag",
                "GameplayTag",
                struct_body(name_prop("TagName", "ItemA")),
            ),
            struct_prop(
                "TintColor",
                "Color",
                struct.pack("<I", 0xFF112233),
            ),
            struct_prop(
                "Glow",
                "LinearColor",
                struct.pack("<ffff", 0.1, 0.2, 0.3, 1.0),
            ),
            struct_prop(
                "Spin",
                "Rotator",
                struct.pack("<fff", 10.0, 20.0, 30.0),
            ),
            struct_prop(
                "Rotation",
                "Quat",
                struct.pack("<ffff", 0.0, 0.0, 0.0, 1.0),
            ),
            prop(
                "Numbers",
                "ArrayProperty",
                struct.pack("<i", 3) + struct.pack("<iii", 1, 2, 3),
                type_specific=fname("IntProperty"),
            ),
            prop(
                "Names",
                "ArrayProperty",
                struct.pack("<i", 2) + fname("ItemA") + fname("ItemB"),
                type_specific=fname("NameProperty"),
            ),
            array_struct_prop(
                "Structs",
                "RecCue",
                [
                    struct_body(
                        prop("Count", "IntProperty", struct.pack("<i", 2)),
                        prop("Note", "StrProperty", fstring("cue")),
                    )
                ],
            ),
            prop(
                "Lookup",
                "MapProperty",
                b"\x00" * 8,
                type_specific=fname("NameProperty") + fname("StrProperty"),
            ),
        ]
        row1_props = [
            prop("Title", "StrProperty", fstring("Second")),
            text_table_prop("Caption", "ST_Test", "ST_Key"),
        ]
        row_entries = [
            (fname("Alpha"), alpha_props),
            (fname("Row", 2), row1_props),
        ]
        if duplicate_row:
            row_entries.append((fname("Alpha"), [bool_prop("Enabled", False)]))

    payload = (
        payload_prefix
        + struct.pack("<i", len(row_entries))
        + b"".join(
            row_name + b"".join(properties) + fname("None")
            for row_name, properties in row_entries
        )
    )
    uexp = payload + PACKAGE_TAG

    names_bytes = b"".join(
        fstring(value) + (struct.pack("<I", 0) if value else b"")
        for value in NAMES
    )
    data_table_import = (
        fname("/Script/CoreUObject")
        + fname("Class")
        + struct.pack("<i", 0)
        + fname("DataTable")
    )
    row_struct_import_bytes = (
        fname("/Script/CoreUObject")
        + fname("ScriptStruct")
        + struct.pack("<i", 0)
        + fname("RecTestRow")
    )
    imports_bytes = (
        row_struct_import_bytes + data_table_import
        if reverse_imports
        else data_table_import + row_struct_import_bytes
    )

    def build_header(name_offset, import_offset, export_offset, uasset_len, bulk_offset):
        chunks = [
            struct.pack("<I", UASSET_MAGIC),
            struct.pack("<i", -7),
            struct.pack("<i", 0),
            struct.pack("<i", 0),  # unversioned file version
            struct.pack("<i", 0),
            struct.pack("<i", 0),  # custom version count
            struct.pack("<i", uasset_len),  # package total header size
            fstring("None"),
            struct.pack("<I", EDITOR_ONLY),
            struct.pack("<i", len(NAMES)),
            struct.pack("<i", name_offset),
            struct.pack("<i", 0),
            struct.pack("<i", 0),
            struct.pack("<i", 1),
            struct.pack("<i", export_offset),
            struct.pack("<i", 2),
            struct.pack("<i", import_offset),
            struct.pack("<i", 0),
            struct.pack("<i", 0),
            struct.pack("<i", 0),
            struct.pack("<i", 0),
            struct.pack("<i", 0),
            b"\x00" * 16,
            struct.pack("<i", 1),
            struct.pack("<ii", 1, len(NAMES)),
            struct.pack("<HHHI", 4, 27, 2, 0),
            fstring(""),
            struct.pack("<HHHI", 4, 27, 2, 0),
            fstring(""),
            struct.pack("<I", 0),
            struct.pack("<i", 0),
            struct.pack("<I", 0),
            struct.pack("<i", 0),
            struct.pack("<i", 0),
            struct.pack("<q", bulk_offset),
            struct.pack("<i", 0),
            struct.pack("<i", 0),
            struct.pack("<i", 0),
            struct.pack("<i", 0),
        ]
        return b"".join(chunks)

    placeholder_header = build_header(0, 0, 0, 0, 0)
    header_len = len(placeholder_header)
    name_offset = header_len
    import_offset = name_offset + len(names_bytes)
    export_offset = import_offset + len(imports_bytes)
    data_table_class_index = -2 if reverse_imports else -1

    def export_entry(serial_offset):
        chunks = [
            struct.pack("<iiii", data_table_class_index, 0, -2, 0),
            fname("DT_Test"),
            struct.pack("<I", 0xB),
            struct.pack("<q", len(payload)),
            struct.pack("<q", serial_offset),
            struct.pack("<iii", 0, 0, 0),
            b"\x00" * 16,
            struct.pack("<I", 0),
            struct.pack("<ii", 0, 1),
            struct.pack("<iiiii", 0, 0, 0, 0, 0),
        ]
        return b"".join(chunks)

    export_placeholder = export_entry(0)
    uasset_len = export_offset + len(export_placeholder)
    bulk_offset = uasset_len + len(payload)
    header = build_header(name_offset, import_offset, export_offset, uasset_len, bulk_offset)
    assert len(header) == header_len
    export = export_entry(uasset_len)
    uasset = header + names_bytes + imports_bytes + export
    assert len(uasset) == uasset_len

    # Locate patchable fields for tests.
    export_payload_marker = struct.pack("<q", len(payload))
    size_field_rel = export.index(export_payload_marker)
    size_field_pos = export_offset + size_field_rel
    bulk_field_pos = header.find(struct.pack("<q", bulk_offset))
    num_rows_offset = len(payload_prefix)
    bundle = AssetBundle({"DT_Test.uasset": uasset, "DT_Test.uexp": uexp})
    return {
        "bundle": bundle,
        "uasset": uasset,
        "uexp": uexp,
        "size_field_pos": size_field_pos,
        "bulk_field_pos": bulk_field_pos,
        "num_rows_offset": num_rows_offset,
        "payload_size": len(payload),
    }


def build_permuted_fixture():
    """Build an equivalent package whose name table indices are reversed."""
    global NAMES
    original = NAMES
    try:
        NAMES = list(reversed(original))
        return build_fixture()
    finally:
        NAMES = original


class DataTableCodecTests(unittest.TestCase):
    def setUp(self):
        self.fixture = build_fixture()
        self.bundle = self.fixture["bundle"]

    def test_decode_fields_and_byte_exact_roundtrip(self):
        codec = DataTableCodec()
        self.assertEqual(codec.codec_id, "record.datatable")
        value = check_codec_roundtrip(codec, self.bundle)
        self.assertIsInstance(value, DataTable)
        self.assertEqual(value.row_struct, "RecTestRow")
        self.assertEqual([row.name for row in value.rows], ["Alpha", "Row_1"])
        alpha = value.row("Alpha")
        self.assertIsNotNone(alpha)
        self.assertEqual(alpha.get("Level").value, 5)
        self.assertAlmostEqual(alpha.get("Rate").value, 1.5)
        self.assertIs(alpha.get("Enabled").value, True)
        self.assertIs(alpha.get("Disabled").value, False)
        self.assertEqual(alpha.get("Tint").value, 7)
        self.assertEqual(alpha.get("Kind").value, "ERecTestEnum::A")
        self.assertEqual(alpha.get("Kind").enum_type, "ERecTestEnum")
        self.assertEqual(alpha.get("Label").value, "ItemA")
        self.assertEqual(alpha.get("Title").value, "Hello")
        self.assertEqual(
            alpha.get("Caption").value,
            DataTableText(
                "base",
                flags=0,
                namespace="DT_TestNamespace",
                key="TextKey",
                source_string="TextSource",
            ),
        )
        self.assertEqual(
            alpha.get("EmptyCaption").value,
            DataTableText(
                "none", flags=0, culture_invariant_string=""
            ),
        )
        self.assertEqual(
            alpha.get("Icon").value,
            DataTableSoftObject("/Game/Test/Asset.Asset", ""),
        )
        self.assertEqual(alpha.get("Ref").value, -2)
        self.assertEqual(
            alpha.get("RefStruct").value.get("NestedRef").value, -2
        )
        self.assertEqual(
            alpha.get("RefStructArray").value[0].get("NestedRef").value, -2
        )
        self.assertEqual(alpha.get("ObjectRefs").value, (-2,))
        self.assertEqual(
            alpha.get("RefMap").value, DataTableOpaque(b"\x00" * 8)
        )
        self.assertEqual(alpha.get("RefMap").key_type, "ObjectProperty")
        self.assertEqual(alpha.get("RefMap").value_type, "IntProperty")
        self.assertEqual(alpha.get("Vector").value, DataTableVector(1.0, 2.0, 3.0))
        tag = alpha.get("Tag").value
        self.assertIsInstance(tag, DataTableStruct)
        self.assertEqual(tag.struct_type, "GameplayTag")
        self.assertEqual(tag.get("TagName").value, "ItemA")
        self.assertEqual(alpha.get("TintColor").value, DataTableColor(0xFF112233))
        glow = alpha.get("Glow").value
        self.assertIsInstance(glow, DataTableLinearColor)
        for actual, expected in zip(
            (glow.r, glow.g, glow.b, glow.a), (0.1, 0.2, 0.3, 1.0)
        ):
            self.assertAlmostEqual(actual, expected, places=6)
        self.assertEqual(
            alpha.get("Spin").value, DataTableRotator(10.0, 20.0, 30.0)
        )
        self.assertEqual(
            alpha.get("Rotation").value, DataTableQuat(0.0, 0.0, 0.0, 1.0)
        )
        self.assertEqual(alpha.get("Numbers").value, (1, 2, 3))
        self.assertEqual(alpha.get("Names").value, ("ItemA", "ItemB"))
        structs = alpha.get("Structs").value
        self.assertEqual(len(structs), 1)
        self.assertEqual(structs[0].struct_type, "RecCue")
        self.assertEqual(structs[0].get("Count").value, 2)
        self.assertEqual(structs[0].get("Note").value, "cue")
        lookup = alpha.get("Lookup")
        self.assertEqual(lookup.value, DataTableOpaque(b"\x00" * 8))
        self.assertEqual(lookup.key_type, "NameProperty")
        self.assertEqual(lookup.value_type, "StrProperty")
        self.assertIsNone(alpha.get("Missing"))
        row1 = value.row("Row_1")
        self.assertIsNotNone(row1)
        self.assertEqual(row1.get("Title").value, "Second")
        self.assertEqual(
            row1.get("Caption").value,
            DataTableText("string_table", flags=0, table_id="ST_Test", key="ST_Key"),
        )

    def test_edit_values_updates_payload_and_package_offsets(self):
        codec = DataTableCodec()
        value = codec.decode(self.bundle)
        alpha = value.row("Alpha")
        edits = {
            "Level": 9,
            "Enabled": False,
            "Disabled": True,
            "Title": "Hello, changed world!",
            "Vector": DataTableVector(4.5, 5.5, 6.5),
            "TintColor": DataTableColor(0x80402010),
            "Glow": DataTableLinearColor(0.5, 0.25, 0.125, 1.0),
            "Spin": DataTableRotator(1.0, 2.0, 3.0),
            "Rotation": DataTableQuat(1.0, 0.0, 0.0, 0.0),
            "Caption": DataTableText(
                "base",
                namespace="DT_TestNamespace",
                key="TextKey",
                source_string="Changed source",
            ),
            "Numbers": (9, 8),
            "Lookup": DataTableOpaque(b"\x00" * 12),
            "Structs": (
                DataTableStruct(
                    "RecCue",
                    (
                        replace(alpha.get("Structs").value[0].get("Count"), value=7),
                        alpha.get("Structs").value[0].get("Note"),
                    ),
                ),
            ),
        }
        new_properties = tuple(
            replace(item, value=edits[item.name]) if item.name in edits else item
            for item in alpha.properties
        )
        edited_row = replace(alpha, properties=new_properties)
        edited_table = replace(
            value,
            rows=tuple(edited_row if row.name == "Alpha" else row for row in value.rows),
        )
        rebuilt = codec.encode(edited_table, self.bundle)
        self.assertEqual(set(rebuilt.files), set(self.bundle.files))
        new_uasset = rebuilt.files["DT_Test.uasset"]
        new_uexp = rebuilt.files["DT_Test.uexp"]
        delta = len(new_uexp) - len(self.fixture["uexp"])
        self.assertNotEqual(delta, 0)
        self.assertEqual(
            struct.unpack_from("<q", new_uasset, self.fixture["size_field_pos"])[0],
            self.fixture["payload_size"] + delta,
        )
        self.assertEqual(
            struct.unpack_from("<q", new_uasset, self.fixture["bulk_field_pos"])[0],
            len(self.fixture["uasset"]) + self.fixture["payload_size"] + delta,
        )
        diffs = [
            index
            for index, (old, new) in enumerate(zip(self.fixture["uasset"], new_uasset))
            if old != new
        ]
        expected_diffs = set(
            range(self.fixture["size_field_pos"], self.fixture["size_field_pos"] + 8)
        ) | set(
            range(self.fixture["bulk_field_pos"], self.fixture["bulk_field_pos"] + 8)
        )
        self.assertTrue(set(diffs).issubset(expected_diffs), diffs)
        self.assertEqual(len(new_uasset), len(self.fixture["uasset"]))

        decoded = codec.decode(rebuilt)
        edited_alpha = decoded.row("Alpha")
        self.assertEqual(edited_alpha.get("Level").value, 9)
        self.assertIs(edited_alpha.get("Enabled").value, False)
        self.assertIs(edited_alpha.get("Disabled").value, True)
        self.assertEqual(edited_alpha.get("Title").value, "Hello, changed world!")
        self.assertEqual(
            edited_alpha.get("Vector").value, DataTableVector(4.5, 5.5, 6.5)
        )
        self.assertEqual(
            edited_alpha.get("TintColor").value, DataTableColor(0x80402010)
        )
        self.assertEqual(
            edited_alpha.get("Glow").value,
            DataTableLinearColor(0.5, 0.25, 0.125, 1.0),
        )
        self.assertEqual(
            edited_alpha.get("Spin").value, DataTableRotator(1.0, 2.0, 3.0)
        )
        self.assertEqual(
            edited_alpha.get("Rotation").value, DataTableQuat(1.0, 0.0, 0.0, 0.0)
        )
        self.assertEqual(
            edited_alpha.get("Caption").value.source_string, "Changed source"
        )
        self.assertEqual(edited_alpha.get("Numbers").value, (9, 8))
        self.assertEqual(edited_alpha.get("Lookup").value, DataTableOpaque(b"\x00" * 12))
        self.assertEqual(edited_alpha.get("Structs").value[0].get("Count").value, 7)
        self.assertEqual(edited_alpha.get("Label").value, "ItemA")
        self.assertEqual(decoded.row("Row_1").get("Title").value, "Second")
        # Encoding the decoded result again is byte-exact.
        self.assertEqual(
            codec.encode(decoded, rebuilt).files["DT_Test.uexp"], new_uexp
        )

    def test_edit_array_struct_to_empty_and_back(self):
        codec = DataTableCodec()
        value = codec.decode(self.bundle)
        alpha = value.row("Alpha")
        original_items = alpha.get("Structs").value
        empty_alpha = replace(
            alpha,
            properties=tuple(
                replace(item, value=())
                if item.name == "Structs"
                else item
                for item in alpha.properties
            ),
        )
        emptied = codec.encode(
            replace(
                value,
                rows=tuple(
                    empty_alpha if row.name == "Alpha" else row for row in value.rows
                ),
            ),
            self.bundle,
        )
        decoded_empty = codec.decode(emptied)
        self.assertEqual(decoded_empty.row("Alpha").get("Structs").value, ())
        restored_alpha = replace(
            decoded_empty.row("Alpha"),
            properties=tuple(
                replace(item, value=original_items)
                if item.name == "Structs"
                else item
                for item in decoded_empty.row("Alpha").properties
            ),
        )
        restored = codec.encode(
            replace(
                decoded_empty,
                rows=tuple(
                    restored_alpha if row.name == "Alpha" else row
                    for row in decoded_empty.rows
                ),
            ),
            emptied,
        )
        decoded_restored = codec.decode(restored)
        self.assertEqual(
            decoded_restored.row("Alpha").get("Structs").value[0].get("Note").value,
            "cue",
        )

    def test_row_rename_reorder_remove_and_add(self):
        codec = DataTableCodec()
        value = codec.decode(self.bundle)
        alpha, row1 = value.rows
        renamed = replace(alpha, name="Row_2")
        reordered = replace(value, rows=(row1, renamed))
        rebuilt = codec.encode(reordered, self.bundle)
        decoded = codec.decode(rebuilt)
        self.assertEqual([row.name for row in decoded.rows], ["Row_1", "Row_2"])

        removed = replace(value, rows=(alpha,))
        decoded_removed = codec.decode(codec.encode(removed, self.bundle))
        self.assertEqual([row.name for row in decoded_removed.rows], ["Alpha"])

        added_row = DataTableRow(
            "Beta",
            (DataTableProperty("Title", "StrProperty", "Added"),),
        )
        with_added = replace(value, rows=(alpha, row1, added_row))
        decoded_added = codec.decode(codec.encode(with_added, self.bundle))
        self.assertEqual(decoded_added.row("Beta").get("Title").value, "Added")

        with self.assertRaises(DataTableError):
            codec.encode(
                replace(value, rows=(replace(alpha, name="NotInNameMap"),)),
                self.bundle,
            )
        with self.assertRaises(DataTableError):
            DataTable(value.row_struct, (alpha, alpha))

    def test_edit_text_and_non_ascii_string_values(self):
        codec = DataTableCodec()
        value = codec.decode(self.bundle)
        row1 = value.row("Row_1")
        row = replace(
            value.row("Alpha"),
            properties=tuple(
                replace(
                    item,
                    value=DataTableText(
                        "raw", text="caf\u00e9", flags=1
                    ),
                )
                if item.name == "Caption"
                else replace(item, value="caf\u00e9")
                if item.name == "Title"
                else item
                for item in value.row("Alpha").properties
            ),
        )
        edited = replace(value, rows=(row, replace(row1, name="Row_2")))
        rebuilt = codec.encode(edited, self.bundle)
        decoded = codec.decode(rebuilt)
        alpha = decoded.row("Alpha")
        self.assertEqual(alpha.get("Title").value, "caf\u00e9")
        self.assertEqual(
            alpha.get("Caption").value,
            DataTableText("raw", text="caf\u00e9", flags=1),
        )
        # Round-tripping the decoded bytes is stable.
        self.assertEqual(codec.encode(decoded, rebuilt), rebuilt)
        # Invalid text histories are rejected during encoding.
        bad = replace(
            alpha,
            properties=tuple(
                replace(item, value=DataTableText("unknown"))
                if item.name == "Caption"
                else item
                for item in alpha.properties
            ),
        )
        with self.assertRaises(DataTableError):
            codec.encode(
                replace(decoded, rows=(bad, decoded.rows[1])),
                rebuilt,
            )

    def test_text_none_preserves_empty_vs_none_when_flags_change(self):
        codec = DataTableCodec()
        value = codec.decode(self.bundle)
        alpha = value.row("Alpha")
        empty_prop = alpha.get("EmptyCaption")
        self.assertEqual(
            empty_prop.value,
            DataTableText("none", flags=0, culture_invariant_string=""),
        )
        flagged_prop = replace(
            empty_prop,
            value=DataTableText("none", flags=5, culture_invariant_string=""),
        )
        flagged_table = replace(
            value,
            rows=tuple(
                replace(
                    alpha,
                    properties=tuple(
                        flagged_prop if item.name == "EmptyCaption" else item
                        for item in alpha.properties
                    ),
                )
                if row.name == "Alpha"
                else row
                for row in value.rows
            ),
        )
        flagged_bundle = codec.encode(flagged_table, self.bundle)
        flagged = codec.decode(flagged_bundle)
        flagged_alpha = flagged.row("Alpha")
        self.assertEqual(
            flagged_alpha.get("EmptyCaption").value,
            DataTableText("none", flags=5, culture_invariant_string=""),
        )

        none_prop = replace(
            flagged_alpha.get("EmptyCaption"),
            value=DataTableText("none", flags=7, culture_invariant_string=None),
        )
        none_table = replace(
            flagged,
            rows=tuple(
                replace(
                    flagged_alpha,
                    properties=tuple(
                        none_prop if item.name == "EmptyCaption" else item
                        for item in flagged_alpha.properties
                    ),
                )
                if row.name == "Alpha"
                else row
                for row in flagged.rows
            ),
        )
        none_bundle = codec.encode(none_table, flagged_bundle)
        decoded = codec.decode(none_bundle)
        self.assertEqual(
            decoded.row("Alpha").get("EmptyCaption").value,
            DataTableText("none", flags=7, culture_invariant_string=None),
        )

    def test_copying_properties_rewires_fnames_for_destination_package(self):
        codec = DataTableCodec()
        source = codec.decode(self.bundle)
        destination_fixture = build_permuted_fixture()
        self.assertNotEqual(
            self.fixture["uasset"], destination_fixture["uasset"]
        )
        destination = codec.decode(destination_fixture["bundle"])
        source_alpha = source.row("Alpha")
        cross_package_unsafe = {
            "Lookup",
            "Ref",
            "RefStruct",
            "RefStructArray",
            "ObjectRefs",
            "RefMap",
        }
        copied_properties = tuple(
            replace(item, value="ItemB") if item.name == "Label" else item
            for item in source_alpha.properties
            if item.name not in cross_package_unsafe
        )
        copied_alpha = replace(source_alpha, properties=copied_properties)
        copied_table = replace(
            destination,
            rows=(copied_alpha, destination.rows[1]),
        )
        rebuilt = codec.encode(copied_table, destination_fixture["bundle"])
        decoded = codec.decode(rebuilt)
        self.assertEqual([row.name for row in decoded.rows], ["Alpha", "Row_1"])
        decoded_alpha = decoded.row("Alpha")
        for prop in source_alpha.properties:
            if prop.name in cross_package_unsafe:
                continue
            expected = "ItemB" if prop.name == "Label" else prop.value
            self.assertEqual(decoded_alpha.get(prop.name).value, expected)

        copied_row1 = source.row("Row_1")
        copied_table = replace(
            destination,
            rows=(destination.rows[0], copied_row1),
        )
        decoded_row1 = codec.decode(
            codec.encode(copied_table, destination_fixture["bundle"])
        ).row("Row_1")
        self.assertEqual(decoded_row1.get("Title").value, "Second")
        self.assertEqual(
            decoded_row1.get("Caption").value,
            DataTableText("string_table", flags=0, table_id="ST_Test", key="ST_Key"),
        )

        opaque_map = source_alpha.get("Lookup")
        dest_alpha = destination.row("Alpha")
        with_map = replace(
            dest_alpha,
            properties=tuple(
                opaque_map if item.name == "Lookup" else item
                for item in dest_alpha.properties
            ),
        )
        with self.assertRaises(DataTableError):
            codec.encode(
                replace(destination, rows=(with_map, destination.rows[1])),
                destination_fixture["bundle"],
            )

    def test_cross_package_copy_rejects_package_local_object_references(self):
        codec = DataTableCodec()
        source = codec.decode(self.bundle)
        destination_fixture = build_permuted_fixture()
        destination = codec.decode(destination_fixture["bundle"])
        source_alpha = source.row("Alpha")
        dest_alpha = destination.row("Alpha")
        for prop_name in (
            "Ref",
            "RefStruct",
            "RefStructArray",
            "ObjectRefs",
            "RefMap",
        ):
            with self.subTest(prop=prop_name):
                copied_prop = source_alpha.get(prop_name)
                self.assertIsNotNone(copied_prop)
                modified_dest = replace(
                    dest_alpha,
                    properties=tuple(
                        copied_prop if item.name == prop_name else item
                        for item in dest_alpha.properties
                    ),
                )
                with self.assertRaises(DataTableError):
                    codec.encode(
                        replace(
                            destination,
                            rows=(modified_dest, destination.rows[1]),
                        ),
                        destination_fixture["bundle"],
                    )

    def test_cached_wire_shortcut_validates_nested_object_provenance(self):
        codec = DataTableCodec()
        destination = codec.decode(self.bundle)
        source_fixture = build_fixture(reverse_imports=True)
        self.assertNotEqual(self.fixture["uasset"], source_fixture["uasset"])
        source = codec.decode(source_fixture["bundle"])
        destination_alpha = destination.row("Alpha")
        source_alpha = source.row("Alpha")
        source_nested = (
            source_alpha.get("RefStruct").value.get("NestedRef")
        )
        self.assertEqual(source_nested.value, -2)

        # Same numerical object index (-2) in both packages, but the reversed
        # import ordering means it points at different import objects.
        mixed_struct = replace(
            destination_alpha.get("RefStruct"),
            value=DataTableStruct("GameplayTag", (source_nested,)),
        )
        mixed_array = replace(
            destination_alpha.get("RefStructArray"),
            value=(
                DataTableStruct("GameplayTag", (source_nested,)),
            ),
        )
        for prop_name, replacement in (
            ("RefStruct", mixed_struct),
            ("RefStructArray", mixed_array),
        ):
            with self.subTest(prop=prop_name):
                mixed_alpha = replace(
                    destination_alpha,
                    properties=tuple(
                        replacement if item.name == prop_name else item
                        for item in destination_alpha.properties
                    ),
                )
                with self.assertRaises(DataTableError):
                    codec.encode(
                        replace(
                            destination,
                            rows=(mixed_alpha, destination.rows[1]),
                        ),
                        self.bundle,
                    )

    def test_new_property_without_wire_metadata(self):
        codec = DataTableCodec()
        value = codec.decode(self.bundle)
        alpha = value.row("Alpha")
        added = replace(
            alpha,
            properties=alpha.properties
            + (
                DataTableProperty("Note", "StrProperty", "new note"),
                DataTableProperty("Count", "IntProperty", 42),
            ),
        )
        rebuilt = codec.encode(
            replace(
                value,
                rows=tuple(added if row.name == "Alpha" else row for row in value.rows),
            ),
            self.bundle,
        )
        decoded = codec.decode(rebuilt).row("Alpha")
        self.assertEqual(decoded.get("Note").value, "new note")
        self.assertEqual(decoded.get("Count").value, 42)

        with self.assertRaises(DataTableError):
            codec.encode(
                replace(
                    value,
                    rows=(
                        replace(
                            alpha,
                            properties=alpha.properties
                            + (DataTableProperty("Level", "IntProperty", "bad"),),
                        ),
                    ),
                ),
                self.bundle,
            )
        with self.assertRaises(DataTableError):
            codec.encode(
                replace(
                    value,
                    rows=(replace(alpha, properties=(replace(alpha.get("Level"), name="Renamed"),)),),
                ),
                self.bundle,
            )

    def test_native_struct_values_and_structural_helpers(self):
        self.assertEqual(DataTableVector(1, 2, 3), DataTableVector(1.0, 2.0, 3.0))
        self.assertEqual(DataTableQuat(0, 0, 0, 1).w, 1)
        self.assertEqual(DataTableRotator(0, 0, 0).roll, 0)
        struct = DataTableStruct("RecTestRow", (DataTableProperty("Int", "IntProperty", 1),))
        self.assertEqual(struct.get("Int").value, 1)
        self.assertIsNone(struct.get("Missing"))
        row = DataTableRow("Alpha", struct.properties)
        self.assertEqual(row.get("Int").value, 1)
        table = DataTable("RecTestRow", (row,))
        self.assertIs(table.row("Alpha"), row)
        self.assertIsNone(table.row("Missing"))

    def test_malformed_packages_and_bundles_raise_datatable_error(self):
        codec = DataTableCodec()
        uasset = self.fixture["uasset"]
        uexp = self.fixture["uexp"]

        def bundle(ua=uasset, ue=uexp):
            return AssetBundle({"DT_Test.uasset": ua, "DT_Test.uexp": ue})

        # Bundle shape errors.
        for bad_bundle in (
            AssetBundle({"DT_Test.uasset": uasset}),
            AssetBundle({"DT_Test.uasset": uasset, "Other.uexp": uexp}),
            AssetBundle({"DT_Test.uasset": uasset, "DT_Test.uexp": uexp, "DT_Test.ubulk": b"x"}),
        ):
            with self.subTest(bundle=sorted(bad_bundle.files)):
                with self.assertRaises(DataTableError):
                    codec.decode(bad_bundle)
        with self.assertRaises(DataTableError):
            codec.decode("not a bundle")  # type: ignore[arg-type]

        bad_magic = bytearray(uasset)
        bad_magic[0:4] = b"BAD!"
        bad_version = bytearray(uasset)
        struct.pack_into("<i", bad_version, 12, 500)
        bad_section = bytearray(uasset)
        struct.pack_into("<i", bad_section, 24, 10_000_000)
        bad_rows = bytearray(uexp)
        struct.pack_into("<i", bad_rows, self.fixture["num_rows_offset"], -1)
        bad_uasset_size = bytearray(uasset)
        struct.pack_into("<q", bad_uasset_size, self.fixture["size_field_pos"], 10_000_000)
        cases = [
            ("bad magic", bundle(ua=bytes(bad_magic))),
            ("unsupported version", bundle(ua=bytes(bad_version))),
            ("invalid header size", bundle(ua=bytes(bad_section))),
            ("truncated export", bundle(ua=bytes(bad_uasset_size))),
            ("negative row count", bundle(ue=bytes(bad_rows))),
            ("missing package tag", bundle(ue=uexp[:-4])),
            ("extra trailing bytes", bundle(ue=uexp + b"x")),
            ("mismatched stem", AssetBundle({"A.uasset": uasset, "B.uexp": uexp})),
        ]
        for label, item in cases:
            with self.subTest(case=label):
                with self.assertRaises(DataTableError):
                    codec.decode(item)

        # Duplicate rows in the wire payload.
        duplicate = build_fixture(duplicate_row=True)
        with self.assertRaises(DataTableError):
            codec.decode(duplicate["bundle"])

        # Unsupported property type, oversized property body, and bad FName.
        bad_property_bytes = (
            fname("Level")
            + fname("Property")
            + struct.pack("<ii", 0, 0)
            + b"\x00"
        )
        unsupported = build_fixture(
            raw_rows=[(fname("Alpha"), [bad_property_bytes])]
        )
        with self.assertRaises(DataTableError):
            codec.decode(unsupported["bundle"])
        oversized_property = (
            fname("Level")
            + fname("IntProperty")
            + struct.pack("<ii", 999, 0)
            + b"\x00"
            + struct.pack("<i", 1)
        )
        oversized = build_fixture(
            raw_rows=[(fname("Alpha"), [oversized_property])]
        )
        with self.assertRaises(DataTableError):
            codec.decode(oversized["bundle"])
        bad_fname = build_fixture(raw_rows=[(fname(9999), [])])
        with self.assertRaises(DataTableError):
            codec.decode(bad_fname["bundle"])

        # UE4.27 versioned packages use the same tagged-property layout.
        versioned = bytearray(uasset)
        struct.pack_into("<i", versioned, 12, 522)
        decoded = codec.decode(bundle(ua=bytes(versioned)))
        self.assertEqual(decoded.row("Alpha").get("Level").value, 5)

    def test_encode_rejects_invalid_values_and_original(self):
        codec = DataTableCodec()
        value = codec.decode(self.bundle)
        alpha = value.row("Alpha")
        bad_table = replace(
            value,
            rows=(
                replace(
                    alpha,
                    properties=tuple(
                        replace(item, value="wrong")
                        if item.name == "Level"
                        else item
                        for item in alpha.properties
                    ),
                ),
                value.rows[1],
            ),
        )
        with self.assertRaises(DataTableError):
            codec.encode(bad_table, self.bundle)
        with self.assertRaises(DataTableError):
            codec.encode("not a table", self.bundle)  # type: ignore[arg-type]
        with self.assertRaises(DataTableError):
            codec.encode(replace(value, row_struct="OtherRow"), self.bundle)
        map_bad = replace(
            alpha,
            properties=tuple(
                replace(item, value="not opaque")
                if item.name == "Lookup"
                else item
                for item in alpha.properties
            ),
        )
        with self.assertRaises(DataTableError):
            codec.encode(
                replace(value, rows=(map_bad, value.rows[1])),
                self.bundle,
            )


if __name__ == "__main__":
    unittest.main()
