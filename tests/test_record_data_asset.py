from dataclasses import replace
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
    build_mod,
    check_codec_roundtrip,
    preflight_mod,
)
from moonanchor.adapters.record import (
    DataAsset,
    DataAssetCodec,
    DataAssetError,
    DataAssetSetPropertyHandler,
    DataTableCodec,
    DataTableError,
    DataTableOperationError,
    DataTableSoftObject,
    DataTableText,
    DataTableVector,
    record_registry,
)
from tests.test_pipeline import write_mod
from tests.test_record_datatable import build_fixture

UASSET_MAGIC = 0x9E2A83C1
PACKAGE_TAG = bytes.fromhex("c1832a9e")
EDITOR_ONLY = 0x80000000
TARGET = "Record/Content/Record/Data/Item/DA_ITEM_CON_0001.uasset"
OP = "dataasset.set_property"

NAMES = [
    "/Game/Record/Data/Item/DA_ITEM_CON_0001",
    "/Script/CoreUObject",
    "/Script/Record",
    "Class",
    "RecConsumableItemDataAsset",
    "ScriptStruct",
    "RecInFieldItemEffect",
    "UseLocations",
    "InFieldUse",
    "InFieldEffects",
    "ActionType",
    "TargetIdentity",
    "NumericValues",
    "StringValues",
    "BoolValues",
    "TeleportDestination",
    "DestinationLevel",
    "PlayerStartTag",
    "ParticleEffectData",
    "ParticleSystem",
    "AttachBoneName",
    "ScalarInt",
    "Rate",
    "Enabled",
    "Disabled",
    "Title",
    "Label",
    "Tint",
    "Kind",
    "Caption",
    "NativeOffset",
    "Numbers",
    "Names",
    "Ref",
    "Icon",
    "Lookup",
    "Nested",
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
    "ObjectProperty",
    "None",
    "RecInFieldItemUseData",
    "RecTeleportDestination",
    "RecParticleEffectData",
    "Vector",
    "ERecInFieldItemActionType",
    "ERecInFieldItemTargetIdentity",
    "ERecTestEnum",
    "ERecInFieldItemActionType::IncreaseHPByPercentage",
    "ERecInFieldItemActionType::RestoreHPByPercentage",
    "ERecInFieldItemTargetIdentity::None",
    "ERecInFieldItemTargetIdentity::Self",
    "ERecItemUseLocation::Any",
    "ERecTestEnum::A",
    "ERecTestEnum::B",
    "ItemA",
    "ItemB",
    "/Game/Test/Asset.Asset",
    "DA_ITEM_CON_0001",
]


def fstring(value):
    if all(ord(char) < 128 for char in value):
        data = value.encode("ascii") + b"\x00"
        return struct.pack("<i", len(data)) + data
    data = value.encode("utf-16-le") + b"\x00\x00"
    return struct.pack("<i", -(len(data) // 2)) + data


def fstring_utf16(value):
    data = value.encode("utf-16-le") + b"\x00\x00"
    return struct.pack("<i", -(len(data) // 2)) + data


def fname(value, number=0):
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
    return prop(
        name,
        "BoolProperty",
        b"",
        type_specific=bytes([1 if value else 0]),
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


def struct_prop(name, struct_type, body):
    return prop(
        name,
        "StructProperty",
        body,
        type_specific=fname(struct_type) + b"\x00" * 16,
    )


def struct_body(*properties):
    return b"".join(properties) + fname("None")


def array_prop(name, inner_type, body):
    return prop(
        name,
        "ArrayProperty",
        body,
        type_specific=fname(inner_type),
    )


def array_struct_prop(name, struct_type, element_bodies):
    elements = b"".join(element_bodies)
    count = len(element_bodies)
    body = struct.pack("<i", count)
    if count:
        body += (
            fname(name)
            + fname("StructProperty")
            + struct.pack("<q", len(elements))
            + fname(struct_type)
            + b"\x00" * 16
            + b"\x00"
            + elements
        )
    return array_prop(name, "StructProperty", body)


def text_base_prop(name, namespace, key, source, flags=0):
    body = (
        struct.pack("<IB", flags, 0)
        + fstring(namespace)
        + fstring(key)
        + fstring(source)
    )
    return prop(name, "TextProperty", body)


def default_properties():
    effect = struct_body(
        enum_prop(
            "ActionType",
            "ERecInFieldItemActionType",
            "ERecInFieldItemActionType::IncreaseHPByPercentage",
        ),
        enum_prop(
            "TargetIdentity",
            "ERecInFieldItemTargetIdentity",
            "ERecInFieldItemTargetIdentity::None",
        ),
        array_prop(
            "NumericValues",
            "FloatProperty",
            struct.pack("<i", 1) + struct.pack("<f", 25.0),
        ),
        array_prop("StringValues", "StrProperty", struct.pack("<i", 0)),
        array_prop("BoolValues", "BoolProperty", struct.pack("<i", 0)),
        struct_prop(
            "TeleportDestination",
            "RecTeleportDestination",
            struct_body(
                name_prop("DestinationLevel", "ItemA"),
                name_prop("PlayerStartTag", "ItemB"),
            ),
        ),
        struct_prop(
            "ParticleEffectData",
            "RecParticleEffectData",
            struct_body(
                prop(
                    "ParticleSystem",
                    "SoftObjectProperty",
                    fname("/Game/Test/Asset.Asset") + fstring(""),
                ),
                name_prop("AttachBoneName", "ItemA"),
            ),
        ),
    )
    return [
        array_prop(
            "UseLocations",
            "EnumProperty",
            struct.pack("<i", 1) + fname("ERecItemUseLocation::Any"),
        ),
        struct_prop(
            "InFieldUse",
            "RecInFieldItemUseData",
            struct_body(
                array_struct_prop(
                    "InFieldEffects",
                    "RecInFieldItemEffect",
                    [effect],
                )
            ),
        ),
        prop("ScalarInt", "IntProperty", struct.pack("<i", 5)),
        prop("Rate", "FloatProperty", struct.pack("<f", 1.5)),
        bool_prop("Enabled", True),
        bool_prop("Disabled", False),
        prop("Title", "StrProperty", fstring("Hello")),
        name_prop("Label", "ItemA"),
        byte_prop("Tint", 7),
        enum_prop("Kind", "ERecTestEnum", "ERecTestEnum::A"),
        text_base_prop(
            "Caption", "DT_TestNamespace", "TextKey", "TextSource"
        ),
        struct_prop(
            "NativeOffset", "Vector", struct.pack("<fff", 1.0, 2.0, 3.0)
        ),
        array_prop(
            "Numbers",
            "IntProperty",
            struct.pack("<i", 3) + struct.pack("<iii", 1, 2, 3),
        ),
        array_prop(
            "Names",
            "NameProperty",
            struct.pack("<i", 2) + fname("ItemA") + fname("ItemB"),
        ),
        prop("Ref", "ObjectProperty", struct.pack("<i", -2)),
        prop(
            "Icon",
            "SoftObjectProperty",
            fname("/Game/Test/Asset.Asset") + fstring(""),
        ),
        prop(
            "Lookup",
            "MapProperty",
            b"\x00" * 8,
            type_specific=fname("NameProperty") + fname("StrProperty"),
        ),
        array_prop("Nested", "ArrayProperty", struct.pack("<i", 0)),
    ]


def build_asset_fixture(
    properties=None,
    *,
    payload_extra=b"",
    object_guid=None,
):
    if properties is None:
        properties = default_properties()
    guid_tail = struct.pack("<i", 0)
    if object_guid is not None:
        assert len(object_guid) == 16
        guid_tail = struct.pack("<i", 1) + bytes(object_guid)
    payload = (
        b"".join(properties)
        + fname("None")
        + guid_tail
        + payload_extra
    )
    uexp = payload + PACKAGE_TAG
    names_bytes = b"".join(
        fstring(value) + (struct.pack("<I", 0) if value else b"")
        for value in NAMES
    )
    imports_bytes = (
        fname("/Script/CoreUObject")
        + fname("Class")
        + struct.pack("<i", 0)
        + fname("RecConsumableItemDataAsset")
        + fname("/Script/CoreUObject")
        + fname("ScriptStruct")
        + struct.pack("<i", 0)
        + fname("RecInFieldItemEffect")
    )

    def build_header(
        name_offset, import_offset, export_offset, uasset_len, bulk_offset
    ):
        chunks = [
            struct.pack("<I", UASSET_MAGIC),
            struct.pack("<i", -7),
            struct.pack("<i", 0),
            struct.pack("<i", 0),
            struct.pack("<i", 0),
            struct.pack("<i", 0),
            struct.pack("<i", uasset_len),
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

    def export_entry(serial_offset):
        chunks = [
            struct.pack("<iiii", -1, 0, -2, 0),
            fname("DA_ITEM_CON_0001"),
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
    header = build_header(
        name_offset, import_offset, export_offset, uasset_len, bulk_offset
    )
    assert len(header) == header_len
    export = export_entry(uasset_len)
    uasset = header + names_bytes + imports_bytes + export
    assert len(uasset) == uasset_len
    export_payload_marker = struct.pack("<q", len(payload))
    size_field_rel = export.index(export_payload_marker)
    size_field_pos = export_offset + size_field_rel
    bulk_field_pos = header.find(struct.pack("<q", bulk_offset))
    bundle = AssetBundle({
        "DA_ITEM_CON_0001.uasset": uasset,
        "DA_ITEM_CON_0001.uexp": uexp,
    })
    return {
        "bundle": bundle,
        "uasset": uasset,
        "uexp": uexp,
        "size_field_pos": size_field_pos,
        "bulk_field_pos": bulk_field_pos,
    }


def top(asset, name):
    item = asset.get(name)
    assert item is not None, name
    return item.value


def struct_field(struct, name):
    item = struct.get(name)
    assert item is not None, name
    return item.value


def first_effect(asset):
    in_field_use = top(asset, "InFieldUse")
    effects = struct_field(in_field_use, "InFieldEffects")
    return effects[0]


def operation(params, *, op=OP, target=TARGET):
    return ModOperation(op, target, params)


class PluginDataAssetSetHandler:
    op = "plugin.dataasset_set"
    codec_id = "record.dataasset"
    api_version = API_VERSION

    def __init__(self):
        self._inner = DataAssetSetPropertyHandler()

    def _translated(self, operation):
        if operation.op != self.op:
            raise DataTableOperationError("plugin operation mismatch")
        return ModOperation(
            "dataasset.set_property", operation.target, operation.params
        )

    def validate(self, operation):
        self._inner.validate(self._translated(operation))

    def apply(self, value, operation):
        return self._inner.apply(value, self._translated(operation))


class HookedPluginDataAssetSetHandler(PluginDataAssetSetHandler):
    op = "plugin.hooked_dataasset_set"

    def conflicts_with(self, operation, other_operation):
        if (
            operation.op != self.op
            or other_operation.op != self.op
        ):
            raise ValueError("plugin hook only understands its own operations")
        return False


class DataAssetCodecTests(unittest.TestCase):
    def setUp(self):
        self.fixture = build_asset_fixture()
        self.bundle = self.fixture["bundle"]
        self.codec = DataAssetCodec()

    def test_decodes_and_exactly_roundtrips_data_asset(self):
        asset = check_codec_roundtrip(self.codec, self.bundle)
        self.assertIsInstance(asset, DataAsset)
        self.assertEqual(asset.class_name, "RecConsumableItemDataAsset")
        self.assertEqual(asset.name, "DA_ITEM_CON_0001")
        self.assertEqual(asset.get("ScalarInt").value, 5)
        effect = first_effect(asset)
        self.assertEqual(
            struct_field(effect, "NumericValues"),
            (25.0,),
        )
        rebuilt = self.codec.encode(asset, self.bundle)
        self.assertEqual(dict(rebuilt.files), dict(self.bundle.files))

    def test_preserves_optional_object_guid_tail(self):
        guid = bytes(range(1, 17))
        fixture = build_asset_fixture(object_guid=guid)
        bundle = fixture["bundle"]
        self.assertIn(guid, bundle.files["DA_ITEM_CON_0001.uexp"])
        asset = check_codec_roundtrip(self.codec, bundle)
        self.assertEqual(asset.get("ScalarInt").value, 5)
        updated = DataAssetSetPropertyHandler().apply(
            asset,
            operation({"path": "ScalarInt", "value": 6}),
        )
        rebuilt = self.codec.encode(updated, bundle)
        self.assertTrue(
            rebuilt.files["DA_ITEM_CON_0001.uexp"].endswith(
                guid + PACKAGE_TAG
            )
        )
        self.assertEqual(
            self.codec.decode(rebuilt).get("ScalarInt").value, 6
        )

    def test_rejects_datatable_packages_and_other_codec_rejects_data_asset(self):
        datatable_bundle = build_fixture()["bundle"]
        with self.assertRaises(DataAssetError):
            self.codec.decode(datatable_bundle)
        with self.assertRaises(DataTableError):
            DataTableCodec().decode(self.bundle)

    def test_rejects_trailing_export_bytes_and_identity_changes(self):
        fixture = build_asset_fixture(payload_extra=b"\x00")
        with self.assertRaises(DataAssetError):
            self.codec.decode(fixture["bundle"])
        asset = self.codec.decode(self.bundle)
        with self.assertRaises(DataAssetError):
            self.codec.encode(replace(asset, class_name="Other"), self.bundle)
        with self.assertRaises(DataAssetError):
            self.codec.encode(replace(asset, name="Other"), self.bundle)
        with self.assertRaises(DataAssetError):
            self.codec.encode("not an asset", self.bundle)


class DataAssetSetPropertyHandlerTests(unittest.TestCase):
    def setUp(self):
        self.fixture = build_asset_fixture()
        self.bundle = self.fixture["bundle"]
        self.codec = DataAssetCodec()
        self.asset = self.codec.decode(self.bundle)
        self.handler = DataAssetSetPropertyHandler()

    def apply_and_roundtrip(self, params, *, asset=None, bundle=None):
        op = operation(params)
        self.handler.validate(op)
        source_asset = self.asset if asset is None else asset
        source_bundle = self.bundle if bundle is None else bundle
        updated = self.handler.apply(source_asset, op)
        rebuilt = self.codec.encode(updated, source_bundle)
        return updated, self.codec.decode(rebuilt), rebuilt

    def test_acceptance_example_edits_nested_array_element(self):
        path = "InFieldUse.InFieldEffects[0].NumericValues[0]"
        updated, decoded, rebuilt = self.apply_and_roundtrip(
            {"path": path, "value": 50.0}
        )
        old_effect = first_effect(self.asset)
        new_effect = first_effect(decoded)
        self.assertEqual(struct_field(old_effect, "NumericValues"), (25.0,))
        self.assertEqual(struct_field(new_effect, "NumericValues"), (50.0,))
        self.assertEqual(
            self.handler.describe_change(
                operation({"path": path, "value": 50.0}),
                self.asset,
                updated,
            ),
            "property path "
            "'InFieldUse.InFieldEffects[0].NumericValues[0]' "
            "array_index 0: 25.0 -> 50.0",
        )
        # Same-size float edit changes only the targeted four bytes of .uexp.
        old_uexp = self.bundle.files["DA_ITEM_CON_0001.uexp"]
        new_uexp = rebuilt.files["DA_ITEM_CON_0001.uexp"]
        old_float = struct.pack("<f", 25.0)
        self.assertEqual(old_uexp.count(old_float), 1)
        self.assertEqual(
            new_uexp, old_uexp.replace(old_float, struct.pack("<f", 50.0), 1)
        )
        self.assertEqual(
            rebuilt.files["DA_ITEM_CON_0001.uasset"],
            self.bundle.files["DA_ITEM_CON_0001.uasset"],
        )

    def test_size_changing_edit_updates_export_size_and_bulk_offset(self):
        updated, decoded, rebuilt = self.apply_and_roundtrip(
            {"path": "Title", "value": "A much longer replacement string"}
        )
        self.assertEqual(top(self.asset, "Title"), "Hello")
        self.assertEqual(
            top(decoded, "Title"), "A much longer replacement string"
        )
        self.assertEqual(top(updated, "Title"), "A much longer replacement string")
        new_size = struct.unpack_from(
            "<q", rebuilt.files["DA_ITEM_CON_0001.uasset"],
            self.fixture["size_field_pos"],
        )[0]
        new_bulk = struct.unpack_from(
            "<q", rebuilt.files["DA_ITEM_CON_0001.uasset"],
            self.fixture["bulk_field_pos"],
        )[0]
        self.assertEqual(
            new_size,
            len(rebuilt.files["DA_ITEM_CON_0001.uexp"]) - len(PACKAGE_TAG),
        )
        self.assertEqual(
            new_bulk,
            len(rebuilt.files["DA_ITEM_CON_0001.uasset"]) + new_size,
        )

    def test_root_array_index_selects_property_instance(self):
        properties = [
            prop("ScalarInt", "IntProperty", struct.pack("<i", 5)),
            prop(
                "ScalarInt",
                "IntProperty",
                struct.pack("<i", 6),
                array_index=1,
            ),
        ]
        fixture = build_asset_fixture(properties)
        bundle = fixture["bundle"]
        asset = self.codec.decode(bundle)
        op0 = operation(
            {"path": "ScalarInt", "value": 7, "array_index": 0}
        )
        op1 = operation(
            {"path": "ScalarInt", "value": 8, "array_index": 1}
        )
        self.assertNotEqual(
            self.handler.conflict_key(op0),
            self.handler.conflict_key(op1),
        )
        self.handler.validate(op1)
        updated = self.handler.apply(asset, op1)
        decoded = self.codec.decode(self.codec.encode(updated, bundle))
        self.assertEqual(decoded.get("ScalarInt", 0).value, 5)
        self.assertEqual(decoded.get("ScalarInt", 1).value, 8)

    def test_edits_supported_property_kinds_and_nested_fields(self):
        cases = [
            (
                {"path": "ScalarInt", "value": 9},
                lambda d: self.assertEqual(top(d, "ScalarInt"), 9),
            ),
            (
                {"path": "Rate", "value": 2.5},
                lambda d: self.assertEqual(top(d, "Rate"), 2.5),
            ),
            (
                {"path": "Enabled", "value": False},
                lambda d: self.assertEqual(top(d, "Enabled"), False),
            ),
            (
                {"path": "Title", "value": "Updated title long"},
                lambda d: self.assertEqual(
                    top(d, "Title"), "Updated title long"
                ),
            ),
            (
                {"path": "Label", "value": "ItemB"},
                lambda d: self.assertEqual(top(d, "Label"), "ItemB"),
            ),
            (
                {"path": "Tint", "value": 255},
                lambda d: self.assertEqual(top(d, "Tint"), 255),
            ),
            (
                {"path": "Kind", "value": "ERecTestEnum::B"},
                lambda d: self.assertEqual(top(d, "Kind"), "ERecTestEnum::B"),
            ),
            (
                {"path": "Numbers[2]", "value": 42},
                lambda d: self.assertEqual(
                    top(d, "Numbers"), (1, 2, 42)
                ),
            ),
            (
                {"path": "Names[1]", "value": "ItemA"},
                lambda d: self.assertEqual(
                    top(d, "Names"), ("ItemA", "ItemA")
                ),
            ),
            (
                {"path": "NativeOffset", "value": {"x": 4.5, "y": 5.5, "z": 6.5}},
                lambda d: self.assertEqual(
                    top(d, "NativeOffset"),
                    DataTableVector(4.5, 5.5, 6.5),
                ),
            ),
            (
                {
                    "path": "Caption",
                    "value": {
                        "history": "base",
                        "namespace": "DT_TestNamespace",
                        "key": "TextKey",
                        "source_string": "New source",
                    },
                },
                lambda d: self.assertEqual(
                    top(d, "Caption"),
                    DataTableText(
                        "base",
                        flags=0,
                        namespace="DT_TestNamespace",
                        key="TextKey",
                        source_string="New source",
                    ),
                ),
            ),
            (
                {
                    "path": "InFieldUse.InFieldEffects[0].TeleportDestination.PlayerStartTag",
                    "value": "ItemA",
                },
                lambda d: self.assertEqual(
                    struct_field(
                        struct_field(
                            first_effect(d), "TeleportDestination"
                        ),
                        "PlayerStartTag",
                    ),
                    "ItemA",
                ),
            ),
            (
                {
                    "path": "InFieldUse.InFieldEffects[0].NumericValues",
                    "value": [50.0, 75.0],
                },
                lambda d: self.assertEqual(
                    struct_field(first_effect(d), "NumericValues"),
                    (50.0, 75.0),
                ),
            ),
            (
                {
                    "path": "UseLocations",
                    "value": ["ERecItemUseLocation::Any"],
                },
                lambda d: self.assertEqual(
                    top(d, "UseLocations"),
                    ("ERecItemUseLocation::Any",),
                ),
            ),
            (
                {"path": "Ref", "value": -1},
                lambda d: self.assertEqual(top(d, "Ref"), -1),
            ),
            (
                {
                    "path": "Icon",
                    "value": {
                        "asset_path": "/Game/Test/Asset.Asset",
                        "sub_path": "Sub",
                    },
                },
                lambda d: self.assertEqual(
                    top(d, "Icon"),
                    DataTableSoftObject("/Game/Test/Asset.Asset", "Sub"),
                ),
            ),
            (
                {"path": "InFieldUse.InFieldEffects[0].StringValues", "value": ["x"]},
                lambda d: self.assertEqual(
                    struct_field(first_effect(d), "StringValues"), ("x",)
                ),
            ),
        ]
        for params, check in cases:
            with self.subTest(path=params["path"]):
                _, decoded, _ = self.apply_and_roundtrip(params)
                check(decoded)

    def test_untouched_array_elements_preserve_original_wire_bytes(self):
        kept = fstring_utf16("KeepMe")
        edited = fstring("EditMe")
        properties = [
            array_prop(
                "StringValues",
                "StrProperty",
                struct.pack("<i", 2) + kept + edited,
            )
        ]
        fixture = build_asset_fixture(properties)
        bundle = fixture["bundle"]
        asset = self.codec.decode(bundle)
        updated = self.handler.apply(
            asset,
            operation({"path": "StringValues[1]", "value": "Changed"}),
        )
        rebuilt = self.codec.encode(updated, bundle)
        new_uexp = rebuilt.files["DA_ITEM_CON_0001.uexp"]
        self.assertIn(kept, new_uexp)
        self.assertNotIn(fstring("KeepMe"), new_uexp)
        decoded = self.codec.decode(rebuilt)
        self.assertEqual(top(decoded, "StringValues"), ("KeepMe", "Changed"))

    def test_whole_struct_edits_accept_object_and_soft_object_fields(self):
        properties = [
            struct_prop(
                "InFieldUse",
                "RecInFieldItemUseData",
                struct_body(
                    prop("Ref", "ObjectProperty", struct.pack("<i", -1)),
                    prop(
                        "Icon",
                        "SoftObjectProperty",
                        fname("/Game/Test/Asset.Asset") + fstring(""),
                    ),
                ),
            )
        ]
        fixture = build_asset_fixture(properties)
        bundle = fixture["bundle"]
        asset = self.codec.decode(bundle)
        updated = self.handler.apply(
            asset,
            operation(
                {
                    "path": "InFieldUse",
                    "value": {
                        "Ref": -2,
                        "Icon": {
                            "asset_path": "/Game/Test/Asset.Asset",
                            "sub_path": "Sub",
                        },
                    },
                }
            ),
        )
        rebuilt = self.codec.encode(updated, bundle)
        decoded = self.codec.decode(rebuilt)
        holder = top(decoded, "InFieldUse")
        self.assertEqual(struct_field(holder, "Ref"), -2)
        self.assertEqual(
            struct_field(holder, "Icon"),
            DataTableSoftObject("/Game/Test/Asset.Asset", "Sub"),
        )

    def test_whole_struct_array_edits_accept_object_and_soft_object_fields(self):
        element = struct_body(
            prop("Ref", "ObjectProperty", struct.pack("<i", -1)),
            prop(
                "Icon",
                "SoftObjectProperty",
                fname("/Game/Test/Asset.Asset") + fstring(""),
            ),
        )
        properties = [
            array_struct_prop(
                "InFieldEffects", "RecInFieldItemEffect", [element]
            )
        ]
        fixture = build_asset_fixture(properties)
        bundle = fixture["bundle"]
        asset = self.codec.decode(bundle)
        updated = self.handler.apply(
            asset,
            operation(
                {
                    "path": "InFieldEffects",
                    "value": [
                        {
                            "Ref": 1,
                            "Icon": {
                                "asset_path": "/Game/Test/Asset.Asset",
                                "sub_path": "Nested",
                            },
                        }
                    ],
                }
            ),
        )
        rebuilt = self.codec.encode(updated, bundle)
        decoded = self.codec.decode(rebuilt)
        effect = top(decoded, "InFieldEffects")[0]
        self.assertEqual(struct_field(effect, "Ref"), 1)
        self.assertEqual(
            struct_field(effect, "Icon"),
            DataTableSoftObject("/Game/Test/Asset.Asset", "Nested"),
        )

    def test_conflicts_with_detects_overlapping_paths_only(self):
        parent = operation({"path": "InFieldUse.InFieldEffects[0].NumericValues", "value": [50.0]})
        child = operation({"path": "InFieldUse.InFieldEffects[0].NumericValues[0]", "value": 50.0})
        sibling = operation({"path": "InFieldUse.InFieldEffects[0].ActionType", "value": "ERecInFieldItemActionType::RestoreHPByPercentage"})
        other_index = operation({"path": "InFieldUse.InFieldEffects[1]", "value": {}})
        root_other_index = operation({"path": "Numbers", "value": [1, 2, 3], "array_index": 1})
        root_default_index = operation({"path": "Numbers", "value": [1, 2, 3]})
        self.assertTrue(self.handler.conflicts_with(parent, child))
        self.assertTrue(self.handler.conflicts_with(child, parent))
        self.assertFalse(self.handler.conflicts_with(parent, sibling))
        self.assertFalse(self.handler.conflicts_with(sibling, parent))
        self.assertFalse(self.handler.conflicts_with(child, other_index))
        self.assertFalse(self.handler.conflicts_with(root_default_index, root_other_index))

    def test_noop_edit_preserves_original_bundle_bytes(self):
        path = "InFieldUse.InFieldEffects[0].NumericValues[0]"
        updated, decoded, rebuilt = self.apply_and_roundtrip(
            {"path": path, "value": 25.0}
        )
        self.assertTrue(
            self.handler.conflict_key(operation({"path": path, "value": 25.0}))
            == self.handler.conflict_key(
                operation({"path": path, "value": 50.0})
            )
        )
        self.assertEqual(
            struct_field(first_effect(decoded), "NumericValues"), (25.0,)
        )
        self.assertEqual(dict(rebuilt.files), dict(self.bundle.files))

    def test_validate_rejects_malformed_paths_and_parameters(self):
        invalid = [
            object(),
            operation(
                {"path": "ScalarInt", "value": 1},
                op="other.operation",
            ),
            operation({"path": "ScalarInt"}),
            operation({"value": 1}),
            operation({"path": "ScalarInt", "value": 1, "extra": 1}),
            operation({"path": "", "value": 1}),
            operation({"path": ".ScalarInt", "value": 1}),
            operation({"path": "ScalarInt.", "value": 1}),
            operation({"path": "InFieldUse..ScalarInt", "value": 1}),
            operation({"path": "InFieldUse.[0]", "value": 1}),
            operation({"path": "InFieldUse[]", "value": 1}),
            operation({"path": "InFieldUse[-1]", "value": 1}),
            operation({"path": "InFieldUse[1.5]", "value": 1}),
            operation({"path": "InFieldUse[abc]", "value": 1}),
            operation({"path": "InFieldUse[0", "value": 1}),
            operation({"path": "InFieldUse[0]extra", "value": 1}),
            operation({"path": "InFieldUse]", "value": 1}),
            operation({"path": "InFieldUse[2147483648]", "value": 1}),
            operation({"path": "A" * 1025, "value": 1}),
            operation({"path": "A\x00B", "value": 1}),
            operation({"path": "A\ud800", "value": 1}),
            operation({"path": 5, "value": 1}),
            operation({"path": ["ScalarInt"], "value": 1}),
            operation({"path": ".".join(["A"] * 65), "value": 1}),
            operation({"path": "ScalarInt", "value": None}),
            operation({"path": "ScalarInt", "value": 1, "array_index": True}),
            operation({"path": "ScalarInt", "value": 1, "array_index": -1}),
            operation({"path": "ScalarInt", "value": 1, "array_index": 2**31}),
        ]
        for item in invalid:
            with self.subTest(operation=getattr(item, "params", item)):
                with self.assertRaises(DataTableOperationError):
                    self.handler.validate(item)

    def test_apply_rejects_missing_out_of_range_and_wrong_traversal(self):
        cases = [
            {"path": "Missing", "value": 1},
            {"path": "InFieldUse.Missing", "value": 1},
            {"path": "InFieldUse.InFieldEffects[0].Missing", "value": 1},
            {"path": "InFieldUse.InFieldEffects[1].NumericValues[0]", "value": 1},
            {"path": "InFieldUse.InFieldEffects[0].NumericValues[1]", "value": 1},
            {"path": "InFieldUse.InFieldEffects[0].NumericValues[0][0]", "value": 1},
            {"path": "ScalarInt[0]", "value": 1},
            {"path": "ScalarInt.X", "value": 1},
            {"path": "InFieldUse[0]", "value": 1},
            {"path": "InFieldUse.InFieldEffects[0][0]", "value": 1},
            {"path": "NativeOffset.x", "value": 1},
            {"path": "Lookup.X", "value": 1},
            {"path": "InFieldUse.InFieldEffects[0].NumericValues[0]", "value": 1, "array_index": 1},
        ]
        for params in cases:
            with self.subTest(params=params):
                with self.assertRaises(DataTableOperationError):
                    self.apply_and_roundtrip(params)
        for wrong in (None, {}, []):
            with self.subTest(value_type=wrong):
                with self.assertRaises(DataTableOperationError):
                    self.handler.apply(
                        wrong,
                        operation({"path": "ScalarInt", "value": 1}),
                    )

    def test_duplicate_property_names_are_rejected_as_ambiguous(self):
        duplicate = [
            prop("ScalarInt", "IntProperty", struct.pack("<i", 1)),
            prop("ScalarInt", "IntProperty", struct.pack("<i", 2)),
        ]
        fixture = build_asset_fixture(duplicate)
        asset = self.codec.decode(fixture["bundle"])
        with self.assertRaises(DataTableOperationError):
            self.handler.apply(
                asset,
                operation({"path": "ScalarInt", "value": 1}),
            )

    def test_rejects_incompatible_values_and_unsupported_types(self):
        invalid = [
            ("ScalarInt", True),
            ("ScalarInt", 1.5),
            ("ScalarInt", "1"),
            ("ScalarInt", 2**31),
            ("Rate", True),
            ("Rate", "2.5"),
            ("Rate", 1e40),
            ("Enabled", 1),
            ("Enabled", "true"),
            ("Title", 5),
            ("Title", "bad\x00text"),
            ("Label", ""),
            ("Label", 5),
            ("Tint", True),
            ("Tint", -1),
            ("Tint", 256),
            ("Tint", "red"),
            ("Kind", ""),
            ("Kind", 5),
            ("InFieldUse.InFieldEffects[0].NumericValues[0]", "50.0"),
            ("InFieldUse.InFieldEffects[0].NumericValues[0]", True),
            ("InFieldUse.InFieldEffects[0].NumericValues", "not a list"),
            ("InFieldUse.InFieldEffects[0].NumericValues", [1, "x"]),
            ("Icon", {"asset_path": ""}),
            ("Icon", {"asset_path": "/Game/Test/Asset.Asset", "extra": 1}),
            ("Ref", True),
            ("Ref", 2),
            ("Ref", -3),
            ("Caption", {"history": "bogus"}),
            ("Caption", {"history": "base", "namespace": "N"}),
            ("Lookup", 1),
            ("Nested[0]", 1),
            ("Nested", []),
        ]
        for path, value in invalid:
            with self.subTest(path=path, value=value):
                params = {"path": path, "value": value}
                with self.assertRaises(DataTableOperationError):
                    self.apply_and_roundtrip(params)

    def test_unknown_fname_value_fails_during_codec_encode(self):
        updated = self.handler.apply(
            self.asset,
            operation({"path": "Label", "value": "MissingName"}),
        )
        with self.assertRaises(DataAssetError) as ctx:
            self.codec.encode(updated, self.bundle)
        self.assertIn("name map", str(ctx.exception))

    def test_registry_includes_codec_and_handler(self):
        registry = record_registry()
        self.assertIn("record.dataasset", registry.codec_ids)
        self.assertIn(OP, registry.operation_ids)
        self.assertEqual(registry.operation(OP).codec_id, "record.dataasset")
        self.assertEqual(registry.codec("record.dataasset").codec_id, "record.dataasset")


class DataAssetBuildPipelineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.fixture = build_asset_fixture()
        self.bundle = self.fixture["bundle"]
        self.source = MemoryAssetSource({TARGET: self.bundle})
        self.registry = record_registry()

    def test_build_and_preflight_accept_issue_example(self):
        path = "InFieldUse.InFieldEffects[0].NumericValues[0]"
        manifest = write_mod(
            self.base / "mod",
            [
                {
                    "op": OP,
                    "target": TARGET,
                    "params": {"path": path, "value": 50.0},
                }
            ],
            mod_id="data-asset-example",
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertEqual(len(result.outputs), 1)
        self.assertTrue(result.outputs[0].changed)
        self.assertIn("[changed]", result.report())
        self.assertIn(path, result.report())
        self.assertIn("25.0 -> 50.0", result.report())
        files = {item.path: item.data for item in result.files}
        self.assertIn(TARGET, files)
        self.assertIn(
            "Record/Content/Record/Data/Item/DA_ITEM_CON_0001.uexp",
            files,
        )
        output_bundle = AssetBundle({
            "DA_ITEM_CON_0001.uasset": files[TARGET],
            "DA_ITEM_CON_0001.uexp": files[
                "Record/Content/Record/Data/Item/DA_ITEM_CON_0001.uexp"
            ],
        })
        decoded = DataAssetCodec().decode(output_bundle)
        self.assertEqual(
            struct_field(first_effect(decoded), "NumericValues"), (50.0,)
        )
        preflight = preflight_mod(manifest, self.source, self.registry)
        self.assertTrue(preflight.targets[0].changed)
        self.assertIn(path, preflight.report())

    def test_conflicting_edits_are_rejected_before_apply(self):
        path = "InFieldUse.InFieldEffects[0].NumericValues[0]"
        operations = [
            {
                "op": OP,
                "target": TARGET,
                "params": {"path": path, "value": 50.0},
            },
            {
                "op": OP,
                "target": TARGET,
                "params": {
                    "path": "InFieldUse.InFieldEffects[0].NumericValues[00]",
                    "value": 60.0,
                },
            },
        ]
        manifest = write_mod(self.base / "conflict", operations)
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        self.assertIn("conflicting operations", str(ctx.exception))
        with self.assertRaises(BuildError):
            preflight_mod(manifest, self.source, self.registry)

    def test_overlapping_parent_and_child_paths_conflict_before_apply(self):
        operations = [
            {
                "op": OP,
                "target": TARGET,
                "params": {
                    "path": "InFieldUse.InFieldEffects[0].NumericValues",
                    "value": [50.0],
                },
            },
            {
                "op": OP,
                "target": TARGET,
                "params": {
                    "path": "InFieldUse.InFieldEffects[0].NumericValues[0]",
                    "value": 60.0,
                },
            },
        ]
        for name, ordered in (
            ("parent-first", operations),
            ("child-first", list(reversed(operations))),
        ):
            with self.subTest(order=name):
                manifest = write_mod(self.base / name, ordered)
                with self.assertRaises(BuildError) as ctx:
                    build_mod(manifest, self.source, self.registry)
                self.assertIn("conflicting operations", str(ctx.exception))
                self.assertIn("overlapping locations", str(ctx.exception))
                with self.assertRaises(BuildError):
                    preflight_mod(manifest, self.source, self.registry)

    def test_sibling_array_elements_apply_together(self):
        manifest = write_mod(
            self.base / "siblings",
            [
                {
                    "op": OP,
                    "target": TARGET,
                    "params": {"path": "Numbers[0]", "value": 7},
                },
                {
                    "op": OP,
                    "target": TARGET,
                    "params": {"path": "Numbers[2]", "value": 9},
                },
            ],
        )
        result = build_mod(manifest, self.source, self.registry)
        files = {item.path: item.data for item in result.files}
        output_bundle = AssetBundle({
            "DA_ITEM_CON_0001.uasset": files[TARGET],
            "DA_ITEM_CON_0001.uexp": files[
                "Record/Content/Record/Data/Item/DA_ITEM_CON_0001.uexp"
            ],
        })
        decoded = DataAssetCodec().decode(output_bundle)
        self.assertEqual(top(decoded, "Numbers"), (7, 2, 9))

    def test_cross_handler_conflicts_are_order_independent(self):
        for handler_class in (
            PluginDataAssetSetHandler,
            HookedPluginDataAssetSetHandler,
        ):
            plugin_op = handler_class.op
            registry = record_registry()
            registry.register_operation(handler_class())
            unrelated = [
                {
                    "op": plugin_op,
                    "target": TARGET,
                    "params": {"path": "Title", "value": "Plugin title"},
                },
                {
                    "op": OP,
                    "target": TARGET,
                    "params": {"path": "ScalarInt", "value": 9},
                },
            ]
            for order, operations in (
                ("plugin-first", unrelated),
                ("dataasset-first", list(reversed(unrelated))),
            ):
                with self.subTest(handler=plugin_op, order=order):
                    manifest = write_mod(
                        self.base / f"cross-{plugin_op}-{order}",
                        operations,
                    )
                    result = build_mod(manifest, self.source, registry)
                    files = {item.path: item.data for item in result.files}
                    output = AssetBundle({
                        "DA_ITEM_CON_0001.uasset": files[TARGET],
                        "DA_ITEM_CON_0001.uexp": files[
                            "Record/Content/Record/Data/Item/"
                            "DA_ITEM_CON_0001.uexp"
                        ],
                    })
                    decoded = DataAssetCodec().decode(output)
                    self.assertEqual(top(decoded, "Title"), "Plugin title")
                    self.assertEqual(top(decoded, "ScalarInt"), 9)
            overlapping = [
                {
                    "op": plugin_op,
                    "target": TARGET,
                    "params": {
                        "path": "InFieldUse.InFieldEffects[0].NumericValues",
                        "value": [50.0],
                    },
                },
                {
                    "op": OP,
                    "target": TARGET,
                    "params": {
                        "path": "InFieldUse.InFieldEffects[0].NumericValues[0]",
                        "value": 60.0,
                    },
                },
            ]
            for order, operations in (
                ("plugin-first", overlapping),
                ("dataasset-first", list(reversed(overlapping))),
            ):
                with self.subTest(
                    handler=plugin_op, order=f"overlap-{order}"
                ):
                    manifest = write_mod(
                        self.base / f"cross-overlap-{plugin_op}-{order}",
                        operations,
                    )
                    with self.assertRaises(BuildError) as ctx:
                        build_mod(manifest, self.source, registry)
                    self.assertIn(
                        "conflicting operations", str(ctx.exception)
                    )
                    self.assertIn("overlapping locations", str(ctx.exception))

    def test_distinct_paths_on_one_asset_apply_together(self):
        path = "InFieldUse.InFieldEffects[0].NumericValues[0]"
        manifest = write_mod(
            self.base / "multi",
            [
                {
                    "op": OP,
                    "target": TARGET,
                    "params": {"path": path, "value": 50.0},
                },
                {
                    "op": OP,
                    "target": TARGET,
                    "params": {
                        "path": "InFieldUse.InFieldEffects[0].ActionType",
                        "value": "ERecInFieldItemActionType::RestoreHPByPercentage",
                    },
                },
            ],
        )
        result = build_mod(manifest, self.source, self.registry)
        files = {item.path: item.data for item in result.files}
        output_bundle = AssetBundle({
            "DA_ITEM_CON_0001.uasset": files[TARGET],
            "DA_ITEM_CON_0001.uexp": files[
                "Record/Content/Record/Data/Item/DA_ITEM_CON_0001.uexp"
            ],
        })
        decoded = DataAssetCodec().decode(output_bundle)
        effect = first_effect(decoded)
        self.assertEqual(
            struct_field(effect, "NumericValues"), (50.0,)
        )
        self.assertEqual(
            struct_field(effect, "ActionType"),
            "ERecInFieldItemActionType::RestoreHPByPercentage",
        )

    def test_noop_build_is_unchanged_and_matches_source_bytes(self):
        path = "InFieldUse.InFieldEffects[0].NumericValues[0]"
        manifest = write_mod(
            self.base / "noop",
            [
                {
                    "op": OP,
                    "target": TARGET,
                    "params": {"path": path, "value": 25.0},
                }
            ],
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertFalse(result.outputs[0].changed)
        self.assertIn("[unchanged]", result.report())
        files = {item.path: item.data for item in result.files}
        self.assertEqual(files[TARGET], self.bundle.files["DA_ITEM_CON_0001.uasset"])
        self.assertEqual(
            files["Record/Content/Record/Data/Item/DA_ITEM_CON_0001.uexp"],
            self.bundle.files["DA_ITEM_CON_0001.uexp"],
        )


if __name__ == "__main__":
    unittest.main()
