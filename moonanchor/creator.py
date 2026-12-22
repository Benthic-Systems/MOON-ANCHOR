"""Display-independent authoring session for the desktop Mod Creator.

The Mod Creator edits supported DataTable scalar cells and nested DataAsset
property paths on local `.uasset` + `.uexp` files. It builds declarative
operations with the existing operation handlers, writes manifests and content
metadata in the existing format, and exports `.moonmod` bundles through the
existing validation, preflight, staging, and bundle pipeline.

This module has no Tk dependency. It never writes to a game installation:
selected files are read into memory, generated project files live in a caller
or temporary directory, and exporting never installs or modifies a mod.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import struct
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .adapters.record import (
    BUNDLE_SUFFIX,
    DataAsset,
    DataAssetCodec,
    DataTable,
    DataTableCodec,
    DataTableOpaque,
    DataTableProperty,
    DataTableSoftObject,
    DataTableStruct,
    DataTableText,
    LocResCodec,
    LocResFile,
    RepakCli,
    RepakError,
    build_mod_bundle,
    find_repak_executable,
    record_registry,
)
from .adapters.record.bundle import ModBundle
from .adapters.record.operations import (
    _NATIVE_STRUCT_SPECS,
    _array_struct_type,
    _get_data_asset_value,
    _parse_property_path,
)
from .build import (
    PreflightResult,
    build_mod,
    load_staged_build,
    preflight_mod,
    stage_build,
)
from .conformance import MemoryAssetSource, check_codec_roundtrip
from .contracts import (
    AssetBundle,
    ContractError,
    ModOperation,
    validate_asset_path,
    validate_mod_id,
)
from .manifest import validate

CREATOR_FORMAT_VERSION = "1.1.0"
CREATOR_CONTENT_PATH = "content/notes.json"
MAX_METADATA_TEXT = 2000
MAX_LOCAL_ASSET_FILE_BYTES = 256 * 1024 * 1024
MAX_CREATOR_OPERATIONS = 100
MAX_PROJECT_JSON_BYTES = 65536

_SCALAR_TYPES = (
    "IntProperty",
    "FloatProperty",
    "BoolProperty",
    "StrProperty",
    "NameProperty",
    "EnumProperty",
    "ByteProperty",
)
_NATIVE_STRUCT_TYPES = frozenset(_NATIVE_STRUCT_SPECS)
_MISSING = object()


class CreatorError(ValueError):
    """A friendly, author-facing Mod Creator error."""


@dataclass(frozen=True)
class ModMetadata:
    """Mod metadata collected by the Mod Creator."""

    mod_id: str = ""
    title: str = ""
    description: str = ""


@dataclass(frozen=True)
class CreatorAssetInfo:
    """Summary of one loaded local asset bundle."""

    target: str
    kind: str
    codec_id: str
    display_name: str
    source_path: Path
    field_count: int
    editable_count: int


@dataclass(frozen=True)
class CreatorField:
    """One browsable/editable (or explicitly unsupported) asset parameter."""

    field_id: str
    asset_target: str
    asset_kind: str
    group: str
    path: str
    array_index: int
    display_path: str
    control: str
    type_label: str
    original: Any
    value: Any
    edited: bool
    editable: bool
    reason: str
    op: str | None
    hint: str


@dataclass(frozen=True)
class CreatorExportResult:
    """Result of exporting a generated mod into a `.moonmod` bundle."""

    bundle: ModBundle
    manifest: Mapping[str, Any]
    preflight_report: str
    build_report: str
    project_dir: Path | None = None

    @property
    def path(self) -> Path:
        return self.bundle.path

    @property
    def mod_id(self) -> str:
        return self.bundle.mod_id

    @property
    def sha256(self) -> str:
        return self.bundle.archive_sha256

    @property
    def size(self) -> int:
        return self.bundle.archive_size


@dataclass(frozen=True)
class _AssetState:
    target: str
    kind: str
    codec_id: str
    display_name: str
    source_path: Path
    bundle: AssetBundle
    decoded: object
    fields: tuple[CreatorField, ...]


def derive_target_path(path: str | os.PathLike[str]) -> str:
    """Derive a Record virtual asset path from a local file path.

    If the selected path contains a `Record/Content/...` directory chain,
    that suffix is used. Otherwise the file is placed at
    `Record/Content/<filename>` so the user can correct it before loading.
    """
    try:
        candidate = Path(os.fspath(path))
    except (TypeError, ValueError) as exc:
        raise CreatorError("Choose a local .uasset file.") from exc
    parts = [part for part in candidate.parts if part not in ("", "/", "\\")]
    name = candidate.name
    if name.casefold().endswith(".uasset"):
        name = name[: -len(".uasset")] + ".uasset"
    for index in range(len(parts) - 1):
        if (
            parts[index].casefold() == "record"
            and parts[index + 1].casefold() == "content"
        ):
            tail = list(parts[index + 2 :])
            if tail and tail[-1].casefold().endswith(".uasset"):
                tail[-1] = tail[-1][: -len(".uasset")] + ".uasset"
            target = "/".join(["Record", "Content", *tail])
            try:
                return validate_asset_path(target)
            except ContractError as exc:
                raise CreatorError(
                    f"Cannot derive a safe target path from {candidate}: {exc}"
                ) from exc
    if not name:
        raise CreatorError("Choose a local .uasset file.")
    target = f"Record/Content/{name}"
    try:
        return validate_asset_path(target)
    except ContractError as exc:
        raise CreatorError(
            f"Cannot derive a safe target path from {candidate}: {exc}"
        ) from exc


def _read_local_file(path: Path, label: str) -> bytes:
    try:
        info = path.stat()
    except OSError as exc:
        raise CreatorError(f"{label} not found: {path}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise CreatorError(f"{label} is not a regular file: {path}")
    if info.st_size > MAX_LOCAL_ASSET_FILE_BYTES:
        raise CreatorError(
            f"{label} is too large ({info.st_size} bytes; limit is "
            f"{MAX_LOCAL_ASSET_FILE_BYTES} bytes): {path}"
        )
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise CreatorError(f"Cannot read {label} {path}: {exc}") from exc
    if len(data) > MAX_LOCAL_ASSET_FILE_BYTES:
        raise CreatorError(
            f"{label} is too large (limit is {MAX_LOCAL_ASSET_FILE_BYTES} "
            f"bytes): {path}"
        )
    return data


def _companion_uexp_path(path: Path) -> Path:
    lower = path.with_suffix(".uexp")
    if lower.is_file():
        return lower
    upper = path.with_suffix(".UEXP")
    if upper.is_file():
        return upper
    return lower


def _contains_surrogate(value: str) -> bool:
    return any(0xD800 <= ord(char) <= 0xDFFF for char in value)


def _valid_op_name(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return "name must be a non-empty string"
    if "\x00" in value:
        return "name must not contain NUL characters"
    if _contains_surrogate(value):
        return "name must not contain surrogate characters"
    return None


def _path_segment_ok(value: object) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if any(char in ".[]\x00" for char in value):
        return False
    return not _contains_surrogate(value)


def _dataasset_path_error(path: str) -> str | None:
    try:
        _parse_property_path(path, op_name="dataasset.set_property")
    except ValueError as exc:
        return str(exc)
    return None


def _type_label(prop: DataTableProperty) -> str:
    if prop.type == "ArrayProperty":
        return f"ArrayProperty ({prop.inner_type or 'unknown'} elements)"
    if prop.type == "StructProperty":
        return f"StructProperty ({prop.struct_type or 'unknown'})"
    if prop.type == "MapProperty":
        return (
            "MapProperty "
            f"({prop.key_type or '?'} -> {prop.value_type or '?'})"
        )
    if prop.type == "EnumProperty" and prop.enum_type:
        return f"EnumProperty ({prop.enum_type})"
    if (
        prop.type == "ByteProperty"
        and prop.enum_type
        and prop.enum_type != "None"
    ):
        return f"ByteProperty ({prop.enum_type})"
    return prop.type


def _scalar_spec(
    prop_type: str, value: object
) -> tuple[str, str] | None:
    if prop_type == "IntProperty":
        return "int", "Signed 32-bit integer."
    if prop_type == "FloatProperty":
        return "float", "Finite number stored as a 32-bit float."
    if prop_type == "BoolProperty":
        return "bool", "True or false."
    if prop_type == "StrProperty":
        return "text", "Text value (NUL characters are not allowed)."
    if prop_type == "NameProperty":
        return (
            "text",
            "Name must already exist in the package name map.",
        )
    if prop_type == "EnumProperty":
        return (
            "text",
            "Enum value must already exist in the package name map.",
        )
    if prop_type == "ByteProperty":
        if isinstance(value, str):
            return (
                "text",
                "Enum value must already exist in the package name map.",
            )
        return "int", "Unsigned integer from 0 to 255."
    return None


def _truncate(text: str, limit: int = 120) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def _value_summary(value: object) -> str:
    if isinstance(value, DataTableText):
        text = f"FText ({value.history})"
    elif isinstance(value, DataTableStruct):
        text = f"struct {value.struct_type} ({len(value.properties)} field(s))"
    elif isinstance(value, DataTableSoftObject):
        text = f"soft object {value.asset_path}"
    elif isinstance(value, DataTableOpaque):
        text = f"opaque ({len(value.data)} bytes)"
    elif isinstance(value, DataTableProperty):
        text = _type_label(value)
    elif isinstance(value, tuple):
        text = f"array ({len(value)} element(s))"
    elif isinstance(value, Mapping):
        text = f"map ({len(value)} entries)"
    else:
        text = repr(value)
    return _truncate(text)


class _FieldBuilder:
    def __init__(self, asset_target: str, asset_kind: str) -> None:
        self.asset_target = asset_target
        self.asset_kind = asset_kind
        self.fields: list[CreatorField] = []

    def _next_id(self) -> str:
        key = json.dumps(
            [self.asset_target, len(self.fields)],
            ensure_ascii=True,
            separators=(",", ":"),
        )
        return f"field:{key}"

    def add_editable(
        self,
        *,
        group: str,
        path: str,
        array_index: int,
        display_path: str,
        control: str,
        type_label: str,
        original: object,
        op: str,
        hint: str,
    ) -> None:
        self.fields.append(
            CreatorField(
                field_id=self._next_id(),
                asset_target=self.asset_target,
                asset_kind=self.asset_kind,
                group=group,
                path=path,
                array_index=array_index,
                display_path=display_path,
                control=control,
                type_label=type_label,
                original=original,
                value=original,
                edited=False,
                editable=True,
                reason="",
                op=op,
                hint=hint,
            )
        )

    def add_unsupported(
        self,
        *,
        group: str,
        path: str,
        array_index: int,
        display_path: str,
        type_label: str,
        original: object,
        reason: str,
    ) -> None:
        summary = _value_summary(original)
        self.fields.append(
            CreatorField(
                field_id=self._next_id(),
                asset_target=self.asset_target,
                asset_kind=self.asset_kind,
                group=group,
                path=path,
                array_index=array_index,
                display_path=display_path,
                control="unsupported",
                type_label=type_label,
                original=summary,
                value=summary,
                edited=False,
                editable=False,
                reason=reason,
                op=None,
                hint="",
            )
        )


def _datatable_unsupported_reason(prop_type: str) -> str:
    if prop_type == "TextProperty":
        return (
            "FText cells are not editable in Mod Creator yet; use "
            "datatable.set_text in a manifest."
        )
    if prop_type == "StructProperty":
        return (
            "Struct cells are not editable in Mod Creator yet; use "
            "datatable.set_struct or datatable.set_struct_field in a manifest."
        )
    if prop_type == "ArrayProperty":
        return (
            "Array cells are not editable in Mod Creator yet; use "
            "datatable.set_array in a manifest."
        )
    if prop_type == "MapProperty":
        return (
            "Map cells are not editable in Mod Creator yet; use "
            "datatable.set_map_entry in a manifest."
        )
    if prop_type in ("ObjectProperty", "SoftObjectProperty"):
        return (
            f"{prop_type} cells are not editable in Mod Creator yet; use a "
            "manifest operation instead."
        )
    return f"{prop_type} cells are not editable in Mod Creator yet."


def _enumerate_datatable_fields(
    asset_target: str, table: DataTable, builder: _FieldBuilder
) -> None:
    for row in table.rows:
        counts: dict[tuple[str, int], int] = {}
        for prop in row.properties:
            key = (prop.name, prop.array_index)
            counts[key] = counts.get(key, 0) + 1
        row_name_error = _valid_op_name(row.name)
        for prop in row.properties:
            display = f"{row.name}.{prop.name}"
            if prop.array_index != 0:
                display += f" (array_index {prop.array_index})"
            base_type = _type_label(prop)
            if counts[(prop.name, prop.array_index)] > 1:
                builder.add_unsupported(
                    group=row.name,
                    path=prop.name,
                    array_index=prop.array_index,
                    display_path=display,
                    type_label=base_type,
                    original=prop.value,
                    reason=(
                        "Duplicate property tag is ambiguous; Mod Creator "
                        "will not edit it."
                    ),
                )
                continue
            if row_name_error is not None:
                builder.add_unsupported(
                    group=row.name,
                    path=prop.name,
                    array_index=prop.array_index,
                    display_path=display,
                    type_label=base_type,
                    original=prop.value,
                    reason=f"Row name is not addressable: {row_name_error}.",
                )
                continue
            prop_name_error = _valid_op_name(prop.name)
            if prop_name_error is not None:
                builder.add_unsupported(
                    group=row.name,
                    path=prop.name,
                    array_index=prop.array_index,
                    display_path=display,
                    type_label=base_type,
                    original=prop.value,
                    reason=(
                        f"Property name is not addressable: {prop_name_error}."
                    ),
                )
                continue
            spec = _scalar_spec(prop.type, prop.value)
            if spec is None:
                builder.add_unsupported(
                    group=row.name,
                    path=prop.name,
                    array_index=prop.array_index,
                    display_path=display,
                    type_label=base_type,
                    original=prop.value,
                    reason=_datatable_unsupported_reason(prop.type),
                )
                continue
            control, hint = spec
            builder.add_editable(
                group=row.name,
                path=prop.name,
                array_index=prop.array_index,
                display_path=display,
                control=control,
                type_label=base_type,
                original=prop.value,
                op="datatable.set_cell",
                hint=hint,
            )


def _add_dataasset_unsupported(
    builder: _FieldBuilder,
    *,
    path: str,
    root_array_index: int,
    display_path: str,
    type_label: str,
    original: object,
    reason: str,
) -> None:
    builder.add_unsupported(
        group="Properties",
        path=path,
        array_index=root_array_index,
        display_path=display_path,
        type_label=type_label,
        original=original,
        reason=reason,
    )


def _walk_dataasset_struct(
    builder: _FieldBuilder,
    struct: DataTableStruct,
    struct_path: str,
    root_array_index: int,
) -> None:
    counts: dict[str, int] = {}
    for child in struct.properties:
        if child.array_index == 0:
            counts[child.name] = counts.get(child.name, 0) + 1
    for child in struct.properties:
        child_path = f"{struct_path}.{child.name}"
        if child.array_index != 0:
            _add_dataasset_unsupported(
                builder,
                path=child_path,
                root_array_index=root_array_index,
                display_path=(
                    f"{child_path} (array_index {child.array_index})"
                ),
                type_label=_type_label(child),
                original=child.value,
                reason=(
                    f"Struct field has array_index {child.array_index}; only "
                    "array_index 0 fields can be addressed by "
                    "dataasset.set_property."
                ),
            )
            continue
        if counts.get(child.name, 0) > 1:
            _add_dataasset_unsupported(
                builder,
                path=child_path,
                root_array_index=root_array_index,
                display_path=child_path,
                type_label=_type_label(child),
                original=child.value,
                reason=(
                    f"Duplicate struct field name {child.name!r} is "
                    "ambiguous; cannot edit."
                ),
            )
            continue
        if not _path_segment_ok(child.name):
            _add_dataasset_unsupported(
                builder,
                path=child_path,
                root_array_index=root_array_index,
                display_path=child_path,
                type_label=_type_label(child),
                original=child.value,
                reason=(
                    "Field name cannot be represented in a data asset "
                    "property path."
                ),
            )
            continue
        _walk_dataasset_property(
            builder, child, child_path, root_array_index
        )


def _walk_dataasset_array(
    builder: _FieldBuilder,
    prop: DataTableProperty,
    path: str,
    root_array_index: int,
) -> None:
    inner = prop.inner_type
    values = prop.value
    label = _type_label(prop)
    if not isinstance(inner, str) or not inner:
        _add_dataasset_unsupported(
            builder,
            path=path,
            root_array_index=root_array_index,
            display_path=path,
            type_label=label,
            original=values,
            reason="ArrayProperty has no inner type metadata.",
        )
        return
    if not isinstance(values, tuple):
        _add_dataasset_unsupported(
            builder,
            path=path,
            root_array_index=root_array_index,
            display_path=path,
            type_label=label,
            original=values,
            reason="ArrayProperty body is not decoded as a tuple.",
        )
        return
    if inner == "ArrayProperty":
        _add_dataasset_unsupported(
            builder,
            path=path,
            root_array_index=root_array_index,
            display_path=path,
            type_label=label,
            original=values,
            reason=(
                "Nested arrays are not supported by the data asset codec."
            ),
        )
        return
    if inner == "MapProperty":
        _add_dataasset_unsupported(
            builder,
            path=path,
            root_array_index=root_array_index,
            display_path=path,
            type_label=label,
            original=values,
            reason=(
                "Arrays of maps are not supported by the data asset codec."
            ),
        )
        return
    if inner in _SCALAR_TYPES:
        if not values:
            _add_dataasset_unsupported(
                builder,
                path=path,
                root_array_index=root_array_index,
                display_path=path,
                type_label=label,
                original=values,
                reason=(
                    "Empty arrays have no existing elements to edit in "
                    "Mod Creator yet."
                ),
            )
            return
        for index, item in enumerate(values):
            item_path = f"{path}[{index}]"
            path_error = _dataasset_path_error(item_path)
            if path_error is not None:
                _add_dataasset_unsupported(
                    builder,
                    path=item_path,
                    root_array_index=root_array_index,
                    display_path=item_path,
                    type_label=f"{inner} array element",
                    original=item,
                    reason=f"Property path is not supported: {path_error}",
                )
                continue
            spec = _scalar_spec(inner, item)
            if spec is None:
                _add_dataasset_unsupported(
                    builder,
                    path=item_path,
                    root_array_index=root_array_index,
                    display_path=item_path,
                    type_label=f"{inner} array element",
                    original=item,
                    reason=(
                        f"{inner} array elements are not editable in "
                        "Mod Creator yet."
                    ),
                )
                continue
            control, hint = spec
            builder.add_editable(
                group="Properties",
                path=item_path,
                array_index=root_array_index,
                display_path=item_path,
                control=control,
                type_label=f"{inner} array element",
                original=item,
                op="dataasset.set_property",
                hint=hint,
            )
        return
    if inner == "StructProperty":
        struct_type = _array_struct_type(prop, values)
        if struct_type in _NATIVE_STRUCT_TYPES:
            if not values:
                _add_dataasset_unsupported(
                    builder,
                    path=path,
                    root_array_index=root_array_index,
                    display_path=path,
                    type_label=label,
                    original=values,
                    reason=(
                        f"Empty {struct_type} arrays are not editable in "
                        "Mod Creator yet."
                    ),
                )
            else:
                for index, item in enumerate(values):
                    item_path = f"{path}[{index}]"
                    _add_dataasset_unsupported(
                        builder,
                        path=item_path,
                        root_array_index=root_array_index,
                        display_path=item_path,
                        type_label=f"{struct_type} array element",
                        original=item,
                        reason=(
                            f"Native struct {struct_type} array elements are "
                            "not editable in Mod Creator yet; use "
                            "dataasset.set_property with the whole array in "
                            "a manifest."
                        ),
                    )
            return
        if not values:
            struct_label = struct_type or "tagged struct"
            _add_dataasset_unsupported(
                builder,
                path=path,
                root_array_index=root_array_index,
                display_path=path,
                type_label=label,
                original=values,
                reason=(
                    f"Empty {struct_label} array has no existing element "
                    "fields to edit; the codec cannot infer fields for new "
                    "elements."
                ),
            )
            return
        for index, item in enumerate(values):
            item_path = f"{path}[{index}]"
            path_error = _dataasset_path_error(item_path)
            if path_error is not None:
                _add_dataasset_unsupported(
                    builder,
                    path=item_path,
                    root_array_index=root_array_index,
                    display_path=item_path,
                    type_label="StructProperty array element",
                    original=item,
                    reason=f"Property path is not supported: {path_error}",
                )
                continue
            if not isinstance(item, DataTableStruct):
                _add_dataasset_unsupported(
                    builder,
                    path=item_path,
                    root_array_index=root_array_index,
                    display_path=item_path,
                    type_label="StructProperty array element",
                    original=item,
                    reason="Array element is not a decoded tagged struct.",
                )
                continue
            _walk_dataasset_struct(
                builder, item, item_path, root_array_index
            )
        return
    if not values:
        _add_dataasset_unsupported(
            builder,
            path=path,
            root_array_index=root_array_index,
            display_path=path,
            type_label=label,
            original=values,
            reason=f"Empty {inner} arrays are not editable in Mod Creator yet.",
        )
        return
    for index, item in enumerate(values):
        item_path = f"{path}[{index}]"
        _add_dataasset_unsupported(
            builder,
            path=item_path,
            root_array_index=root_array_index,
            display_path=item_path,
            type_label=f"{inner} array element",
            original=item,
            reason=f"{inner} array elements are not editable in Mod Creator yet.",
        )


def _walk_dataasset_property(
    builder: _FieldBuilder,
    prop: DataTableProperty,
    path: str,
    root_array_index: int,
) -> None:
    label = _type_label(prop)
    spec = _scalar_spec(prop.type, prop.value)
    if spec is not None:
        path_error = _dataasset_path_error(path)
        if path_error is not None:
            _add_dataasset_unsupported(
                builder,
                path=path,
                root_array_index=root_array_index,
                display_path=path,
                type_label=label,
                original=prop.value,
                reason=f"Property path is not supported: {path_error}",
            )
            return
        control, hint = spec
        builder.add_editable(
            group="Properties",
            path=path,
            array_index=root_array_index,
            display_path=path,
            control=control,
            type_label=label,
            original=prop.value,
            op="dataasset.set_property",
            hint=hint,
        )
        return
    if prop.type == "TextProperty":
        _add_dataasset_unsupported(
            builder,
            path=path,
            root_array_index=root_array_index,
            display_path=path,
            type_label=label,
            original=prop.value,
            reason=(
                "FText properties are not editable in Mod Creator yet; use "
                "dataasset.set_property with an FText object in a manifest."
            ),
        )
        return
    if prop.type == "StructProperty":
        if prop.struct_type in _NATIVE_STRUCT_TYPES:
            _add_dataasset_unsupported(
                builder,
                path=path,
                root_array_index=root_array_index,
                display_path=path,
                type_label=label,
                original=prop.value,
                reason=(
                    "Native struct properties are not editable in Mod Creator "
                    "yet; use dataasset.set_property with an object value in "
                    "a manifest."
                ),
            )
            return
        if not isinstance(prop.value, DataTableStruct):
            _add_dataasset_unsupported(
                builder,
                path=path,
                root_array_index=root_array_index,
                display_path=path,
                type_label=label,
                original=prop.value,
                reason="Struct property value is not a decoded tagged struct.",
            )
            return
        before = len(builder.fields)
        _walk_dataasset_struct(
            builder, prop.value, path, root_array_index
        )
        if len(builder.fields) == before:
            _add_dataasset_unsupported(
                builder,
                path=path,
                root_array_index=root_array_index,
                display_path=path,
                type_label=label,
                original=prop.value,
                reason="Struct has no editable fields.",
            )
        return
    if prop.type == "ArrayProperty":
        _walk_dataasset_array(builder, prop, path, root_array_index)
        return
    if prop.type == "MapProperty":
        _add_dataasset_unsupported(
            builder,
            path=path,
            root_array_index=root_array_index,
            display_path=path,
            type_label=label,
            original=prop.value,
            reason=(
                "MapProperty bodies are not supported by the data asset "
                "codec."
            ),
        )
        return
    if prop.type == "ObjectProperty":
        _add_dataasset_unsupported(
            builder,
            path=path,
            root_array_index=root_array_index,
            display_path=path,
            type_label=label,
            original=prop.value,
            reason=(
                "Object reference properties are not editable in Mod Creator "
                "yet; use dataasset.set_property with a package-local "
                "object index in a manifest."
            ),
        )
        return
    if prop.type == "SoftObjectProperty":
        _add_dataasset_unsupported(
            builder,
            path=path,
            root_array_index=root_array_index,
            display_path=path,
            type_label=label,
            original=prop.value,
            reason=(
                "Soft object reference properties are not editable in Mod "
                "Creator yet; use dataasset.set_property with an object value "
                "in a manifest."
            ),
        )
        return
    _add_dataasset_unsupported(
        builder,
        path=path,
        root_array_index=root_array_index,
        display_path=path,
        type_label=label,
        original=prop.value,
        reason=f"{label} properties are not editable in Mod Creator yet.",
    )


def _enumerate_dataasset_fields(
    asset: DataAsset, builder: _FieldBuilder
) -> None:
    counts: dict[tuple[str, int], int] = {}
    for prop in asset.properties:
        key = (prop.name, prop.array_index)
        counts[key] = counts.get(key, 0) + 1
    for index, prop in enumerate(asset.properties):
        if not _path_segment_ok(prop.name):
            _add_dataasset_unsupported(
                builder,
                path=prop.name,
                root_array_index=prop.array_index,
                display_path=prop.name,
                type_label=_type_label(prop),
                original=prop.value,
                reason=(
                    "Property name cannot be represented in a data asset "
                    "property path."
                ),
            )
            continue
        key = (prop.name, prop.array_index)
        if counts[key] > 1:
            display = prop.name
            if prop.array_index != 0:
                display += f" (array_index {prop.array_index})"
            _add_dataasset_unsupported(
                builder,
                path=prop.name,
                root_array_index=prop.array_index,
                display_path=f"{display} [duplicate #{index}]",
                type_label=_type_label(prop),
                original=prop.value,
                reason=(
                    f"DataAsset has multiple properties named {prop.name!r} "
                    f"at array index {prop.array_index}; refusing an "
                    "ambiguous edit."
                ),
            )
            continue
        _walk_dataasset_property(
            builder, prop, prop.name, prop.array_index
        )


def _enumerate_locres_fields(
    asset_target: str, locres: LocResFile, builder: _FieldBuilder
) -> None:
    counts: dict[tuple[str, str], int] = {}
    for namespace in locres.namespaces:
        for entry in namespace.entries:
            key = (namespace.name, entry.key)
            counts[key] = counts.get(key, 0) + 1
    for namespace in locres.namespaces:
        for entry in namespace.entries:
            display = (
                f"{namespace.name}/{entry.key}"
                if namespace.name
                else entry.key
            )
            if counts[(namespace.name, entry.key)] > 1:
                builder.add_unsupported(
                    group=namespace.name,
                    path=entry.key,
                    array_index=0,
                    display_path=display,
                    type_label="FString",
                    original="",
                    reason=(
                        "Duplicate namespace/key entries are ambiguous; "
                        "Mod Creator will not edit this entry."
                    ),
                )
                continue
            if not 0 <= entry.string_index < len(locres.strings):
                builder.add_unsupported(
                    group=namespace.name,
                    path=entry.key,
                    array_index=0,
                    display_path=display,
                    type_label="FString",
                    original="",
                    reason=(
                        "Entry references an out-of-range string index; "
                        "the localization file is malformed."
                    ),
                )
                continue
            builder.add_editable(
                group=namespace.name,
                path=entry.key,
                array_index=0,
                display_path=display,
                control="text",
                type_label="FString",
                original=locres.strings[entry.string_index].text,
                op="locres.replace_string",
                hint="Enter the replacement localized text.",
            )


def _decode_local_bundle(
    bundle: AssetBundle, source_path: Path
) -> tuple[object, str, str, str]:
    names = tuple(name.casefold() for name in bundle.files)
    if len(names) == 1 and names[0].endswith(".locres"):
        codec = LocResCodec()
        try:
            decoded = check_codec_roundtrip(codec, bundle)
        except Exception as exc:
            raise CreatorError(
                f"Unsupported localization asset {source_path.name!r}: {exc}"
            ) from exc
        assert isinstance(decoded, LocResFile)
        display = (
            f"LocRes (v{decoded.version}, "
            f"{len(decoded.namespaces)} namespace(s), "
            f"{len(decoded.strings)} string(s))"
        )
        return decoded, "locres", codec.codec_id, display
    errors: list[str] = []
    for kind, codec in (
        ("datatable", DataTableCodec()),
        ("dataasset", DataAssetCodec()),
    ):
        try:
            decoded = check_codec_roundtrip(codec, bundle)
        except Exception as exc:  # noqa: BLE001 - report malformed package errors
            errors.append(f"{kind}: {exc}")
            continue
        if kind == "datatable":
            assert isinstance(decoded, DataTable)
            display = (
                f"DataTable ({decoded.row_struct}, {len(decoded.rows)} row(s))"
            )
        else:
            assert isinstance(decoded, DataAsset)
            display = (
                f"DataAsset ({decoded.class_name}, {decoded.name})"
            )
        return decoded, kind, codec.codec_id, display
    detail = "; ".join(errors)
    raise CreatorError(
        f"Unsupported asset {source_path.name!r}: expected a supported "
        f"UE4.27 DataTable or DataAsset bundle ({detail})"
    )


def _values_equal(left: object, right: object) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, float):
        if math.isnan(left) and isinstance(right, float) and math.isnan(right):
            return True
        return struct.pack("<d", left) == struct.pack("<d", right)
    return left == right


def _extract_value(
    kind: str, decoded: object, field: CreatorField
) -> object:
    if kind == "locres":
        if not isinstance(decoded, LocResFile):
            raise CreatorError("Decoded localization file is invalid.")
        text = decoded.translation(field.group, field.path)
        if text is None:
            raise CreatorError(
                f"Localized entry {field.display_path!r} disappeared after "
                "edit."
            )
        return text
    if kind == "datatable":
        if not isinstance(decoded, DataTable):
            raise CreatorError("Decoded DataTable is invalid.")
        row = decoded.row(field.group)
        if row is None:
            raise CreatorError(
                f"DataTable row {field.group!r} disappeared after edit."
            )
        prop = row.get(field.path, field.array_index)
        if prop is None:
            raise CreatorError(
                f"DataTable property {field.path!r} disappeared after edit."
            )
        return prop.value
    if not isinstance(decoded, DataAsset):
        raise CreatorError("Decoded DataAsset is invalid.")
    steps = _parse_property_path(
        field.path, op_name="dataasset.set_property"
    )
    return _get_data_asset_value(
        decoded,
        steps,
        field.array_index,
        op_name="dataasset.set_property",
    )


def format_field_value(field: CreatorField, value: object = None) -> str:
    """Render a field value for display in a table or detail pane."""
    if value is None:
        value = field.value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str) and value == "":
        return "(empty)"
    if value is None:
        return "(none)"
    return str(value)


def field_input_text(field: CreatorField) -> str:
    """Return the initial editor text for an editable field."""
    if field.control == "bool":
        return "true" if bool(field.value) else "false"
    if field.control == "float" and isinstance(field.value, float):
        return repr(field.value)
    if field.value is None:
        return ""
    return str(field.value)


class ModCreatorSession:
    """Display-independent Mod Creator authoring and export state."""

    def __init__(
        self,
        *,
        metadata: ModMetadata | None = None,
        repak_path: str | os.PathLike[str] | None = None,
        env: Mapping[str, str] | None = None,
        repak: RepakCli | None = None,
    ) -> None:
        if metadata is not None and not isinstance(metadata, ModMetadata):
            raise CreatorError("metadata must be a ModMetadata value")
        if repak is not None and not isinstance(repak, RepakCli):
            raise CreatorError("repak must be a RepakCli instance")
        self._metadata = metadata if metadata is not None else ModMetadata()
        self._repak_path = repak_path
        self._env = os.environ if env is None else env
        self._repak = repak
        self._registry = record_registry()
        self._assets: dict[str, _AssetState] = {}
        self._asset_order: list[str] = []
        self._field_defs: dict[str, CreatorField] = {}
        self._edits: dict[str, Any] = {}

    @property
    def metadata(self) -> ModMetadata:
        return self._metadata

    @property
    def repak_path(self) -> str | os.PathLike[str] | None:
        return self._repak_path

    @property
    def env(self) -> Mapping[str, str]:
        return self._env

    @property
    def modified_count(self) -> int:
        return len(self._edits)

    def set_metadata(
        self,
        *,
        mod_id: str | None = None,
        title: str | None = None,
        description: str | None = None,
    ) -> None:
        for label, value in (
            ("mod id", mod_id),
            ("title", title),
            ("description", description),
        ):
            if value is not None and not isinstance(value, str):
                raise CreatorError(f"Mod {label} must be text.")
        self._metadata = ModMetadata(
            mod_id=self._metadata.mod_id if mod_id is None else mod_id,
            title=self._metadata.title if title is None else title,
            description=(
                self._metadata.description
                if description is None
                else description
            ),
        )

    def _asset_info(self, state: _AssetState) -> CreatorAssetInfo:
        editable = sum(1 for field in state.fields if field.editable)
        return CreatorAssetInfo(
            target=state.target,
            kind=state.kind,
            codec_id=state.codec_id,
            display_name=state.display_name,
            source_path=state.source_path,
            field_count=len(state.fields),
            editable_count=editable,
        )

    def assets(self) -> tuple[CreatorAssetInfo, ...]:
        return tuple(
            self._asset_info(self._assets[target])
            for target in self._asset_order
        )

    def _public_field(self, field: CreatorField) -> CreatorField:
        if field.field_id in self._edits:
            return replace(
                field, value=self._edits[field.field_id], edited=True
            )
        return field

    def fields(
        self, asset_target: str | None = None
    ) -> tuple[CreatorField, ...]:
        if asset_target is not None and asset_target not in self._assets:
            raise CreatorError(f"Unknown asset target: {asset_target!r}")
        result: list[CreatorField] = []
        for target in self._asset_order:
            if asset_target is not None and target != asset_target:
                continue
            for field in self._assets[target].fields:
                result.append(self._public_field(field))
        return tuple(result)

    def field(self, field_id: str) -> CreatorField:
        try:
            base = self._field_defs[field_id]
        except KeyError as exc:
            raise CreatorError(f"Unknown field: {field_id!r}") from exc
        return self._public_field(base)

    def asset_bundle(self, target: str) -> AssetBundle:
        state = self._assets.get(target)
        if state is None:
            raise CreatorError(f"Unknown asset target: {target!r}")
        return state.bundle

    def asset_file_hashes(self, target: str) -> dict[str, str]:
        return {
            name: hashlib.sha256(data).hexdigest()
            for name, data in self.asset_bundle(target).files.items()
        }

    def remove_asset(self, target: str) -> None:
        state = self._assets.pop(target, None)
        if state is None:
            raise CreatorError(f"Unknown asset target: {target!r}")
        self._asset_order.remove(target)
        for field in state.fields:
            self._field_defs.pop(field.field_id, None)
            self._edits.pop(field.field_id, None)

    def operation_for(
        self, field_id: str, value: object = _MISSING
    ) -> dict[str, Any]:
        field = self.field(field_id)
        if value is _MISSING:
            value = self._edits.get(field_id, field.original)
        return self._make_operation(field, value).to_dict()

    def load_asset_file(
        self,
        path: str | os.PathLike[str],
        *,
        target: str | None = None,
    ) -> CreatorAssetInfo:
        try:
            raw_path = os.fspath(path)
        except (TypeError, ValueError) as exc:
            raise CreatorError("Choose a local .uasset file.") from exc
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise CreatorError("Choose a local .uasset file.")
        file_path = Path(raw_path.strip())
        target_text = (
            derive_target_path(file_path)
            if target is None or not str(target).strip()
            else str(target).strip()
        )
        validated_target = self._validate_asset_target(target_text)
        bundle = self._local_asset_bundle(file_path, validated_target)
        return self.load_asset_bundle(
            validated_target, bundle, source_path=file_path
        )

    def _local_asset_bundle(
        self, file_path: Path, validated_target: str
    ) -> AssetBundle:
        suffix = file_path.suffix.casefold()
        if suffix == ".uasset":
            if not validated_target.endswith(".uasset"):
                raise CreatorError(
                    "Target asset path must end with lowercase '.uasset' "
                    "for a .uasset file."
                )
            uasset_data = _read_local_file(file_path, ".uasset file")
            uexp_path = _companion_uexp_path(file_path)
            uexp_data = _read_local_file(
                uexp_path, ".uexp companion file"
            )
            uasset_name = validated_target.rsplit("/", 1)[-1]
            uexp_name = uasset_name[: -len(".uasset")] + ".uexp"
            return AssetBundle(
                {
                    uasset_name: uasset_data,
                    uexp_name: uexp_data,
                }
            )
        if suffix == ".locres":
            if not validated_target.endswith(".locres"):
                raise CreatorError(
                    "Target asset path must end with lowercase '.locres' "
                    "for a .locres file."
                )
            target_name = validated_target.rsplit("/", 1)[-1]
            return AssetBundle(
                {target_name: _read_local_file(file_path, ".locres file")}
            )
        raise CreatorError(
            "Choose a local .uasset file (its .uexp companion must sit "
            "beside it) or a .locres file."
        )

    def replace_asset_file(
        self,
        target: str,
        path: str | os.PathLike[str],
    ) -> CreatorAssetInfo:
        """Reload one existing target from a local file transactionally."""
        try:
            raw_path = os.fspath(path)
        except (TypeError, ValueError) as exc:
            raise CreatorError("Choose a local .uasset file.") from exc
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise CreatorError("Choose a local .uasset file.")
        file_path = Path(raw_path.strip())
        validated_target = self._validate_asset_target(target)
        existing = next(
            (
                key
                for key in self._assets
                if key.casefold() == validated_target.casefold()
            ),
            None,
        )
        if existing is None:
            return self.load_asset_file(
                file_path, target=validated_target
            )
        bundle = self._local_asset_bundle(file_path, existing)
        return self.replace_asset_bundle(
            existing, bundle, source_path=file_path
        )

    def _validate_asset_target(self, target: object) -> str:
        if not isinstance(target, str):
            raise CreatorError("Target asset path must be text.")
        text = target.strip()
        if not text:
            raise CreatorError("Target asset path must not be empty.")
        try:
            validated = validate_asset_path(text)
        except ContractError as exc:
            raise CreatorError(f"Invalid target asset path: {exc}") from exc
        if not validated.startswith("Record/"):
            raise CreatorError(
                "Target asset path must start with 'Record/' so it can be "
                "exported in a .moonmod bundle."
            )
        return validated

    def load_asset_bundle(
        self,
        target: str,
        bundle: AssetBundle,
        *,
        source_path: str | os.PathLike[str] | None = None,
    ) -> CreatorAssetInfo:
        """Load an in-memory asset bundle under a Record target path."""
        validated_target = self._validate_asset_target(target)
        key = validated_target.casefold()
        if any(existing.casefold() == key for existing in self._assets):
            raise CreatorError(
                f"An asset is already loaded for target "
                f"{validated_target!r}."
            )
        state = self._prepare_asset_bundle(
            validated_target, bundle, source_path=source_path
        )
        return self._install_asset(state)

    def _prepare_asset_bundle(
        self,
        target: str,
        bundle: AssetBundle,
        *,
        source_path: str | os.PathLike[str] | None = None,
    ) -> _AssetState:
        validated_target = self._validate_asset_target(target)
        if not isinstance(bundle, AssetBundle):
            raise CreatorError("Asset bundle must be an AssetBundle.")
        if not bundle.files:
            raise CreatorError("Asset bundle is empty.")
        total = 0
        for name, data in bundle.files.items():
            if not isinstance(name, str) or not name:
                raise CreatorError("Asset bundle file names must be text.")
            if not isinstance(data, bytes):
                raise CreatorError("Asset bundle contents must be bytes.")
            if len(data) > MAX_LOCAL_ASSET_FILE_BYTES:
                raise CreatorError(f"Asset bundle file is too large: {name}")
            total += len(data)
        if total > MAX_LOCAL_ASSET_FILE_BYTES:
            raise CreatorError("Asset bundle is too large.")
        names = tuple(name.casefold() for name in bundle.files)
        has_locres = any(name.endswith(".locres") for name in names)
        has_uasset = any(name.endswith(".uasset") for name in names)
        if has_locres:
            if len(bundle.files) != 1 or not validated_target.endswith(
                ".locres"
            ):
                raise CreatorError(
                    "A .locres bundle must contain one file and target a "
                    "'.locres' asset path."
                )
            bundle_name = next(iter(bundle.files))
            target_name = validated_target.rsplit("/", 1)[-1]
            if bundle_name != target_name:
                bundle = AssetBundle(
                    {target_name: bundle.files[bundle_name]}
                )
        elif has_uasset:
            if not validated_target.endswith(".uasset"):
                raise CreatorError(
                    "Target asset path must end with lowercase '.uasset'."
                )
            uasset_names = [
                name
                for name in bundle.files
                if name.casefold().endswith(".uasset")
            ]
            uexp_names = [
                name
                for name in bundle.files
                if name.casefold().endswith(".uexp")
            ]
            extras = [
                name
                for name in bundle.files
                if name not in uasset_names and name not in uexp_names
            ]
            if (
                len(uasset_names) != 1
                or len(uexp_names) > 1
                or extras
            ):
                raise CreatorError(
                    "A .uasset bundle must contain exactly one .uasset "
                    "file, at most one .uexp companion, and no other files."
                )
            if uexp_names:
                uasset_stem = uasset_names[0].rsplit(".", 1)[0]
                uexp_stem = uexp_names[0].rsplit(".", 1)[0]
                if uasset_stem.casefold() != uexp_stem.casefold():
                    raise CreatorError(
                        ".uasset and .uexp companion must share the same "
                        f"base name: {uasset_names[0]!r} and "
                        f"{uexp_names[0]!r}."
                    )
            target_name = validated_target.rsplit("/", 1)[-1]
            uexp_name = target_name[: -len(".uasset")] + ".uexp"
            normalized = {target_name: bundle.files[uasset_names[0]]}
            if uexp_names:
                normalized[uexp_name] = bundle.files[uexp_names[0]]
            bundle = AssetBundle(normalized)
        else:
            raise CreatorError(
                "Asset bundle must contain a .uasset or .locres file."
            )
        label = (
            Path(os.fspath(source_path))
            if source_path is not None
            else Path(validated_target)
        )
        decoded, kind, codec_id, display_name = _decode_local_bundle(
            bundle, label
        )
        builder = _FieldBuilder(validated_target, kind)
        if kind == "datatable":
            assert isinstance(decoded, DataTable)
            _enumerate_datatable_fields(validated_target, decoded, builder)
        elif kind == "dataasset":
            assert isinstance(decoded, DataAsset)
            _enumerate_dataasset_fields(decoded, builder)
        else:
            assert isinstance(decoded, LocResFile)
            _enumerate_locres_fields(validated_target, decoded, builder)
        fields = tuple(builder.fields)
        state = _AssetState(
            target=validated_target,
            kind=kind,
            codec_id=codec_id,
            display_name=display_name,
            source_path=label,
            bundle=bundle,
            decoded=decoded,
            fields=fields,
        )
        return state

    def _install_asset(self, state: _AssetState) -> CreatorAssetInfo:
        self._assets[state.target] = state
        self._asset_order.append(state.target)
        for field in state.fields:
            self._field_defs[field.field_id] = field
        return self._asset_info(state)

    def replace_asset_bundle(
        self,
        target: str,
        bundle: AssetBundle,
        *,
        source_path: str | os.PathLike[str] | None = None,
    ) -> CreatorAssetInfo:
        """Replace one loaded target, leaving it untouched on failure."""
        validated_target = self._validate_asset_target(target)
        existing = next(
            (
                key
                for key in self._assets
                if key.casefold() == validated_target.casefold()
            ),
            None,
        )
        if existing is None:
            return self.load_asset_bundle(
                validated_target, bundle, source_path=source_path
            )
        state = self._prepare_asset_bundle(
            existing, bundle, source_path=source_path
        )
        old = self._assets[existing]
        for field in old.fields:
            self._field_defs.pop(field.field_id, None)
            self._edits.pop(field.field_id, None)
        self._assets[existing] = state
        for field in state.fields:
            self._field_defs[field.field_id] = field
        return self._asset_info(state)

    def _make_operation(
        self, field: CreatorField, value: object
    ) -> ModOperation:
        params: dict[str, object]
        if field.asset_kind == "locres":
            params = {"key": field.path, "value": value}
            if field.group:
                params["namespace"] = field.group
            op_name = "locres.replace_string"
        elif field.asset_kind == "datatable":
            params = {
                "row": field.group,
                "property": field.path,
                "value": value,
            }
            if field.array_index != 0:
                params["array_index"] = field.array_index
            op_name = "datatable.set_cell"
        else:
            params = {"path": field.path, "value": value}
            if field.array_index != 0:
                params["array_index"] = field.array_index
            op_name = "dataasset.set_property"
        try:
            return ModOperation(op_name, field.asset_target, params)
        except ContractError as exc:
            raise CreatorError(
                f"Invalid value for {field.display_path!r}: {exc}"
            ) from exc

    def set_field_value(
        self, field_id: str, value: object
    ) -> CreatorField:
        field = self.field(field_id)
        if not field.editable:
            raise CreatorError(
                f"Unsupported field {field.display_path!r}: {field.reason}"
            )
        state = self._assets[field.asset_target]
        operation = self._make_operation(field, value)
        try:
            handler = self._registry.validate_operation(operation)
            updated = handler.apply(state.decoded, operation)
            codec = self._registry.codec(state.codec_id)
            rebuilt = codec.encode(updated, state.bundle)
            redecoded = codec.decode(rebuilt)
        except CreatorError:
            raise
        except (
            ContractError,
            ValueError,
            TypeError,
            OverflowError,
            struct.error,
            AssertionError,
        ) as exc:
            raise CreatorError(
                f"Invalid value for {field.display_path!r} "
                f"({field.type_label}): {exc}"
            ) from exc
        canonical = _extract_value(state.kind, redecoded, field)
        if _values_equal(canonical, field.original):
            self._edits.pop(field_id, None)
        else:
            self._edits[field_id] = value
        return self.field(field_id)

    def set_field_text(
        self, field_id: str, text: object
    ) -> CreatorField:
        field = self.field(field_id)
        if not field.editable:
            raise CreatorError(
                f"Unsupported field {field.display_path!r}: {field.reason}"
            )
        if field.control == "bool":
            if isinstance(text, bool):
                value: object = text
            elif isinstance(text, str):
                normalized = text.strip().casefold()
                if normalized in ("true", "1", "yes", "on"):
                    value = True
                elif normalized in ("false", "0", "no", "off"):
                    value = False
                else:
                    raise CreatorError(
                        f"Invalid value for {field.display_path!r}: enter "
                        "true or false."
                    )
            else:
                raise CreatorError(
                    f"Invalid value for {field.display_path!r}: enter true "
                    "or false."
                )
            return self.set_field_value(field_id, value)
        if field.control == "int":
            if isinstance(text, bool):
                raise CreatorError(
                    f"Invalid value for {field.display_path!r} "
                    f"({field.type_label}): enter a whole number."
                )
            raw = text if isinstance(text, str) else str(text)
            stripped = raw.strip()
            if not stripped:
                raise CreatorError(
                    f"Invalid value for {field.display_path!r} "
                    f"({field.type_label}): enter a whole number."
                )
            if re.fullmatch(r"[+-]?\d+", stripped) is None:
                raise CreatorError(
                    f"Invalid value for {field.display_path!r} "
                    f"({field.type_label}): enter a whole number without a "
                    "decimal point or extra characters."
                )
            value = int(stripped)
            return self.set_field_value(field_id, value)
        if field.control == "float":
            if isinstance(text, bool):
                raise CreatorError(
                    f"Invalid value for {field.display_path!r} "
                    f"({field.type_label}): enter a finite number."
                )
            raw = text if isinstance(text, str) else str(text)
            stripped = raw.strip()
            if not stripped:
                raise CreatorError(
                    f"Invalid value for {field.display_path!r} "
                    f"({field.type_label}): enter a number."
                )
            try:
                number = float(stripped)
            except ValueError as exc:
                raise CreatorError(
                    f"Invalid value for {field.display_path!r} "
                    f"({field.type_label}): enter a number."
                ) from exc
            if not math.isfinite(number):
                raise CreatorError(
                    f"Invalid value for {field.display_path!r} "
                    f"({field.type_label}): enter a finite number."
                )
            return self.set_field_value(field_id, number)
        if field.control == "text":
            if not isinstance(text, str):
                raise CreatorError(
                    f"Invalid value for {field.display_path!r}: enter text."
                )
            return self.set_field_value(field_id, text)
        raise CreatorError(
            f"Unsupported editor control {field.control!r} for "
            f"{field.display_path!r}."
        )

    def reset_field(self, field_id: str) -> CreatorField:
        self.field(field_id)
        self._edits.pop(field_id, None)
        return self.field(field_id)

    def reset_all(self) -> int:
        count = len(self._edits)
        self._edits.clear()
        return count

    def _operations(self) -> list[dict[str, Any]]:
        operations: list[dict[str, Any]] = []
        for target in self._asset_order:
            state = self._assets[target]
            for field in state.fields:
                if field.field_id in self._edits:
                    operation = self._make_operation(
                        field, self._edits[field.field_id]
                    )
                    operations.append(operation.to_dict())
        return operations

    def operations(self) -> list[dict[str, Any]]:
        """Return declarative operations for all current edits."""
        return self._operations()

    def _validate_metadata(self) -> None:
        if not self._assets:
            raise CreatorError(
                "Add at least one local .uasset file before validating or "
                "exporting."
            )
        if not self._edits:
            raise CreatorError(
                "Add at least one parameter change before validating or "
                "exporting."
            )
        if len(self._edits) > MAX_CREATOR_OPERATIONS:
            raise CreatorError(
                f"A manifest supports at most {MAX_CREATOR_OPERATIONS} "
                "operations; reset some edits before exporting."
            )
        mod_id = self._metadata.mod_id
        try:
            validate_mod_id(mod_id)
        except ContractError as exc:
            raise CreatorError(
                f"Invalid mod id {mod_id!r}: {exc}. Use lowercase letters, "
                "digits, and hyphens (for example 'my-first-mod')."
            ) from exc
        if (
            not self._metadata.title.strip()
            or len(self._metadata.title) > MAX_METADATA_TEXT
        ):
            raise CreatorError(
                "Enter a mod title (1 to "
                f"{MAX_METADATA_TEXT} characters)."
            )
        if (
            not self._metadata.description.strip()
            or len(self._metadata.description) > MAX_METADATA_TEXT
        ):
            raise CreatorError(
                "Enter a mod description (1 to "
                f"{MAX_METADATA_TEXT} characters)."
            )

    def generate_manifest(self) -> dict[str, Any]:
        """Generate a validated-shape manifest (format 1.1.0) from edits."""
        self._validate_metadata()
        return {
            "format_version": CREATOR_FORMAT_VERSION,
            "id": self._metadata.mod_id,
            "content": [CREATOR_CONTENT_PATH],
            "operations": self._operations(),
        }

    def manifest_json(self) -> str:
        return (
            json.dumps(
                self.generate_manifest(), indent=2, ensure_ascii=False
            )
            + "\n"
        )

    def _content_document(self) -> dict[str, str]:
        return {
            "title": self._metadata.title,
            "description": self._metadata.description,
        }

    def write_project(
        self,
        directory: str | os.PathLike[str],
        *,
        overwrite: bool = False,
    ) -> Path:
        """Write manifest.json and content/notes.json into directory.

        Existing project files are rejected unless ``overwrite`` is true.
        """
        manifest = self.generate_manifest()
        content = self._content_document()
        manifest_bytes = (
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
        ).encode("utf-8")
        content_bytes = (
            json.dumps(content, indent=2, ensure_ascii=False) + "\n"
        ).encode("utf-8")
        if len(manifest_bytes) > MAX_PROJECT_JSON_BYTES:
            raise CreatorError(
                "Generated manifest exceeds the 64 KiB manifest limit; "
                "reduce the number or size of edits."
            )
        if len(content_bytes) > MAX_PROJECT_JSON_BYTES:
            raise CreatorError(
                "Generated content metadata exceeds the 64 KiB content file "
                "limit; shorten the title or description."
            )
        try:
            root = Path(os.fspath(directory))
        except (TypeError, ValueError) as exc:
            raise CreatorError(
                "Project directory must be a valid path."
            ) from exc
        if root.exists() and not root.is_dir():
            raise CreatorError(
                f"Project directory is not a directory: {root}"
            )
        content_path = root / "content" / "notes.json"
        manifest_path = root / "manifest.json"
        if not overwrite:
            existing = [
                path
                for path in (manifest_path, content_path)
                if path.exists()
            ]
            if existing:
                names = ", ".join(str(path) for path in existing)
                raise CreatorError(
                    "Project files already exist; choose another directory "
                    f"or pass overwrite=True: {names}"
                )
        try:
            content_path.parent.mkdir(parents=True, exist_ok=True)
            content_path.write_bytes(content_bytes)
            manifest_path.write_bytes(manifest_bytes)
        except OSError as exc:
            raise CreatorError(
                f"Cannot write generated project files: {exc}"
            ) from exc
        try:
            validate(manifest_path)
        except (ValueError, OSError, RecursionError) as exc:
            raise CreatorError(
                f"Generated manifest failed validation: {exc}"
            ) from exc
        return manifest_path

    def _source(self) -> MemoryAssetSource:
        if not self._assets:
            raise CreatorError(
                "Add at least one local .uasset file before validating or "
                "exporting."
            )
        return MemoryAssetSource(
            {
                target: self._assets[target].bundle
                for target in self._asset_order
            }
        )

    def preflight(self) -> PreflightResult:
        """Validate and preflight the generated manifest in memory."""
        self.generate_manifest()
        source = self._source()
        with tempfile.TemporaryDirectory(
            prefix="moonanchor-creator-"
        ) as temp:
            manifest_path = self.write_project(temp)
            try:
                validate(manifest_path)
                return preflight_mod(
                    manifest_path, source, self._registry
                )
            except CreatorError:
                raise
            except (
                ValueError,
                OSError,
                RuntimeError,
                RecursionError,
            ) as exc:
                raise CreatorError(f"Preflight failed: {exc}") from exc

    def _resolve_repak(self) -> RepakCli:
        if self._repak is not None:
            return self._repak
        try:
            executable = find_repak_executable(
                self._repak_path, env=self._env
            )
        except RepakError as exc:
            raise CreatorError(
                f"Cannot export .moonmod: {exc}"
            ) from exc
        return RepakCli(executable)

    def export_bundle(
        self,
        output_path: str | os.PathLike[str],
        *,
        project_dir: str | os.PathLike[str] | None = None,
        overwrite: bool = False,
    ) -> CreatorExportResult:
        """Validate, preflight, build, stage, and export a .moonmod bundle."""
        manifest = self.generate_manifest()
        try:
            raw_output = os.fspath(output_path)
        except (TypeError, ValueError) as exc:
            raise CreatorError(
                "Choose an output .moonmod file."
            ) from exc
        if not isinstance(raw_output, str) or not raw_output.strip():
            raise CreatorError("Choose an output .moonmod file.")
        output = Path(raw_output.strip())
        if output.suffix.casefold() != BUNDLE_SUFFIX:
            raise CreatorError(
                "Output file must use the .moonmod extension."
            )
        overwrite_output = False
        if output.exists() or output.is_symlink():
            if not overwrite:
                raise CreatorError(f"Output file already exists: {output}")
            if output.is_symlink() or not output.is_file():
                raise CreatorError(
                    f"Output path is not a regular file: {output}"
                )
            overwrite_output = True
        source = self._source()
        repak = self._resolve_repak()
        temp_context: tempfile.TemporaryDirectory[str] | None = None
        if project_dir is None:
            temp_context = tempfile.TemporaryDirectory(
                prefix="moonanchor-creator-project-"
            )
            project_root = Path(temp_context.name)
            persistent_dir: Path | None = None
        else:
            project_root = Path(os.fspath(project_dir))
            persistent_dir = project_root
        try:
            manifest_path = self.write_project(
                project_root, overwrite=overwrite
            )
            try:
                validate(manifest_path)
                preflight_result = preflight_mod(
                    manifest_path, source, self._registry
                )
            except CreatorError:
                raise
            except (
                ValueError,
                OSError,
                RuntimeError,
                RecursionError,
            ) as exc:
                raise CreatorError(f"Preflight failed: {exc}") from exc
            try:
                build_result = build_mod(
                    manifest_path, source, self._registry
                )
            except (
                ValueError,
                OSError,
                RuntimeError,
                RecursionError,
            ) as exc:
                raise CreatorError(f"Build failed: {exc}") from exc
            try:
                with tempfile.TemporaryDirectory(
                    prefix="moonanchor-creator-stage-"
                ) as stage_temp:
                    stage_path = stage_build(
                        build_result, Path(stage_temp) / "stage"
                    )
                    staged = load_staged_build(stage_path)
                    publish_path = output
                    if overwrite_output:
                        output.parent.mkdir(parents=True, exist_ok=True)
                        descriptor, temporary = tempfile.mkstemp(
                            prefix=".tmp-",
                            suffix=BUNDLE_SUFFIX,
                            dir=output.parent,
                        )
                        os.close(descriptor)
                        os.unlink(temporary)
                        publish_path = Path(temporary)
                    try:
                        bundle = build_mod_bundle(
                            staged, manifest_path, publish_path, repak
                        )
                        if overwrite_output:
                            os.replace(publish_path, output)
                            bundle = replace(bundle, path=output)
                    finally:
                        if overwrite_output:
                            try:
                                publish_path.unlink(missing_ok=True)
                            except OSError:
                                pass
            except CreatorError:
                raise
            except (
                ValueError,
                OSError,
                RuntimeError,
                RecursionError,
            ) as exc:
                raise CreatorError(f"Export failed: {exc}") from exc
            return CreatorExportResult(
                bundle=bundle,
                manifest=manifest,
                preflight_report=preflight_result.report(),
                build_report=build_result.report(),
                project_dir=persistent_dir,
            )
        finally:
            if temp_context is not None:
                temp_context.cleanup()


__all__ = [
    "CREATOR_CONTENT_PATH",
    "CREATOR_FORMAT_VERSION",
    "MAX_CREATOR_OPERATIONS",
    "MAX_METADATA_TEXT",
    "CreatorAssetInfo",
    "CreatorError",
    "CreatorExportResult",
    "CreatorField",
    "ModCreatorSession",
    "ModMetadata",
    "derive_target_path",
    "field_input_text",
    "format_field_value",
]
