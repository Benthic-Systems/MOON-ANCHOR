"""Declarative operation handlers for Record DataTable bundles."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
import math
import struct

from ...contracts import API_VERSION, ModOperation
from .datatable import (
    DataTable,
    DataTableColor,
    DataTableError,
    DataTableLinearColor,
    DataTableProperty,
    DataTableQuat,
    DataTableRotator,
    DataTableRow,
    DataTableStruct,
    DataTableText,
    DataTableVector,
)
from .locres import (
    LocResEntry,
    LocResError,
    LocResFile,
    LocResNamespace,
    LocResString,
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
        return value
    if kind in ("NameProperty", "EnumProperty"):
        if not isinstance(value, str) or not value or "\x00" in value:
            raise DataTableOperationError(
                f"{kind} cell value must be a non-empty string without NUL characters"
            )
        return value
    if kind == "ByteProperty":
        if isinstance(prop.value, str):
            if not isinstance(value, str) or not value or "\x00" in value:
                raise DataTableOperationError(
                    "ByteProperty enum cell value must be a non-empty string"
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
        if not isinstance(prop.value, DataTableText):
            raise DataTableOperationError(
                f"{op_name} requires a decoded FText value"
            )
        spec = _parse_text_value(value, op_name=op_name)
        return _text_from_spec(spec, prop.value.flags, op_name=op_name)
    if prop.type == "StructProperty":
        if prop.struct_type not in _NATIVE_STRUCT_SPECS:
            raise DataTableOperationError(
                f"{op_name} only supports editing scalar, FText, and native "
                "struct fields; use a deeper path for nested tagged structs"
            )
        return _coerce_native_struct(
            prop.struct_type, value, op_name=op_name
        )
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
        if isinstance(value, float) and not math.isfinite(value):
            raise DataTableOperationError("value must be a finite number")
        if isinstance(value, str) and "\x00" in value:
            raise DataTableOperationError(
                "value must not contain NUL characters"
            )
        if isinstance(value, Mapping) and not value:
            raise DataTableOperationError(
                "datatable.set_struct_field value object must not be empty"
            )
        if not isinstance(
            value, (bool, int, float, str, Mapping)
        ):
            raise DataTableOperationError(
                "value must be a scalar or object"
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
        key = operation.params["key"]
        if not isinstance(key, str) or not key:
            raise LocResOperationError("key must be a non-empty string")
        if "\x00" in key:
            raise LocResOperationError("key must not contain NUL characters")
        value = operation.params["value"]
        if not isinstance(value, str):
            raise LocResOperationError("value must be a string")
        if "\x00" in value:
            raise LocResOperationError("value must not contain NUL characters")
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
        if not isinstance(value, LocResFile):
            raise LocResOperationError(
                "locres.replace_string requires a decoded LocResFile value"
            )
        if not isinstance(value.strings, tuple):
            raise LocResOperationError(
                "locres.replace_string requires a valid decoded LocResFile"
            )
        for item in value.strings:
            if not isinstance(item, LocResString):
                raise LocResOperationError(
                    "locres.replace_string requires a valid decoded LocResFile"
                )
            if not isinstance(item.text, str):
                raise LocResOperationError(
                    "locres.replace_string requires a valid decoded LocResFile"
                )
            if (
                isinstance(item.ref_count, bool)
                or not isinstance(item.ref_count, int)
                or not -(2**31) <= item.ref_count < 2**31
            ):
                raise LocResOperationError(
                    "locres.replace_string requires a valid decoded LocResFile"
                )
        if not isinstance(value.namespaces, tuple):
            raise LocResOperationError(
                "locres.replace_string requires a valid decoded LocResFile"
            )
        for namespace_item in value.namespaces:
            if not isinstance(namespace_item, LocResNamespace):
                raise LocResOperationError(
                    "locres.replace_string requires a valid decoded LocResFile"
                )
            if not isinstance(namespace_item.name, str):
                raise LocResOperationError(
                    "locres.replace_string requires a valid decoded LocResFile"
                )
            if not isinstance(namespace_item.entries, tuple):
                raise LocResOperationError(
                    "locres.replace_string requires a valid decoded LocResFile"
                )
            for entry in namespace_item.entries:
                if not isinstance(entry, LocResEntry):
                    raise LocResOperationError(
                        "locres.replace_string requires a valid decoded LocResFile"
                    )
                if not isinstance(entry.key, str):
                    raise LocResOperationError(
                        "locres.replace_string requires a valid decoded LocResFile"
                    )
                if (
                    isinstance(entry.string_index, bool)
                    or not isinstance(entry.string_index, int)
                    or entry.string_index < 0
                ):
                    raise LocResOperationError(
                        "locres.replace_string requires a valid decoded LocResFile"
                    )
        return value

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


__all__ = [
    "DataTableOperationError",
    "DataTableSetCellHandler",
    "DataTableSetStructFieldHandler",
    "DataTableSetStructHandler",
    "DataTableSetTextHandler",
    "LocResOperationError",
    "LocResReplaceStringHandler",
]
