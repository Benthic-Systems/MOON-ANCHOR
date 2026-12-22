"""Unreal Engine 4.27 ``DataTable`` (``.uasset`` + ``.uexp``) codec.

The codec decodes cooked UE4.27 DataTable packages that store their export
payload in the companion ``.uexp`` sidecar. It preserves every decoded wire
detail so an unchanged value round-trips byte-for-byte, while edited values are
re-serialized with updated export sizes and offsets.

Only data is interpreted; mod content is never executed. Complex map bodies are
kept as opaque bytes because their element schema is not stored in the cooked
property tag.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, fields, is_dataclass
import hashlib
import struct

from ...contracts import API_VERSION, AssetBundle, ContractError

_UASSET_MAGIC = 0x9E2A83C1
_PACKAGE_FILE_TAG = bytes.fromhex("c1832a9e")
_OBJECT_VERSION_UE4_27 = 522
_RF_CLASS_DEFAULT_OBJECT = 0x00000010
_PKG_FILTER_EDITOR_ONLY = 0x80000000
_PKG_UNVERSIONED_PROPERTIES = 0x00002000
_MAX_COLLECTION_ENTRIES = 10_000_000
_NATIVE_STRUCTS = frozenset(
    {"Vector", "Rotator", "Quat", "LinearColor", "Color"}
)
# Opaque map bodies are only safe to copy verbatim across packages when their
# element types cannot contain FName indices or package-local object references.
_MAP_CROSS_PACKAGE_SAFE_TYPES = frozenset(
    {
        "IntProperty",
        "FloatProperty",
        "BoolProperty",
        "ByteProperty",
        "StrProperty",
    }
)
# Map element types interpreted by the map operations and cross-package
# translation. Other map element shapes (FText, structs, arrays, ...) remain
# opaque.
_MAP_SCALAR_TYPES = frozenset(
    {
        "BoolProperty",
        "ByteProperty",
        "EnumProperty",
        "FloatProperty",
        "IntProperty",
        "NameProperty",
        "ObjectProperty",
        "SoftObjectProperty",
        "StrProperty",
    }
)
_MAP_FNAME_TYPES = frozenset(
    {"EnumProperty", "NameProperty", "SoftObjectProperty"}
)
_KNOWN_TYPES = frozenset(
    {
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
    }
)


class DataTableError(ContractError):
    """Raised when a DataTable package is malformed or unsupported."""


@dataclass(frozen=True)
class DataTableText:
    """Decoded UE ``FText`` value.

    ``history`` is one of ``"none"``, ``"base"``, ``"string_table"``, or
    ``"raw"``. The relevant text fields differ by history: ``base`` uses
    ``namespace``/``key``/``source_string``; ``string_table`` uses
    ``table_id``/``key``; ``raw`` uses ``text``; ``none`` uses
    ``culture_invariant_string``.
    """

    history: str
    flags: int = 0
    namespace: str | None = None
    key: str | None = None
    source_string: str | None = None
    table_id: str | None = None
    text: str | None = None
    culture_invariant_string: str | None = None


@dataclass(frozen=True)
class DataTableVector:
    x: float
    y: float
    z: float


@dataclass(frozen=True)
class DataTableRotator:
    pitch: float
    yaw: float
    roll: float


@dataclass(frozen=True)
class DataTableQuat:
    x: float
    y: float
    z: float
    w: float


@dataclass(frozen=True)
class DataTableLinearColor:
    r: float
    g: float
    b: float
    a: float


@dataclass(frozen=True)
class DataTableColor:
    """Packed ``FColor`` value as a 32-bit ARGB integer."""

    argb: int


@dataclass(frozen=True)
class DataTableSoftObject:
    asset_path: str
    sub_path: str = ""


@dataclass(frozen=True)
class DataTableOpaque:
    """Uninterpreted property body preserved verbatim."""

    data: bytes


@dataclass(frozen=True)
class _FNameWire:
    index: int
    number: int
    raw: bytes
    display: str


@dataclass(frozen=True)
class _ArrayStructWire:
    name: _FNameWire
    type: _FNameWire
    struct_type: _FNameWire
    guid: bytes
    guid_tail: bytes


@dataclass(frozen=True)
class _PropertyWire:
    raw: bytes
    prefix: bytes
    tail: bytes
    body: bytes
    snapshot: tuple[object, ...]
    source_digest: bytes = field(default=b"", repr=False, compare=False)
    array_struct: _ArrayStructWire | None = None
    array_element_raw: tuple[bytes, ...] | None = field(
        default=None, repr=False, compare=False
    )
    package: _Package | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class _RowNameWire:
    display: str
    index: int
    number: int
    raw: bytes
    source_digest: bytes = field(default=b"", repr=False, compare=False)


@dataclass(frozen=True)
class DataTableProperty:
    name: str
    type: str
    value: object
    array_index: int = 0
    enum_type: str | None = None
    struct_type: str | None = None
    inner_type: str | None = None
    key_type: str | None = None
    value_type: str | None = None
    _wire: _PropertyWire | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise DataTableError("DataTable property name must be a non-empty string")
        if not isinstance(self.type, str) or self.type not in _KNOWN_TYPES:
            raise DataTableError(f"unsupported DataTable property type: {self.type!r}")
        if (
            isinstance(self.array_index, bool)
            or not isinstance(self.array_index, int)
            or self.array_index < 0
        ):
            raise DataTableError("DataTable property array_index must be a nonnegative integer")
        for label, value in (
            ("enum_type", self.enum_type),
            ("struct_type", self.struct_type),
            ("inner_type", self.inner_type),
            ("key_type", self.key_type),
            ("value_type", self.value_type),
        ):
            if value is not None and not isinstance(value, str):
                raise DataTableError(f"DataTable property {label} must be a string or None")


@dataclass(frozen=True)
class DataTableStruct:
    struct_type: str
    properties: tuple[DataTableProperty, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.struct_type, str) or not self.struct_type:
            raise DataTableError("DataTable struct type must be a non-empty string")
        if not isinstance(self.properties, tuple) or any(
            not isinstance(item, DataTableProperty) for item in self.properties
        ):
            raise DataTableError("DataTable struct properties must be DataTableProperty values")

    def get(self, name: str, array_index: int = 0) -> DataTableProperty | None:
        for item in self.properties:
            if item.name == name and item.array_index == array_index:
                return item
        return None


@dataclass(frozen=True)
class DataTableRow:
    name: str
    properties: tuple[DataTableProperty, ...]
    _name_wire: _RowNameWire | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise DataTableError("DataTable row name must be a non-empty string")
        if not isinstance(self.properties, tuple) or any(
            not isinstance(item, DataTableProperty) for item in self.properties
        ):
            raise DataTableError("DataTable row properties must be DataTableProperty values")

    def get(self, name: str, array_index: int = 0) -> DataTableProperty | None:
        for item in self.properties:
            if item.name == name and item.array_index == array_index:
                return item
        return None


@dataclass(frozen=True)
class DataTable:
    row_struct: str
    rows: tuple[DataTableRow, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.row_struct, str) or not self.row_struct:
            raise DataTableError("DataTable row_struct must be a non-empty string")
        if not isinstance(self.rows, tuple) or any(
            not isinstance(row, DataTableRow) for row in self.rows
        ):
            raise DataTableError("DataTable rows must be DataTableRow values")
        seen: set[str] = set()
        for row in self.rows:
            if row.name in seen:
                raise DataTableError(f"duplicate DataTable row name: {row.name!r}")
            seen.add(row.name)

    def row(self, name: str) -> DataTableRow | None:
        for item in self.rows:
            if item.name == name:
                return item
        return None


class _Reader:
    def __init__(self, data: bytes, pos: int = 0, end: int | None = None) -> None:
        self.data = data
        self.pos = pos
        self.end = len(data) if end is None else end

    def remaining(self) -> int:
        return self.end - self.pos

    def take(self, count: int) -> bytes:
        if count < 0 or self.pos + count > self.end:
            raise DataTableError("DataTable data is truncated")
        result = self.data[self.pos : self.pos + count]
        self.pos += count
        return result

    def u8(self) -> int:
        if self.pos + 1 > self.end:
            raise DataTableError("DataTable data is truncated")
        value = self.data[self.pos]
        self.pos += 1
        return value

    def i8(self) -> int:
        value = self.u8()
        return value - 256 if value >= 128 else value

    def bool_byte(self) -> bool:
        value = self.u8()
        if value not in (0, 1):
            raise DataTableError(f"invalid serialized boolean value: {value}")
        return bool(value)

    def i32(self) -> int:
        return struct.unpack("<i", self.take(4))[0]

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def i64(self) -> int:
        return struct.unpack("<q", self.take(8))[0]

    def f32(self) -> float:
        return struct.unpack("<f", self.take(4))[0]

    def guid(self) -> bytes:
        return self.take(16)


def _read_fstring(reader: _Reader) -> str:
    length = reader.i32()
    if length == 0:
        return ""
    if length > 0:
        raw = reader.take(length)
        if not raw.endswith(b"\x00"):
            raise DataTableError("FString is missing its null terminator")
        try:
            return raw[:-1].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DataTableError("FString contains invalid UTF-8") from exc
    units = -length
    if units > _MAX_COLLECTION_ENTRIES:
        raise DataTableError("FString length is too large")
    raw = reader.take(units * 2)
    if not raw.endswith(b"\x00\x00"):
        raise DataTableError("FString is missing its UTF-16 null terminator")
    try:
        return raw[:-2].decode("utf-16-le")
    except UnicodeDecodeError as exc:
        raise DataTableError("FString contains invalid UTF-16") from exc


def _write_fstring(value: object, name: str = "string") -> bytes:
    if not isinstance(value, str):
        raise DataTableError(f"{name} must be a string")
    if "\x00" in value:
        raise DataTableError(f"{name} must not contain NUL characters")
    if all(ord(char) < 128 for char in value):
        raw = value.encode("ascii") + b"\x00"
        return struct.pack("<i", len(raw)) + raw
    raw = value.encode("utf-16-le") + b"\x00\x00"
    return struct.pack("<i", -(len(raw) // 2)) + raw


def _check_int32(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not -(2**31) <= value < 2**31:
        raise DataTableError(f"{name} must be a signed 32-bit integer")
    return value


def _check_u32(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0xFFFFFFFF:
        raise DataTableError(f"{name} must be an unsigned 32-bit integer")
    return value


def _check_float(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DataTableError(f"{name} must be a number")
    return float(value)


def _wire_state_equal(left: object, right: object) -> bool:
    """Compare decoded state bit-exactly for float payloads.

    Python equality treats ``0.0 == -0.0`` and never equates NaNs, which would
    either drop signed-zero edits in the cached-wire fast path or treat an
    unchanged NaN as an edit. Compare floats by their IEEE-754 bits recursively.
    """
    if type(left) is not type(right):
        return False
    if isinstance(left, float):
        return struct.pack("<d", left) == struct.pack("<d", right)
    if is_dataclass(left):
        return all(
            _wire_state_equal(getattr(left, item.name), getattr(right, item.name))
            for item in fields(left)
            if item.compare
        )
    if isinstance(left, Mapping):
        if len(left) != len(right):
            return False
        return all(
            key in right and _wire_state_equal(value, right[key])
            for key, value in left.items()
        )
    if isinstance(left, (tuple, list)):
        return len(left) == len(right) and all(
            _wire_state_equal(first, second)
            for first, second in zip(left, right)
        )
    return left == right


def _property_state(prop: DataTableProperty) -> tuple[object, ...]:
    return (
        prop.name,
        prop.type,
        prop.array_index,
        prop.enum_type,
        prop.struct_type,
        prop.inner_type,
        prop.key_type,
        prop.value_type,
        prop.value,
    )


def _property_metadata(prop: DataTableProperty) -> tuple[object, ...]:
    return _property_state(prop)[:-1]


def _fname_display(name: str, number: int) -> str:
    return name if number == 0 else f"{name}_{number - 1}"


class _Package:
    def __init__(
        self, uasset: bytes, *, require_data_table: bool = True
    ) -> None:
        self.uasset = uasset
        self.digest = hashlib.sha256(uasset).digest()
        self.names: tuple[str, ...] = ()
        self.name_to_index: dict[str, int] = {}
        self.imports: list[dict[str, object]] = []
        self.export: dict[str, object] = {}
        self.bulk_field_pos = 0
        self.bulk_offset = 0
        self.none_wire: _FNameWire | None = None
        self.import_count = 0
        self.export_count = 0
        self._require_data_table = require_data_table
        self._parse_header_and_tables()

    def _parse_header_and_tables(self) -> None:
        reader = _Reader(self.uasset)
        if reader.u32() != _UASSET_MAGIC:
            raise DataTableError("not a UE4 package (bad .uasset magic)")
        legacy_version = reader.i32()
        if legacy_version != -7:
            raise DataTableError(
                f"unsupported .uasset legacy file version: {legacy_version}"
            )
        reader.i32()  # LegacyUE3Version
        file_version_ue4 = reader.i32()
        if file_version_ue4 not in (0, _OBJECT_VERSION_UE4_27):
            raise DataTableError(
                f"unsupported .uasset UE4 object version: {file_version_ue4}"
            )
        reader.i32()  # FileVersionLicenseeUE
        custom_version_count = reader.i32()
        if custom_version_count < 0 or custom_version_count > 4096:
            raise DataTableError("invalid custom version count in .uasset")
        for _ in range(custom_version_count):
            reader.guid()
            reader.i32()
        section_six = reader.i32()
        if section_six < 0 or section_six > len(self.uasset):
            raise DataTableError("invalid .uasset package header size")
        _read_fstring(reader)
        package_flags = reader.u32()
        filter_editor_only = bool(package_flags & _PKG_FILTER_EDITOR_ONLY)
        if package_flags & _PKG_UNVERSIONED_PROPERTIES:
            raise DataTableError(
                "packages with unversioned properties are not supported by this codec"
            )
        name_count = reader.i32()
        name_offset = reader.i32()
        if not filter_editor_only:
            _read_fstring(reader)
        reader.i32()  # GatherableTextDataCount
        reader.i32()  # GatherableTextDataOffset
        export_count = reader.i32()
        export_offset = reader.i32()
        import_count = reader.i32()
        import_offset = reader.i32()
        self.export_count = export_count
        self.import_count = import_count
        if export_count != 1:
            raise DataTableError(
                "DataTable packages with more or fewer than one export are not supported"
            )
        reader.i32()  # DependsOffset
        reader.i32()  # SoftPackageReferencesCount
        reader.i32()  # SoftPackageReferencesOffset
        reader.i32()  # SearchableNamesOffset
        reader.i32()  # ThumbnailTableOffset
        reader.guid()  # PackageGuid
        if not filter_editor_only:
            reader.guid()  # PersistentGuid
        generation_count = reader.i32()
        if generation_count < 0 or generation_count > 4096:
            raise DataTableError("invalid generation count in .uasset")
        for _ in range(generation_count):
            reader.i32()
            reader.i32()

        def read_engine_version() -> None:
            reader.take(6)  # major/minor/patch uint16 values
            reader.u32()  # changelist
            _read_fstring(reader)  # branch

        read_engine_version()
        read_engine_version()
        reader.u32()  # CompressionFlags
        if reader.i32() != 0:
            raise DataTableError("package-level compression is not supported")
        reader.u32()  # PackageSource
        additional_count = reader.i32()
        if additional_count < 0 or additional_count > 4096:
            raise DataTableError("invalid additional package count in .uasset")
        for _ in range(additional_count):
            _read_fstring(reader)
        reader.i32()  # AssetRegistryDataOffset
        self.bulk_field_pos = reader.pos
        self.bulk_offset = reader.i64()
        reader.i32()  # WorldTileInfoDataOffset
        chunk_count = reader.i32()
        if chunk_count < 0 or chunk_count > 4096:
            raise DataTableError("invalid chunk count in .uasset")
        for _ in range(chunk_count):
            reader.i32()
        reader.i32()  # PreloadDependencyCount
        reader.i32()  # PreloadDependencyOffset

        if name_count < 0 or name_count > 1_000_000:
            raise DataTableError("invalid name table count in .uasset")
        if not 0 <= name_offset <= len(self.uasset):
            raise DataTableError("invalid name table offset in .uasset")
        if not 0 <= import_offset <= len(self.uasset):
            raise DataTableError("invalid import table offset in .uasset")
        if not 0 <= export_offset <= len(self.uasset):
            raise DataTableError("invalid export table offset in .uasset")

        name_reader = _Reader(self.uasset, name_offset)
        names: list[str] = []
        for _ in range(name_count):
            name = _read_fstring(name_reader)
            if name:
                name_reader.u32()  # name hash
            names.append(name)
        self.names = tuple(names)
        for index, name in enumerate(names):
            self.name_to_index.setdefault(name, index)
        if not self.names:
            raise DataTableError("DataTable package has an empty name table")

        if import_count < 0 or import_count > 1_000_000:
            raise DataTableError("invalid import table count in .uasset")
        import_reader = _Reader(self.uasset, import_offset)
        imports: list[dict[str, object]] = []
        for _ in range(import_count):
            class_package = self.read_fname(import_reader).display
            class_name = self.read_fname(import_reader).display
            outer = import_reader.i32()
            object_name = self.read_fname(import_reader).display
            if not filter_editor_only:
                self.read_fname(import_reader)  # PackageName
            imports.append(
                {
                    "class_package": class_package,
                    "class_name": class_name,
                    "outer": outer,
                    "object_name": object_name,
                }
            )
        self.imports = imports

        export_reader = _Reader(self.uasset, export_offset)
        class_index = export_reader.i32()
        export_reader.i32()  # SuperIndex
        export_reader.i32()  # TemplateIndex
        export_reader.i32()  # OuterIndex
        object_name = self.read_fname(export_reader).display
        object_flags = export_reader.u32()
        size_field_pos = export_reader.pos
        serial_size = export_reader.i64()
        serial_offset = export_reader.i64()
        export_reader.i32()  # bForcedExport
        export_reader.i32()  # bNotForClient
        export_reader.i32()  # bNotForServer
        export_reader.guid()  # PackageGuid
        export_reader.u32()  # PackageFlags
        export_reader.i32()  # bNotAlwaysLoadedForEditorGame
        export_reader.i32()  # bIsAsset
        for _ in range(5):
            export_reader.i32()
        if serial_size < 0 or serial_offset < 0:
            raise DataTableError("invalid export size or offset in .uasset")
        class_name = ""
        if class_index < 0:
            import_index = -class_index - 1
            if not 0 <= import_index < len(self.imports):
                raise DataTableError("export references an out-of-range import")
            class_name = str(self.imports[import_index]["object_name"])
        elif class_index == 0:
            class_name = "Class"
        if self._require_data_table:
            if not class_name.endswith("DataTable"):
                raise DataTableError(
                    f"export is not a DataTable (class {class_name!r})"
                )
        elif not class_name:
            raise DataTableError("export class could not be resolved")
        elif class_name.endswith("DataTable"):
            raise DataTableError(
                "export is a DataTable, not a property-based data asset "
                f"(class {class_name!r})"
            )
        self.export = {
            "name": object_name,
            "class": class_name,
            "flags": object_flags,
            "size_field_pos": size_field_pos,
            "serial_size": serial_size,
            "serial_offset": serial_offset,
        }

    def read_fname(self, reader: _Reader) -> _FNameWire:
        start = reader.pos
        index = reader.i32()
        number = reader.i32()
        if not 0 <= index < len(self.names):
            raise DataTableError(f"FName references an out-of-range name index: {index}")
        if number < 0:
            raise DataTableError("FName instance number must be nonnegative")
        display = _fname_display(self.names[index], number)
        return _FNameWire(index, number, reader.data[start : start + 8], display)

    def resolve_fname(self, display: object, kind: str = "name") -> tuple[int, int]:
        if not isinstance(display, str) or not display or "\x00" in display:
            raise DataTableError(f"{kind} must be a non-empty string without NUL characters")
        index = self.name_to_index.get(display)
        if index is not None:
            return index, 0
        if "0" <= display[-1] <= "9":
            cursor = len(display) - 1
            while cursor > 1 and "0" <= display[cursor] <= "9":
                cursor -= 1
            if display[cursor] == "_":
                suffix = display[cursor + 1 :]
                if (
                    suffix
                    and (len(suffix) == 1 or suffix[0] != "0")
                    and len(suffix) <= 10
                    and all("0" <= char <= "9" for char in suffix)
                ):
                    base = display[:cursor]
                    base_index = self.name_to_index.get(base)
                    if base_index is not None:
                        number = int(suffix) + 1
                        if number <= 0x7FFFFFFF:
                            return base_index, number
        raise DataTableError(
            f"{kind} {display!r} is not present in the package name map"
        )

    def fname_bytes(self, display: object, kind: str = "name") -> bytes:
        index, number = self.resolve_fname(display, kind)
        return struct.pack("<II", index, number)

    def note_none(self, wire: _FNameWire) -> None:
        if self.none_wire is None:
            self.none_wire = wire
        elif self.none_wire.raw != wire.raw:
            raise DataTableError("inconsistent None FName encoding in DataTable")

    def none_bytes(self) -> bytes:
        if self.none_wire is not None:
            return self.none_wire.raw
        return self.fname_bytes("None", "None FName")


@dataclass(frozen=True)
class _Tag:
    start: int
    body_pos: int
    end: int
    name: _FNameWire
    type_name: str
    size: int
    array_index: int
    enum_type: str | None
    struct_type: str | None
    inner_type: str | None
    key_type: str | None
    value_type: str | None
    bool_value: bool | None


def _read_tag(pkg: _Package, reader: _Reader) -> _Tag | None:
    start = reader.pos
    name = pkg.read_fname(reader)
    if name.display == "None":
        pkg.note_none(name)
        return None
    type_wire = pkg.read_fname(reader)
    type_name = type_wire.display
    if type_name not in _KNOWN_TYPES:
        raise DataTableError(f"unsupported DataTable property type: {type_name!r}")
    size = reader.i32()
    if size < 0:
        raise DataTableError("DataTable property has a negative size")
    array_index = reader.i32()
    if array_index < 0:
        raise DataTableError("DataTable property has a negative array index")
    enum_type = None
    struct_type = None
    inner_type = None
    key_type = None
    value_type = None
    bool_value = None
    if type_name == "StructProperty":
        struct_type = pkg.read_fname(reader).display
        reader.guid()
    elif type_name == "BoolProperty":
        bool_value = reader.bool_byte()
    elif type_name == "ByteProperty":
        enum_type = pkg.read_fname(reader).display
    elif type_name == "EnumProperty":
        enum_type = pkg.read_fname(reader).display
    elif type_name == "ArrayProperty":
        inner_type = pkg.read_fname(reader).display
    elif type_name == "MapProperty":
        key_type = pkg.read_fname(reader).display
        value_type = pkg.read_fname(reader).display
    if reader.bool_byte():
        reader.guid()
    body_pos = reader.pos
    if body_pos + size > reader.end:
        raise DataTableError("DataTable property body extends past its container")
    return _Tag(
        start=start,
        body_pos=body_pos,
        end=body_pos + size,
        name=name,
        type_name=type_name,
        size=size,
        array_index=array_index,
        enum_type=enum_type,
        struct_type=struct_type,
        inner_type=inner_type,
        key_type=key_type,
        value_type=value_type,
        bool_value=bool_value,
    )


def _decode_native_struct(reader: _Reader, struct_type: str) -> object:
    if struct_type == "Vector":
        return DataTableVector(reader.f32(), reader.f32(), reader.f32())
    if struct_type == "Rotator":
        return DataTableRotator(reader.f32(), reader.f32(), reader.f32())
    if struct_type == "Quat":
        return DataTableQuat(reader.f32(), reader.f32(), reader.f32(), reader.f32())
    if struct_type == "LinearColor":
        return DataTableLinearColor(
            reader.f32(), reader.f32(), reader.f32(), reader.f32()
        )
    if struct_type == "Color":
        return DataTableColor(reader.u32())
    raise DataTableError(f"unknown native struct type: {struct_type!r}")


def _decode_text(pkg: _Package, reader: _Reader) -> DataTableText:
    flags = reader.u32()
    history = reader.i8()
    if history == -1:
        has_value = reader.i32()
        if has_value not in (0, 1):
            raise DataTableError("invalid FText None-history flag")
        text = _read_fstring(reader) if has_value else None
        return DataTableText("none", flags=flags, culture_invariant_string=text)
    if history == 0:
        namespace = _read_fstring(reader)
        key = _read_fstring(reader)
        source = _read_fstring(reader)
        return DataTableText(
            "base",
            flags=flags,
            namespace=namespace,
            key=key,
            source_string=source,
        )
    if history == 11:
        table_id = pkg.read_fname(reader).display
        key = _read_fstring(reader)
        return DataTableText("string_table", flags=flags, table_id=table_id, key=key)
    if history == 13:
        return DataTableText("raw", flags=flags, text=_read_fstring(reader))
    raise DataTableError(f"unsupported FText history type: {history}")


def _encode_text(pkg: _Package, value: object) -> bytes:
    if not isinstance(value, DataTableText):
        raise DataTableError("TextProperty value must be a DataTableText")
    flags = _check_u32(value.flags, "text flags")
    if value.history == "none":
        text = value.culture_invariant_string
        if text is None:
            body = struct.pack("<i", 0)
        else:
            body = struct.pack("<i", 1) + _write_fstring(text, "text")
        return struct.pack("<Ib", flags, -1) + body
    if value.history == "base":
        for label, item in (
            ("namespace", value.namespace),
            ("key", value.key),
            ("source_string", value.source_string),
        ):
            if not isinstance(item, str):
                raise DataTableError(f"base FText {label} must be a string")
        return (
            struct.pack("<Ib", flags, 0)
            + _write_fstring(value.namespace, "text namespace")
            + _write_fstring(value.key, "text key")
            + _write_fstring(value.source_string, "text source string")
        )
    if value.history == "string_table":
        if not isinstance(value.table_id, str) or not isinstance(value.key, str):
            raise DataTableError("string table FText requires table_id and key strings")
        return (
            struct.pack("<Ib", flags, 11)
            + pkg.fname_bytes(value.table_id, "FText table id")
            + _write_fstring(value.key, "text key")
        )
    if value.history == "raw":
        if not isinstance(value.text, str):
            raise DataTableError("raw FText requires a text string")
        return struct.pack("<Ib", flags, 13) + _write_fstring(value.text, "text")
    raise DataTableError(f"unsupported FText history type: {value.history!r}")


def _decode_soft_object(pkg: _Package, reader: _Reader) -> DataTableSoftObject:
    asset_path = pkg.read_fname(reader).display
    sub_path = _read_fstring(reader)
    return DataTableSoftObject(asset_path, sub_path)


def _encode_soft_object(pkg: _Package, value: object) -> bytes:
    if not isinstance(value, DataTableSoftObject):
        raise DataTableError("SoftObjectProperty value must be a DataTableSoftObject")
    return pkg.fname_bytes(value.asset_path, "soft object path") + _write_fstring(
        value.sub_path, "soft object sub path"
    )


def _read_map_scalar_value(
    pkg: _Package, reader: _Reader, type_name: str, label: str
) -> object:
    if type_name == "IntProperty":
        return reader.i32()
    if type_name == "FloatProperty":
        return reader.f32()
    if type_name == "BoolProperty":
        return reader.bool_byte()
    if type_name == "ByteProperty":
        return reader.u8()
    if type_name == "StrProperty":
        return _read_fstring(reader)
    if type_name in ("EnumProperty", "NameProperty"):
        return pkg.read_fname(reader).display
    if type_name == "SoftObjectProperty":
        return _decode_soft_object(pkg, reader)
    if type_name == "ObjectProperty":
        return reader.i32()
    raise DataTableError(
        f"unsupported MapProperty element type {type_name!r} for {label}"
    )


def _write_map_scalar_value(
    pkg: _Package, value: object, type_name: str, label: str
) -> bytes:
    if type_name == "IntProperty":
        return struct.pack("<i", _check_int32(value, label))
    if type_name == "FloatProperty":
        number = _check_float(value, label)
        try:
            return struct.pack("<f", number)
        except (OverflowError, struct.error) as exc:
            raise DataTableError(
                f"{label} must fit in a finite 32-bit float"
            ) from exc
    if type_name == "BoolProperty":
        if not isinstance(value, bool):
            raise DataTableError(f"{label} must be a boolean")
        return bytes([1 if value else 0])
    if type_name == "ByteProperty":
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 0 <= value <= 255
        ):
            raise DataTableError(f"{label} must be an unsigned byte")
        return bytes([value])
    if type_name == "StrProperty":
        return _write_fstring(value, label)
    if type_name in ("EnumProperty", "NameProperty"):
        return pkg.fname_bytes(value, label)
    if type_name == "SoftObjectProperty":
        return _encode_soft_object(pkg, value)
    if type_name == "ObjectProperty":
        return struct.pack("<i", _check_int32(value, label))
    raise DataTableError(
        f"unsupported MapProperty element type {type_name!r} for {label}"
    )


def _translate_map_body(
    pkg: _Package,
    prop: DataTableProperty,
    wire: _PropertyWire | None,
    data: bytes,
) -> bytes:
    key_type = prop.key_type
    value_type = prop.value_type
    if not isinstance(key_type, str) or not isinstance(value_type, str):
        raise DataTableError("MapProperty requires key_type and value_type")
    if (
        key_type not in _MAP_SCALAR_TYPES
        or value_type not in _MAP_SCALAR_TYPES
    ):
        raise DataTableError(
            "cannot copy an opaque MapProperty between packages whose key/value "
            "types may contain package-local names or object indices"
        )
    if key_type == "ObjectProperty" or value_type == "ObjectProperty":
        raise DataTableError(
            "cannot copy an ObjectProperty map between packages: object "
            "indices are package-local"
        )
    if (
        key_type in _MAP_CROSS_PACKAGE_SAFE_TYPES
        and value_type in _MAP_CROSS_PACKAGE_SAFE_TYPES
    ):
        return data
    source = wire.package if wire is not None else None
    if not isinstance(source, _Package):
        raise DataTableError(
            "cannot translate FName-backed MapProperty entries without the "
            "source package name map"
        )
    reader = _Reader(data)
    count = reader.i32()
    if count < 0 or count > _MAX_COLLECTION_ENTRIES:
        raise DataTableError("invalid MapProperty entry count")
    chunks = [struct.pack("<i", count)]
    for _ in range(count):
        key_start = reader.pos
        key_value = _read_map_scalar_value(
            source, reader, key_type, "map key"
        )
        key_raw = data[key_start : reader.pos]
        if key_type in _MAP_FNAME_TYPES:
            key_raw = _write_map_scalar_value(
                pkg, key_value, key_type, "map key"
            )
        value_start = reader.pos
        value_value = _read_map_scalar_value(
            source, reader, value_type, "map value"
        )
        value_raw = data[value_start : reader.pos]
        if value_type in _MAP_FNAME_TYPES:
            value_raw = _write_map_scalar_value(
                pkg, value_value, value_type, "map value"
            )
        chunks.append(key_raw)
        chunks.append(value_raw)
    if reader.pos != len(data):
        raise DataTableError("MapProperty body has trailing bytes")
    return b"".join(chunks)


def _array_element_reader(pkg: _Package, reader: _Reader, inner_type: str) -> object:
    if inner_type == "IntProperty":
        return reader.i32()
    if inner_type == "FloatProperty":
        return reader.f32()
    if inner_type == "BoolProperty":
        return reader.bool_byte()
    if inner_type == "ByteProperty":
        return reader.u8()
    if inner_type in ("EnumProperty", "NameProperty"):
        return pkg.read_fname(reader).display
    if inner_type == "StrProperty":
        return _read_fstring(reader)
    if inner_type == "SoftObjectProperty":
        return _decode_soft_object(pkg, reader)
    if inner_type == "TextProperty":
        return _decode_text(pkg, reader)
    if inner_type == "ObjectProperty":
        return reader.i32()
    raise DataTableError(f"unsupported DataTable array element type: {inner_type!r}")


def _array_element_writer(
    pkg: _Package, value: object, inner_type: str, label: str
) -> bytes:
    if inner_type == "IntProperty":
        return struct.pack("<i", _check_int32(value, label))
    if inner_type == "FloatProperty":
        return struct.pack("<f", _check_float(value, label))
    if inner_type == "BoolProperty":
        if not isinstance(value, bool):
            raise DataTableError(f"{label} must be a boolean")
        return bytes([1 if value else 0])
    if inner_type == "ByteProperty":
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 255:
            raise DataTableError(f"{label} must be an unsigned byte")
        return bytes([value])
    if inner_type in ("EnumProperty", "NameProperty"):
        return pkg.fname_bytes(value, label)
    if inner_type == "StrProperty":
        return _write_fstring(value, label)
    if inner_type == "SoftObjectProperty":
        return _encode_soft_object(pkg, value)
    if inner_type == "TextProperty":
        return _encode_text(pkg, value)
    if inner_type == "ObjectProperty":
        return struct.pack("<i", _check_int32(value, label))
    raise DataTableError(f"unsupported DataTable array element type: {inner_type!r}")


def _decode_struct_value(
    pkg: _Package, reader: _Reader, struct_type: str, end: int
) -> object:
    if struct_type in _NATIVE_STRUCTS:
        value = _decode_native_struct(reader, struct_type)
        if reader.pos != end:
            raise DataTableError(f"native struct {struct_type!r} has an unexpected size")
        return value
    properties: list[DataTableProperty] = []
    while True:
        prop = _decode_property(pkg, reader)
        if prop is None:
            break
        properties.append(prop)
    if reader.pos != end:
        raise DataTableError(f"struct {struct_type!r} body has trailing bytes")
    return DataTableStruct(struct_type, tuple(properties))


def _decode_property(pkg: _Package, reader: _Reader) -> DataTableProperty | None:
    tag = _read_tag(pkg, reader)
    if tag is None:
        return None
    body_bytes = reader.data[tag.body_pos : tag.end]
    body = _Reader(reader.data, tag.body_pos, tag.end)
    array_struct: _ArrayStructWire | None = None
    array_element_raw: tuple[bytes, ...] | None = None
    if tag.type_name == "IntProperty":
        value: object = body.i32()
    elif tag.type_name == "FloatProperty":
        value = body.f32()
    elif tag.type_name == "BoolProperty":
        if tag.size != 0:
            raise DataTableError("BoolProperty must not have a body")
        value = bool(tag.bool_value)
    elif tag.type_name == "EnumProperty":
        value = pkg.read_fname(body).display
    elif tag.type_name == "NameProperty":
        value = pkg.read_fname(body).display
    elif tag.type_name == "StrProperty":
        value = _read_fstring(body)
    elif tag.type_name == "TextProperty":
        value = _decode_text(pkg, body)
    elif tag.type_name == "SoftObjectProperty":
        value = _decode_soft_object(pkg, body)
    elif tag.type_name == "ObjectProperty":
        value = body.i32()
    elif tag.type_name == "ByteProperty":
        if tag.size == 1:
            value = body.u8()
        elif tag.size == 8:
            value = pkg.read_fname(body).display
        else:
            raise DataTableError("ByteProperty has an unexpected body size")
    elif tag.type_name == "StructProperty":
        if tag.struct_type is None:
            raise DataTableError("StructProperty tag is missing its struct type")
        value = _decode_struct_value(pkg, body, tag.struct_type, tag.end)
    elif tag.type_name == "ArrayProperty":
        if tag.inner_type is None:
            raise DataTableError("ArrayProperty tag is missing its inner type")
        inner_type = tag.inner_type
        count = body.i32()
        if count < 0 or count > _MAX_COLLECTION_ENTRIES:
            raise DataTableError("invalid DataTable array length")
        items: list[object] = []
        element_raws: list[bytes] = []
        if inner_type == "StructProperty":
            if count == 0 and body.pos == tag.end:
                value = ()
            else:
                name_wire = pkg.read_fname(body)
                type_wire = pkg.read_fname(body)
                length = body.i64()
                struct_wire = pkg.read_fname(body)
                guid = body.guid()
                tail_start = body.pos
                if body.bool_byte():
                    body.guid()
                guid_tail = body.data[tail_start : body.pos]
                array_struct = _ArrayStructWire(
                    name_wire, type_wire, struct_wire, guid, guid_tail
                )
                if name_wire.display == "None" or type_wire.display == "None":
                    if count != 0 or body.pos != tag.end:
                        raise DataTableError("invalid empty struct array layout")
                    value = ()
                else:
                    if type_wire.display != "StructProperty":
                        raise DataTableError(
                            "struct array inner tag type must be StructProperty"
                        )
                    struct_type = struct_wire.display
                    element_start = body.pos
                    if struct_type in _NATIVE_STRUCTS:
                        for _ in range(count):
                            raw_start = body.pos
                            items.append(_decode_native_struct(body, struct_type))
                            element_raws.append(
                                body.data[raw_start : body.pos]
                            )
                    elif length < 0:
                        raise DataTableError("struct array has a negative length")
                    else:
                        for _ in range(count):
                            raw_start = body.pos
                            element_properties: list[DataTableProperty] = []
                            while True:
                                item = _decode_property(pkg, body)
                                if item is None:
                                    break
                                element_properties.append(item)
                            items.append(
                                DataTableStruct(struct_type, tuple(element_properties))
                            )
                            element_raws.append(
                                body.data[raw_start : body.pos]
                            )
                    if body.pos - element_start != length:
                        raise DataTableError("struct array length does not match its elements")
                    value = tuple(items)
        else:
            for _ in range(count):
                raw_start = body.pos
                items.append(_array_element_reader(pkg, body, inner_type))
                element_raws.append(body.data[raw_start : body.pos])
            value = tuple(items)
        array_element_raw = tuple(element_raws)
    elif tag.type_name == "MapProperty":
        body.pos = tag.end
        value = DataTableOpaque(body_bytes)
    else:  # pragma: no cover - rejected by _read_tag
        raise DataTableError(f"unsupported DataTable property type: {tag.type_name!r}")
    if body.pos != tag.end:
        raise DataTableError(
            f"DataTable property {tag.name.display!r} ({tag.type_name}) has trailing bytes"
        )
    reader.pos = tag.end
    raw = reader.data[tag.start : tag.end]
    prefix = reader.data[tag.start : tag.start + 16]
    tail = reader.data[tag.start + 20 : tag.body_pos]
    prop = DataTableProperty(
        name=tag.name.display,
        type=tag.type_name,
        value=value,
        array_index=tag.array_index,
        enum_type=tag.enum_type,
        struct_type=tag.struct_type,
        inner_type=tag.inner_type,
        key_type=tag.key_type,
        value_type=tag.value_type,
        _wire=None,
    )
    wire = _PropertyWire(
        raw=raw,
        prefix=prefix,
        tail=tail,
        body=body_bytes,
        snapshot=_property_state(prop),
        source_digest=pkg.digest,
        array_struct=array_struct,
        array_element_raw=array_element_raw,
        package=pkg,
    )
    return DataTableProperty(
        name=prop.name,
        type=prop.type,
        value=prop.value,
        array_index=prop.array_index,
        enum_type=prop.enum_type,
        struct_type=prop.struct_type,
        inner_type=prop.inner_type,
        key_type=prop.key_type,
        value_type=prop.value_type,
        _wire=wire,
    )


_NATIVE_STRUCT_CLASSES = {
    "Vector": DataTableVector,
    "Rotator": DataTableRotator,
    "Quat": DataTableQuat,
    "LinearColor": DataTableLinearColor,
    "Color": DataTableColor,
}


def _pack_floats(values: tuple[object, ...], label: str) -> bytes:
    return struct.pack(
        f"<{len(values)}f",
        *(_check_float(item, f"{label} component") for item in values),
    )


def _encode_native_struct(value: object, struct_type: str) -> bytes:
    expected = _NATIVE_STRUCT_CLASSES.get(struct_type)
    if expected is None:
        raise DataTableError(f"unknown native struct type: {struct_type!r}")
    if not isinstance(value, expected):
        raise DataTableError(
            f"{struct_type} struct value must be a {expected.__name__}"
        )
    if struct_type == "Vector":
        return _pack_floats((value.x, value.y, value.z), "vector")
    if struct_type == "Rotator":
        return _pack_floats((value.pitch, value.yaw, value.roll), "rotator")
    if struct_type == "Quat":
        return _pack_floats((value.x, value.y, value.z, value.w), "quat")
    if struct_type == "LinearColor":
        return _pack_floats((value.r, value.g, value.b, value.a), "linear color")
    if struct_type == "Color":
        return struct.pack("<I", _check_u32(value.argb, "color argb"))
    raise DataTableError(f"unknown native struct type: {struct_type!r}")


def _encode_struct_property(
    pkg: _Package, prop: DataTableProperty, wire: _PropertyWire | None
) -> bytes:
    if not isinstance(prop.struct_type, str) or not prop.struct_type:
        raise DataTableError("StructProperty requires struct_type")
    if prop.struct_type in _NATIVE_STRUCTS:
        return _encode_native_struct(prop.value, prop.struct_type)
    value = prop.value
    if not isinstance(value, DataTableStruct):
        raise DataTableError("tagged struct value must be a DataTableStruct")
    if value.struct_type != prop.struct_type:
        raise DataTableError(
            f"struct value type {value.struct_type!r} does not match property {prop.struct_type!r}"
        )
    chunks = [_encode_property(pkg, item) for item in value.properties]
    chunks.append(pkg.none_bytes())
    return b"".join(chunks)


def _encode_array_property(
    pkg: _Package, prop: DataTableProperty, wire: _PropertyWire | None
) -> bytes:
    if not isinstance(prop.inner_type, str) or not prop.inner_type:
        raise DataTableError("ArrayProperty requires inner_type")
    if not isinstance(prop.value, tuple):
        raise DataTableError("ArrayProperty value must be a tuple")
    values = prop.value
    inner_type = prop.inner_type
    same_package = wire is not None and wire.source_digest == pkg.digest
    old_values = (
        wire.snapshot[-1]
        if wire is not None and isinstance(wire.snapshot[-1], tuple)
        else ()
    )
    raw_elements = (
        wire.array_element_raw
        if same_package and wire is not None
        else None
    )

    def unchanged_element(index: int, item: object) -> bytes | None:
        if (
            raw_elements is not None
            and index < len(raw_elements)
            and index < len(old_values)
            and _wire_state_equal(item, old_values[index])
        ):
            return raw_elements[index]
        return None

    if inner_type == "StructProperty":
        if prop.struct_type is not None and not isinstance(prop.struct_type, str):
            raise DataTableError("ArrayProperty struct_type must be a string or None")
        if prop.struct_type is None:
            if wire is not None and wire.array_struct is not None:
                struct_type = wire.array_struct.struct_type.display
            elif values and isinstance(values[0], DataTableStruct):
                struct_type = values[0].struct_type
            else:
                raise DataTableError(
                    "struct array property requires struct_type when edited"
                )
        else:
            struct_type = prop.struct_type
        elements = bytearray()
        if struct_type in _NATIVE_STRUCTS:
            expected = _NATIVE_STRUCT_CLASSES[struct_type]
            for index, item in enumerate(values):
                raw = unchanged_element(index, item)
                if raw is not None:
                    elements.extend(raw)
                    continue
                if not isinstance(item, expected):
                    raise DataTableError(
                        f"array element {index} does not match struct type {struct_type!r}"
                    )
                elements.extend(_encode_native_struct(item, struct_type))
        else:
            for index, item in enumerate(values):
                raw = unchanged_element(index, item)
                if raw is not None:
                    elements.extend(raw)
                    continue
                if not isinstance(item, DataTableStruct):
                    raise DataTableError(
                        f"array element {index} must be a DataTableStruct"
                    )
                if item.struct_type != struct_type:
                    raise DataTableError(
                        f"array element {index} type {item.struct_type!r} does not match {struct_type!r}"
                    )
                for child in item.properties:
                    elements.extend(_encode_property(pkg, child))
                elements.extend(pkg.none_bytes())
        count = len(values)
        chunks = [struct.pack("<i", count)]
        original_array = wire.array_struct if wire is not None else None
        if count > 0 or original_array is not None:
            if (
                same_package
                and original_array is not None
                and original_array.name.display != "None"
                and prop.name == original_array.name.display
            ):
                name_bytes = original_array.name.raw
            else:
                name_bytes = pkg.fname_bytes(prop.name, "array inner name")
            if (
                same_package
                and original_array is not None
                and original_array.type.display == "StructProperty"
            ):
                type_bytes = original_array.type.raw
            else:
                type_bytes = pkg.fname_bytes("StructProperty", "array inner type")
            if (
                same_package
                and original_array is not None
                and struct_type == original_array.struct_type.display
            ):
                struct_bytes = original_array.struct_type.raw
            else:
                struct_bytes = pkg.fname_bytes(struct_type, "array struct type")
            guid = original_array.guid if original_array is not None else b"\x00" * 16
            guid_tail = (
                original_array.guid_tail if original_array is not None else b"\x00"
            )
            chunks.append(name_bytes)
            chunks.append(type_bytes)
            chunks.append(struct.pack("<q", len(elements)))
            chunks.append(struct_bytes)
            chunks.append(guid)
            chunks.append(guid_tail)
        chunks.append(bytes(elements))
        return b"".join(chunks)
    chunks = [struct.pack("<i", len(values))]
    for index, item in enumerate(values):
        raw = unchanged_element(index, item)
        if raw is not None:
            chunks.append(raw)
        else:
            chunks.append(
                _array_element_writer(
                    pkg, item, inner_type, f"array element {index}"
                )
            )
    return b"".join(chunks)


def _encode_body(
    pkg: _Package, prop: DataTableProperty, wire: _PropertyWire | None
) -> bytes:
    kind = prop.type
    value = prop.value
    if kind == "IntProperty":
        return struct.pack("<i", _check_int32(value, "IntProperty value"))
    if kind == "FloatProperty":
        return struct.pack("<f", _check_float(value, "FloatProperty value"))
    if kind == "BoolProperty":
        if not isinstance(value, bool):
            raise DataTableError("BoolProperty value must be a boolean")
        return b""
    if kind in ("EnumProperty", "NameProperty"):
        return pkg.fname_bytes(value, f"{kind} value")
    if kind == "StrProperty":
        return _write_fstring(value, "StrProperty value")
    if kind == "TextProperty":
        return _encode_text(pkg, value)
    if kind == "SoftObjectProperty":
        return _encode_soft_object(pkg, value)
    if kind == "ObjectProperty":
        return struct.pack("<i", _check_int32(value, "ObjectProperty value"))
    if kind == "ByteProperty":
        if isinstance(value, str):
            if wire is not None and len(wire.body) != 8:
                raise DataTableError("ByteProperty was not an FName-backed enum")
            return pkg.fname_bytes(value, "ByteProperty value")
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 255:
            raise DataTableError("ByteProperty value must be an unsigned byte")
        if wire is not None and len(wire.body) != 1:
            raise DataTableError("ByteProperty was not a byte-backed value")
        return bytes([value])
    if kind == "StructProperty":
        return _encode_struct_property(pkg, prop, wire)
    if kind == "ArrayProperty":
        return _encode_array_property(pkg, prop, wire)
    if kind == "MapProperty":
        if not isinstance(value, DataTableOpaque):
            raise DataTableError("MapProperty value must be a DataTableOpaque body")
        if not isinstance(value.data, bytes):
            raise DataTableError("opaque property data must be bytes")
        if wire is not None and wire.source_digest != pkg.digest:
            return _translate_map_body(pkg, prop, wire, value.data)
        return value.data
    raise DataTableError(f"unsupported DataTable property type: {kind!r}")


def _serialize_property_from_model(
    pkg: _Package, prop: DataTableProperty, wire: _PropertyWire | None
) -> bytes:
    name_bytes = pkg.fname_bytes(prop.name, "property name")
    type_bytes = pkg.fname_bytes(prop.type, "property type")
    body = _encode_body(pkg, prop, wire)
    tail = bytearray(struct.pack("<i", prop.array_index))
    if prop.type == "StructProperty":
        if not isinstance(prop.struct_type, str) or not prop.struct_type:
            raise DataTableError("StructProperty requires struct_type")
        tail.extend(pkg.fname_bytes(prop.struct_type, "struct type"))
        tail.extend(b"\x00" * 16)
        tail.append(0)
    elif prop.type == "BoolProperty":
        if not isinstance(prop.value, bool):
            raise DataTableError("BoolProperty value must be a boolean")
        tail.append(1 if prop.value else 0)
        tail.append(0)
    elif prop.type in ("ByteProperty", "EnumProperty"):
        enum_type = prop.enum_type if prop.enum_type is not None else "None"
        tail.extend(pkg.fname_bytes(enum_type, "enum type"))
        tail.append(0)
    elif prop.type == "ArrayProperty":
        if not isinstance(prop.inner_type, str) or not prop.inner_type:
            raise DataTableError("ArrayProperty requires inner_type")
        tail.extend(pkg.fname_bytes(prop.inner_type, "array inner type"))
        tail.append(0)
    elif prop.type == "MapProperty":
        if not isinstance(prop.key_type, str) or not isinstance(prop.value_type, str):
            raise DataTableError("MapProperty requires key_type and value_type")
        tail.extend(pkg.fname_bytes(prop.key_type, "map key type"))
        tail.extend(pkg.fname_bytes(prop.value_type, "map value type"))
        tail.append(0)
    else:
        tail.append(0)
    return (
        name_bytes
        + type_bytes
        + struct.pack("<i", len(body))
        + bytes(tail)
        + body
    )


def _check_cross_package_property(prop: DataTableProperty) -> None:
    """Reject cross-package references that cannot be translated safely."""
    if prop.type == "ObjectProperty":
        raise DataTableError(
            "cannot copy ObjectProperty between packages: object indices are package-local"
        )
    if prop.type == "ArrayProperty" and prop.inner_type == "ObjectProperty":
        raise DataTableError(
            "cannot copy ObjectProperty arrays between packages: "
            "object indices are package-local"
        )
    if prop.type == "MapProperty":
        if (
            prop.key_type not in _MAP_SCALAR_TYPES
            or prop.value_type not in _MAP_SCALAR_TYPES
        ):
            raise DataTableError(
                "cannot copy an opaque MapProperty between packages whose "
                "key/value types may contain package-local names or object "
                "indices"
            )
        if (
            prop.key_type == "ObjectProperty"
            or prop.value_type == "ObjectProperty"
        ):
            raise DataTableError(
                "cannot copy an ObjectProperty map between packages: object "
                "indices are package-local"
            )


def _nested_properties(prop: DataTableProperty) -> tuple[DataTableProperty, ...]:
    value = prop.value
    if prop.type == "StructProperty" and isinstance(value, DataTableStruct):
        return value.properties
    if (
        prop.type == "ArrayProperty"
        and prop.inner_type == "StructProperty"
        and isinstance(value, tuple)
    ):
        nested: list[DataTableProperty] = []
        for item in value:
            if isinstance(item, DataTableStruct):
                nested.extend(item.properties)
        return tuple(nested)
    return ()


def _validate_nested_provenance(pkg: _Package, prop: DataTableProperty) -> None:
    for child in _nested_properties(prop):
        wire = child._wire
        if wire is not None and wire.source_digest != pkg.digest:
            _check_cross_package_property(child)
        _validate_nested_provenance(pkg, child)


def _encode_property(pkg: _Package, prop: DataTableProperty) -> bytes:
    if not isinstance(prop, DataTableProperty):
        raise DataTableError("DataTable row properties must be DataTableProperty values")
    wire = prop._wire
    state = _property_state(prop)
    if wire is not None:
        if _property_metadata(prop) != wire.snapshot[:-1]:
            raise DataTableError(
                "editing DataTable property metadata is not supported; only values may change"
            )
        if wire.source_digest == pkg.digest:
            if _wire_state_equal(state, wire.snapshot):
                _validate_nested_provenance(pkg, prop)
                return wire.raw
            body = _encode_body(pkg, prop, wire)
            tail = wire.tail
            if prop.type == "BoolProperty":
                if len(tail) < 5:
                    raise DataTableError("BoolProperty tag is truncated")
                tail = tail[:4] + bytes([1 if prop.value else 0]) + tail[5:]
            return wire.prefix + struct.pack("<i", len(body)) + tail + body
        # Raw decoded wire bytes contain source-package FName indices and object
        # indices. Rebuild FName references with the destination name table and
        # reject package-local object references that cannot be translated.
        _check_cross_package_property(prop)
        return _serialize_property_from_model(pkg, prop, wire)
    return _serialize_property_from_model(pkg, prop, None)


@dataclass(frozen=True)
class _DecodedBundle:
    package: _Package
    table: DataTable
    uasset_path: str
    uexp_path: str
    uexp_prefix: bytes
    uexp_suffix: bytes
    export_prefix: bytes
    export_payload_size: int
    uasset: bytes
    uexp: bytes


def _split_bundle(bundle: AssetBundle) -> tuple[str, str, bytes, bytes]:
    if not isinstance(bundle, AssetBundle):
        raise DataTableError("bundle must be an AssetBundle")
    uasset_paths = [path for path in bundle.paths if path.endswith(".uasset")]
    uexp_paths = [path for path in bundle.paths if path.endswith(".uexp")]
    if len(bundle.files) != 2 or len(uasset_paths) != 1 or len(uexp_paths) != 1:
        raise DataTableError(
            "a DataTable bundle must contain exactly one .uasset and one .uexp file"
        )
    uasset_path = uasset_paths[0]
    uexp_path = uexp_paths[0]
    if uasset_path[: -len(".uasset")] != uexp_path[: -len(".uexp")]:
        raise DataTableError("DataTable .uasset and .uexp files must share a stem")
    return (
        uasset_path,
        uexp_path,
        bundle.files[uasset_path],
        bundle.files[uexp_path],
    )


def _decode_bundle(bundle: AssetBundle) -> _DecodedBundle:
    uasset_path, uexp_path, uasset, uexp = _split_bundle(bundle)
    pkg = _Package(uasset)
    export = pkg.export
    serial_size = int(export["serial_size"])
    serial_offset = int(export["serial_offset"])
    if serial_offset < len(uasset):
        raise DataTableError(
            "export serial offset points inside the .uasset header"
        )
    uexp_start = serial_offset - len(uasset)
    if uexp_start + serial_size > len(uexp):
        raise DataTableError("DataTable export data is truncated in .uexp")
    uexp_suffix = uexp[uexp_start + serial_size :]
    if uexp_suffix != _PACKAGE_FILE_TAG:
        raise DataTableError("DataTable .uexp is missing its package file tag")
    payload = uexp[uexp_start : uexp_start + serial_size]
    reader = _Reader(payload)

    row_struct_property: _Tag | None = None
    while True:
        tag = _read_tag(pkg, reader)
        if tag is None:
            break
        if tag.name.display == "RowStruct":
            row_struct_property = tag
        reader.pos = tag.end
    if row_struct_property is None:
        raise DataTableError("DataTable export has no RowStruct property")
    if row_struct_property.type_name != "ObjectProperty" or row_struct_property.size != 4:
        raise DataTableError("DataTable RowStruct property is malformed")
    row_struct_reader = _Reader(payload, row_struct_property.body_pos, row_struct_property.end)
    import_index = row_struct_reader.i32()
    if import_index >= 0:
        raise DataTableError("DataTable RowStruct must reference an import")
    resolved_import = -import_index - 1
    if not 0 <= resolved_import < len(pkg.imports):
        raise DataTableError("DataTable RowStruct references an out-of-range import")
    row_struct = str(pkg.imports[resolved_import]["object_name"])

    if not (int(export["flags"]) & _RF_CLASS_DEFAULT_OBJECT):
        has_object_guid = reader.i32()
        if has_object_guid not in (0, 1):
            raise DataTableError("invalid export ObjectGuid flag in DataTable")
        if has_object_guid:
            reader.guid()
    export_prefix = payload[: reader.pos]
    num_rows = reader.i32()
    if num_rows < 0 or num_rows > _MAX_COLLECTION_ENTRIES:
        raise DataTableError("invalid DataTable row count")
    rows: list[DataTableRow] = []
    for _ in range(num_rows):
        row_name = pkg.read_fname(reader)
        row_properties: list[DataTableProperty] = []
        while True:
            prop = _decode_property(pkg, reader)
            if prop is None:
                break
            row_properties.append(prop)
        rows.append(
            DataTableRow(
                name=row_name.display,
                properties=tuple(row_properties),
                _name_wire=_RowNameWire(
                    display=row_name.display,
                    index=row_name.index,
                    number=row_name.number,
                    raw=row_name.raw,
                    source_digest=pkg.digest,
                ),
            )
        )
    if reader.pos != len(payload):
        raise DataTableError("DataTable export has trailing bytes after its rows")
    table = DataTable(row_struct=row_struct, rows=tuple(rows))
    return _DecodedBundle(
        package=pkg,
        table=table,
        uasset_path=uasset_path,
        uexp_path=uexp_path,
        uexp_prefix=uexp[:uexp_start],
        uexp_suffix=uexp_suffix,
        export_prefix=export_prefix,
        export_payload_size=serial_size,
        uasset=uasset,
        uexp=uexp,
    )


def _encode_row_name(pkg: _Package, row: DataTableRow) -> bytes:
    wire = row._name_wire
    if (
        wire is not None
        and wire.source_digest == pkg.digest
        and row.name == wire.display
    ):
        return wire.raw
    return pkg.fname_bytes(row.name, "row name")


class DataTableCodec:
    """Decode and re-encode UE4.27 ``DataTable`` ``.uasset``/``.uexp`` pairs."""

    codec_id = "record.datatable"
    api_version = API_VERSION

    def decode(self, bundle: AssetBundle) -> DataTable:
        return _decode_bundle(bundle).table

    def encode(self, value: DataTable, original: AssetBundle) -> AssetBundle:
        if not isinstance(value, DataTable):
            raise DataTableError("DataTable encode value must be a DataTable")
        decoded = _decode_bundle(original)
        if value.row_struct != decoded.table.row_struct:
            raise DataTableError(
                "changing a DataTable's row struct is not supported"
            )
        pkg = decoded.package
        chunks = [decoded.export_prefix]
        chunks.append(struct.pack("<i", len(value.rows)))
        seen_names: set[str] = set()
        for row in value.rows:
            if row.name in seen_names:
                raise DataTableError(f"duplicate DataTable row name: {row.name!r}")
            seen_names.add(row.name)
            chunks.append(_encode_row_name(pkg, row))
            for prop in row.properties:
                chunks.append(_encode_property(pkg, prop))
            chunks.append(pkg.none_bytes())
        new_payload = b"".join(chunks)
        new_uexp = (
            decoded.uexp_prefix
            + new_payload
            + decoded.uexp_suffix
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
    "DataTable",
    "DataTableCodec",
    "DataTableColor",
    "DataTableError",
    "DataTableLinearColor",
    "DataTableOpaque",
    "DataTableProperty",
    "DataTableQuat",
    "DataTableRotator",
    "DataTableRow",
    "DataTableSoftObject",
    "DataTableStruct",
    "DataTableText",
    "DataTableVector",
]
