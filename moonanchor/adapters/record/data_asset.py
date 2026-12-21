"""Single-export UE4.27 data asset (.uasset + .uexp) codec.

The codec decodes cooked UE4.27 packages whose single export serializes a plain
tagged property list (plus the optional UObject GUID field) instead of a
DataTable row map. It preserves every decoded property wire detail so an
unchanged value round-trips byte-for-byte, while edited values are
re-serialized with updated export sizes and offsets.

Only data is interpreted; mod content is never executed. Map bodies remain
opaque bytes because their element schema is not stored in the cooked property
tag. Packages with custom native export serialization or trailing bytes after
their properties are rejected.
"""
from __future__ import annotations

from dataclasses import dataclass
import struct

from ...contracts import API_VERSION, AssetBundle
from .datatable import (
    _PACKAGE_FILE_TAG,
    _RF_CLASS_DEFAULT_OBJECT,
    DataTableError,
    DataTableProperty,
    _Reader,
    _decode_property,
    _encode_property,
    _split_bundle,
    _Package,
)


class DataAssetError(DataTableError):
    """Raised when a data asset package is malformed or unsupported."""


@dataclass(frozen=True)
class DataAsset:
    """Decoded single-export property-based data asset."""

    class_name: str
    name: str
    properties: tuple[DataTableProperty, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.class_name, str) or not self.class_name:
            raise DataAssetError(
                "DataAsset class_name must be a non-empty string"
            )
        if not isinstance(self.name, str) or not self.name:
            raise DataAssetError("DataAsset name must be a non-empty string")
        if not isinstance(self.properties, tuple) or any(
            not isinstance(item, DataTableProperty)
            for item in self.properties
        ):
            raise DataAssetError(
                "DataAsset properties must be DataTableProperty values"
            )

    def get(self, name: str, array_index: int = 0) -> DataTableProperty | None:
        for item in self.properties:
            if item.name == name and item.array_index == array_index:
                return item
        return None


@dataclass(frozen=True)
class _DecodedAssetBundle:
    package: _Package
    asset: DataAsset
    uasset_path: str
    uexp_path: str
    uexp_prefix: bytes
    uexp_suffix: bytes
    guid_tail: bytes
    export_payload_size: int
    uasset: bytes
    uexp: bytes


def _decode_asset_bundle(bundle: AssetBundle) -> _DecodedAssetBundle:
    uasset_path, uexp_path, uasset, uexp = _split_bundle(bundle)
    pkg = _Package(uasset, require_data_table=False)
    export = pkg.export
    serial_size = int(export["serial_size"])
    serial_offset = int(export["serial_offset"])
    if serial_offset < len(uasset):
        raise DataAssetError(
            "export serial offset points inside the .uasset header"
        )
    uexp_start = serial_offset - len(uasset)
    if uexp_start + serial_size > len(uexp):
        raise DataAssetError("data asset export data is truncated in .uexp")
    uexp_suffix = uexp[uexp_start + serial_size :]
    if uexp_suffix != _PACKAGE_FILE_TAG:
        raise DataAssetError(
            "data asset .uexp is missing its package file tag"
        )
    payload = uexp[uexp_start : uexp_start + serial_size]
    reader = _Reader(payload)
    properties: list[DataTableProperty] = []
    while True:
        prop = _decode_property(pkg, reader)
        if prop is None:
            break
        properties.append(prop)
    properties_end = reader.pos
    if not (int(export["flags"]) & _RF_CLASS_DEFAULT_OBJECT):
        has_object_guid = reader.i32()
        if has_object_guid not in (0, 1):
            raise DataAssetError("invalid export ObjectGuid flag in data asset")
        if has_object_guid:
            reader.guid()
    guid_tail = payload[properties_end : reader.pos]
    if reader.pos != len(payload):
        raise DataAssetError(
            "data asset export has trailing bytes after its properties"
        )
    asset = DataAsset(
        class_name=str(export["class"]),
        name=str(export["name"]),
        properties=tuple(properties),
    )
    return _DecodedAssetBundle(
        package=pkg,
        asset=asset,
        uasset_path=uasset_path,
        uexp_path=uexp_path,
        uexp_prefix=uexp[:uexp_start],
        uexp_suffix=uexp_suffix,
        guid_tail=guid_tail,
        export_payload_size=serial_size,
        uasset=uasset,
        uexp=uexp,
    )


class DataAssetCodec:
    """Decode and re-encode UE4.27 property-based data asset bundles."""

    codec_id = "record.dataasset"
    api_version = API_VERSION

    def decode(self, bundle: AssetBundle) -> DataAsset:
        if not isinstance(bundle, AssetBundle):
            raise DataAssetError("bundle must be an AssetBundle")
        try:
            return _decode_asset_bundle(bundle).asset
        except DataAssetError:
            raise
        except DataTableError as exc:
            raise DataAssetError(str(exc)) from exc

    def encode(self, value: DataAsset, original: AssetBundle) -> AssetBundle:
        if not isinstance(value, DataAsset):
            raise DataAssetError("DataAsset encode value must be a DataAsset")
        if not isinstance(original, AssetBundle):
            raise DataAssetError("original must be an AssetBundle")
        try:
            decoded = _decode_asset_bundle(original)
        except DataAssetError:
            raise
        except DataTableError as exc:
            raise DataAssetError(str(exc)) from exc
        if value.class_name != decoded.asset.class_name:
            raise DataAssetError(
                "changing a data asset's class is not supported"
            )
        if value.name != decoded.asset.name:
            raise DataAssetError(
                "changing a data asset's object name is not supported"
            )
        pkg = decoded.package
        chunks: list[bytes] = []
        for prop in value.properties:
            if not isinstance(prop, DataTableProperty):
                raise DataAssetError(
                    "DataAsset properties must be DataTableProperty values"
                )
            try:
                chunks.append(_encode_property(pkg, prop))
            except DataAssetError:
                raise
            except DataTableError as exc:
                raise DataAssetError(str(exc)) from exc
        chunks.append(pkg.none_bytes())
        chunks.append(decoded.guid_tail)
        new_payload = b"".join(chunks)
        new_uexp = (
            decoded.uexp_prefix + new_payload + decoded.uexp_suffix
        )
        new_uasset = decoded.uasset
        new_size = len(new_payload)
        if new_size != decoded.export_payload_size:
            delta = new_size - decoded.export_payload_size
            export = pkg.export
            size_field_pos = int(export["size_field_pos"])
            patched = bytearray(new_uasset)
            struct.pack_into("<q", patched, size_field_pos, new_size)
            if pkg.bulk_offset:
                struct.pack_into(
                    "<q",
                    patched,
                    pkg.bulk_field_pos,
                    pkg.bulk_offset + delta,
                )
            new_uasset = bytes(patched)
        return AssetBundle(
            {
                decoded.uasset_path: new_uasset,
                decoded.uexp_path: new_uexp,
            }
        )


__all__ = [
    "DataAsset",
    "DataAssetCodec",
    "DataAssetError",
]
