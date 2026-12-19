"""Declarative operation handlers for Record DataTable bundles."""
from __future__ import annotations

from dataclasses import replace
import math
import struct

from ...contracts import API_VERSION, ModOperation
from .datatable import DataTable, DataTableError, DataTableProperty


class DataTableOperationError(DataTableError):
    """Raised when a declarative DataTable operation is invalid or unsupported."""


def _validate_name(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise DataTableOperationError(
            f"{label} must be a non-empty string without NUL characters"
        )
    return value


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
        array_index = operation.params.get("array_index", 0)
        if (
            isinstance(array_index, bool)
            or not isinstance(array_index, int)
            or not 0 <= array_index <= 0x7FFFFFFF
        ):
            raise DataTableOperationError(
                "array_index must be a nonnegative signed 32-bit integer"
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

    @staticmethod
    def _coerce(prop: DataTableProperty, value: object) -> object:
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
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise DataTableOperationError(
                    "FloatProperty cell value must be a finite number"
                )
            try:
                number = float(value)
            except (OverflowError, ValueError) as exc:
                raise DataTableOperationError(
                    "FloatProperty cell value must be a finite number"
                ) from exc
            if not math.isfinite(number):
                raise DataTableOperationError(
                    "FloatProperty cell value must be a finite number"
                )
            # The decoded DataTable model stores the wire's float32 value.
            # Canonicalize so an edit like 0.1 matches a re-decode exactly.
            try:
                canonical = struct.unpack("<f", struct.pack("<f", number))[0]
            except (OverflowError, struct.error) as exc:
                raise DataTableOperationError(
                    "FloatProperty cell value must fit in a finite 32-bit float"
                ) from exc
            if not math.isfinite(canonical):
                raise DataTableOperationError(
                    "FloatProperty cell value must fit in a finite 32-bit float"
                )
            return canonical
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
            f"datatable.set_cell does not support editing {kind} properties"
        )

    def apply(self, value: object, operation: ModOperation) -> DataTable:
        row_name, prop_name, array_index, new_value = self._params(operation)
        if not isinstance(value, DataTable):
            raise DataTableOperationError(
                "datatable.set_cell requires a decoded DataTable value"
            )
        row = value.row(row_name)
        if row is None:
            raise DataTableOperationError(
                f"DataTable has no row named {row_name!r}"
            )
        prop = row.get(prop_name, array_index)
        if prop is None:
            raise DataTableOperationError(
                f"DataTable row {row_name!r} has no property {prop_name!r} "
                f"at array index {array_index}"
            )
        coerced = self._coerce(prop, new_value)
        updated_prop = replace(prop, value=coerced)
        updated_row = replace(
            row,
            properties=tuple(
                updated_prop if item is prop else item for item in row.properties
            ),
        )
        return replace(
            value,
            rows=tuple(updated_row if item is row else item for item in value.rows),
        )


__all__ = ["DataTableOperationError", "DataTableSetCellHandler"]
