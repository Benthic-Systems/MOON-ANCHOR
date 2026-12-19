"""Declarative operation handlers for Record DataTable bundles."""
from __future__ import annotations

from dataclasses import replace
import math
import struct

from ...contracts import API_VERSION, ModOperation
from .datatable import DataTable, DataTableError, DataTableProperty, DataTableRow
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

    def conflict_key(self, operation: ModOperation) -> str:
        row, prop, array_index, _ = self._params(operation)
        return f"row {row!r} property {prop!r} array_index {array_index}"

    @staticmethod
    def _cell(
        value: object, row_name: str, prop_name: str, array_index: int
    ) -> tuple[DataTableRow, DataTableProperty]:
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
        return row, prop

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
        row, prop = self._cell(value, row_name, prop_name, array_index)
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
    "LocResOperationError",
    "LocResReplaceStringHandler",
]
