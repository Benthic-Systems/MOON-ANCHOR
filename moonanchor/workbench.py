"""Versioned local projects for the MOON ANCHOR Modding Workbench.

A project records mod metadata, a selected game profile, references to local
asset inputs, edits, presets, and a small undo history. It never stores base
game asset bytes: assets stay in local files or the local asset cache, and a
project file only references them by path plus per-file SHA-256 pins.

Projects reuse :class:`moonanchor.creator.ModCreatorSession` for decoding,
editing, validation, preflight, and `.moonmod` export. Opening a project
reloads each referenced asset, verifies its file hashes, and reports missing,
changed, stale, orphaned, or invalid edits instead of silently discarding
them.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .adapters.record import RepakCli, record_registry
from .build import PreflightResult
from .cache import AssetCache
from .contracts import (
    AssetBundle,
    ContractError,
    ModOperation,
    validate_asset_path,
)
from .creator import (
    CreatorError,
    CreatorExportResult,
    CreatorField,
    ModCreatorSession,
    ModMetadata,
    _values_equal,
    derive_target_path,
)

PROJECT_FORMAT_VERSION = "1.0.0"
PROJECT_SUFFIX = ".moonproject"
MAX_PROJECT_BYTES = 8 * 1024 * 1024
MAX_PROJECT_ASSETS = 256
MAX_PROJECT_EDITS = 4096
MAX_PROJECT_PRESETS = 128
MAX_PROJECT_TEXT = 2000

PROJECT_PROFILE_RECORD = "record.pc"
_KIND_CODECS = {
    "datatable": "record.datatable",
    "dataasset": "record.dataasset",
    "locres": "record.locres",
}
_EDIT_OP_KINDS = {
    "datatable.set_cell": "datatable",
    "dataasset.set_property": "dataasset",
    "locres.replace_string": "locres",
}
_CONTROL_VALUES = ("int", "float", "bool", "text")

EDIT_ACTIVE = "active"
EDIT_STALE = "stale"
EDIT_ORPHANED = "orphaned"
EDIT_MISSING_ASSET = "missing-asset"
EDIT_INVALID = "invalid"

_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_PROFILE_RE = re.compile(r"[a-z][a-z0-9_.-]{0,63}\Z")
_SOURCE_TYPES = ("file", "cache")


class ProjectError(ValueError):
    """A friendly, author-facing project error."""


@dataclass(frozen=True)
class ProjectAsset:
    """One local asset input referenced by a project."""

    target: str
    kind: str
    codec_id: str
    display_name: str
    source_type: str
    source_path: str
    cache_asset_path: str | None
    files: Mapping[str, str]


@dataclass(frozen=True)
class ProjectEdit:
    """One declarative edit and its provenance in a project."""

    asset: str
    op: str
    group: str
    path: str
    array_index: int
    display_path: str
    type_label: str
    control: str
    original: Any
    value: Any
    params: Mapping[str, Any]
    provenance: Mapping[str, Any]
    status: str = EDIT_ACTIVE
    detail: str = ""

    @property
    def key(self) -> str:
        return edit_key(
            self.asset, self.op, self.group, self.path, self.array_index
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "asset": self.asset,
            "op": self.op,
            "group": self.group,
            "path": self.path,
            "array_index": self.array_index,
            "display_path": self.display_path,
            "type_label": self.type_label,
            "control": self.control,
            "original": self.original,
            "value": self.value,
            "params": dict(self.params),
            "provenance": dict(self.provenance),
        }


@dataclass(frozen=True)
class ProjectPreset:
    """A reusable value for one operation type."""

    name: str
    op: str
    value: Any
    type_label: str = ""

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "name": self.name,
            "op": self.op,
            "value": self.value,
        }
        if self.type_label:
            result["type_label"] = self.type_label
        return result


def edit_key(
    asset: str, op: str, group: str, path: str, array_index: int
) -> str:
    """Return the stable identity of one editable field or project edit."""
    return json.dumps(
        [asset, op, group, path, array_index],
        ensure_ascii=True,
        separators=(",", ":"),
    )


def field_edit_key(field: CreatorField) -> str:
    return edit_key(
        field.asset_target,
        field.op or "",
        field.group,
        field.path,
        field.array_index,
    )


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _bundle_hashes(bundle: AssetBundle) -> dict[str, str]:
    return {
        name: _sha256(data) for name, data in sorted(bundle.files.items())
    }


def _asset_digest(files: Mapping[str, str]) -> str:
    payload = json.dumps(
        dict(files), sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return _sha256(payload)


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ProjectError(f"duplicate project JSON key: {key!r}")
        result[key] = value
    return result


def _text(
    value: object,
    label: str,
    *,
    allow_empty: bool = True,
    limit: int = MAX_PROJECT_TEXT,
) -> str:
    if not isinstance(value, str):
        raise ProjectError(f"{label} must be text.")
    if not allow_empty and not value:
        raise ProjectError(f"{label} must not be empty.")
    if len(value) > limit:
        raise ProjectError(f"{label} is too long (limit {limit}).")
    if "\x00" in value:
        raise ProjectError(f"{label} must not contain NUL characters.")
    return value


def _integer(value: object, label: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProjectError(f"{label} must be an integer.")
    if value < minimum:
        raise ProjectError(f"{label} must be at least {minimum}.")
    return value


def _plain_value(value: object, label: str, depth: int = 0) -> None:
    if depth > 32:
        raise ProjectError(f"{label} is nested too deeply.")
    if value is None or isinstance(value, (bool, int, str)):
        if isinstance(value, str):
            if len(value) > MAX_PROJECT_TEXT * 16:
                raise ProjectError(f"{label} contains an oversized string.")
            if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
                raise ProjectError(
                    f"{label} must not contain surrogate characters."
                )
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ProjectError(f"{label} must contain finite numbers.")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _plain_value(item, f"{label}[{index}]", depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ProjectError(f"{label} keys must be text.")
            _plain_value(item, f"{label}.{key}", depth + 1)
        return
    raise ProjectError(
        f"{label} must be plain JSON (got {type(value).__name__})."
    )


def _exact_keys(
    value: Mapping[str, Any], label: str, allowed: set[str]
) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise ProjectError(
            f"{label} has unknown field(s): {', '.join(unknown)}"
        )


def _version_tuple(value: str) -> tuple[int, int, int] | None:
    parts = value.split(".")
    if len(parts) != 3 or any(not item.isdigit() for item in parts):
        return None
    return tuple(int(item) for item in parts)  # type: ignore[return-value]


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=".tmp-", suffix=".moonproject", dir=path.parent
    )
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    except BaseException:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


class WorkbenchProject:
    """A local, versioned Workbench project backed by a creator session."""

    def __init__(
        self,
        *,
        metadata: ModMetadata | None = None,
        profile: str = PROJECT_PROFILE_RECORD,
        repak_path: str | os.PathLike[str] | None = None,
        env: Mapping[str, str] | None = None,
        repak: RepakCli | None = None,
        path: str | os.PathLike[str] | None = None,
    ) -> None:
        if not isinstance(profile, str) or not _PROFILE_RE.fullmatch(profile):
            raise ProjectError("Project profile must be a short identifier.")
        self._session = ModCreatorSession(
            metadata=metadata,
            repak_path=repak_path,
            env=env,
            repak=repak,
        )
        self._profile = profile
        self._path = Path(path) if path is not None else None
        self._assets: dict[str, ProjectAsset] = {}
        self._asset_order: list[str] = []
        self._asset_status: dict[str, tuple[str, str]] = {}
        self._edits: dict[str, ProjectEdit] = {}
        self._edit_order: list[str] = []
        self._presets: dict[str, ProjectPreset] = {}
        self._preset_order: list[str] = []
        self._history: list[dict[str, Any]] = []
        self._history_index = -1
        self._registry = record_registry()
        self._reset_history()
        self._saved_document = copy.deepcopy(self.to_dict())

    @classmethod
    def create(
        cls,
        *,
        mod_id: str = "",
        title: str = "",
        description: str = "",
        profile: str = PROJECT_PROFILE_RECORD,
        repak_path: str | os.PathLike[str] | None = None,
        env: Mapping[str, str] | None = None,
        repak: RepakCli | None = None,
    ) -> WorkbenchProject:
        return cls(
            metadata=ModMetadata(mod_id, title, description),
            profile=profile,
            repak_path=repak_path,
            env=env,
            repak=repak,
        )

    @property
    def session(self) -> ModCreatorSession:
        return self._session

    @property
    def metadata(self) -> ModMetadata:
        return self._session.metadata

    @property
    def profile(self) -> str:
        return self._profile

    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def dirty(self) -> bool:
        return self.to_dict() != self._saved_document

    @property
    def can_undo(self) -> bool:
        return self._history_index > 0

    @property
    def can_redo(self) -> bool:
        return self._history_index < len(self._history) - 1

    def assets(self) -> tuple[ProjectAsset, ...]:
        return tuple(self._assets[target] for target in self._asset_order)

    def edits(self) -> tuple[ProjectEdit, ...]:
        return tuple(self._edits[key] for key in self._edit_order)

    def presets(self) -> tuple[ProjectPreset, ...]:
        return tuple(self._presets[name] for name in self._preset_order)

    def asset_status(self, target: str) -> tuple[str, str]:
        return self._asset_status.get(target, ("unknown", ""))

    def set_metadata(
        self,
        *,
        mod_id: str | None = None,
        title: str | None = None,
        description: str | None = None,
    ) -> None:
        self._session.set_metadata(
            mod_id=mod_id, title=title, description=description
        )
        self._push_history()

    # -- asset references -------------------------------------------------

    def _source_text(self, path: Path) -> str:
        if self._path is not None:
            try:
                relative = os.path.relpath(path, self._path.parent)
            except ValueError:
                relative = None
            if relative is not None and not relative.startswith(".."):
                return Path(relative).as_posix()
        return str(path)

    def _resolve_source_path(self, text: str) -> Path:
        path = Path(text)
        if not path.is_absolute() and self._path is not None:
            path = self._path.parent / path
        return Path(os.path.abspath(path))

    def _canonical_target(self, target: str) -> str:
        folded = target.casefold()
        for existing in self._asset_order:
            if existing.casefold() == folded:
                return existing
        return target

    def _loaded_targets(self) -> set[str]:
        return {item.target for item in self._session.assets()}

    def _record_asset(
        self,
        info: Any,
        *,
        source_type: str,
        source_path: str,
        cache_asset_path: str | None = None,
    ) -> ProjectAsset:
        files = self._session.asset_file_hashes(info.target)
        asset = ProjectAsset(
            target=info.target,
            kind=info.kind,
            codec_id=info.codec_id,
            display_name=info.display_name,
            source_type=source_type,
            source_path=source_path,
            cache_asset_path=cache_asset_path,
            files=files,
        )
        if asset.target in self._assets:
            self._assets[asset.target] = asset
        else:
            self._assets[asset.target] = asset
            self._asset_order.append(asset.target)
        self._asset_status[asset.target] = ("loaded", "")
        self._rebind_all()
        self._reset_history()
        return asset

    def add_asset_file(
        self,
        path: str | os.PathLike[str],
        *,
        target: str | None = None,
    ) -> ProjectAsset:
        try:
            file_path = Path(os.fspath(path))
        except (TypeError, ValueError) as exc:
            raise ProjectError("Choose a local asset file.") from exc
        target_text = (
            derive_target_path(file_path)
            if target is None or not str(target).strip()
            else str(target).strip()
        )
        canonical = self._canonical_target(target_text)
        if canonical in self._loaded_targets():
            info = self._session.replace_asset_file(
                canonical, file_path
            )
        else:
            info = self._session.load_asset_file(
                file_path, target=canonical
            )
        return self._record_asset(
            info,
            source_type="file",
            source_path=str(Path(os.path.abspath(file_path))),
        )

    def add_asset_bundle(
        self,
        target: str,
        bundle: AssetBundle,
        *,
        cache_root: str | os.PathLike[str] | None = None,
        cache_asset_path: str | None = None,
    ) -> ProjectAsset:
        if cache_root is None:
            raise ProjectError(
                "A cache root is required to reference an extracted asset "
                "without copying it into the project."
            )
        try:
            cache_path = Path(os.fspath(cache_root))
        except (TypeError, ValueError) as exc:
            raise ProjectError(
                "Cache root must be a valid directory path."
            ) from exc
        if "\x00" in str(cache_path):
            raise ProjectError(
                "Cache root must not contain NUL characters."
            )
        try:
            is_dir = cache_path.is_dir()
        except (OSError, ValueError) as exc:
            raise ProjectError(
                f"Cannot inspect cache root {cache_path}: {exc}"
            ) from exc
        if not is_dir:
            raise ProjectError(
                f"Cache root is not an existing directory: {cache_path}"
            )
        cache_source_path = str(Path(os.path.abspath(cache_path)))
        if not isinstance(target, str) or not target.strip():
            raise ProjectError("Asset target must be a non-empty path.")
        target_text = target.strip()
        cache_key = cache_asset_path or target_text
        try:
            validate_asset_path(cache_key)
        except ContractError as exc:
            raise ProjectError(f"Invalid cache asset path: {exc}") from exc
        if not isinstance(bundle, AssetBundle):
            raise ProjectError("Asset bundle must be an AssetBundle.")
        try:
            cached = AssetCache(cache_path).read_asset(cache_key)
        except (ValueError, OSError) as exc:
            raise ProjectError(
                f"Cache does not contain a readable asset for "
                f"{cache_key!r}: {exc}"
            ) from exc
        if dict(cached.files) != dict(bundle.files):
            raise ProjectError(
                f"Cache entry for {cache_key!r} does not match the "
                "selected asset."
            )
        canonical = self._canonical_target(target_text)
        if canonical in self._loaded_targets():
            info = self._session.replace_asset_bundle(canonical, bundle)
        else:
            info = self._session.load_asset_bundle(canonical, bundle)
        return self._record_asset(
            info,
            source_type="cache",
            source_path=cache_source_path,
            cache_asset_path=cache_key,
        )

    def remove_asset(self, target: str) -> None:
        if target not in self._assets:
            raise ProjectError(f"Unknown project asset: {target!r}")
        self._session.remove_asset(target)
        del self._assets[target]
        self._asset_order.remove(target)
        self._asset_status.pop(target, None)
        for key in list(self._edit_order):
            if self._edits[key].asset == target:
                del self._edits[key]
                self._edit_order.remove(key)
        self._reset_history()

    # -- edits ------------------------------------------------------------

    def _find_field(self, edit: ProjectEdit) -> CreatorField | None:
        wanted = edit.key
        for field in self._session.fields(edit.asset):
            if not field.editable or field.op != edit.op:
                continue
            if field_edit_key(field) == wanted:
                return field
        return None

    def _edit_from_field(self, field: CreatorField) -> ProjectEdit:
        operation = self._session.operation_for(field.field_id)
        files = self._session.asset_file_hashes(field.asset_target)
        return ProjectEdit(
            asset=field.asset_target,
            op=operation["op"],
            group=field.group,
            path=field.path,
            array_index=field.array_index,
            display_path=field.display_path,
            type_label=field.type_label,
            control=field.control,
            original=field.original,
            value=field.value,
            params=operation["params"],
            provenance={
                "editor": "mod-creator",
                "asset_digest": _asset_digest(files),
            },
        )

    def _put_edit(self, edit: ProjectEdit) -> None:
        key = edit.key
        if key not in self._edits:
            self._edit_order.append(key)
        self._edits[key] = edit

    def _drop_edit(self, key: str) -> None:
        if key in self._edits:
            del self._edits[key]
            self._edit_order.remove(key)

    def _capture_session_edits(self) -> None:
        active: set[str] = set()
        for target in [item.target for item in self._session.assets()]:
            for field in self._session.fields(target):
                if not field.edited:
                    continue
                key = field_edit_key(field)
                active.add(key)
                edit = self._edit_from_field(field)
                state, detail = self._asset_status.get(
                    edit.asset, ("missing", "Asset is not loaded.")
                )
                if state == "changed":
                    edit = replace(
                        edit,
                        status=EDIT_STALE,
                        detail=(
                            "Source asset files changed since the project "
                            "was saved; review the edit before applying it."
                        ),
                    )
                elif state == "missing":
                    edit = replace(
                        edit,
                        status=EDIT_MISSING_ASSET,
                        detail=detail or "Asset source is missing.",
                    )
                self._put_edit(edit)
        for key in list(self._edit_order):
            edit = self._edits[key]
            if edit.status == EDIT_ACTIVE and key not in active:
                self._drop_edit(key)

    def _rebind_all(self) -> None:
        self._session.reset_all()
        for key in list(self._edit_order):
            self._rebind_edit(key)

    def _rebind_edit(self, key: str) -> None:
        edit = self._edits[key]
        state, detail = self._asset_status.get(
            edit.asset, ("missing", "Asset is not loaded.")
        )
        if state == "missing":
            self._edits[key] = replace(
                edit,
                status=EDIT_MISSING_ASSET,
                detail=detail or "Asset source is missing.",
            )
            return
        field = self._find_field(edit)
        if field is None:
            self._edits[key] = replace(
                edit,
                status=EDIT_ORPHANED,
                detail=(
                    "The saved field no longer exists in the current asset."
                ),
            )
            return
        if state == "changed":
            self._edits[key] = replace(
                edit,
                status=EDIT_STALE,
                detail=(
                    "Source asset files changed since the project was saved; "
                    "review the edit before applying it."
                ),
            )
            return
        expected_digest = edit.provenance.get("asset_digest")
        current_digest = _asset_digest(
            self._session.asset_file_hashes(edit.asset)
        )
        if expected_digest is None:
            self._edits[key] = replace(
                edit,
                status=EDIT_STALE,
                detail=(
                    "Edit has no saved asset digest; review it before "
                    "applying it."
                ),
            )
            return
        if expected_digest != current_digest:
            self._edits[key] = replace(
                edit,
                status=EDIT_STALE,
                detail=(
                    "Asset bytes differ from the version this edit was "
                    "saved against; review the edit before applying it."
                ),
            )
            return
        if not _values_equal(field.original, edit.original):
            self._edits[key] = replace(
                edit,
                status=EDIT_STALE,
                detail="The original value changed in the source asset.",
            )
            return
        try:
            expected = self._session.operation_for(field.field_id, edit.value)
            if dict(edit.params) != expected["params"]:
                raise CreatorError(
                    "Saved operation parameters do not match the field."
                )
            updated = self._session.set_field_value(
                field.field_id, edit.value
            )
        except (CreatorError, ContractError, ValueError) as exc:
            self._edits[key] = replace(
                edit, status=EDIT_INVALID, detail=str(exc)
            )
            return
        if not updated.edited:
            self._drop_edit(key)
            return
        self._edits[key] = replace(
            edit,
            status=EDIT_ACTIVE,
            detail="",
            value=updated.value,
        )

    def set_field_text(self, field_id: str, text: object) -> CreatorField:
        field = self._session.set_field_text(field_id, text)
        self._capture_session_edits()
        self._push_history()
        return field

    def reset_field(self, field_id: str) -> CreatorField:
        field = self._session.reset_field(field_id)
        self._drop_edit(field_edit_key(field))
        self._push_history()
        return field

    def reset_all(self) -> int:
        count = len(self._edits)
        self._session.reset_all()
        self._edits.clear()
        self._edit_order.clear()
        self._push_history()
        return count

    def remove_edit(self, key: str) -> None:
        if key not in self._edits:
            raise ProjectError(f"Unknown project edit: {key!r}")
        edit = self._edits[key]
        if edit.status == EDIT_ACTIVE:
            field = self._find_field(edit)
            if field is not None:
                self._session.reset_field(field.field_id)
        self._drop_edit(key)
        self._push_history()

    def issues(self) -> tuple[str, ...]:
        result = []
        for edit in self.edits():
            if edit.status == EDIT_ACTIVE:
                continue
            result.append(
                f"{edit.status}: {edit.asset} {edit.display_path}"
                + (f" ({edit.detail})" if edit.detail else "")
            )
        return tuple(result)

    # -- presets ----------------------------------------------------------

    def add_preset(self, name: str, field_id: str) -> ProjectPreset:
        name = _text(name.strip(), "Preset name", allow_empty=False, limit=80)
        field = self._session.field(field_id)
        if field.op is None:
            raise ProjectError("Unsupported fields cannot be saved as presets.")
        preset = ProjectPreset(
            name=name,
            op=field.op,
            value=field.value,
            type_label=field.type_label,
        )
        if name not in self._presets:
            self._preset_order.append(name)
        self._presets[name] = preset
        self._push_history()
        return preset

    def apply_preset(self, name: str, field_id: str) -> CreatorField:
        try:
            preset = self._presets[name]
        except KeyError as exc:
            raise ProjectError(f"Unknown preset: {name!r}") from exc
        field = self._session.field(field_id)
        if field.op != preset.op:
            raise ProjectError(
                f"Preset {name!r} targets {preset.op!r}, not {field.op!r}."
            )
        updated = self._session.set_field_value(field_id, preset.value)
        self._capture_session_edits()
        self._push_history()
        return updated

    def remove_preset(self, name: str) -> None:
        if name not in self._presets:
            raise ProjectError(f"Unknown preset: {name!r}")
        del self._presets[name]
        self._preset_order.remove(name)
        self._push_history()

    # -- history ----------------------------------------------------------

    def _snapshot(self) -> dict[str, Any]:
        metadata = self.metadata
        return {
            "mod": {
                "id": metadata.mod_id,
                "title": metadata.title,
                "description": metadata.description,
            },
            "edits": [
                self._edits[key].to_dict() for key in self._edit_order
            ],
            "presets": [
                self._presets[name].to_dict()
                for name in self._preset_order
            ],
        }

    def _reset_history(self) -> None:
        self._history = [self._snapshot()]
        self._history_index = 0

    def commit_history(self) -> None:
        """Record the current metadata, edit, and preset state as a step."""
        self._push_history()

    def _push_history(self) -> None:
        snapshot = self._snapshot()
        if (
            self._history
            and snapshot == self._history[self._history_index]
        ):
            return
        del self._history[self._history_index + 1 :]
        self._history.append(snapshot)
        if len(self._history) > 100:
            self._history.pop(0)
        self._history_index = len(self._history) - 1

    def _restore_snapshot(self, snapshot: Mapping[str, Any]) -> None:
        mod = snapshot["mod"]
        assert isinstance(mod, dict)
        self._session.set_metadata(
            mod_id=mod["id"],
            title=mod["title"],
            description=mod["description"],
        )
        edits = [
            self._edit_from_dict(item)
            for item in snapshot["edits"]  # type: ignore[union-attr]
        ]
        self._edits = {edit.key: edit for edit in edits}
        self._edit_order = [edit.key for edit in edits]
        presets = [
            self._preset_from_dict(item)
            for item in snapshot["presets"]  # type: ignore[union-attr]
        ]
        self._presets = {preset.name: preset for preset in presets}
        self._preset_order = [preset.name for preset in presets]
        self._rebind_all()

    def undo(self) -> bool:
        if not self.can_undo:
            return False
        self._history_index -= 1
        self._restore_snapshot(self._history[self._history_index])
        return True

    def redo(self) -> bool:
        if not self.can_redo:
            return False
        self._history_index += 1
        self._restore_snapshot(self._history[self._history_index])
        return True

    # -- manifests and export --------------------------------------------

    def conflicts(self) -> tuple[str, ...]:
        seen_locations: dict[tuple[str, str], int] = {}
        seen_operations: dict[str, int] = {}
        messages: list[str] = []
        for index, item in enumerate(self._session.operations(), 1):
            operation = ModOperation(
                item["op"], item["target"], item["params"]
            )
            identity = json.dumps(
                item, sort_keys=True, separators=(",", ":")
            )
            if identity in seen_operations:
                messages.append(
                    f"Operation {index} duplicates operation "
                    f"{seen_operations[identity]}."
                )
            else:
                seen_operations[identity] = index
            handler = self._registry.validate_operation(operation)
            method = getattr(handler, "conflict_key", None)
            if method is None:
                continue
            location = (item["target"], method(operation))
            if location in seen_locations:
                messages.append(
                    f"Operations {seen_locations[location]} and {index} "
                    f"conflict at {location[1]} on {item['target']}."
                )
            else:
                seen_locations[location] = index
        return tuple(messages)

    def _require_exportable(self) -> None:
        issues = self.issues()
        if issues:
            raise ProjectError(
                "Resolve project issues before exporting: "
                + "; ".join(issues)
            )
        conflicts = self.conflicts()
        if conflicts:
            raise ProjectError(
                "Resolve conflicting operations before exporting: "
                + "; ".join(conflicts)
            )
        for edit in self._edits.values():
            if edit.status != EDIT_ACTIVE:
                continue
            state, _detail = self._asset_status.get(
                edit.asset, ("missing", "Asset is not loaded.")
            )
            if state != "loaded":
                raise ProjectError(
                    f"Asset {edit.asset} is {state}; reload it before "
                    "exporting."
                )
        if not self._session.modified_count:
            raise ProjectError("Add at least one edit before exporting.")

    def generate_manifest(self) -> dict[str, Any]:
        self._require_exportable()
        return self._session.generate_manifest()

    def manifest_json(self) -> str:
        return (
            json.dumps(
                self.generate_manifest(), indent=2, ensure_ascii=False
            )
            + "\n"
        )

    def preflight(self) -> PreflightResult:
        self._require_exportable()
        return self._session.preflight()

    def export_bundle(
        self,
        output_path: str | os.PathLike[str],
        *,
        project_dir: str | os.PathLike[str] | None = None,
        overwrite: bool = False,
    ) -> CreatorExportResult:
        self._require_exportable()
        return self._session.export_bundle(
            output_path,
            project_dir=project_dir,
            overwrite=overwrite,
        )

    # -- serialization ----------------------------------------------------

    def _asset_to_dict(self, asset: ProjectAsset) -> dict[str, Any]:
        source: dict[str, Any] = {"type": asset.source_type}
        if asset.source_type == "file":
            source["path"] = self._source_text(Path(asset.source_path))
        else:
            source["cache_root"] = self._source_text(
                Path(asset.source_path)
            )
            source["asset_path"] = asset.cache_asset_path
        return {
            "target": asset.target,
            "kind": asset.kind,
            "codec_id": asset.codec_id,
            "display_name": asset.display_name,
            "source": source,
            "files": dict(asset.files),
        }

    def to_dict(self) -> dict[str, Any]:
        metadata = self.metadata
        return {
            "format_version": PROJECT_FORMAT_VERSION,
            "profile": self._profile,
            "mod": {
                "id": metadata.mod_id,
                "title": metadata.title,
                "description": metadata.description,
            },
            "assets": [
                self._asset_to_dict(self._assets[target])
                for target in self._asset_order
            ],
            "edits": [
                self._edits[key].to_dict() for key in self._edit_order
            ],
            "presets": [
                self._presets[name].to_dict()
                for name in self._preset_order
            ],
        }

    def save(
        self,
        path: str | os.PathLike[str] | None = None,
        *,
        overwrite: bool = False,
    ) -> Path:
        destination = (
            Path(path) if path is not None else self._path
        )
        if destination is None:
            raise ProjectError("Choose a project file path before saving.")
        if (
            path is not None
            and destination != self._path
            and destination.exists()
            and not overwrite
        ):
            raise ProjectError(
                f"Project file already exists: {destination}"
            )
        previous = self._path
        self._path = destination
        try:
            document = self.to_dict()
            encoded = (
                json.dumps(document, indent=2, ensure_ascii=False) + "\n"
            ).encode("utf-8")
            if len(encoded) > MAX_PROJECT_BYTES:
                raise ProjectError(
                    "Project file is too large (limit "
                    f"{MAX_PROJECT_BYTES} bytes)."
                )
            _atomic_write(destination, encoded)
        except BaseException:
            self._path = previous
            raise
        self._saved_document = copy.deepcopy(document)
        return destination

    @classmethod
    def load(
        cls,
        path: str | os.PathLike[str],
        *,
        repak_path: str | os.PathLike[str] | None = None,
        env: Mapping[str, str] | None = None,
        repak: RepakCli | None = None,
    ) -> WorkbenchProject:
        project_path = Path(path)
        raw = _read_project_bytes(project_path)
        try:
            document = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_reject_duplicate_keys,
            )
        except ProjectError:
            raise
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProjectError(f"Invalid project JSON: {exc}") from exc
        if not isinstance(document, dict):
            raise ProjectError("Project JSON root must be an object.")
        version = document.get("format_version")
        if not isinstance(version, str) or _version_tuple(version) is None:
            raise ProjectError(
                "Project is missing a valid 'format_version'."
            )
        if version != PROJECT_FORMAT_VERSION:
            raise ProjectError(
                f"Unsupported project format version {version!r}; this "
                f"build supports {PROJECT_FORMAT_VERSION}."
            )
        _exact_keys(
            document,
            "Project",
            {"format_version", "profile", "mod", "assets", "edits", "presets"},
        )
        project = cls(
            profile=_text(document.get("profile"), "Project profile"),
            repak_path=repak_path,
            env=env,
            repak=repak,
            path=project_path,
        )
        mod = _require_object(document.get("mod"), "Project mod metadata")
        _exact_keys(mod, "Project mod metadata", {"id", "title", "description"})
        project._session.set_metadata(
            mod_id=_text(mod.get("id"), "Mod id"),
            title=_text(mod.get("title"), "Mod title"),
            description=_text(mod.get("description"), "Mod description"),
        )
        assets = document.get("assets")
        if not isinstance(assets, list):
            raise ProjectError("Project 'assets' must be an array.")
        if len(assets) > MAX_PROJECT_ASSETS:
            raise ProjectError("Project has too many assets.")
        for item in assets:
            asset = project._asset_from_dict(item)
            if asset.target.casefold() in {
                existing.casefold() for existing in project._assets
            }:
                raise ProjectError(
                    f"Duplicate project asset target: {asset.target!r}"
                )
            project._assets[asset.target] = asset
            project._asset_order.append(asset.target)
        edits = document.get("edits")
        if not isinstance(edits, list):
            raise ProjectError("Project 'edits' must be an array.")
        if len(edits) > MAX_PROJECT_EDITS:
            raise ProjectError("Project has too many edits.")
        for item in edits:
            edit = project._edit_from_dict(item)
            if edit.key in project._edits:
                raise ProjectError(
                    f"Duplicate project edit: {edit.display_path!r}"
                )
            project._edits[edit.key] = edit
            project._edit_order.append(edit.key)
        presets = document.get("presets")
        if not isinstance(presets, list):
            raise ProjectError("Project 'presets' must be an array.")
        if len(presets) > MAX_PROJECT_PRESETS:
            raise ProjectError("Project has too many presets.")
        for item in presets:
            preset = project._preset_from_dict(item)
            if preset.name in project._presets:
                raise ProjectError(
                    f"Duplicate project preset: {preset.name!r}"
                )
            project._presets[preset.name] = preset
            project._preset_order.append(preset.name)
        project._load_assets()
        project._rebind_all()
        project._reset_history()
        project._saved_document = copy.deepcopy(project.to_dict())
        return project

    def _asset_from_dict(self, value: object) -> ProjectAsset:
        item = _require_object(value, "Project asset")
        _exact_keys(
            item,
            "Project asset",
            {"target", "kind", "codec_id", "display_name", "source", "files"},
        )
        target = _text(item.get("target"), "Asset target", allow_empty=False)
        try:
            target = validate_asset_path(target)
        except ContractError as exc:
            raise ProjectError(f"Invalid asset target: {exc}") from exc
        if not target.startswith("Record/"):
            raise ProjectError(
                f"Asset target must start with 'Record/': {target!r}"
            )
        kind = _text(item.get("kind"), "Asset kind", allow_empty=False)
        if kind not in _KIND_CODECS:
            raise ProjectError(f"Unsupported asset kind: {kind!r}")
        codec_id = _text(
            item.get("codec_id"), "Asset codec id", allow_empty=False
        )
        if codec_id != _KIND_CODECS[kind]:
            raise ProjectError(
                f"Asset codec {codec_id!r} does not match kind {kind!r}."
            )
        expected_suffix = ".locres" if kind == "locres" else ".uasset"
        if not target.endswith(expected_suffix):
            raise ProjectError(
                f"{kind} asset target must end with {expected_suffix!r}."
            )
        display_name = _text(
            item.get("display_name"),
            "Asset display name",
            allow_empty=False,
        )
        source = _require_object(item.get("source"), "Asset source")
        source_type = _text(source.get("type"), "Asset source type")
        if source_type not in _SOURCE_TYPES:
            raise ProjectError(
                f"Unsupported asset source type: {source_type!r}"
            )
        if source_type == "file":
            _exact_keys(source, "Asset source", {"type", "path"})
            source_path = _text(
                source.get("path"), "Asset source path", allow_empty=False
            )
            cache_asset_path = None
        else:
            _exact_keys(
                source, "Asset source", {"type", "cache_root", "asset_path"}
            )
            source_path = _text(
                source.get("cache_root"),
                "Asset cache root",
                allow_empty=False,
            )
            cache_asset_path = _text(
                source.get("asset_path"),
                "Asset cache path",
                allow_empty=False,
            )
            try:
                validate_asset_path(cache_asset_path)
            except ContractError as exc:
                raise ProjectError(
                    f"Invalid cache asset path: {exc}"
                ) from exc
        raw_files = _require_object(item.get("files"), "Asset files")
        if not 1 <= len(raw_files) <= 16:
            raise ProjectError("Asset files must have 1 to 16 entries.")
        files: dict[str, str] = {}
        for name, digest in raw_files.items():
            try:
                validate_asset_path(name)
            except ContractError as exc:
                raise ProjectError(
                    f"Invalid asset file name {name!r}: {exc}"
                ) from exc
            if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
                raise ProjectError(
                    f"Asset file {name!r} needs a lowercase SHA-256."
                )
            files[name] = digest
        return ProjectAsset(
            target=target,
            kind=kind,
            codec_id=codec_id,
            display_name=display_name,
            source_type=source_type,
            source_path=str(self._resolve_source_path(source_path)),
            cache_asset_path=cache_asset_path,
            files=files,
        )

    def _edit_from_dict(self, value: object) -> ProjectEdit:
        item = _require_object(value, "Project edit")
        _exact_keys(
            item,
            "Project edit",
            {
                "asset",
                "op",
                "group",
                "path",
                "array_index",
                "display_path",
                "type_label",
                "control",
                "original",
                "value",
                "params",
                "provenance",
            },
        )
        asset = _text(item.get("asset"), "Edit asset", allow_empty=False)
        if asset not in self._assets:
            raise ProjectError(
                f"Edit references an unknown asset target: {asset!r}"
            )
        op = _text(item.get("op"), "Edit operation", allow_empty=False)
        if op not in _EDIT_OP_KINDS:
            raise ProjectError(f"Unsupported edit operation: {op!r}")
        if _EDIT_OP_KINDS[op] != self._assets[asset].kind:
            raise ProjectError(
                f"Edit operation {op!r} does not match asset kind "
                f"{self._assets[asset].kind!r}."
            )
        group = _text(item.get("group"), "Edit group")
        path = _text(item.get("path"), "Edit path", allow_empty=False)
        array_index = _integer(item.get("array_index"), "Edit array index")
        display_path = _text(
            item.get("display_path"), "Edit display path", allow_empty=False
        )
        type_label = _text(item.get("type_label"), "Edit type label")
        control = _text(item.get("control"), "Edit control")
        if control not in _CONTROL_VALUES:
            raise ProjectError(f"Unsupported edit control: {control!r}")
        original = item.get("original")
        edit_value = item.get("value")
        _plain_value(original, "Edit original value")
        _plain_value(edit_value, "Edit value")
        params = _require_object(item.get("params"), "Edit params")
        _plain_value(params, "Edit params")
        provenance = _require_object(
            item.get("provenance"), "Edit provenance"
        )
        _plain_value(provenance, "Edit provenance")
        digest = provenance.get("asset_digest")
        if digest is not None and (
            not isinstance(digest, str)
            or not _SHA256_RE.fullmatch(digest)
        ):
            raise ProjectError(
                "Edit provenance asset_digest must be a lowercase SHA-256."
            )
        return ProjectEdit(
            asset=asset,
            op=op,
            group=group,
            path=path,
            array_index=array_index,
            display_path=display_path,
            type_label=type_label,
            control=control,
            original=original,
            value=edit_value,
            params=params,
            provenance=provenance,
        )

    def _preset_from_dict(self, value: object) -> ProjectPreset:
        item = _require_object(value, "Project preset")
        _exact_keys(
            item, "Project preset", {"name", "op", "value", "type_label"}
        )
        name = _text(
            item.get("name"), "Preset name", allow_empty=False, limit=80
        )
        op = _text(item.get("op"), "Preset operation", allow_empty=False)
        if op not in _EDIT_OP_KINDS:
            raise ProjectError(f"Unsupported preset operation: {op!r}")
        preset_value = item.get("value")
        _plain_value(preset_value, "Preset value")
        type_label = _text(
            item.get("type_label", ""), "Preset type label"
        )
        return ProjectPreset(
            name=name, op=op, value=preset_value, type_label=type_label
        )

    # -- loading assets ---------------------------------------------------

    def _load_assets(self) -> None:
        for target in self._asset_order:
            asset = self._assets[target]
            try:
                if asset.source_type == "file":
                    self._session.load_asset_file(
                        Path(asset.source_path), target=asset.target
                    )
                else:
                    cache = AssetCache(asset.source_path)
                    bundle = cache.read_asset(
                        asset.cache_asset_path or asset.target
                    )
                    self._session.load_asset_bundle(asset.target, bundle)
            except (
                CreatorError,
                ContractError,
                OSError,
                ValueError,
            ) as exc:
                self._asset_status[target] = ("missing", str(exc))
                continue
            actual = self._session.asset_file_hashes(target)
            if actual != dict(asset.files):
                self._asset_status[target] = (
                    "changed",
                    "Source asset files differ from the saved hashes.",
                )
            else:
                self._asset_status[target] = ("loaded", "")


def _read_project_bytes(path: Path) -> bytes:
    if path.is_symlink():
        raise ProjectError("Project file must not be a symbolic link.")
    try:
        info = path.stat()
    except OSError as exc:
        raise ProjectError(f"Cannot open project {path}: {exc}") from exc
    if not path.is_file():
        raise ProjectError(f"Project path is not a file: {path}")
    if info.st_size > MAX_PROJECT_BYTES:
        raise ProjectError(
            f"Project file is too large (limit {MAX_PROJECT_BYTES} bytes)."
        )
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ProjectError(f"Cannot read project {path}: {exc}") from exc


def _require_object(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ProjectError(f"{label} must be an object.")
    return value


__all__ = [
    "EDIT_ACTIVE",
    "EDIT_INVALID",
    "EDIT_MISSING_ASSET",
    "EDIT_ORPHANED",
    "EDIT_STALE",
    "MAX_PROJECT_BYTES",
    "PROJECT_FORMAT_VERSION",
    "PROJECT_PROFILE_RECORD",
    "PROJECT_SUFFIX",
    "ProjectAsset",
    "ProjectEdit",
    "ProjectError",
    "ProjectPreset",
    "WorkbenchProject",
    "edit_key",
    "field_edit_key",
]
