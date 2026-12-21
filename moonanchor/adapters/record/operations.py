"""Declarative operation handlers for Record DataTable bundles."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import lru_cache
import math
import struct

from ...contracts import API_VERSION, ModOperation
from .data_asset import DataAsset
from .datatable import (
    DataTable,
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
    _fname_display as _datatable_fname_display,
    _Reader as _DataTableReader,
    _read_fstring as _read_datatable_fstring,
    _write_fstring as _write_datatable_fstring,
)
from .locres import (
    LocResEntry,
    LocResError,
    LocResFile,
    LocResNamespace,
    LocResString,
    _locres_key_hash,
    _str_crc32,
)


class DataTableOperationError(DataTableError):
    """Raised when a declarative DataTable operation is invalid or unsupported."""


class LocResOperationError(LocResError):
    """Raised when a declarative locres operation is invalid or unsupported."""


def _validate_name(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise DataTableOperationError(
            f"{label} must be a non-empty string without NUL characters"
        )
    if _contains_surrogate(value):
        raise DataTableOperationError(
            f"{label} must not contain surrogate characters"
        )
    return value


def _validate_array_index(value: object) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= 0x7FFFFFFF
    ):
        raise DataTableOperationError(
            "array_index must be a nonnegative signed 32-bit integer"
        )
    return value


def _cell(
    value: object, row_name: str, prop_name: str, array_index: int, *, op_name: str
) -> tuple[DataTableRow, DataTableProperty]:
    if not isinstance(value, DataTable):
        raise DataTableOperationError(
            f"{op_name} requires a decoded DataTable value"
        )
    row = value.row(row_name)
    if row is None:
        raise DataTableOperationError(f"DataTable has no row named {row_name!r}")
    prop = row.get(prop_name, array_index)
    if prop is None:
        raise DataTableOperationError(
            f"DataTable row {row_name!r} has no property {prop_name!r} "
            f"at array index {array_index}"
        )
    return row, prop


def _replace_property(
    value: DataTable,
    row: DataTableRow,
    old_prop: DataTableProperty,
    new_prop: DataTableProperty,
) -> DataTable:
    updated_row = replace(
        row,
        properties=tuple(
            new_prop if item is old_prop else item for item in row.properties
        ),
    )
    return replace(
        value,
        rows=tuple(updated_row if item is row else item for item in value.rows),
    )


def _finite_float32(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DataTableOperationError(f"{label} must be a finite number")
    try:
        number = float(value)
    except (OverflowError, ValueError) as exc:
        raise DataTableOperationError(f"{label} must be a finite number") from exc
    if not math.isfinite(number):
        raise DataTableOperationError(f"{label} must be a finite number")
    try:
        canonical = struct.unpack("<f", struct.pack("<f", number))[0]
    except (OverflowError, struct.error) as exc:
        raise DataTableOperationError(
            f"{label} must fit in a finite 32-bit float"
        ) from exc
    if not math.isfinite(canonical):
        raise DataTableOperationError(
            f"{label} must fit in a finite 32-bit float"
        )
    return canonical


def _coerce_scalar(
    prop: DataTableProperty, value: object, *, op_name: str
) -> object:
    kind = prop.type
    if kind == "IntProperty":
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not -(2**31) <= value < 2**31
        ):
            raise DataTableOperationError(
                "IntProperty cell value must be a signed 32-bit integer"
            )
        return value
    if kind == "FloatProperty":
        return _finite_float32(value, "FloatProperty cell value")
    if kind == "BoolProperty":
        if not isinstance(value, bool):
            raise DataTableOperationError(
                "BoolProperty cell value must be a boolean"
            )
        return value
    if kind == "StrProperty":
        if not isinstance(value, str):
            raise DataTableOperationError(
                "StrProperty cell value must be a string"
            )
        if "\x00" in value:
            raise DataTableOperationError(
                "StrProperty cell value must not contain NUL characters"
            )
        if _contains_surrogate(value):
            raise DataTableOperationError(
                "StrProperty cell value must not contain surrogate characters"
            )
        return value
    if kind in ("NameProperty", "EnumProperty"):
        if not isinstance(value, str) or not value or "\x00" in value:
            raise DataTableOperationError(
                f"{kind} cell value must be a non-empty string without NUL characters"
            )
        if _contains_surrogate(value):
            raise DataTableOperationError(
                f"{kind} cell value must not contain surrogate characters"
            )
        return value
    if kind == "ByteProperty":
        if isinstance(prop.value, str):
            if not isinstance(value, str) or not value or "\x00" in value:
                raise DataTableOperationError(
                    "ByteProperty enum cell value must be a non-empty string"
                )
            if _contains_surrogate(value):
                raise DataTableOperationError(
                    "ByteProperty enum cell value must not contain surrogate characters"
                )
            return value
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 0 <= value <= 255
        ):
            raise DataTableOperationError(
                "ByteProperty cell value must be an unsigned byte"
            )
        return value
    raise DataTableOperationError(
        f"{op_name} does not support editing {kind} properties"
    )


_MAX_ARRAY_ITEMS = 10_000_000
_MAX_MAP_ENTRIES = 10_000_000
_MAX_DECLARATIVE_DEPTH = 64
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
_FNAME_MAP_TYPES = frozenset(
    {"EnumProperty", "NameProperty", "SoftObjectProperty"}
)
_SUPPORTED_ARRAY_ELEMENT_TYPES = frozenset(
    {
        "IntProperty",
        "FloatProperty",
        "BoolProperty",
        "ByteProperty",
        "EnumProperty",
        "NameProperty",
        "ObjectProperty",
        "SoftObjectProperty",
        "StrProperty",
        "TextProperty",
        "StructProperty",
    }
)


def _contains_surrogate(value: str) -> bool:
    return any(0xD800 <= ord(char) <= 0xDFFF for char in value)
_NATIVE_STRUCT_VALUE_TYPES = (
    (DataTableVector, "Vector"),
    (DataTableRotator, "Rotator"),
    (DataTableQuat, "Quat"),
    (DataTableLinearColor, "LinearColor"),
    (DataTableColor, "Color"),
)


def _validate_plain_value(
    value: object,
    *,
    op_name: str,
    label: str = "value",
    depth: int = 0,
) -> None:
    if depth > _MAX_DECLARATIVE_DEPTH:
        raise DataTableOperationError(
            f"{op_name} {label} is nested too deeply"
        )
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, str):
        if "\x00" in value:
            raise DataTableOperationError(
                f"{op_name} {label} must not contain NUL characters"
            )
        if _contains_surrogate(value):
            raise DataTableOperationError(
                f"{op_name} {label} must not contain surrogate characters"
            )
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise DataTableOperationError(
                f"{op_name} {label} must contain finite numbers"
            )
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str) or not key:
                raise DataTableOperationError(
                    f"{op_name} {label} object field names must be non-empty "
                    "strings"
                )
            if _contains_surrogate(key):
                raise DataTableOperationError(
                    f"{op_name} {label} object field names must not contain "
                    "surrogate characters"
                )
            _validate_plain_value(
                item,
                op_name=op_name,
                label=f"{label} field {key!r}",
                depth=depth + 1,
            )
        return
    if isinstance(value, (list, tuple)):
        if len(value) > _MAX_ARRAY_ITEMS:
            raise DataTableOperationError(
                f"{op_name} {label} has too many elements"
            )
        for index, item in enumerate(value):
            _validate_plain_value(
                item,
                op_name=op_name,
                label=f"{label} element {index}",
                depth=depth + 1,
            )
        return
    raise DataTableOperationError(f"{op_name} {label} must be plain JSON data")


def _coerce_text_value(
    prop: DataTableProperty, value: object, *, op_name: str
) -> DataTableText:
    if not isinstance(prop.value, DataTableText):
        raise DataTableOperationError(
            f"{op_name} requires a decoded FText value"
        )
    spec = _parse_text_value(value, op_name=op_name)
    return _text_from_spec(spec, prop.value.flags, op_name=op_name)


def _array_struct_type(
    prop: DataTableProperty, values: tuple[object, ...]
) -> str | None:
    wire = prop._wire
    if wire is not None and wire.array_struct is not None:
        display = wire.array_struct.struct_type.display
        if display and display != "None":
            return display
    if isinstance(prop.struct_type, str) and prop.struct_type:
        return prop.struct_type
    for item in values:
        if isinstance(item, DataTableStruct):
            return item.struct_type
        for cls, type_name in _NATIVE_STRUCT_VALUE_TYPES:
            if isinstance(item, cls):
                return type_name
    return None


def _property_package(prop: DataTableProperty) -> object | None:
    wire = prop._wire
    return wire.package if wire is not None else None


def _validate_text_string(
    value: object, label: str, *, op_name: str, allow_empty: bool
) -> str:
    if not isinstance(value, str):
        raise DataTableOperationError(f"{op_name} {label} must be a string")
    if not allow_empty and not value:
        raise DataTableOperationError(
            f"{op_name} {label} must be a non-empty string"
        )
    if "\x00" in value:
        raise DataTableOperationError(
            f"{op_name} {label} must not contain NUL characters"
        )
    if _contains_surrogate(value):
        raise DataTableOperationError(
            f"{op_name} {label} must not contain surrogate characters"
        )
    return value


def _parse_soft_object_spec(
    value: object, *, op_name: str, label: str
) -> tuple[str, str]:
    if not isinstance(value, Mapping):
        raise DataTableOperationError(
            f"{op_name} {label} must be an object with asset_path and "
            "optional sub_path"
        )
    allowed = {"asset_path", "sub_path"}
    unknown = sorted(str(key) for key in value if key not in allowed)
    if unknown:
        raise DataTableOperationError(
            f"{op_name} {label} has unknown field(s): " + ", ".join(unknown)
        )
    if "asset_path" not in value:
        raise DataTableOperationError(
            f"{op_name} {label} is missing field(s): asset_path"
        )
    asset_path = _validate_text_string(
        value["asset_path"],
        f"{label} asset_path",
        op_name=op_name,
        allow_empty=False,
    )
    sub_path = _validate_text_string(
        value.get("sub_path", ""),
        f"{label} sub_path",
        op_name=op_name,
        allow_empty=True,
    )
    return asset_path, sub_path


def _resolve_fname_reference(
    pkg: object | None, value: str, label: str, *, op_name: str
) -> tuple[int, int, str]:
    if pkg is None:
        raise DataTableOperationError(
            f"{op_name} requires a decoded package name map to edit {label}"
        )
    try:
        index, number = pkg.resolve_fname(value, label)
    except DataTableError as exc:
        raise DataTableOperationError(
            f"{op_name} {label} is invalid: {exc}"
        ) from exc
    display = _datatable_fname_display(pkg.names[index], number)
    return index, number, display


def _validate_object_index(
    pkg: object | None, number: int, label: str, *, op_name: str
) -> int:
    if pkg is not None:
        import_count = getattr(pkg, "import_count", None)
        export_count = getattr(pkg, "export_count", None)
        if isinstance(import_count, int) and isinstance(export_count, int):
            if not (-import_count <= number <= export_count):
                raise DataTableOperationError(
                    f"{op_name} {label} {number} is outside the package "
                    f"import/export table range "
                    f"{-import_count}..{export_count}"
                )
    return number


def _coerce_object_reference(
    value: object, *, op_name: str, label: str, pkg: object | None = None
) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not -(2**31) <= value < 2**31
    ):
        raise DataTableOperationError(
            f"{op_name} {label} must be a signed 32-bit package-local "
            "object index"
        )
    return _validate_object_index(pkg, value, label, op_name=op_name)


def _coerce_soft_object(
    value: object, *, op_name: str, label: str, pkg: object | None = None
) -> DataTableSoftObject:
    asset_path, sub_path = _parse_soft_object_spec(
        value, op_name=op_name, label=label
    )
    if pkg is not None:
        _, _, asset_path = _resolve_fname_reference(
            pkg, asset_path, f"{label} asset_path", op_name=op_name
        )
    return DataTableSoftObject(asset_path, sub_path)


def _coerce_array_scalar(
    inner_type: str, value: object, *, label: str, op_name: str
) -> object:
    if inner_type == "IntProperty":
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not -(2**31) <= value < 2**31
        ):
            raise DataTableOperationError(
                f"{op_name} {label} must be a signed 32-bit integer"
            )
        return value
    if inner_type == "FloatProperty":
        return _finite_float32(value, f"{op_name} {label}")
    if inner_type == "BoolProperty":
        if not isinstance(value, bool):
            raise DataTableOperationError(
                f"{op_name} {label} must be a boolean"
            )
        return value
    if inner_type == "ByteProperty":
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 0 <= value <= 255
        ):
            raise DataTableOperationError(
                f"{op_name} {label} must be an unsigned byte"
            )
        return value
    if inner_type in ("EnumProperty", "NameProperty"):
        if not isinstance(value, str) or not value or "\x00" in value:
            raise DataTableOperationError(
                f"{op_name} {label} must be a non-empty string without NUL "
                "characters"
            )
        if _contains_surrogate(value):
            raise DataTableOperationError(
                f"{op_name} {label} must not contain surrogate characters"
            )
        return value
    if inner_type == "StrProperty":
        if not isinstance(value, str):
            raise DataTableOperationError(
                f"{op_name} {label} must be a string"
            )
        if "\x00" in value:
            raise DataTableOperationError(
                f"{op_name} {label} must not contain NUL characters"
            )
        if _contains_surrogate(value):
            raise DataTableOperationError(
                f"{op_name} {label} must not contain surrogate characters"
            )
        return value
    raise DataTableOperationError(
        f"{op_name} does not support ArrayProperty inner type "
        f"{inner_type!r}"
    )


def _coerce_tagged_struct(
    struct: DataTableStruct,
    value: object,
    *,
    op_name: str,
    data_asset: bool = False,
) -> DataTableStruct:
    if not isinstance(struct, DataTableStruct):
        raise DataTableOperationError(
            f"{op_name} requires a decoded DataTableStruct value"
        )
    if not isinstance(value, Mapping):
        raise DataTableOperationError(
            f"{op_name} struct {struct.struct_type!r} value must be an "
            "object keyed by field name"
        )
    properties = struct.properties
    if any(item.array_index != 0 for item in properties):
        raise DataTableOperationError(
            f"{op_name} cannot replace struct {struct.struct_type!r} with "
            "array-indexed fields as an object"
        )
    names = [item.name for item in properties]
    if len(set(names)) != len(names):
        raise DataTableOperationError(
            f"{op_name} cannot replace struct {struct.struct_type!r} with "
            "duplicate field names as an object"
        )
    expected = set(names)
    keys = set(value)
    missing = expected - keys
    if missing:
        raise DataTableOperationError(
            f"{op_name} struct {struct.struct_type!r} value is missing "
            "field(s): " + ", ".join(sorted(missing))
        )
    unknown = keys - expected
    if unknown:
        raise DataTableOperationError(
            f"{op_name} struct {struct.struct_type!r} value has unknown "
            "field(s): " + ", ".join(sorted(unknown))
        )
    updated = []
    for child in properties:
        if data_asset:
            coerced = _coerce_data_asset_property_value(
                child, value[child.name], op_name=op_name
            )
        else:
            coerced = _coerce_property_value(
                child, value[child.name], op_name=op_name
            )
        updated.append(replace(child, value=coerced))
    return DataTableStruct(struct.struct_type, tuple(updated))


def _coerce_array_property(
    prop: DataTableProperty,
    value: object,
    *,
    op_name: str,
    data_asset: bool = False,
) -> tuple[object, ...]:
    if prop.type != "ArrayProperty":
        raise DataTableOperationError(
            f"{op_name} requires an ArrayProperty cell, got {prop.type}"
        )
    if not isinstance(prop.inner_type, str) or not prop.inner_type:
        raise DataTableOperationError(
            f"{op_name} requires an ArrayProperty with an inner type"
        )
    if not isinstance(value, (list, tuple)):
        raise DataTableOperationError(
            f"{op_name} value must be a list of array elements"
        )
    if len(value) > _MAX_ARRAY_ITEMS:
        raise DataTableOperationError(
            f"{op_name} value has too many array elements"
        )
    if not isinstance(prop.value, tuple):
        raise DataTableOperationError(
            f"{op_name} requires a decoded ArrayProperty tuple value"
        )
    inner_type = prop.inner_type
    if inner_type not in _SUPPORTED_ARRAY_ELEMENT_TYPES:
        raise DataTableOperationError(
            f"{op_name} does not support ArrayProperty inner type "
            f"{inner_type!r}"
        )
    old_values = prop.value
    if inner_type == "StructProperty":
        struct_type = _array_struct_type(prop, old_values)
        if struct_type in _NATIVE_STRUCT_SPECS:
            return tuple(
                _coerce_native_struct(
                    struct_type, item, op_name=op_name
                )
                for item in value
            )
        template = next(
            (
                item
                for item in old_values
                if isinstance(item, DataTableStruct)
            ),
            None,
        )
        if template is None:
            if value:
                if struct_type is None:
                    raise DataTableOperationError(
                        f"{op_name} cannot edit a non-empty struct array "
                        "whose struct type is unknown"
                    )
                raise DataTableOperationError(
                    f"{op_name} cannot infer the fields of "
                    f"{struct_type!r} struct array elements from an empty "
                    "array"
                )
            return ()
        result = []
        for index, item in enumerate(value):
            base = (
                old_values[index]
                if index < len(old_values)
                and isinstance(old_values[index], DataTableStruct)
                else template
            )
            result.append(
                _coerce_tagged_struct(
                    base, item, op_name=op_name, data_asset=data_asset
                )
            )
        return tuple(result)
    result = []
    pkg = _property_package(prop)
    for index, item in enumerate(value):
        old_item = old_values[index] if index < len(old_values) else None
        label = f"array element {index}"
        if inner_type == "TextProperty":
            spec = _parse_text_value(item, op_name=op_name)
            old_flags = (
                old_item.flags
                if isinstance(old_item, DataTableText)
                else 0
            )
            result.append(
                _text_from_spec(spec, old_flags, op_name=op_name)
            )
        elif inner_type == "SoftObjectProperty":
            result.append(
                _coerce_soft_object(
                    item, op_name=op_name, label=label, pkg=pkg
                )
            )
        elif inner_type == "ObjectProperty":
            result.append(
                _coerce_object_reference(
                    item, op_name=op_name, label=label, pkg=pkg
                )
            )
        else:
            result.append(
                _coerce_array_scalar(
                    inner_type,
                    item,
                    label=label,
                    op_name=op_name,
                )
            )
    return tuple(result)


def _coerce_property_value(
    prop: DataTableProperty, value: object, *, op_name: str
) -> object:
    kind = prop.type
    if kind == "TextProperty":
        return _coerce_text_value(prop, value, op_name=op_name)
    if kind == "StructProperty":
        if prop.struct_type in _NATIVE_STRUCT_SPECS:
            return _coerce_native_struct(
                prop.struct_type, value, op_name=op_name
            )
        if not isinstance(prop.value, DataTableStruct):
            raise DataTableOperationError(
                f"{op_name} requires a decoded DataTableStruct value for "
                f"struct {prop.struct_type!r}"
            )
        return _coerce_tagged_struct(prop.value, value, op_name=op_name)
    if kind == "ArrayProperty":
        return _coerce_array_property(prop, value, op_name=op_name)
    return _coerce_scalar(prop, value, op_name=op_name)


def _require_data_asset(value: object, *, op_name: str) -> DataAsset:
    if not isinstance(value, DataAsset):
        raise DataTableOperationError(
            f"{op_name} requires a decoded DataAsset value"
        )
    if not isinstance(value.properties, tuple) or any(
        not isinstance(item, DataTableProperty)
        for item in value.properties
    ):
        raise DataTableOperationError(
            f"{op_name} requires a valid decoded DataAsset"
        )
    return value


_MAX_PROPERTY_PATH_STEPS = 64
_MAX_PROPERTY_PATH_CHARS = 1024


def _parse_property_path(
    path: object, *, op_name: str
) -> tuple[tuple[str, object], ...]:
    if not isinstance(path, str) or not path:
        raise DataTableOperationError(
            f"{op_name} path must be a non-empty string"
        )
    if len(path) > _MAX_PROPERTY_PATH_CHARS:
        raise DataTableOperationError(
            f"{op_name} path must be at most {_MAX_PROPERTY_PATH_CHARS} characters"
        )
    if "\x00" in path:
        raise DataTableOperationError(
            f"{op_name} path must not contain NUL characters"
        )
    if _contains_surrogate(path):
        raise DataTableOperationError(
            f"{op_name} path must not contain surrogate characters"
        )
    steps: list[tuple[str, object]] = []
    length = len(path)
    position = 0
    while position < length:
        start = position
        while position < length and path[position] not in ".[]":
            position += 1
        name = path[start:position]
        if not name:
            raise DataTableOperationError(
                f"{op_name} path has an empty field name at position {start}"
            )
        steps.append(("field", name))
        while position < length and path[position] == "[":
            end = path.find("]", position + 1)
            if end == -1:
                raise DataTableOperationError(
                    f"{op_name} path has an unclosed array index at position {position}"
                )
            raw_index = path[position + 1 : end]
            if not raw_index or not all(
                "0" <= char <= "9" for char in raw_index
            ):
                raise DataTableOperationError(
                    f"{op_name} path array index at position {position} must be "
                    "a nonnegative integer"
                )
            if len(raw_index) > 10:
                raise DataTableOperationError(
                    f"{op_name} path array index is out of range"
                )
            index = int(raw_index)
            if index > 0x7FFFFFFF:
                raise DataTableOperationError(
                    f"{op_name} path array index must be a nonnegative signed "
                    "32-bit integer"
                )
            steps.append(("index", index))
            position = end + 1
        if len(steps) > _MAX_PROPERTY_PATH_STEPS:
            raise DataTableOperationError(
                f"{op_name} path must have at most "
                f"{_MAX_PROPERTY_PATH_STEPS} steps"
            )
        if position < length:
            if path[position] != ".":
                raise DataTableOperationError(
                    f"{op_name} path has an unexpected character "
                    f"{path[position]!r} at position {position}"
                )
            position += 1
            if position == length:
                raise DataTableOperationError(
                    f"{op_name} path must not end with a dot"
                )
    if not steps:
        raise DataTableOperationError(
            f"{op_name} path must identify a property"
        )
    return tuple(steps)


@lru_cache(maxsize=4096)
def _parse_cached_data_asset_path(
    path: str,
) -> tuple[tuple[str, object], ...]:
    return _parse_property_path(path, op_name="dataasset.set_property")


def _format_property_path(steps: tuple[tuple[str, object], ...]) -> str:
    parts: list[str] = []
    for kind, argument in steps:
        if kind == "field":
            if parts:
                parts.append(".")
            parts.append(str(argument))
        else:
            parts.append(f"[{argument}]")
    return "".join(parts)


def _find_data_asset_property(
    asset: DataAsset,
    name: str,
    array_index: int,
    *,
    op_name: str,
) -> tuple[int, DataTableProperty]:
    matches = [
        (index, item)
        for index, item in enumerate(asset.properties)
        if item.name == name and item.array_index == array_index
    ]
    if not matches:
        raise DataTableOperationError(
            f"{op_name} DataAsset has no property {name!r} at array index "
            f"{array_index}"
        )
    if len(matches) > 1:
        raise DataTableOperationError(
            f"{op_name} DataAsset has {len(matches)} properties named {name!r} "
            f"at array index {array_index}; refusing an ambiguous edit"
        )
    return matches[0]


def _find_struct_property(
    struct: DataTableStruct, name: str, *, op_name: str
) -> tuple[int, DataTableProperty]:
    matches = [
        (index, item)
        for index, item in enumerate(struct.properties)
        if item.name == name and item.array_index == 0
    ]
    if not matches:
        raise DataTableOperationError(
            f"{op_name} struct {struct.struct_type!r} has no property {name!r} "
            "at array index 0"
        )
    if len(matches) > 1:
        raise DataTableOperationError(
            f"{op_name} struct {struct.struct_type!r} has {len(matches)} "
            f"properties named {name!r} at array index 0; refusing an ambiguous "
            "edit"
        )
    return matches[0]


def _coerce_data_asset_property_value(
    prop: DataTableProperty, value: object, *, op_name: str
) -> object:
    kind = prop.type
    if kind == "TextProperty":
        return _coerce_text_value(prop, value, op_name=op_name)
    if kind == "StructProperty":
        if prop.struct_type in _NATIVE_STRUCT_SPECS:
            return _coerce_native_struct(
                prop.struct_type, value, op_name=op_name
            )
        if not isinstance(prop.value, DataTableStruct):
            raise DataTableOperationError(
                f"{op_name} requires a decoded DataTableStruct value for "
                f"struct {prop.struct_type!r}"
            )
        return _coerce_tagged_struct(
            prop.value, value, op_name=op_name, data_asset=True
        )
    if kind == "ArrayProperty":
        return _coerce_array_property(
            prop, value, op_name=op_name, data_asset=True
        )
    if kind == "ObjectProperty":
        if isinstance(prop.value, bool) or not isinstance(prop.value, int):
            raise DataTableOperationError(
                f"{op_name} requires a decoded ObjectProperty integer value"
            )
        return _coerce_object_reference(
            value,
            op_name=op_name,
            label="ObjectProperty value",
            pkg=_property_package(prop),
        )
    if kind == "SoftObjectProperty":
        if not isinstance(prop.value, DataTableSoftObject):
            raise DataTableOperationError(
                f"{op_name} requires a decoded SoftObjectProperty value"
            )
        return _coerce_soft_object(
            value,
            op_name=op_name,
            label="SoftObjectProperty value",
            pkg=_property_package(prop),
        )
    if kind == "MapProperty":
        raise DataTableOperationError(
            f"{op_name} does not support editing MapProperty properties"
        )
    return _coerce_scalar(prop, value, op_name=op_name)


def _coerce_data_asset_array_element(
    prop: DataTableProperty,
    index: int,
    value: object,
    *,
    op_name: str,
) -> object:
    inner_type, old_values = _require_array_property(
        prop, op_name=op_name
    )
    if index < 0 or index >= len(old_values):
        raise DataTableOperationError(
            f"{op_name} array index {index} is out of range for property "
            f"{prop.name!r} with length {len(old_values)}"
        )
    old_item = old_values[index]
    label = f"array element {index}"
    if inner_type == "StructProperty":
        struct_type = _array_struct_type(prop, old_values)
        if struct_type in _NATIVE_STRUCT_SPECS:
            return _coerce_native_struct(
                struct_type, value, op_name=op_name
            )
        if not isinstance(old_item, DataTableStruct):
            raise DataTableOperationError(
                f"{op_name} cannot edit struct array element {index} of "
                f"property {prop.name!r}"
            )
        return _coerce_tagged_struct(
            old_item, value, op_name=op_name, data_asset=True
        )
    if inner_type == "TextProperty":
        if not isinstance(old_item, DataTableText):
            raise DataTableOperationError(
                f"{op_name} requires a decoded FText array element"
            )
        spec = _parse_text_value(value, op_name=op_name)
        return _text_from_spec(spec, old_item.flags, op_name=op_name)
    if inner_type == "SoftObjectProperty":
        return _coerce_soft_object(
            value,
            op_name=op_name,
            label=label,
            pkg=_property_package(prop),
        )
    if inner_type == "ObjectProperty":
        return _coerce_object_reference(
            value,
            op_name=op_name,
            label=label,
            pkg=_property_package(prop),
        )
    return _coerce_array_scalar(
        inner_type, value, label=label, op_name=op_name
    )


def _set_struct_step(
    struct: DataTableStruct,
    steps: tuple[tuple[str, object], ...],
    new_value: object,
    *,
    op_name: str,
) -> DataTableStruct:
    kind, argument = steps[0]
    if kind != "field":
        raise DataTableOperationError(
            f"{op_name} struct {struct.struct_type!r} cannot be indexed with "
            f"[{argument}]; use a field name"
        )
    index, child = _find_struct_property(
        struct, str(argument), op_name=op_name
    )
    updated_child = _set_property_step(
        child, steps[1:], new_value, op_name=op_name
    )
    properties = (
        struct.properties[:index]
        + (updated_child,)
        + struct.properties[index + 1 :]
    )
    return replace(struct, properties=properties)


def _set_property_step(
    prop: DataTableProperty,
    steps: tuple[tuple[str, object], ...],
    new_value: object,
    *,
    op_name: str,
) -> DataTableProperty:
    if not steps:
        coerced = _coerce_data_asset_property_value(
            prop, new_value, op_name=op_name
        )
        return replace(prop, value=coerced)
    kind, argument = steps[0]
    rest = steps[1:]
    if kind == "field":
        if prop.type != "StructProperty" or not isinstance(
            prop.value, DataTableStruct
        ):
            if (
                prop.type == "StructProperty"
                and prop.struct_type in _NATIVE_STRUCT_SPECS
            ):
                raise DataTableOperationError(
                    f"{op_name} cannot traverse native struct field "
                    f"{argument!r}; edit the whole {prop.struct_type} property"
                )
            raise DataTableOperationError(
                f"{op_name} path field {argument!r} requires a tagged "
                f"StructProperty, got {prop.type}"
            )
        updated_struct = _set_struct_step(
            prop.value, steps, new_value, op_name=op_name
        )
        return replace(prop, value=updated_struct)
    if prop.type != "ArrayProperty" or not isinstance(prop.value, tuple):
        raise DataTableOperationError(
            f"{op_name} path index [{argument}] requires an ArrayProperty, "
            f"got {prop.type}"
        )
    _require_array_property(prop, op_name=op_name)
    values = prop.value
    if argument < 0 or argument >= len(values):
        raise DataTableOperationError(
            f"{op_name} array index {argument} is out of range for property "
            f"{prop.name!r} with length {len(values)}"
        )
    if rest:
        element = values[argument]
        if not isinstance(element, DataTableStruct):
            raise DataTableOperationError(
                f"{op_name} cannot traverse into array element {argument} of "
                f"property {prop.name!r}; only tagged struct elements have "
                "named fields"
            )
        updated_element = _set_struct_step(
            element, rest, new_value, op_name=op_name
        )
    else:
        updated_element = _coerce_data_asset_array_element(
            prop, argument, new_value, op_name=op_name
        )
    new_values = (
        values[:argument]
        + (updated_element,)
        + values[argument + 1 :]
    )
    return replace(prop, value=new_values)


def _set_data_asset_value(
    asset: DataAsset,
    steps: tuple[tuple[str, object], ...],
    root_array_index: int,
    new_value: object,
    *,
    op_name: str,
) -> DataAsset:
    root_name = str(steps[0][1])
    index, root_prop = _find_data_asset_property(
        asset, root_name, root_array_index, op_name=op_name
    )
    updated_root = _set_property_step(
        root_prop, steps[1:], new_value, op_name=op_name
    )
    properties = (
        asset.properties[:index]
        + (updated_root,)
        + asset.properties[index + 1 :]
    )
    return replace(asset, properties=properties)


def _get_struct_step(
    struct: DataTableStruct,
    steps: tuple[tuple[str, object], ...],
    *,
    op_name: str,
) -> object:
    kind, argument = steps[0]
    if kind != "field":
        raise DataTableOperationError(
            f"{op_name} struct {struct.struct_type!r} cannot be indexed with "
            f"[{argument}]; use a field name"
        )
    _, child = _find_struct_property(
        struct, str(argument), op_name=op_name
    )
    return _get_property_step(child, steps[1:], op_name=op_name)


def _get_property_step(
    prop: DataTableProperty,
    steps: tuple[tuple[str, object], ...],
    *,
    op_name: str,
) -> object:
    if not steps:
        return prop.value
    kind, argument = steps[0]
    rest = steps[1:]
    if kind == "field":
        if prop.type != "StructProperty" or not isinstance(
            prop.value, DataTableStruct
        ):
            raise DataTableOperationError(
                f"{op_name} path field {argument!r} requires a tagged "
                f"StructProperty, got {prop.type}"
            )
        return _get_struct_step(
            prop.value, steps, op_name=op_name
        )
    if prop.type != "ArrayProperty" or not isinstance(prop.value, tuple):
        raise DataTableOperationError(
            f"{op_name} path index [{argument}] requires an ArrayProperty, "
            f"got {prop.type}"
        )
    _require_array_property(prop, op_name=op_name)
    values = prop.value
    if argument < 0 or argument >= len(values):
        raise DataTableOperationError(
            f"{op_name} array index {argument} is out of range for property "
            f"{prop.name!r} with length {len(values)}"
        )
    element = values[argument]
    if not rest:
        return element
    if not isinstance(element, DataTableStruct):
        raise DataTableOperationError(
            f"{op_name} cannot traverse into array element {argument} of "
            f"property {prop.name!r}; only tagged struct elements have named "
            "fields"
        )
    return _get_struct_step(element, rest, op_name=op_name)


def _get_data_asset_value(
    asset: DataAsset,
    steps: tuple[tuple[str, object], ...],
    root_array_index: int,
    *,
    op_name: str,
) -> object:
    root_name = str(steps[0][1])
    _, root_prop = _find_data_asset_property(
        asset, root_name, root_array_index, op_name=op_name
    )
    return _get_property_step(
        root_prop, steps[1:], op_name=op_name
    )


class DataAssetSetPropertyHandler:
    """Edit one nested property in a decoded data asset by declarative path.

    path is a non-empty string of dot-separated field names with optional
    zero-based array indexes, for example
    InFieldUse.InFieldEffects[0].NumericValues[0]. Optional array_index
    (default 0) selects the root property instance. The final target may be
    a scalar, FText object, native/tagged struct object, whole array, or one
    existing array element.
    """

    op = "dataasset.set_property"
    codec_id = "record.dataasset"
    api_version = API_VERSION

    _REQUIRED_PARAMS = frozenset({"path", "value"})
    _ALLOWED_PARAMS = _REQUIRED_PARAMS | {"array_index"}

    def __init__(self) -> None:
        self._conflict_location_cache: dict[
            int,
            tuple[
                ModOperation,
                tuple[tuple[tuple[str, object], ...], int] | None,
            ],
        ] = {}

    @staticmethod
    def _params(
        operation: object,
    ) -> tuple[tuple[tuple[str, object], ...], int, object]:
        if not isinstance(operation, ModOperation):
            raise DataTableOperationError("operation must be a ModOperation")
        if operation.op != DataAssetSetPropertyHandler.op:
            raise DataTableOperationError(
                "dataasset.set_property cannot apply operation "
                f"{operation.op!r}"
            )
        keys = set(operation.params)
        missing = DataAssetSetPropertyHandler._REQUIRED_PARAMS - keys
        if missing:
            raise DataTableOperationError(
                "dataasset.set_property is missing parameter(s): "
                + ", ".join(sorted(missing))
            )
        unknown = keys - DataAssetSetPropertyHandler._ALLOWED_PARAMS
        if unknown:
            raise DataTableOperationError(
                "dataasset.set_property has unknown parameter(s): "
                + ", ".join(sorted(unknown))
            )
        steps = _parse_property_path(
            operation.params["path"],
            op_name=DataAssetSetPropertyHandler.op,
        )
        array_index = _validate_array_index(
            operation.params.get("array_index", 0)
        )
        value = operation.params["value"]
        if value is None:
            raise DataTableOperationError(
                "dataasset.set_property value must not be null"
            )
        _validate_plain_value(
            value,
            op_name=DataAssetSetPropertyHandler.op,
            label="value",
        )
        return steps, array_index, value

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        steps, array_index, _ = self._params(operation)
        return (
            f"property path {_format_property_path(steps)!r} "
            f"array_index {array_index}"
        )

    def conflict_path(self, operation: ModOperation) -> tuple[object, ...]:
        steps, array_index, _ = self._params(operation)
        return (("root_array_index", array_index), *steps)

    def _remember_conflict_location(
        self,
        operation: ModOperation,
        location: tuple[tuple[tuple[str, object], ...], int] | None,
    ) -> tuple[tuple[tuple[str, object], ...], int] | None:
        if len(self._conflict_location_cache) >= 4096:
            self._conflict_location_cache.clear()
        self._conflict_location_cache[id(operation)] = (operation, location)
        return location

    def _conflict_location(
        self, operation: object
    ) -> tuple[tuple[tuple[str, object], ...], int] | None:
        if not isinstance(operation, ModOperation):
            return None
        cached = self._conflict_location_cache.get(id(operation))
        if cached is not None and cached[0] is operation:
            return cached[1]
        params = operation.params
        if operation.op == self.op:
            steps, array_index, _ = self._params(operation)
            location = (steps, array_index)
        else:
            location = None
            if "path" in params and isinstance(params["path"], str):
                try:
                    steps = _parse_cached_data_asset_path(params["path"])
                    array_index = _validate_array_index(
                        params.get("array_index", 0)
                    )
                except DataTableOperationError:
                    pass
                else:
                    location = (steps, array_index)
        return self._remember_conflict_location(operation, location)

    def conflicts_with(
        self, operation: ModOperation, other_operation: ModOperation
    ) -> bool:
        first = self._conflict_location(operation)
        second = self._conflict_location(other_operation)
        if first is None or second is None:
            return False
        steps, array_index = first
        other_steps, other_array_index = second
        if array_index != other_array_index:
            return False
        shorter = min(len(steps), len(other_steps))
        return steps[:shorter] == other_steps[:shorter]

    def apply(self, value: object, operation: ModOperation) -> DataAsset:
        steps, array_index, new_value = self._params(operation)
        asset = _require_data_asset(
            value, op_name=DataAssetSetPropertyHandler.op
        )
        return _set_data_asset_value(
            asset,
            steps,
            array_index,
            new_value,
            op_name=DataAssetSetPropertyHandler.op,
        )

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        steps, array_index, _ = self._params(operation)
        before_asset = _require_data_asset(
            before, op_name=DataAssetSetPropertyHandler.op
        )
        after_asset = _require_data_asset(
            after, op_name=DataAssetSetPropertyHandler.op
        )
        old_value = _get_data_asset_value(
            before_asset,
            steps,
            array_index,
            op_name=DataAssetSetPropertyHandler.op,
        )
        new_value = _get_data_asset_value(
            after_asset,
            steps,
            array_index,
            op_name=DataAssetSetPropertyHandler.op,
        )
        return (
            f"property path {_format_property_path(steps)!r} "
            f"array_index {array_index}: {old_value!r} -> {new_value!r}"
        )


@dataclass(frozen=True)
class _MapScalar:
    value: object
    identity: object
    raw: bytes


def _validate_map_scalar(
    value: object, label: str, *, op_name: str
) -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        _finite_float32(value, f"{op_name} {label}")
        return
    if isinstance(value, str):
        if "\x00" in value:
            raise DataTableOperationError(
                f"{op_name} {label} must not contain NUL characters"
            )
        if _contains_surrogate(value):
            raise DataTableOperationError(
                f"{op_name} {label} must not contain surrogate characters"
            )
        return
    if isinstance(value, Mapping):
        _parse_soft_object_spec(value, op_name=op_name, label=label)
        return
    raise DataTableOperationError(
        f"{op_name} {label} must be a scalar value or soft object descriptor"
    )


def _coerce_map_scalar(
    value: object,
    type_name: str,
    label: str,
    *,
    op_name: str,
    pkg: object | None = None,
    exact_int_float: bool = False,
) -> _MapScalar:
    if type_name == "IntProperty":
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not -(2**31) <= value < 2**31
        ):
            raise DataTableOperationError(
                f"{op_name} {label} must be a signed 32-bit integer"
            )
        return _MapScalar(value, value, struct.pack("<i", value))
    if type_name == "FloatProperty":
        canonical = _finite_float32(value, f"{op_name} {label}")
        if (
            exact_int_float
            and isinstance(value, int)
            and not isinstance(value, bool)
            and canonical != value
        ):
            raise DataTableOperationError(
                f"{op_name} {label} integer must be exactly representable "
                "as a 32-bit float key"
            )
        raw = struct.pack("<f", canonical)
        return _MapScalar(canonical, canonical, raw)
    if type_name == "BoolProperty":
        if not isinstance(value, bool):
            raise DataTableOperationError(
                f"{op_name} {label} must be a boolean"
            )
        return _MapScalar(value, value, bytes([1 if value else 0]))
    if type_name == "ByteProperty":
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 0 <= value <= 255
        ):
            raise DataTableOperationError(
                f"{op_name} {label} must be an unsigned byte"
            )
        return _MapScalar(value, value, bytes([value]))
    if type_name == "StrProperty":
        if not isinstance(value, str):
            raise DataTableOperationError(
                f"{op_name} {label} must be a string"
            )
        if "\x00" in value:
            raise DataTableOperationError(
                f"{op_name} {label} must not contain NUL characters"
            )
        if _contains_surrogate(value):
            raise DataTableOperationError(
                f"{op_name} {label} must not contain surrogate characters"
            )
        try:
            raw = _write_datatable_fstring(value, label)
        except (DataTableError, UnicodeEncodeError) as exc:
            raise DataTableOperationError(
                f"{op_name} {label} is invalid: {exc}"
            ) from exc
        return _MapScalar(value, value, raw)
    if type_name in ("EnumProperty", "NameProperty"):
        if not isinstance(value, str) or not value or "\x00" in value:
            raise DataTableOperationError(
                f"{op_name} {label} must be a non-empty string without NUL "
                "characters"
            )
        if _contains_surrogate(value):
            raise DataTableOperationError(
                f"{op_name} {label} must not contain surrogate characters"
            )
        index, number, display = _resolve_fname_reference(
            pkg, value, label, op_name=op_name
        )
        raw = struct.pack("<II", index, number)
        return _MapScalar(display, (index, number), raw)
    if type_name == "SoftObjectProperty":
        asset_path, sub_path = _parse_soft_object_spec(
            value, op_name=op_name, label=label
        )
        index, number, display = _resolve_fname_reference(
            pkg, asset_path, f"{label} asset_path", op_name=op_name
        )
        try:
            raw = struct.pack("<II", index, number) + _write_datatable_fstring(
                sub_path, label
            )
        except (DataTableError, UnicodeEncodeError) as exc:
            raise DataTableOperationError(
                f"{op_name} {label} is invalid: {exc}"
            ) from exc
        return _MapScalar(
            DataTableSoftObject(display, sub_path),
            (index, number, sub_path),
            raw,
        )
    if type_name == "ObjectProperty":
        number = _coerce_object_reference(
            value, op_name=op_name, label=label, pkg=pkg
        )
        return _MapScalar(number, number, struct.pack("<i", number))
    raise DataTableOperationError(
        f"{op_name} does not support MapProperty element type {type_name!r}"
    )


def _decode_map_scalar(
    reader: _DataTableReader,
    type_name: str,
    pkg: object | None,
    label: str,
    *,
    op_name: str,
) -> _MapScalar:
    if type_name in _FNAME_MAP_TYPES and pkg is None:
        raise DataTableOperationError(
            f"{op_name} requires a decoded package name map to edit "
            f"{type_name} map entries"
        )
    start = reader.pos
    try:
        if type_name == "IntProperty":
            value: object = reader.i32()
            identity: object = value
        elif type_name == "FloatProperty":
            value = reader.f32()
            if not math.isfinite(value):
                raise DataTableOperationError(
                    f"{op_name} cannot edit a MapProperty containing "
                    f"non-finite {label}"
                )
            identity = value
        elif type_name == "BoolProperty":
            value = reader.bool_byte()
            identity = value
        elif type_name == "ByteProperty":
            value = reader.u8()
            identity = value
        elif type_name == "StrProperty":
            value = _read_datatable_fstring(reader)
            identity = value
        elif type_name in ("EnumProperty", "NameProperty"):
            wire = pkg.read_fname(reader)
            value = wire.display
            identity = (wire.index, wire.number)
        elif type_name == "SoftObjectProperty":
            wire = pkg.read_fname(reader)
            sub_path = _read_datatable_fstring(reader)
            value = DataTableSoftObject(wire.display, sub_path)
            identity = (wire.index, wire.number, sub_path)
        elif type_name == "ObjectProperty":
            value = reader.i32()
            _validate_object_index(pkg, value, label, op_name=op_name)
            identity = value
        else:
            raise DataTableOperationError(
                f"{op_name} does not support MapProperty element type "
                f"{type_name!r}"
            )
    except DataTableOperationError:
        raise
    except DataTableError as exc:
        raise DataTableOperationError(
            f"{op_name} requires a well-formed MapProperty body: {exc}"
        ) from exc
    raw = reader.data[start : reader.pos]
    return _MapScalar(value, identity, raw)


def _map_scalar_equal(
    left: _MapScalar,
    right: _MapScalar,
    type_name: str,
    *,
    as_key: bool,
) -> bool:
    if type_name in _FNAME_MAP_TYPES:
        return left.identity == right.identity
    if type_name == "FloatProperty":
        if as_key:
            return left.value == right.value
        return struct.pack("<f", float(left.value)) == struct.pack(
            "<f", float(right.value)
        )
    return (
        type(left.value) is type(right.value)
        and left.value == right.value
    )


def _decode_map_entries(
    prop: DataTableProperty, *, op_name: str
) -> list[tuple[_MapScalar, _MapScalar]]:
    key_type = prop.key_type
    value_type = prop.value_type
    if (
        not isinstance(key_type, str)
        or not isinstance(value_type, str)
        or key_type not in _MAP_SCALAR_TYPES
        or value_type not in _MAP_SCALAR_TYPES
    ):
        raise DataTableOperationError(
            f"{op_name} only supports MapProperty cells with BoolProperty, "
            "ByteProperty, EnumProperty, FloatProperty, IntProperty, "
            "NameProperty, ObjectProperty, SoftObjectProperty, or "
            "StrProperty keys and values; got key "
            f"{key_type!r} and value {value_type!r}"
        )
    if not isinstance(prop.value, DataTableOpaque) or not isinstance(
        prop.value.data, bytes
    ):
        raise DataTableOperationError(
            f"{op_name} requires a decoded opaque MapProperty body"
        )
    pkg = _property_package(prop)
    body = prop.value.data
    reader = _DataTableReader(body)
    try:
        count = reader.i32()
        if count < 0 or count > _MAX_MAP_ENTRIES:
            raise DataTableOperationError(
                f"{op_name} requires a well-formed MapProperty body (invalid "
                "entry count)"
            )
        entries: list[tuple[_MapScalar, _MapScalar]] = []
        seen_keys: set[object] = set()
        for index in range(count):
            key = _decode_map_scalar(
                reader,
                key_type,
                pkg,
                f"map entry {index} key",
                op_name=op_name,
            )
            value = _decode_map_scalar(
                reader,
                value_type,
                pkg,
                f"map entry {index} value",
                op_name=op_name,
            )
            if key.identity in seen_keys:
                raise DataTableOperationError(
                    f"{op_name} cannot edit a MapProperty body with duplicate "
                    "keys"
                )
            seen_keys.add(key.identity)
            entries.append((key, value))
        if reader.pos != len(body):
            raise DataTableOperationError(
                f"{op_name} requires a well-formed MapProperty body "
                "(trailing bytes)"
            )
    except DataTableOperationError:
        raise
    except DataTableError as exc:
        raise DataTableOperationError(
            f"{op_name} requires a well-formed MapProperty body: {exc}"
        ) from exc
    return entries


def _encode_map_entries(
    entries: list[tuple[bytes, bytes]], *, op_name: str
) -> bytes:
    if len(entries) > _MAX_MAP_ENTRIES:
        raise DataTableOperationError(
            f"{op_name} MapProperty has too many entries"
        )
    chunks = [struct.pack("<i", len(entries))]
    for key_raw, value_raw in entries:
        if not isinstance(key_raw, bytes) or not isinstance(
            value_raw, bytes
        ):
            raise DataTableOperationError(
                f"{op_name} map entry wire data must be bytes"
            )
        chunks.append(key_raw)
        chunks.append(value_raw)
    return b"".join(chunks)


def _describe_map_key(key: object) -> str:
    if isinstance(key, Mapping):
        return repr(dict(key))
    return repr(key)


def _map_key_descriptor(key: object) -> str:
    if isinstance(key, bool):
        return f"bool {key!r}"
    if isinstance(key, int):
        try:
            canonical = _finite_float32(key, "map key")
        except DataTableOperationError:
            return f"number {key}"
        if canonical == key:
            if canonical.is_integer():
                return f"number {int(canonical)}"
            return f"number {canonical!r}"
        return f"number {key}"
    if isinstance(key, float):
        try:
            canonical = _finite_float32(key, "map key")
        except DataTableOperationError:
            return f"number {key!r}"
        if canonical == 0.0:
            canonical = 0.0
        if canonical.is_integer():
            return f"number {int(canonical)}"
        return f"number {canonical!r}"
    if isinstance(key, Mapping):
        return (
            f"soft object {key.get('asset_path')!r} "
            f"{key.get('sub_path', '')!r}"
        )
    return f"string {key!r}"


_TEXT_HISTORY_FIELDS = {
    "none": ("culture_invariant_string",),
    "base": ("namespace", "key", "source_string"),
    "string_table": ("table_id", "key"),
    "raw": ("text",),
}
_MAX_TEXT_FLAGS = 0xFFFFFFFF


def _parse_text_value(value: object, *, op_name: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise DataTableOperationError(
            f"{op_name} value must be an object describing an FText value"
        )
    history = value.get("history")
    if not isinstance(history, str) or history not in _TEXT_HISTORY_FIELDS:
        raise DataTableOperationError(
            f"{op_name} value history must be one of "
            + ", ".join(repr(item) for item in sorted(_TEXT_HISTORY_FIELDS))
        )
    fields = _TEXT_HISTORY_FIELDS[history]
    required = {"history", *fields}
    allowed = required | {"flags"}
    keys = set(value)
    missing = required - keys
    if missing:
        raise DataTableOperationError(
            f"{op_name} value history {history!r} is missing field(s): "
            + ", ".join(sorted(missing))
        )
    unknown = keys - allowed
    if unknown:
        raise DataTableOperationError(
            f"{op_name} value history {history!r} has unknown field(s): "
            + ", ".join(sorted(unknown))
        )
    spec: dict[str, object] = {"history": history, "flags": None}
    if "flags" in value:
        flags = value["flags"]
        if (
            isinstance(flags, bool)
            or not isinstance(flags, int)
            or not 0 <= flags <= _MAX_TEXT_FLAGS
        ):
            raise DataTableOperationError(
                f"{op_name} value flags must be an unsigned 32-bit integer"
            )
        spec["flags"] = flags
    if history == "none":
        text = value["culture_invariant_string"]
        if text is not None and (
            not isinstance(text, str) or "\x00" in text
        ):
            raise DataTableOperationError(
                f"{op_name} none FText culture_invariant_string must be a "
                "string or null without NUL characters"
            )
        spec["culture_invariant_string"] = text
    elif history == "base":
        for field in ("namespace", "key", "source_string"):
            item = value[field]
            if not isinstance(item, str) or "\x00" in item:
                raise DataTableOperationError(
                    f"{op_name} base FText {field} must be a string without "
                    "NUL characters"
                )
            spec[field] = item
    elif history == "string_table":
        table_id = value["table_id"]
        if not isinstance(table_id, str) or not table_id or "\x00" in table_id:
            raise DataTableOperationError(
                f"{op_name} string_table FText table_id must be a non-empty "
                "string without NUL characters"
            )
        key = value["key"]
        if not isinstance(key, str) or "\x00" in key:
            raise DataTableOperationError(
                f"{op_name} string_table FText key must be a string without "
                "NUL characters"
            )
        spec["table_id"] = table_id
        spec["key"] = key
    else:
        text = value["text"]
        if not isinstance(text, str) or "\x00" in text:
            raise DataTableOperationError(
                f"{op_name} raw FText text must be a string without NUL "
                "characters"
            )
        spec["text"] = text
    for item in spec.values():
        if isinstance(item, str) and _contains_surrogate(item):
            raise DataTableOperationError(
                f"{op_name} value must not contain surrogate characters"
            )
    return spec


def _text_from_spec(
    spec: Mapping[str, object], old_flags: int, *, op_name: str
) -> DataTableText:
    flags = old_flags if spec["flags"] is None else spec["flags"]
    if (
        isinstance(flags, bool)
        or not isinstance(flags, int)
        or not 0 <= flags <= _MAX_TEXT_FLAGS
    ):
        raise DataTableOperationError(
            f"{op_name} cannot preserve invalid FText flags"
        )
    history = spec["history"]
    if history == "none":
        return DataTableText(
            "none",
            flags=flags,
            culture_invariant_string=spec["culture_invariant_string"],
        )
    if history == "base":
        return DataTableText(
            "base",
            flags=flags,
            namespace=spec["namespace"],
            key=spec["key"],
            source_string=spec["source_string"],
        )
    if history == "string_table":
        return DataTableText(
            "string_table",
            flags=flags,
            table_id=spec["table_id"],
            key=spec["key"],
        )
    if history == "raw":
        return DataTableText("raw", flags=flags, text=spec["text"])
    raise DataTableOperationError(
        f"{op_name} does not support FText history {history!r}"
    )


_NATIVE_STRUCT_SPECS = {
    "Vector": (DataTableVector, ("x", "y", "z")),
    "Rotator": (DataTableRotator, ("pitch", "yaw", "roll")),
    "Quat": (DataTableQuat, ("x", "y", "z", "w")),
    "LinearColor": (DataTableLinearColor, ("r", "g", "b", "a")),
    "Color": (DataTableColor, ("argb",)),
}
_NATIVE_STRUCT_FIELDS = frozenset(
    name for _, names in _NATIVE_STRUCT_SPECS.values() for name in names
)


def _validate_native_struct_value(value: object, *, op_name: str) -> None:
    if not isinstance(value, Mapping):
        raise DataTableOperationError(
            f"{op_name} value must be an object describing a native struct"
        )
    if not value:
        raise DataTableOperationError(
            f"{op_name} value must be a non-empty object describing a native "
            "struct"
        )
    if any(not isinstance(key, str) or not key for key in value):
        raise DataTableOperationError(
            f"{op_name} value field names must be non-empty strings"
        )
    unknown = sorted(key for key in value if key not in _NATIVE_STRUCT_FIELDS)
    if unknown:
        raise DataTableOperationError(
            f"{op_name} value has unknown native struct field(s): "
            + ", ".join(unknown)
        )
    for key, item in value.items():
        if key == "argb":
            if (
                isinstance(item, bool)
                or not isinstance(item, int)
                or not 0 <= item <= 0xFFFFFFFF
            ):
                raise DataTableOperationError(
                    f"{op_name} Color.argb must be an unsigned 32-bit integer"
                )
        else:
            _finite_float32(item, f"{op_name} {key}")


def _coerce_native_struct(
    struct_type: object, value: object, *, op_name: str
) -> object:
    expected = (
        _NATIVE_STRUCT_SPECS.get(struct_type)
        if isinstance(struct_type, str)
        else None
    )
    if expected is None:
        raise DataTableOperationError(
            f"{op_name} does not support editing {struct_type!r} struct "
            "properties"
        )
    cls, names = expected
    if not isinstance(value, Mapping):
        raise DataTableOperationError(
            f"{op_name} {struct_type} value must be an object with field(s): "
            + ", ".join(names)
        )
    expected_keys = set(names)
    keys = set(value)
    missing = expected_keys - keys
    if missing:
        raise DataTableOperationError(
            f"{op_name} {struct_type} value is missing field(s): "
            + ", ".join(sorted(missing))
        )
    unknown = keys - expected_keys
    if unknown:
        raise DataTableOperationError(
            f"{op_name} {struct_type} value has unknown field(s): "
            + ", ".join(sorted(unknown))
        )
    if struct_type == "Color":
        argb = value["argb"]
        if (
            isinstance(argb, bool)
            or not isinstance(argb, int)
            or not 0 <= argb <= 0xFFFFFFFF
        ):
            raise DataTableOperationError(
                f"{op_name} Color.argb must be an unsigned 32-bit integer"
            )
        return DataTableColor(argb)
    return cls(
        **{
            name: _finite_float32(
                value[name], f"{op_name} {struct_type}.{name}"
            )
            for name in names
        }
    )


class DataTableSetCellHandler:
    """Set one typed scalar DataTable cell from declarative JSON params.

    Supported property types are ``IntProperty``, ``FloatProperty``,
    ``BoolProperty``, ``StrProperty``, ``NameProperty``, ``EnumProperty``, and
    ``ByteProperty`` (byte or FName-backed enum value). Complex properties stay
    untouched unless a handler models their full schema.
    """

    op = "datatable.set_cell"
    codec_id = "record.datatable"
    api_version = API_VERSION

    _REQUIRED_PARAMS = frozenset({"row", "property", "value"})
    _ALLOWED_PARAMS = _REQUIRED_PARAMS | {"array_index"}

    @staticmethod
    def _params(operation: object) -> tuple[str, str, int, object]:
        if not isinstance(operation, ModOperation):
            raise DataTableOperationError("operation must be a ModOperation")
        if operation.op != DataTableSetCellHandler.op:
            raise DataTableOperationError(
                f"datatable.set_cell cannot apply operation {operation.op!r}"
            )
        keys = set(operation.params)
        missing = DataTableSetCellHandler._REQUIRED_PARAMS - keys
        if missing:
            raise DataTableOperationError(
                "datatable.set_cell is missing parameter(s): "
                + ", ".join(sorted(missing))
            )
        unknown = keys - DataTableSetCellHandler._ALLOWED_PARAMS
        if unknown:
            raise DataTableOperationError(
                "datatable.set_cell has unknown parameter(s): "
                + ", ".join(sorted(unknown))
            )
        row = _validate_name(operation.params["row"], "row")
        prop = _validate_name(operation.params["property"], "property")
        array_index = _validate_array_index(
            operation.params.get("array_index", 0)
        )
        value = operation.params["value"]
        if not isinstance(value, (bool, int, float, str)):
            raise DataTableOperationError(
                "value must be a scalar DataTable cell value"
            )
        if isinstance(value, float) and not math.isfinite(value):
            raise DataTableOperationError("value must be a finite number")
        if isinstance(value, str) and "\x00" in value:
            raise DataTableOperationError("value must not contain NUL characters")
        return row, prop, array_index, value

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        row, prop, array_index, _ = self._params(operation)
        return f"row {row!r} property {prop!r} array_index {array_index}"

    @staticmethod
    def _cell(
        value: object, row_name: str, prop_name: str, array_index: int
    ) -> tuple[DataTableRow, DataTableProperty]:
        return _cell(
            value,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableSetCellHandler.op,
        )

    @staticmethod
    def _coerce(prop: DataTableProperty, value: object) -> object:
        return _coerce_scalar(
            prop, value, op_name=DataTableSetCellHandler.op
        )

    def apply(self, value: object, operation: ModOperation) -> DataTable:
        row_name, prop_name, array_index, new_value = self._params(operation)
        row, prop = self._cell(value, row_name, prop_name, array_index)
        coerced = self._coerce(prop, new_value)
        updated_prop = replace(prop, value=coerced)
        return _replace_property(value, row, prop, updated_prop)

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        row_name, prop_name, array_index, _ = self._params(operation)
        _, old_prop = self._cell(before, row_name, prop_name, array_index)
        _, new_prop = self._cell(after, row_name, prop_name, array_index)
        return (
            f"row {row_name!r} property {prop_name!r} array_index {array_index}: "
            f"{old_prop.value!r} -> {new_prop.value!r}"
        )


class DataTableSetTextHandler:
    """Replace one DataTable ``TextProperty`` FText cell declaratively.

    ``value`` is a JSON object describing the new ``FText`` history:
    ``none`` (``culture_invariant_string`` string or null), ``base``
    (``namespace``, ``key``, ``source_string``), ``string_table``
    (``table_id``, ``key``), or ``raw`` (``text``). An optional unsigned
    32-bit ``flags`` field overrides the existing FText flags; otherwise they
    are preserved.
    """

    op = "datatable.set_text"
    codec_id = "record.datatable"
    api_version = API_VERSION

    _REQUIRED_PARAMS = frozenset({"row", "property", "value"})
    _ALLOWED_PARAMS = _REQUIRED_PARAMS | {"array_index"}

    @staticmethod
    def _params(
        operation: object,
    ) -> tuple[str, str, int, dict[str, object]]:
        if not isinstance(operation, ModOperation):
            raise DataTableOperationError("operation must be a ModOperation")
        if operation.op != DataTableSetTextHandler.op:
            raise DataTableOperationError(
                f"datatable.set_text cannot apply operation {operation.op!r}"
            )
        keys = set(operation.params)
        missing = DataTableSetTextHandler._REQUIRED_PARAMS - keys
        if missing:
            raise DataTableOperationError(
                "datatable.set_text is missing parameter(s): "
                + ", ".join(sorted(missing))
            )
        unknown = keys - DataTableSetTextHandler._ALLOWED_PARAMS
        if unknown:
            raise DataTableOperationError(
                "datatable.set_text has unknown parameter(s): "
                + ", ".join(sorted(unknown))
            )
        row = _validate_name(operation.params["row"], "row")
        prop = _validate_name(operation.params["property"], "property")
        array_index = _validate_array_index(
            operation.params.get("array_index", 0)
        )
        spec = _parse_text_value(
            operation.params["value"], op_name=DataTableSetTextHandler.op
        )
        return row, prop, array_index, spec

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        row, prop, array_index, _ = self._params(operation)
        return f"row {row!r} property {prop!r} array_index {array_index}"

    def apply(self, value: object, operation: ModOperation) -> DataTable:
        row_name, prop_name, array_index, spec = self._params(operation)
        row, prop = _cell(
            value,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableSetTextHandler.op,
        )
        if prop.type != "TextProperty":
            raise DataTableOperationError(
                "datatable.set_text requires a TextProperty cell, got "
                f"{prop.type}"
            )
        if not isinstance(prop.value, DataTableText):
            raise DataTableOperationError(
                "datatable.set_text requires a decoded FText value"
            )
        updated_prop = replace(
            prop,
            value=_text_from_spec(
                spec, prop.value.flags, op_name=DataTableSetTextHandler.op
            ),
        )
        return _replace_property(value, row, prop, updated_prop)

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        row_name, prop_name, array_index, _ = self._params(operation)
        _, old_prop = _cell(
            before,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableSetTextHandler.op,
        )
        _, new_prop = _cell(
            after,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableSetTextHandler.op,
        )
        return (
            f"row {row_name!r} property {prop_name!r} array_index {array_index}: "
            f"{old_prop.value!r} -> {new_prop.value!r}"
        )


class DataTableSetStructHandler:
    """Replace one native (non-tagged) UE4 struct DataTable cell.

    Supported native struct types are ``Vector`` (``x``, ``y``, ``z``),
    ``Rotator`` (``pitch``, ``yaw``, ``roll``), ``Quat`` (``x``, ``y``, ``z``,
    ``w``), ``LinearColor`` (``r``, ``g``, ``b``, ``a``), and ``Color``
    (unsigned 32-bit ``argb``). Float components are canonicalized to float32.
    Tagged struct fields are edited with ``datatable.set_struct_field``.
    """

    op = "datatable.set_struct"
    codec_id = "record.datatable"
    api_version = API_VERSION

    _REQUIRED_PARAMS = frozenset({"row", "property", "value"})
    _ALLOWED_PARAMS = _REQUIRED_PARAMS | {"array_index"}

    @staticmethod
    def _params(
        operation: object,
    ) -> tuple[str, str, int, object]:
        if not isinstance(operation, ModOperation):
            raise DataTableOperationError("operation must be a ModOperation")
        if operation.op != DataTableSetStructHandler.op:
            raise DataTableOperationError(
                f"datatable.set_struct cannot apply operation {operation.op!r}"
            )
        keys = set(operation.params)
        missing = DataTableSetStructHandler._REQUIRED_PARAMS - keys
        if missing:
            raise DataTableOperationError(
                "datatable.set_struct is missing parameter(s): "
                + ", ".join(sorted(missing))
            )
        unknown = keys - DataTableSetStructHandler._ALLOWED_PARAMS
        if unknown:
            raise DataTableOperationError(
                "datatable.set_struct has unknown parameter(s): "
                + ", ".join(sorted(unknown))
            )
        row = _validate_name(operation.params["row"], "row")
        prop = _validate_name(operation.params["property"], "property")
        array_index = _validate_array_index(
            operation.params.get("array_index", 0)
        )
        value = operation.params["value"]
        _validate_native_struct_value(
            value, op_name=DataTableSetStructHandler.op
        )
        return row, prop, array_index, value

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        row, prop, array_index, _ = self._params(operation)
        return f"row {row!r} property {prop!r} array_index {array_index}"

    def apply(self, value: object, operation: ModOperation) -> DataTable:
        row_name, prop_name, array_index, struct_value = self._params(
            operation
        )
        row, prop = _cell(
            value,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableSetStructHandler.op,
        )
        if prop.type != "StructProperty":
            raise DataTableOperationError(
                "datatable.set_struct requires a StructProperty cell, got "
                f"{prop.type}"
            )
        if prop.struct_type not in _NATIVE_STRUCT_SPECS:
            raise DataTableOperationError(
                "datatable.set_struct only supports native struct properties "
                f"({', '.join(sorted(_NATIVE_STRUCT_SPECS))}); use "
                "datatable.set_struct_field for fields of tagged structs"
            )
        updated_prop = replace(
            prop,
            value=_coerce_native_struct(
                prop.struct_type,
                struct_value,
                op_name=DataTableSetStructHandler.op,
            ),
        )
        return _replace_property(value, row, prop, updated_prop)

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        row_name, prop_name, array_index, _ = self._params(operation)
        _, old_prop = _cell(
            before,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableSetStructHandler.op,
        )
        _, new_prop = _cell(
            after,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableSetStructHandler.op,
        )
        return (
            f"row {row_name!r} property {prop_name!r} array_index {array_index}: "
            f"{old_prop.value!r} -> {new_prop.value!r}"
        )


_MAX_STRUCT_PATH = 64


def _resolve_struct_field(
    prop: DataTableProperty, path: tuple[str, ...], *, op_name: str
) -> DataTableProperty:
    if prop.type != "StructProperty":
        raise DataTableOperationError(
            f"{op_name} requires a StructProperty cell, got {prop.type}"
        )
    if prop.struct_type in _NATIVE_STRUCT_SPECS or not isinstance(
        prop.value, DataTableStruct
    ):
        raise DataTableOperationError(
            f"{op_name} requires a tagged DataTableStruct value; native "
            "structs are edited with datatable.set_struct"
        )
    current = prop.value
    for depth, name in enumerate(path):
        matches = [
            item
            for item in current.properties
            if item.name == name and item.array_index == 0
        ]
        if not matches:
            raise DataTableOperationError(
                f"DataTable struct {current.struct_type!r} has no property "
                f"{name!r} at array index 0"
            )
        if len(matches) > 1:
            raise DataTableOperationError(
                f"DataTable struct {current.struct_type!r} has {len(matches)} "
                f"properties named {name!r} at array index 0; refusing an "
                "ambiguous edit"
            )
        child = matches[0]
        if depth == len(path) - 1:
            return child
        if child.type != "StructProperty" or not isinstance(
            child.value, DataTableStruct
        ):
            raise DataTableOperationError(
                f"DataTable struct field {name!r} is not a tagged struct"
            )
        current = child.value
    raise DataTableOperationError("struct field path must not be empty")


def _replace_struct_path(
    struct: DataTableStruct,
    path: tuple[str, ...],
    updated_child: DataTableProperty,
) -> DataTableStruct:
    name = path[0]
    child = next(
        item
        for item in struct.properties
        if item.name == name and item.array_index == 0
    )
    if len(path) == 1:
        replacement = updated_child
    else:
        if not isinstance(child.value, DataTableStruct):
            raise DataTableOperationError(
                f"DataTable struct field {name!r} is not a tagged struct"
            )
        replacement = replace(
            child,
            value=_replace_struct_path(
                child.value, path[1:], updated_child
            ),
        )
    return replace(
        struct,
        properties=tuple(
            replacement if item is child else item
            for item in struct.properties
        ),
    )


def _coerce_struct_field_value(
    prop: DataTableProperty, value: object, *, op_name: str
) -> object:
    if prop.type == "TextProperty":
        return _coerce_text_value(prop, value, op_name=op_name)
    if prop.type == "StructProperty":
        if prop.struct_type not in _NATIVE_STRUCT_SPECS:
            raise DataTableOperationError(
                f"{op_name} only supports editing scalar, FText, and native "
                "struct fields, plus array fields; use a deeper path for "
                "nested tagged structs"
            )
        return _coerce_native_struct(
            prop.struct_type, value, op_name=op_name
        )
    if prop.type == "ArrayProperty":
        return _coerce_array_property(prop, value, op_name=op_name)
    return _coerce_scalar(prop, value, op_name=op_name)


class DataTableSetStructFieldHandler:
    """Edit one field inside a tagged ``DataTableStruct`` DataTable cell.

    ``path`` is a non-empty list of field names (at array index 0) traversing
    nested tagged structs. The final field may be a scalar, ``TextProperty``
    (using the ``datatable.set_text`` value object schema), or a native struct
    (using the ``datatable.set_struct`` value object schema). Struct fields
    cannot be added, removed, or reordered by this operation.
    """

    op = "datatable.set_struct_field"
    codec_id = "record.datatable"
    api_version = API_VERSION

    _REQUIRED_PARAMS = frozenset({"row", "property", "path", "value"})
    _ALLOWED_PARAMS = _REQUIRED_PARAMS | {"array_index"}

    @staticmethod
    def _params(
        operation: object,
    ) -> tuple[str, str, int, tuple[str, ...], object]:
        if not isinstance(operation, ModOperation):
            raise DataTableOperationError("operation must be a ModOperation")
        if operation.op != DataTableSetStructFieldHandler.op:
            raise DataTableOperationError(
                f"datatable.set_struct_field cannot apply operation "
                f"{operation.op!r}"
            )
        keys = set(operation.params)
        missing = DataTableSetStructFieldHandler._REQUIRED_PARAMS - keys
        if missing:
            raise DataTableOperationError(
                "datatable.set_struct_field is missing parameter(s): "
                + ", ".join(sorted(missing))
            )
        unknown = keys - DataTableSetStructFieldHandler._ALLOWED_PARAMS
        if unknown:
            raise DataTableOperationError(
                "datatable.set_struct_field has unknown parameter(s): "
                + ", ".join(sorted(unknown))
            )
        row = _validate_name(operation.params["row"], "row")
        prop = _validate_name(operation.params["property"], "property")
        array_index = _validate_array_index(
            operation.params.get("array_index", 0)
        )
        raw_path = operation.params["path"]
        if (
            not isinstance(raw_path, (tuple, list))
            or not 1 <= len(raw_path) <= _MAX_STRUCT_PATH
        ):
            raise DataTableOperationError(
                f"path must be a list of 1 to {_MAX_STRUCT_PATH} field names"
            )
        path = tuple(_validate_name(item, "path field") for item in raw_path)
        value = operation.params["value"]
        if isinstance(value, Mapping) and not value:
            raise DataTableOperationError(
                "datatable.set_struct_field value object must not be empty"
            )
        _validate_plain_value(
            value,
            op_name=DataTableSetStructFieldHandler.op,
        )
        if not isinstance(
            value, (bool, int, float, str, Mapping, list, tuple)
        ):
            raise DataTableOperationError(
                "value must be a scalar, list, or object"
            )
        return row, prop, array_index, path, value

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        row, prop, array_index, path, _ = self._params(operation)
        return (
            f"row {row!r} property {prop!r} array_index {array_index} "
            f"path {path!r}"
        )

    def apply(self, value: object, operation: ModOperation) -> DataTable:
        row_name, prop_name, array_index, path, field_value = self._params(
            operation
        )
        row, prop = _cell(
            value,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableSetStructFieldHandler.op,
        )
        target = _resolve_struct_field(
            prop, path, op_name=DataTableSetStructFieldHandler.op
        )
        coerced = _coerce_struct_field_value(
            target, field_value, op_name=DataTableSetStructFieldHandler.op
        )
        updated_target = replace(target, value=coerced)
        updated_struct = _replace_struct_path(
            prop.value, path, updated_target
        )
        updated_prop = replace(prop, value=updated_struct)
        return _replace_property(value, row, prop, updated_prop)

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        row_name, prop_name, array_index, path, _ = self._params(operation)
        _, old_prop = _cell(
            before,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableSetStructFieldHandler.op,
        )
        _, new_prop = _cell(
            after,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableSetStructFieldHandler.op,
        )
        old_field = _resolve_struct_field(
            old_prop, path, op_name=DataTableSetStructFieldHandler.op
        )
        new_field = _resolve_struct_field(
            new_prop, path, op_name=DataTableSetStructFieldHandler.op
        )
        return (
            f"row {row_name!r} property {prop_name!r} array_index "
            f"{array_index} path {path!r}: "
            f"{old_field.value!r} -> {new_field.value!r}"
        )


class DataTableSetArrayHandler:
    """Replace one ``ArrayProperty`` DataTable cell declaratively.

    ``value`` is a JSON list of array elements. Supported element types are
    scalar properties (``IntProperty``, ``FloatProperty``, ``BoolProperty``,
    ``ByteProperty``, ``EnumProperty``, ``NameProperty``, ``StrProperty``),
    ``TextProperty`` (using the ``datatable.set_text`` value schema per
    element, preserving existing element flags by index when omitted),
    ``StructProperty`` arrays of native structs (using the
    ``datatable.set_struct`` value schema per element), and arrays of tagged
    structs (using a JSON object mapping every struct field name to its
    value). The whole array is replaced, so its length may change.
    """

    op = "datatable.set_array"
    codec_id = "record.datatable"
    api_version = API_VERSION

    _REQUIRED_PARAMS = frozenset({"row", "property", "value"})
    _ALLOWED_PARAMS = _REQUIRED_PARAMS | {"array_index"}

    @staticmethod
    def _params(
        operation: object,
    ) -> tuple[str, str, int, tuple[object, ...]]:
        if not isinstance(operation, ModOperation):
            raise DataTableOperationError("operation must be a ModOperation")
        if operation.op != DataTableSetArrayHandler.op:
            raise DataTableOperationError(
                f"datatable.set_array cannot apply operation {operation.op!r}"
            )
        keys = set(operation.params)
        missing = DataTableSetArrayHandler._REQUIRED_PARAMS - keys
        if missing:
            raise DataTableOperationError(
                "datatable.set_array is missing parameter(s): "
                + ", ".join(sorted(missing))
            )
        unknown = keys - DataTableSetArrayHandler._ALLOWED_PARAMS
        if unknown:
            raise DataTableOperationError(
                "datatable.set_array has unknown parameter(s): "
                + ", ".join(sorted(unknown))
            )
        row = _validate_name(operation.params["row"], "row")
        prop = _validate_name(operation.params["property"], "property")
        array_index = _validate_array_index(
            operation.params.get("array_index", 0)
        )
        value = operation.params["value"]
        if not isinstance(value, (list, tuple)):
            raise DataTableOperationError(
                "datatable.set_array value must be a list of array elements"
            )
        if len(value) > _MAX_ARRAY_ITEMS:
            raise DataTableOperationError(
                "datatable.set_array value has too many array elements"
            )
        for index, item in enumerate(value):
            if item is None:
                raise DataTableOperationError(
                    f"datatable.set_array value element {index} must not be "
                    "null"
                )
            _validate_plain_value(
                item,
                op_name=DataTableSetArrayHandler.op,
                label=f"value element {index}",
            )
        return row, prop, array_index, tuple(value)

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        row, prop, array_index, _ = self._params(operation)
        return f"row {row!r} property {prop!r} array_index {array_index}"

    def apply(self, value: object, operation: ModOperation) -> DataTable:
        row_name, prop_name, array_index, items = self._params(operation)
        row, prop = _cell(
            value,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableSetArrayHandler.op,
        )
        if prop.type != "ArrayProperty":
            raise DataTableOperationError(
                "datatable.set_array requires an ArrayProperty cell, got "
                f"{prop.type}"
            )
        coerced = _coerce_array_property(
            prop, items, op_name=DataTableSetArrayHandler.op
        )
        updated_prop = replace(prop, value=coerced)
        return _replace_property(value, row, prop, updated_prop)

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        row_name, prop_name, array_index, _ = self._params(operation)
        _, old_prop = _cell(
            before,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableSetArrayHandler.op,
        )
        _, new_prop = _cell(
            after,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableSetArrayHandler.op,
        )
        return (
            f"row {row_name!r} property {prop_name!r} array_index "
            f"{array_index}: {old_prop.value!r} -> {new_prop.value!r}"
        )


def _validate_element_index(value: object, label: str, *, op_name: str) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= 0x7FFFFFFF
    ):
        raise DataTableOperationError(
            f"{op_name} {label} must be a nonnegative signed 32-bit integer"
        )
    return value


def _require_array_property(
    prop: DataTableProperty, *, op_name: str
) -> tuple[str, tuple[object, ...]]:
    if prop.type != "ArrayProperty":
        raise DataTableOperationError(
            f"{op_name} requires an ArrayProperty cell, got {prop.type}"
        )
    if not isinstance(prop.inner_type, str) or not prop.inner_type:
        raise DataTableOperationError(
            f"{op_name} requires an ArrayProperty with an inner type"
        )
    if prop.inner_type not in _SUPPORTED_ARRAY_ELEMENT_TYPES:
        raise DataTableOperationError(
            f"{op_name} does not support ArrayProperty inner type "
            f"{prop.inner_type!r}"
        )
    if not isinstance(prop.value, tuple):
        raise DataTableOperationError(
            f"{op_name} requires a decoded ArrayProperty tuple value"
        )
    return prop.inner_type, prop.value


def _coerce_array_element(
    prop: DataTableProperty,
    value: object,
    old_values: tuple[object, ...],
    *,
    op_name: str,
    label: str,
) -> object:
    inner_type, _ = _require_array_property(prop, op_name=op_name)
    if inner_type == "StructProperty":
        struct_type = _array_struct_type(prop, old_values)
        if struct_type in _NATIVE_STRUCT_SPECS:
            return _coerce_native_struct(struct_type, value, op_name=op_name)
        template = next(
            (
                item
                for item in old_values
                if isinstance(item, DataTableStruct)
            ),
            None,
        )
        if template is None:
            if struct_type is None:
                raise DataTableOperationError(
                    f"{op_name} cannot edit a struct array whose struct type "
                    "is unknown"
                )
            raise DataTableOperationError(
                f"{op_name} cannot infer the fields of {struct_type!r} struct "
                "array elements from an empty array"
            )
        return _coerce_tagged_struct(template, value, op_name=op_name)
    if inner_type == "TextProperty":
        spec = _parse_text_value(value, op_name=op_name)
        return _text_from_spec(spec, 0, op_name=op_name)
    if inner_type == "SoftObjectProperty":
        return _coerce_soft_object(
            value,
            op_name=op_name,
            label=label,
            pkg=_property_package(prop),
        )
    if inner_type == "ObjectProperty":
        return _coerce_object_reference(
            value,
            op_name=op_name,
            label=label,
            pkg=_property_package(prop),
        )
    return _coerce_array_scalar(
        inner_type, value, label=label, op_name=op_name
    )


class DataTableInsertArrayElementHandler:
    """Insert one element into an ArrayProperty DataTable cell.

    The element is inserted before the zero-based index; index equal to the
    current length appends. Supported element types and value schemas match
    datatable.set_array. New TextProperty elements use default flags unless
    the value object supplies flags. Struct arrays require an existing
    element template (or a known native struct type) to infer fields.
    """

    op = "datatable.insert_array_element"
    codec_id = "record.datatable"
    api_version = API_VERSION

    _REQUIRED_PARAMS = frozenset({"row", "property", "index", "value"})
    _ALLOWED_PARAMS = _REQUIRED_PARAMS | {"array_index"}

    @staticmethod
    def _params(
        operation: object,
    ) -> tuple[str, str, int, int, object]:
        if not isinstance(operation, ModOperation):
            raise DataTableOperationError("operation must be a ModOperation")
        if operation.op != DataTableInsertArrayElementHandler.op:
            raise DataTableOperationError(
                "datatable.insert_array_element cannot apply operation "
                f"{operation.op!r}"
            )
        keys = set(operation.params)
        missing = DataTableInsertArrayElementHandler._REQUIRED_PARAMS - keys
        if missing:
            raise DataTableOperationError(
                "datatable.insert_array_element is missing parameter(s): "
                + ", ".join(sorted(missing))
            )
        unknown = keys - DataTableInsertArrayElementHandler._ALLOWED_PARAMS
        if unknown:
            raise DataTableOperationError(
                "datatable.insert_array_element has unknown parameter(s): "
                + ", ".join(sorted(unknown))
            )
        row = _validate_name(operation.params["row"], "row")
        prop = _validate_name(operation.params["property"], "property")
        array_index = _validate_array_index(
            operation.params.get("array_index", 0)
        )
        index = _validate_element_index(
            operation.params["index"],
            "index",
            op_name=DataTableInsertArrayElementHandler.op,
        )
        element = operation.params["value"]
        if element is None:
            raise DataTableOperationError(
                "datatable.insert_array_element value must not be null"
            )
        _validate_plain_value(
            element,
            op_name=DataTableInsertArrayElementHandler.op,
            label="value",
        )
        return row, prop, array_index, index, element

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        row, prop, array_index, _, _ = self._params(operation)
        return f"row {row!r} property {prop!r} array_index {array_index}"

    def apply(self, value: object, operation: ModOperation) -> DataTable:
        row_name, prop_name, array_index, index, element = self._params(
            operation
        )
        row, prop = _cell(
            value,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableInsertArrayElementHandler.op,
        )
        _, old_values = _require_array_property(
            prop, op_name=DataTableInsertArrayElementHandler.op
        )
        if index > len(old_values):
            raise DataTableOperationError(
                "datatable.insert_array_element index "
                f"{index} is out of range for array of length {len(old_values)}"
            )
        if len(old_values) >= _MAX_ARRAY_ITEMS:
            raise DataTableOperationError(
                "datatable.insert_array_element would exceed the maximum "
                "array length"
            )
        coerced = _coerce_array_element(
            prop,
            element,
            old_values,
            op_name=DataTableInsertArrayElementHandler.op,
            label=f"array element {index}",
        )
        new_values = old_values[:index] + (coerced,) + old_values[index:]
        updated_prop = replace(prop, value=new_values)
        return _replace_property(value, row, prop, updated_prop)

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        row_name, prop_name, array_index, index, _ = self._params(operation)
        _, old_prop = _cell(
            before,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableInsertArrayElementHandler.op,
        )
        _, new_prop = _cell(
            after,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableInsertArrayElementHandler.op,
        )
        old_values = tuple(old_prop.value)
        new_values = tuple(new_prop.value)
        displaced = old_values[index] if index < len(old_values) else None
        inserted = new_values[index] if index < len(new_values) else None
        return (
            f"row {row_name!r} property {prop_name!r} array_index "
            f"{array_index} array index {index}: {displaced!r} -> "
            f"{inserted!r} (length {len(old_values)} -> {len(new_values)})"
        )


class DataTableRemoveArrayElementHandler:
    """Remove one element from an ArrayProperty DataTable cell by index."""

    op = "datatable.remove_array_element"
    codec_id = "record.datatable"
    api_version = API_VERSION

    _REQUIRED_PARAMS = frozenset({"row", "property", "index"})
    _ALLOWED_PARAMS = _REQUIRED_PARAMS | {"array_index"}

    @staticmethod
    def _params(
        operation: object,
    ) -> tuple[str, str, int, int]:
        if not isinstance(operation, ModOperation):
            raise DataTableOperationError("operation must be a ModOperation")
        if operation.op != DataTableRemoveArrayElementHandler.op:
            raise DataTableOperationError(
                "datatable.remove_array_element cannot apply operation "
                f"{operation.op!r}"
            )
        keys = set(operation.params)
        missing = DataTableRemoveArrayElementHandler._REQUIRED_PARAMS - keys
        if missing:
            raise DataTableOperationError(
                "datatable.remove_array_element is missing parameter(s): "
                + ", ".join(sorted(missing))
            )
        unknown = keys - DataTableRemoveArrayElementHandler._ALLOWED_PARAMS
        if unknown:
            raise DataTableOperationError(
                "datatable.remove_array_element has unknown parameter(s): "
                + ", ".join(sorted(unknown))
            )
        row = _validate_name(operation.params["row"], "row")
        prop = _validate_name(operation.params["property"], "property")
        array_index = _validate_array_index(
            operation.params.get("array_index", 0)
        )
        index = _validate_element_index(
            operation.params["index"],
            "index",
            op_name=DataTableRemoveArrayElementHandler.op,
        )
        return row, prop, array_index, index

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        row, prop, array_index, _ = self._params(operation)
        return f"row {row!r} property {prop!r} array_index {array_index}"

    def apply(self, value: object, operation: ModOperation) -> DataTable:
        row_name, prop_name, array_index, index = self._params(operation)
        row, prop = _cell(
            value,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableRemoveArrayElementHandler.op,
        )
        _, old_values = _require_array_property(
            prop, op_name=DataTableRemoveArrayElementHandler.op
        )
        if index >= len(old_values):
            raise DataTableOperationError(
                "datatable.remove_array_element index "
                f"{index} is out of range for array of length {len(old_values)}"
            )
        new_values = old_values[:index] + old_values[index + 1 :]
        updated_prop = replace(prop, value=new_values)
        return _replace_property(value, row, prop, updated_prop)

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        row_name, prop_name, array_index, index = self._params(operation)
        _, old_prop = _cell(
            before,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableRemoveArrayElementHandler.op,
        )
        _, new_prop = _cell(
            after,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableRemoveArrayElementHandler.op,
        )
        old_values = tuple(old_prop.value)
        new_values = tuple(new_prop.value)
        removed = old_values[index] if index < len(old_values) else None
        replacement = new_values[index] if index < len(new_values) else None
        return (
            f"row {row_name!r} property {prop_name!r} array_index "
            f"{array_index} array index {index}: {removed!r} -> "
            f"{replacement!r} (length {len(old_values)} -> {len(new_values)})"
        )


class DataTableMoveArrayElementHandler:
    """Move one element to another index in an ArrayProperty cell.

    Both indexes refer to the original array; after moving, the element ends
    up at to_index and all other elements keep their relative order.
    """

    op = "datatable.move_array_element"
    codec_id = "record.datatable"
    api_version = API_VERSION

    _REQUIRED_PARAMS = frozenset({"row", "property", "from_index", "to_index"})
    _ALLOWED_PARAMS = _REQUIRED_PARAMS | {"array_index"}

    @staticmethod
    def _params(
        operation: object,
    ) -> tuple[str, str, int, int, int]:
        if not isinstance(operation, ModOperation):
            raise DataTableOperationError("operation must be a ModOperation")
        if operation.op != DataTableMoveArrayElementHandler.op:
            raise DataTableOperationError(
                "datatable.move_array_element cannot apply operation "
                f"{operation.op!r}"
            )
        keys = set(operation.params)
        missing = DataTableMoveArrayElementHandler._REQUIRED_PARAMS - keys
        if missing:
            raise DataTableOperationError(
                "datatable.move_array_element is missing parameter(s): "
                + ", ".join(sorted(missing))
            )
        unknown = keys - DataTableMoveArrayElementHandler._ALLOWED_PARAMS
        if unknown:
            raise DataTableOperationError(
                "datatable.move_array_element has unknown parameter(s): "
                + ", ".join(sorted(unknown))
            )
        row = _validate_name(operation.params["row"], "row")
        prop = _validate_name(operation.params["property"], "property")
        array_index = _validate_array_index(
            operation.params.get("array_index", 0)
        )
        from_index = _validate_element_index(
            operation.params["from_index"],
            "from_index",
            op_name=DataTableMoveArrayElementHandler.op,
        )
        to_index = _validate_element_index(
            operation.params["to_index"],
            "to_index",
            op_name=DataTableMoveArrayElementHandler.op,
        )
        return row, prop, array_index, from_index, to_index

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        row, prop, array_index, _, _ = self._params(operation)
        return f"row {row!r} property {prop!r} array_index {array_index}"

    def apply(self, value: object, operation: ModOperation) -> DataTable:
        row_name, prop_name, array_index, from_index, to_index = self._params(
            operation
        )
        row, prop = _cell(
            value,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableMoveArrayElementHandler.op,
        )
        _, old_values = _require_array_property(
            prop, op_name=DataTableMoveArrayElementHandler.op
        )
        if from_index >= len(old_values) or to_index >= len(old_values):
            raise DataTableOperationError(
                "datatable.move_array_element index is out of range for "
                f"array of length {len(old_values)}"
            )
        if from_index == to_index:
            return value
        items = list(old_values)
        item = items.pop(from_index)
        items.insert(to_index, item)
        updated_prop = replace(prop, value=tuple(items))
        return _replace_property(value, row, prop, updated_prop)

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        row_name, prop_name, array_index, from_index, to_index = self._params(
            operation
        )
        _, old_prop = _cell(
            before,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableMoveArrayElementHandler.op,
        )
        _, new_prop = _cell(
            after,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableMoveArrayElementHandler.op,
        )
        old_values = tuple(old_prop.value)
        new_values = tuple(new_prop.value)
        moved = (
            old_values[from_index] if from_index < len(old_values) else None
        )
        return (
            f"row {row_name!r} property {prop_name!r} array_index "
            f"{array_index} array index {from_index} -> {to_index}: "
            f"{moved!r} (length {len(old_values)} -> {len(new_values)})"
        )


class DataTableSetMapEntryHandler:
    """Set or add one entry in a supported ``MapProperty`` DataTable cell.

    Supported maps have self-contained scalar key and value types
    (``BoolProperty``, ``ByteProperty``, ``FloatProperty``,
    ``IntProperty``, ``StrProperty``), FName-backed types
    (``EnumProperty``, ``NameProperty``, ``SoftObjectProperty``), or
    package-local ``ObjectProperty`` indices. Maps containing FText,
    structs, arrays, or other complex types remain opaque and are rejected.
    Existing key order and untouched entry wire bytes are preserved; new keys
    are appended.
    """

    op = "datatable.set_map_entry"
    codec_id = "record.datatable"
    api_version = API_VERSION

    _REQUIRED_PARAMS = frozenset({"row", "property", "key", "value"})
    _ALLOWED_PARAMS = _REQUIRED_PARAMS | {"array_index"}

    @staticmethod
    def _params(
        operation: object,
    ) -> tuple[str, str, int, object, object]:
        if not isinstance(operation, ModOperation):
            raise DataTableOperationError("operation must be a ModOperation")
        if operation.op != DataTableSetMapEntryHandler.op:
            raise DataTableOperationError(
                "datatable.set_map_entry cannot apply operation "
                f"{operation.op!r}"
            )
        keys = set(operation.params)
        missing = DataTableSetMapEntryHandler._REQUIRED_PARAMS - keys
        if missing:
            raise DataTableOperationError(
                "datatable.set_map_entry is missing parameter(s): "
                + ", ".join(sorted(missing))
            )
        unknown = keys - DataTableSetMapEntryHandler._ALLOWED_PARAMS
        if unknown:
            raise DataTableOperationError(
                "datatable.set_map_entry has unknown parameter(s): "
                + ", ".join(sorted(unknown))
            )
        row = _validate_name(operation.params["row"], "row")
        prop = _validate_name(operation.params["property"], "property")
        array_index = _validate_array_index(
            operation.params.get("array_index", 0)
        )
        key = operation.params["key"]
        map_value = operation.params["value"]
        _validate_map_scalar(
            key, "key", op_name=DataTableSetMapEntryHandler.op
        )
        _validate_map_scalar(
            map_value, "value", op_name=DataTableSetMapEntryHandler.op
        )
        return row, prop, array_index, key, map_value

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        row, prop, array_index, key, _ = self._params(operation)
        return (
            f"row {row!r} property {prop!r} array_index {array_index} "
            f"map key {_map_key_descriptor(key)}"
        )

    def apply(self, value: object, operation: ModOperation) -> DataTable:
        row_name, prop_name, array_index, key, map_value = self._params(
            operation
        )
        row, prop = _cell(
            value,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableSetMapEntryHandler.op,
        )
        if prop.type != "MapProperty":
            raise DataTableOperationError(
                "datatable.set_map_entry requires a MapProperty cell, got "
                f"{prop.type}"
            )
        entries = _decode_map_entries(
            prop, op_name=DataTableSetMapEntryHandler.op
        )
        key_type = str(prop.key_type)
        value_type = str(prop.value_type)
        pkg = _property_package(prop)
        new_key = _coerce_map_scalar(
            key,
            key_type,
            "map key",
            op_name=DataTableSetMapEntryHandler.op,
            pkg=pkg,
            exact_int_float=True,
        )
        new_value = _coerce_map_scalar(
            map_value,
            value_type,
            "map value",
            op_name=DataTableSetMapEntryHandler.op,
            pkg=pkg,
        )
        found = None
        for index, (existing_key, existing_value) in enumerate(entries):
            if _map_scalar_equal(
                new_key, existing_key, key_type, as_key=True
            ):
                if _map_scalar_equal(
                    new_value, existing_value, value_type, as_key=False
                ):
                    return value
                found = index
                break
        if found is None:
            entries.append((new_key, new_value))
        else:
            old_key, _ = entries[found]
            entries[found] = (old_key, new_value)
        body = _encode_map_entries(
            [(item[0].raw, item[1].raw) for item in entries],
            op_name=DataTableSetMapEntryHandler.op,
        )
        updated_prop = replace(prop, value=DataTableOpaque(body))
        return _replace_property(value, row, prop, updated_prop)

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        row_name, prop_name, array_index, key, _ = self._params(operation)
        _, old_prop = _cell(
            before,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableSetMapEntryHandler.op,
        )
        _, new_prop = _cell(
            after,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableSetMapEntryHandler.op,
        )
        old_entries = _decode_map_entries(
            old_prop, op_name=DataTableSetMapEntryHandler.op
        )
        new_entries = _decode_map_entries(
            new_prop, op_name=DataTableSetMapEntryHandler.op
        )
        key_type = str(old_prop.key_type)
        coerced_key = _coerce_map_scalar(
            key,
            key_type,
            "map key",
            op_name=DataTableSetMapEntryHandler.op,
            pkg=_property_package(old_prop),
            exact_int_float=True,
        )
        old_value = next(
            (
                entry[1].value
                for entry in old_entries
                if _map_scalar_equal(
                    coerced_key, entry[0], key_type, as_key=True
                )
            ),
            None,
        )
        new_value = next(
            (
                entry[1].value
                for entry in new_entries
                if _map_scalar_equal(
                    coerced_key, entry[0], key_type, as_key=True
                )
            ),
            None,
        )
        return (
            f"row {row_name!r} property {prop_name!r} array_index "
            f"{array_index} map key {_describe_map_key(key)}: "
            f"{old_value!r} -> {new_value!r}"
        )


class DataTableRemoveMapEntryHandler:
    """Remove one entry from a supported ``MapProperty`` DataTable cell.

    Supported maps, value schemas, FName resolution rules, and conflict rules
    match ``datatable.set_map_entry``. Missing keys, duplicate keys in
    malformed maps, out-of-range object indices, and unsupported element types
    are rejected. The remaining map entries keep their original order and wire
    bytes.
    """

    op = "datatable.remove_map_entry"
    codec_id = "record.datatable"
    api_version = API_VERSION

    _REQUIRED_PARAMS = frozenset({"row", "property", "key"})
    _ALLOWED_PARAMS = _REQUIRED_PARAMS | {"array_index"}

    @staticmethod
    def _params(
        operation: object,
    ) -> tuple[str, str, int, object]:
        if not isinstance(operation, ModOperation):
            raise DataTableOperationError("operation must be a ModOperation")
        if operation.op != DataTableRemoveMapEntryHandler.op:
            raise DataTableOperationError(
                "datatable.remove_map_entry cannot apply operation "
                f"{operation.op!r}"
            )
        keys = set(operation.params)
        missing = DataTableRemoveMapEntryHandler._REQUIRED_PARAMS - keys
        if missing:
            raise DataTableOperationError(
                "datatable.remove_map_entry is missing parameter(s): "
                + ", ".join(sorted(missing))
            )
        unknown = keys - DataTableRemoveMapEntryHandler._ALLOWED_PARAMS
        if unknown:
            raise DataTableOperationError(
                "datatable.remove_map_entry has unknown parameter(s): "
                + ", ".join(sorted(unknown))
            )
        row = _validate_name(operation.params["row"], "row")
        prop = _validate_name(operation.params["property"], "property")
        array_index = _validate_array_index(
            operation.params.get("array_index", 0)
        )
        key = operation.params["key"]
        _validate_map_scalar(
            key, "key", op_name=DataTableRemoveMapEntryHandler.op
        )
        return row, prop, array_index, key

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        row, prop, array_index, key = self._params(operation)
        return (
            f"row {row!r} property {prop!r} array_index {array_index} "
            f"map key {_map_key_descriptor(key)}"
        )

    def apply(self, value: object, operation: ModOperation) -> DataTable:
        row_name, prop_name, array_index, key = self._params(operation)
        row, prop = _cell(
            value,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableRemoveMapEntryHandler.op,
        )
        if prop.type != "MapProperty":
            raise DataTableOperationError(
                "datatable.remove_map_entry requires a MapProperty cell, "
                f"got {prop.type}"
            )
        entries = _decode_map_entries(
            prop, op_name=DataTableRemoveMapEntryHandler.op
        )
        key_type = str(prop.key_type)
        target_key = _coerce_map_scalar(
            key,
            key_type,
            "map key",
            op_name=DataTableRemoveMapEntryHandler.op,
            pkg=_property_package(prop),
            exact_int_float=True,
        )
        matches = [
            index
            for index, (existing_key, _) in enumerate(entries)
            if _map_scalar_equal(
                target_key, existing_key, key_type, as_key=True
            )
        ]
        if not matches:
            raise DataTableOperationError(
                f"datatable.remove_map_entry target map has no entry for "
                f"key {key!r}"
            )
        if len(matches) > 1:
            raise DataTableOperationError(
                "datatable.remove_map_entry target map has duplicate keys "
                f"for {key!r}; refusing an ambiguous removal"
            )
        del entries[matches[0]]
        body = _encode_map_entries(
            [(item[0].raw, item[1].raw) for item in entries],
            op_name=DataTableRemoveMapEntryHandler.op,
        )
        updated_prop = replace(prop, value=DataTableOpaque(body))
        return _replace_property(value, row, prop, updated_prop)

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        row_name, prop_name, array_index, key = self._params(operation)
        _, old_prop = _cell(
            before,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableRemoveMapEntryHandler.op,
        )
        _, new_prop = _cell(
            after,
            row_name,
            prop_name,
            array_index,
            op_name=DataTableRemoveMapEntryHandler.op,
        )
        old_entries = _decode_map_entries(
            old_prop, op_name=DataTableRemoveMapEntryHandler.op
        )
        new_entries = _decode_map_entries(
            new_prop, op_name=DataTableRemoveMapEntryHandler.op
        )
        key_type = str(old_prop.key_type)
        coerced_key = _coerce_map_scalar(
            key,
            key_type,
            "map key",
            op_name=DataTableRemoveMapEntryHandler.op,
            pkg=_property_package(old_prop),
            exact_int_float=True,
        )
        old_value = next(
            (
                entry[1].value
                for entry in old_entries
                if _map_scalar_equal(
                    coerced_key, entry[0], key_type, as_key=True
                )
            ),
            None,
        )
        new_value = next(
            (
                entry[1].value
                for entry in new_entries
                if _map_scalar_equal(
                    coerced_key, entry[0], key_type, as_key=True
                )
            ),
            None,
        )
        return (
            f"row {row_name!r} property {prop_name!r} array_index "
            f"{array_index} map key {_describe_map_key(key)}: "
            f"{old_value!r} -> {new_value!r}"
        )


_MAX_TABLE_ROWS = 10_000_000


def _require_table(value: object, *, op_name: str) -> DataTable:
    if not isinstance(value, DataTable):
        raise DataTableOperationError(
            f"{op_name} requires a decoded DataTable value"
        )
    return value


def _require_row(table: DataTable, row_name: str) -> DataTableRow:
    row = table.row(row_name)
    if row is None:
        raise DataTableOperationError(
            f"DataTable has no row named {row_name!r}"
        )
    return row


def _row_conflict_key(row_name: str) -> str:
    return f"row {row_name!r}"


class DataTableAddRowHandler:
    """Append a new DataTable row cloned from an existing prototype row.

    The new row is appended at the end of the table and copies the
    prototype's decoded properties and wire metadata. Existing rows are
    untouched. The new row must not already exist, the prototype row must
    exist, and the new row name must resolve in the package FName map during
    codec encoding (including existing ``Name_N`` instance suffixes). Use
    cell operations with the new row name to customize the copied values.
    """

    op = "datatable.add_row"
    codec_id = "record.datatable"
    api_version = API_VERSION

    _REQUIRED_PARAMS = frozenset({"row", "prototype"})
    _ALLOWED_PARAMS = _REQUIRED_PARAMS

    @staticmethod
    def _params(operation: object) -> tuple[str, str]:
        if not isinstance(operation, ModOperation):
            raise DataTableOperationError("operation must be a ModOperation")
        if operation.op != DataTableAddRowHandler.op:
            raise DataTableOperationError(
                f"datatable.add_row cannot apply operation {operation.op!r}"
            )
        keys = set(operation.params)
        missing = DataTableAddRowHandler._REQUIRED_PARAMS - keys
        if missing:
            raise DataTableOperationError(
                "datatable.add_row is missing parameter(s): "
                + ", ".join(sorted(missing))
            )
        unknown = keys - DataTableAddRowHandler._ALLOWED_PARAMS
        if unknown:
            raise DataTableOperationError(
                "datatable.add_row has unknown parameter(s): "
                + ", ".join(sorted(unknown))
            )
        row = _validate_name(operation.params["row"], "row")
        prototype = _validate_name(
            operation.params["prototype"], "prototype"
        )
        return row, prototype

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        row, _ = self._params(operation)
        return _row_conflict_key(row)

    def apply(self, value: object, operation: ModOperation) -> DataTable:
        row_name, prototype_name = self._params(operation)
        table = _require_table(value, op_name=DataTableAddRowHandler.op)
        if table.row(row_name) is not None:
            raise DataTableOperationError(
                f"DataTable already has a row named {row_name!r}"
            )
        prototype = _require_row(table, prototype_name)
        if len(table.rows) >= _MAX_TABLE_ROWS:
            raise DataTableOperationError(
                "datatable.add_row cannot add more rows to this DataTable"
            )
        added = replace(prototype, name=row_name, _name_wire=None)
        return replace(table, rows=table.rows + (added,))

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        row_name, prototype_name = self._params(operation)
        _require_table(before, op_name=DataTableAddRowHandler.op)
        _require_table(after, op_name=DataTableAddRowHandler.op)
        return (
            f"row {row_name!r}: absent -> added from prototype "
            f"{prototype_name!r}"
        )


class DataTableRemoveRowHandler:
    """Remove one existing row from a decoded DataTable.

    Remaining rows keep their order, decoded values, and original wire
    metadata. Missing rows are rejected; an emptied table keeps its row
    struct and encodes with zero rows.
    """

    op = "datatable.remove_row"
    codec_id = "record.datatable"
    api_version = API_VERSION

    _REQUIRED_PARAMS = frozenset({"row"})
    _ALLOWED_PARAMS = _REQUIRED_PARAMS

    @staticmethod
    def _params(operation: object) -> str:
        if not isinstance(operation, ModOperation):
            raise DataTableOperationError("operation must be a ModOperation")
        if operation.op != DataTableRemoveRowHandler.op:
            raise DataTableOperationError(
                f"datatable.remove_row cannot apply operation {operation.op!r}"
            )
        keys = set(operation.params)
        missing = DataTableRemoveRowHandler._REQUIRED_PARAMS - keys
        if missing:
            raise DataTableOperationError(
                "datatable.remove_row is missing parameter(s): "
                + ", ".join(sorted(missing))
            )
        unknown = keys - DataTableRemoveRowHandler._ALLOWED_PARAMS
        if unknown:
            raise DataTableOperationError(
                "datatable.remove_row has unknown parameter(s): "
                + ", ".join(sorted(unknown))
            )
        return _validate_name(operation.params["row"], "row")

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        return _row_conflict_key(self._params(operation))

    def apply(self, value: object, operation: ModOperation) -> DataTable:
        row_name = self._params(operation)
        table = _require_table(value, op_name=DataTableRemoveRowHandler.op)
        target = _require_row(table, row_name)
        remaining = tuple(item for item in table.rows if item is not target)
        return replace(table, rows=remaining)

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        row_name = self._params(operation)
        _require_table(before, op_name=DataTableRemoveRowHandler.op)
        _require_table(after, op_name=DataTableRemoveRowHandler.op)
        return f"row {row_name!r}: present -> removed"


class DataTableRenameRowHandler:
    """Rename one existing DataTable row in place.

    The row keeps its position, properties, and property wire metadata. A
    rename to the same name is a no-op returning the original table. Missing
    source rows and duplicate destination rows are rejected. The new name
    must resolve in the package FName map during codec encoding (including
    existing ``Name_N`` instance suffixes).
    """

    op = "datatable.rename_row"
    codec_id = "record.datatable"
    api_version = API_VERSION

    _REQUIRED_PARAMS = frozenset({"row", "new_name"})
    _ALLOWED_PARAMS = _REQUIRED_PARAMS

    @staticmethod
    def _params(operation: object) -> tuple[str, str]:
        if not isinstance(operation, ModOperation):
            raise DataTableOperationError("operation must be a ModOperation")
        if operation.op != DataTableRenameRowHandler.op:
            raise DataTableOperationError(
                f"datatable.rename_row cannot apply operation {operation.op!r}"
            )
        keys = set(operation.params)
        missing = DataTableRenameRowHandler._REQUIRED_PARAMS - keys
        if missing:
            raise DataTableOperationError(
                "datatable.rename_row is missing parameter(s): "
                + ", ".join(sorted(missing))
            )
        unknown = keys - DataTableRenameRowHandler._ALLOWED_PARAMS
        if unknown:
            raise DataTableOperationError(
                "datatable.rename_row has unknown parameter(s): "
                + ", ".join(sorted(unknown))
            )
        row = _validate_name(operation.params["row"], "row")
        new_name = _validate_name(
            operation.params["new_name"], "new_name"
        )
        return row, new_name

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        row, _ = self._params(operation)
        return _row_conflict_key(row)

    def apply(self, value: object, operation: ModOperation) -> DataTable:
        row_name, new_name = self._params(operation)
        table = _require_table(value, op_name=DataTableRenameRowHandler.op)
        target = _require_row(table, row_name)
        if new_name == row_name:
            return table
        if table.row(new_name) is not None:
            raise DataTableOperationError(
                f"DataTable already has a row named {new_name!r}"
            )
        renamed = replace(target, name=new_name, _name_wire=None)
        return replace(
            table,
            rows=tuple(
                renamed if item is target else item for item in table.rows
            ),
        )

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        row_name, new_name = self._params(operation)
        _require_table(before, op_name=DataTableRenameRowHandler.op)
        _require_table(after, op_name=DataTableRenameRowHandler.op)
        return (
            f"row {row_name!r}: name {row_name!r} -> {new_name!r}"
        )


def _validate_locres_model(value: object, *, op_name: str) -> LocResFile:
    if not isinstance(value, LocResFile):
        raise LocResOperationError(
            f"{op_name} requires a decoded LocResFile value"
        )
    if value.version not in (2, 3):
        raise LocResOperationError(
            f"{op_name} requires a locres version 2 or 3 file"
        )
    if not isinstance(value.strings, tuple):
        raise LocResOperationError(
            f"{op_name} requires a valid decoded LocResFile"
        )
    for item in value.strings:
        if not isinstance(item, LocResString):
            raise LocResOperationError(
                f"{op_name} requires a valid decoded LocResFile"
            )
        if not isinstance(item.text, str):
            raise LocResOperationError(
                f"{op_name} requires a valid decoded LocResFile"
            )
        if (
            isinstance(item.ref_count, bool)
            or not isinstance(item.ref_count, int)
            or not -(2**31) <= item.ref_count < 2**31
        ):
            raise LocResOperationError(
                f"{op_name} requires a valid decoded LocResFile"
            )
    if not isinstance(value.namespaces, tuple):
        raise LocResOperationError(
            f"{op_name} requires a valid decoded LocResFile"
        )
    for namespace_item in value.namespaces:
        if not isinstance(namespace_item, LocResNamespace):
            raise LocResOperationError(
                f"{op_name} requires a valid decoded LocResFile"
            )
        if not isinstance(namespace_item.name, str):
            raise LocResOperationError(
                f"{op_name} requires a valid decoded LocResFile"
            )
        if not isinstance(namespace_item.entries, tuple):
            raise LocResOperationError(
                f"{op_name} requires a valid decoded LocResFile"
            )
        for entry in namespace_item.entries:
            if not isinstance(entry, LocResEntry):
                raise LocResOperationError(
                    f"{op_name} requires a valid decoded LocResFile"
                )
            if not isinstance(entry.key, str):
                raise LocResOperationError(
                    f"{op_name} requires a valid decoded LocResFile"
                )
            if (
                isinstance(entry.string_index, bool)
                or not isinstance(entry.string_index, int)
                or entry.string_index < 0
            ):
                raise LocResOperationError(
                    f"{op_name} requires a valid decoded LocResFile"
                )
    return value


def _validate_locres_indices(model: LocResFile, *, op_name: str) -> None:
    for item in model.namespaces:
        for entry in item.entries:
            if entry.string_index >= len(model.strings):
                raise LocResOperationError(
                    f"{op_name} requires a valid decoded LocResFile "
                    "(out-of-range string index)"
                )


def _locres_lookup_text(
    model: LocResFile, namespace: str, key: str, *, op_name: str
) -> str | None:
    namespace_matches = [
        item for item in model.namespaces if item.name == namespace
    ]
    if not namespace_matches:
        return None
    matches = [
        entry
        for item in namespace_matches
        for entry in item.entries
        if entry.key == key
    ]
    if not matches:
        return None
    if len(matches) > 1:
        raise LocResOperationError(
            f"{op_name} found {len(matches)} entries for namespace "
            f"{namespace!r} key {key!r}; refusing an ambiguous lookup"
        )
    if matches[0].string_index >= len(model.strings):
        raise LocResOperationError(
            f"{op_name} found an entry with an out-of-range string index"
        )
    return model.strings[matches[0].string_index].text


class LocResReplaceStringHandler:
    """Replace one localized string in a decoded ``LocResFile``.

    ``key`` selects the entry inside ``namespace`` (an empty string targets
    the default namespace). The entry's key and hashes, unedited entries'
    string indices, and untouched strings' text stay intact. When the selected
    string index is unique, its text is replaced in place. When the index is
    shared with other entries, a new string-table entry is appended, only the
    selected entry is repointed to it, and the original string's ``ref_count``
    is decremented when it matches the number of referencing entries (or
    preserved when the existing metadata is inconsistent). Edited strings use
    the codec's canonical encoding.
    """

    op = "locres.replace_string"
    codec_id = "record.locres"
    api_version = API_VERSION

    _REQUIRED_PARAMS = frozenset({"key", "value"})
    _ALLOWED_PARAMS = _REQUIRED_PARAMS | {"namespace"}

    @staticmethod
    def _params(operation: object) -> tuple[str, str, str]:
        if not isinstance(operation, ModOperation):
            raise LocResOperationError("operation must be a ModOperation")
        if operation.op != LocResReplaceStringHandler.op:
            raise LocResOperationError(
                f"locres.replace_string cannot apply operation {operation.op!r}"
            )
        keys = set(operation.params)
        missing = LocResReplaceStringHandler._REQUIRED_PARAMS - keys
        if missing:
            raise LocResOperationError(
                "locres.replace_string is missing parameter(s): "
                + ", ".join(sorted(missing))
            )
        unknown = keys - LocResReplaceStringHandler._ALLOWED_PARAMS
        if unknown:
            raise LocResOperationError(
                "locres.replace_string has unknown parameter(s): "
                + ", ".join(sorted(unknown))
            )
        namespace = operation.params.get("namespace", "")
        if not isinstance(namespace, str):
            raise LocResOperationError("namespace must be a string")
        if "\x00" in namespace:
            raise LocResOperationError("namespace must not contain NUL characters")
        if _contains_surrogate(namespace):
            raise LocResOperationError(
                "namespace must not contain surrogate characters"
            )
        key = operation.params["key"]
        if not isinstance(key, str) or not key:
            raise LocResOperationError("key must be a non-empty string")
        if "\x00" in key:
            raise LocResOperationError("key must not contain NUL characters")
        if _contains_surrogate(key):
            raise LocResOperationError(
                "key must not contain surrogate characters"
            )
        value = operation.params["value"]
        if not isinstance(value, str):
            raise LocResOperationError("value must be a string")
        if "\x00" in value:
            raise LocResOperationError("value must not contain NUL characters")
        if _contains_surrogate(value):
            raise LocResOperationError(
                "value must not contain surrogate characters"
            )
        return namespace, key, value

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        namespace, key, _ = self._params(operation)
        return f"namespace {namespace!r} key {key!r}"

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        namespace, key, _ = self._params(operation)
        _, _, old_string = self._resolve(before, namespace, key)
        _, _, new_string = self._resolve(after, namespace, key)
        return (
            f"namespace {namespace!r} key {key!r}: "
            f"{old_string.text!r} -> {new_string.text!r}"
        )

    @staticmethod
    def _validate_model(value: object) -> LocResFile:
        return _validate_locres_model(
            value, op_name=LocResReplaceStringHandler.op
        )

    @classmethod
    def _resolve(
        cls, value: object, namespace: str, key: str
    ) -> tuple[LocResFile, LocResEntry, LocResString]:
        value = cls._validate_model(value)
        namespace_found = False
        matches = []
        for item in value.namespaces:
            if item.name != namespace:
                continue
            namespace_found = True
            for entry in item.entries:
                if entry.key == key:
                    matches.append(entry)
        if not namespace_found:
            raise LocResOperationError(
                f"locres has no namespace named {namespace!r}"
            )
        if not matches:
            raise LocResOperationError(
                f"locres namespace {namespace!r} has no key named {key!r}"
            )
        if len(matches) > 1:
            raise LocResOperationError(
                f"locres namespace {namespace!r} has {len(matches)} entries for "
                f"key {key!r}; refusing an ambiguous replacement"
            )
        entry = matches[0]
        if not 0 <= entry.string_index < len(value.strings):
            raise LocResOperationError(
                f"locres key {key!r} references an out-of-range string index"
            )
        return value, entry, value.strings[entry.string_index]

    def apply(self, value: object, operation: ModOperation) -> LocResFile:
        namespace, key, new_text = self._params(operation)
        value = self._validate_model(value)
        _validate_locres_indices(
            value, op_name=LocResReplaceStringHandler.op
        )
        value, entry, current = self._resolve(value, namespace, key)
        if current.text == new_text:
            return value
        matching_entries = sum(
            1
            for item in value.namespaces
            for candidate in item.entries
            if candidate.string_index == entry.string_index
        )
        if matching_entries <= 1:
            updated = replace(current, text=new_text, encoding=None)
            strings = tuple(
                updated if index == entry.string_index else item
                for index, item in enumerate(value.strings)
            )
            return replace(value, strings=strings)
        # Shared string indices are common in compiled locres files (for
        # example identical battle lines). Replace only the selected entry so
        # unrelated keys that share the same string table entry stay intact.
        adjusted = (
            replace(current, ref_count=current.ref_count - 1)
            if current.ref_count == matching_entries and current.ref_count > 0
            else current
        )
        strings = tuple(
            adjusted if index == entry.string_index else item
            for index, item in enumerate(value.strings)
        ) + (LocResString(text=new_text, ref_count=1),)
        new_index = len(value.strings)
        namespaces = tuple(
            replace(
                namespace_item,
                entries=tuple(
                    replace(candidate, string_index=new_index)
                    if candidate is entry
                    else candidate
                    for candidate in namespace_item.entries
                ),
            )
            if any(candidate is entry for candidate in namespace_item.entries)
            else namespace_item
            for namespace_item in value.namespaces
        )
        return replace(value, strings=strings, namespaces=namespaces)


class LocResAddStringHandler:
    """Add one localized string entry to a decoded ``LocResFile``.

    ``key`` selects the entry inside optional ``namespace`` (defaults to the
    empty namespace); an existing namespace is used or a new namespace is
    appended. Existing keys are rejected so replacement stays explicit in
    ``locres.replace_string``. A fresh string-table entry is appended for the
    new text, preserving all existing string indices. Namespace and key
    hashes use the file version's optimized hash (CRC32 for version 2,
    CityHash64 UTF-16 folded for version 3). ``source_hash`` defaults to the
    CRC32 hash of the optional ``source`` string (default empty), matching
    the FText source-string hash stored in locres entries.
    """

    op = "locres.add_string"
    codec_id = "record.locres"
    api_version = API_VERSION

    _REQUIRED_PARAMS = frozenset({"key", "value"})
    _ALLOWED_PARAMS = _REQUIRED_PARAMS | {
        "namespace",
        "source",
        "source_hash",
    }

    @staticmethod
    def _params(operation: object) -> tuple[str, str, str, int]:
        if not isinstance(operation, ModOperation):
            raise LocResOperationError("operation must be a ModOperation")
        if operation.op != LocResAddStringHandler.op:
            raise LocResOperationError(
                f"locres.add_string cannot apply operation {operation.op!r}"
            )
        keys = set(operation.params)
        missing = LocResAddStringHandler._REQUIRED_PARAMS - keys
        if missing:
            raise LocResOperationError(
                "locres.add_string is missing parameter(s): "
                + ", ".join(sorted(missing))
            )
        unknown = keys - LocResAddStringHandler._ALLOWED_PARAMS
        if unknown:
            raise LocResOperationError(
                "locres.add_string has unknown parameter(s): "
                + ", ".join(sorted(unknown))
            )
        namespace = operation.params.get("namespace", "")
        if not isinstance(namespace, str):
            raise LocResOperationError("namespace must be a string")
        if "\x00" in namespace:
            raise LocResOperationError(
                "namespace must not contain NUL characters"
            )
        if _contains_surrogate(namespace):
            raise LocResOperationError(
                "namespace must not contain surrogate characters"
            )
        key = operation.params["key"]
        if not isinstance(key, str) or not key:
            raise LocResOperationError("key must be a non-empty string")
        if "\x00" in key:
            raise LocResOperationError("key must not contain NUL characters")
        if _contains_surrogate(key):
            raise LocResOperationError(
                "key must not contain surrogate characters"
            )
        value = operation.params["value"]
        if not isinstance(value, str):
            raise LocResOperationError("value must be a string")
        if "\x00" in value:
            raise LocResOperationError(
                "value must not contain NUL characters"
            )
        if _contains_surrogate(value):
            raise LocResOperationError(
                "value must not contain surrogate characters"
            )
        if "source" in operation.params and "source_hash" in operation.params:
            raise LocResOperationError(
                "locres.add_string accepts either source or source_hash, "
                "not both"
            )
        if "source_hash" in operation.params:
            source_hash = operation.params["source_hash"]
            if (
                isinstance(source_hash, bool)
                or not isinstance(source_hash, int)
                or not 0 <= source_hash <= 0xFFFFFFFF
            ):
                raise LocResOperationError(
                    "source_hash must be an unsigned 32-bit integer"
                )
        else:
            source = operation.params.get("source", "")
            if not isinstance(source, str):
                raise LocResOperationError("source must be a string")
            if "\x00" in source:
                raise LocResOperationError(
                    "source must not contain NUL characters"
                )
            if _contains_surrogate(source):
                raise LocResOperationError(
                    "source must not contain surrogate characters"
                )
            source_hash = _str_crc32(source)
        return namespace, key, value, source_hash

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        namespace, key, _, _ = self._params(operation)
        return f"namespace {namespace!r} key {key!r}"

    def apply(self, value: object, operation: ModOperation) -> LocResFile:
        namespace, key, new_text, source_hash = self._params(operation)
        model = _validate_locres_model(value, op_name=self.op)
        _validate_locres_indices(model, op_name=self.op)
        namespace_matches = [
            item for item in model.namespaces if item.name == namespace
        ]
        if len(namespace_matches) > 1:
            raise LocResOperationError(
                f"locres has {len(namespace_matches)} namespaces named "
                f"{namespace!r}; refusing an ambiguous insertion"
            )
        new_index = len(model.strings)
        entry = LocResEntry(
            key_hash=_locres_key_hash(key, model.version),
            key=key,
            source_hash=source_hash,
            string_index=new_index,
        )
        new_string = LocResString(text=new_text, ref_count=1)
        if not namespace_matches:
            new_namespace = LocResNamespace(
                name_hash=_locres_key_hash(namespace, model.version),
                name=namespace,
                entries=(entry,),
            )
            return replace(
                model,
                strings=model.strings + (new_string,),
                namespaces=model.namespaces + (new_namespace,),
            )
        namespace_item = namespace_matches[0]
        if any(
            candidate.key == key for candidate in namespace_item.entries
        ):
            raise LocResOperationError(
                f"locres namespace {namespace!r} already has key {key!r}"
            )
        updated_namespace = replace(
            namespace_item,
            entries=namespace_item.entries + (entry,),
        )
        namespaces = tuple(
            updated_namespace if item is namespace_item else item
            for item in model.namespaces
        )
        return replace(
            model,
            strings=model.strings + (new_string,),
            namespaces=namespaces,
        )

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        namespace, key, _, _ = self._params(operation)
        old_model = _validate_locres_model(before, op_name=self.op)
        new_model = _validate_locres_model(after, op_name=self.op)
        old_text = _locres_lookup_text(
            old_model, namespace, key, op_name=self.op
        )
        new_text = _locres_lookup_text(
            new_model, namespace, key, op_name=self.op
        )
        return (
            f"namespace {namespace!r} key {key!r}: "
            f"{old_text!r} -> {new_text!r}"
        )


class LocResRemoveStringHandler:
    """Remove one localized string entry from a decoded ``LocResFile``.

    ``key`` selects the entry inside optional ``namespace`` (defaults to the
    empty namespace). Missing namespaces/keys and duplicate keys are
    rejected. Untouched entries keep their string indices; the removed
    entry's string-table row is retained (so other indices stay stable) and
    its ``ref_count`` is decremented when it matched the number of
    referencing entries.
    """

    op = "locres.remove_string"
    codec_id = "record.locres"
    api_version = API_VERSION

    _REQUIRED_PARAMS = frozenset({"key"})
    _ALLOWED_PARAMS = _REQUIRED_PARAMS | {"namespace"}

    @staticmethod
    def _params(operation: object) -> tuple[str, str]:
        if not isinstance(operation, ModOperation):
            raise LocResOperationError("operation must be a ModOperation")
        if operation.op != LocResRemoveStringHandler.op:
            raise LocResOperationError(
                "locres.remove_string cannot apply operation "
                f"{operation.op!r}"
            )
        keys = set(operation.params)
        missing = LocResRemoveStringHandler._REQUIRED_PARAMS - keys
        if missing:
            raise LocResOperationError(
                "locres.remove_string is missing parameter(s): "
                + ", ".join(sorted(missing))
            )
        unknown = keys - LocResRemoveStringHandler._ALLOWED_PARAMS
        if unknown:
            raise LocResOperationError(
                "locres.remove_string has unknown parameter(s): "
                + ", ".join(sorted(unknown))
            )
        namespace = operation.params.get("namespace", "")
        if not isinstance(namespace, str):
            raise LocResOperationError("namespace must be a string")
        if "\x00" in namespace:
            raise LocResOperationError(
                "namespace must not contain NUL characters"
            )
        if _contains_surrogate(namespace):
            raise LocResOperationError(
                "namespace must not contain surrogate characters"
            )
        key = operation.params["key"]
        if not isinstance(key, str) or not key:
            raise LocResOperationError("key must be a non-empty string")
        if "\x00" in key:
            raise LocResOperationError("key must not contain NUL characters")
        if _contains_surrogate(key):
            raise LocResOperationError(
                "key must not contain surrogate characters"
            )
        return namespace, key

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        namespace, key = self._params(operation)
        return f"namespace {namespace!r} key {key!r}"

    @staticmethod
    def _resolve(
        model: LocResFile, namespace: str, key: str
    ) -> tuple[LocResNamespace, LocResEntry]:
        namespace_found = False
        matches: list[tuple[LocResNamespace, LocResEntry]] = []
        for item in model.namespaces:
            if item.name != namespace:
                continue
            namespace_found = True
            for entry in item.entries:
                if entry.key == key:
                    matches.append((item, entry))
        if not namespace_found:
            raise LocResOperationError(
                f"locres has no namespace named {namespace!r}"
            )
        if not matches:
            raise LocResOperationError(
                f"locres namespace {namespace!r} has no key named {key!r}"
            )
        if len(matches) > 1:
            raise LocResOperationError(
                f"locres namespace {namespace!r} has {len(matches)} entries "
                f"for key {key!r}; refusing an ambiguous removal"
            )
        return matches[0]

    def apply(self, value: object, operation: ModOperation) -> LocResFile:
        namespace, key = self._params(operation)
        model = _validate_locres_model(value, op_name=self.op)
        _validate_locres_indices(model, op_name=self.op)
        namespace_item, entry = self._resolve(model, namespace, key)
        if entry.string_index >= len(model.strings):
            raise LocResOperationError(
                "locres.remove_string target references an out-of-range "
                "string index"
            )
        updated_namespace = replace(
            namespace_item,
            entries=tuple(
                candidate
                for candidate in namespace_item.entries
                if candidate is not entry
            ),
        )
        namespaces = tuple(
            updated_namespace if item is namespace_item else item
            for item in model.namespaces
        )
        referencing = sum(
            1
            for item in model.namespaces
            for candidate in item.entries
            if candidate.string_index == entry.string_index
        )
        current = model.strings[entry.string_index]
        strings = model.strings
        if current.ref_count == referencing and current.ref_count > 0:
            updated_string = replace(
                current, ref_count=current.ref_count - 1
            )
            strings = tuple(
                updated_string if index == entry.string_index else item
                for index, item in enumerate(model.strings)
            )
        return replace(model, strings=strings, namespaces=namespaces)

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        namespace, key = self._params(operation)
        old_model = _validate_locres_model(before, op_name=self.op)
        new_model = _validate_locres_model(after, op_name=self.op)
        old_text = _locres_lookup_text(
            old_model, namespace, key, op_name=self.op
        )
        new_text = _locres_lookup_text(
            new_model, namespace, key, op_name=self.op
        )
        return (
            f"namespace {namespace!r} key {key!r}: "
            f"{old_text!r} -> {new_text!r}"
        )


__all__ = [
    "DataTableAddRowHandler",
    "DataTableOperationError",
    "DataTableRemoveMapEntryHandler",
    "DataTableRemoveRowHandler",
    "DataTableRenameRowHandler",
    "DataTableSetArrayHandler",
    "DataTableSetCellHandler",
    "DataTableSetMapEntryHandler",
    "DataTableSetStructFieldHandler",
    "DataTableSetStructHandler",
    "DataTableSetTextHandler",
    "LocResAddStringHandler",
    "LocResOperationError",
    "LocResRemoveStringHandler",
    "LocResReplaceStringHandler",
]
