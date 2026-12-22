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
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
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
MAX_PROJECT_HISTORY = 100

RECOVERY_SUFFIX = ".recovery"
RECOVERY_FORMAT_VERSION = "1.0.0"
MAX_RECOVERY_BYTES = MAX_PROJECT_BYTES + 64 * 1024

RECOVERY_AVAILABLE = "available"
RECOVERY_OBSOLETE = "obsolete"
RECOVERY_CORRUPT = "corrupt"
RECOVERY_UNSUPPORTED = "unsupported"

ASSET_LOADED = "loaded"
ASSET_CHANGED = "changed"
ASSET_MISSING = "missing"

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


@dataclass(frozen=True)
class RelinkPreview:
    """What replacing one asset source would change, before it is accepted."""

    target: str
    source_type: str
    source_path: str
    expected_files: Mapping[str, str]
    actual_files: Mapping[str, str]
    loadable: bool
    error: str = ""

    @property
    def exact_match(self) -> bool:
        return (
            self.loadable
            and dict(self.expected_files) == dict(self.actual_files)
        )

    @property
    def changed_files(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                name
                for name, digest in self.actual_files.items()
                if self.expected_files.get(name) != digest
            )
        )

    @property
    def missing_files(self) -> tuple[str, ...]:
        return tuple(
            sorted(set(self.expected_files) - set(self.actual_files))
        )

    @property
    def extra_files(self) -> tuple[str, ...]:
        return tuple(
            sorted(set(self.actual_files) - set(self.expected_files))
        )

    def summary(self) -> str:
        if not self.loadable:
            return f"Cannot relink {self.target}: {self.error}"
        if self.exact_match:
            return f"{self.target}: content matches the saved hashes."
        changed = ", ".join(self.changed_files) or "none"
        missing = ", ".join(self.missing_files) or "none"
        extra = ", ".join(self.extra_files) or "none"
        return (
            f"{self.target}: content differs (changed: {changed}; "
            f"missing: {missing}; extra: {extra})."
        )


@dataclass(frozen=True)
class EditReview:
    """The information needed to review one saved edit against its source."""

    key: str
    status: str
    asset: str
    display_path: str
    saved_original: Any
    current_source: Any
    proposed_value: Any
    can_reapply: bool
    detail: str = ""


@dataclass(frozen=True)
class HealthIssue:
    """One actionable entry in a project health summary."""

    category: str
    code: str
    message: str
    action: str
    severity: str = "blocker"
    asset: str = ""
    edit_key: str = ""


@dataclass(frozen=True)
class ProjectHealth:
    """Grouped project issues that block or warn about export."""

    assets: tuple[HealthIssue, ...] = ()
    edits: tuple[HealthIssue, ...] = ()
    conflicts: tuple[HealthIssue, ...] = ()
    export: tuple[HealthIssue, ...] = ()

    @property
    def issues(self) -> tuple[HealthIssue, ...]:
        return self.assets + self.edits + self.conflicts + self.export

    @property
    def blockers(self) -> tuple[HealthIssue, ...]:
        return tuple(
            issue
            for issue in self.issues
            if issue.severity == "blocker"
        )

    @property
    def ok(self) -> bool:
        return not self.issues

    @property
    def can_export(self) -> bool:
        return not (self.edits or self.conflicts or self.export)

    def summary(self) -> str:
        missing = sum(
            1 for issue in self.assets if issue.code == "asset-missing"
        )
        changed = sum(
            1 for issue in self.assets if issue.code == "asset-changed"
        )
        return (
            f"{missing} missing asset(s), {changed} changed asset(s), "
            f"{len(self.edits)} unresolved edit(s), "
            f"{len(self.conflicts)} conflict(s), "
            f"{len(self.export)} export blocker(s)"
        )


@dataclass(frozen=True)
class RecoveryInfo:
    """A recovery snapshot discovered beside a saved project."""

    path: Path
    status: str
    detail: str
    saved_at: str = ""
    document: Mapping[str, Any] | None = None
    fingerprint: str = ""

    @property
    def available(self) -> bool:
        return self.status == RECOVERY_AVAILABLE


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


def _atomic_write(
    path: Path, data: bytes, *, suffix: str = ".moonproject"
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=".tmp-", suffix=suffix, dir=path.parent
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


def _document_digest(document: object) -> str:
    payload = json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return _sha256(payload)


def _file_digest(path: Path) -> str | None:
    try:
        return _sha256(path.read_bytes())
    except OSError:
        return None

@contextmanager
def _recovery_lock(path: Path):
    """Serialize recovery mutations with an OS-backed advisory lock."""
    if os.name == "nt":
        import msvcrt
    else:
        import fcntl
    lock_path = path.with_name(path.name + ".lock")
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as exc:
        raise ProjectError(
            f"Cannot open the recovery lock: {exc}"
        ) from exc
    locked = False
    try:
        if os.name == "nt":
            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b"\0")
            os.lseek(descriptor, 0, os.SEEK_SET)
            try:
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                locked = True
            except OSError as exc:
                raise ProjectError(
                    "Another session is updating the recovery snapshot; "
                    "try again."
                ) from exc
        else:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except OSError as exc:
                raise ProjectError(
                    "Another session is updating the recovery snapshot; "
                    "try again."
                ) from exc
        yield
    finally:
        if locked:
            try:
                if os.name == "nt":
                    os.lseek(descriptor, 0, os.SEEK_SET)
                    msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(descriptor)



def _utc_now() -> str:
    stamp = datetime.now(UTC).replace(microsecond=0)
    return stamp.isoformat().replace("+00:00", "Z")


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
        self._repak = repak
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
        self._recovery: RecoveryInfo | None = None
        self._recovery_fingerprint: str | None = None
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
        self._asset_status[asset.target] = (ASSET_LOADED, "")
        self._rebind_all()
        self._push_history()
        return asset

    def add_asset_file(
        self,
        path: str | os.PathLike[str],
        *,
        target: str | None = None,
        accept_changed: bool = False,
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
        if canonical in self._assets:
            return self.relink_asset_file(
                canonical,
                file_path,
                accept_changed=accept_changed,
            )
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
        accept_changed: bool = False,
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
        if canonical in self._assets:
            return self.relink_asset_bundle(
                canonical,
                bundle,
                cache_root=cache_path,
                cache_asset_path=cache_key,
                accept_changed=accept_changed,
            )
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
        self._push_history()

    # -- relinking --------------------------------------------------------

    def _require_asset(self, target: str) -> ProjectAsset:
        canonical = self._canonical_target(str(target))
        try:
            return self._assets[canonical]
        except KeyError as exc:
            raise ProjectError(
                f"Unknown project asset: {target!r}"
            ) from exc

    def _probe_source(
        self,
        asset: ProjectAsset,
        *,
        file_path: Path | None = None,
        bundle: AssetBundle | None = None,
        cache_root: Path | None = None,
        cache_asset_path: str | None = None,
    ) -> tuple[dict[str, str], str]:
        """Read a candidate source in a throwaway session.

        Nothing in the project session is touched, so a rejected candidate
        can never overwrite the loaded asset.
        """
        probe = ModCreatorSession(env=self._session.env)
        if file_path is not None:
            probe.load_asset_file(file_path, target=asset.target)
        else:
            assert bundle is not None and cache_root is not None
            cached = AssetCache(cache_root).read_asset(
                cache_asset_path or asset.target
            )
            if dict(cached.files) != dict(bundle.files):
                raise ProjectError(
                    "Cache entry does not match the selected asset."
                )
            probe.load_asset_bundle(asset.target, bundle)
        info = probe.assets()[0]
        if info.kind != asset.kind:
            raise ProjectError(
                f"Candidate asset kind {info.kind!r} does not match the "
                f"project asset kind {asset.kind!r}."
            )
        if info.codec_id != asset.codec_id:
            raise ProjectError(
                f"Candidate codec {info.codec_id!r} does not match the "
                f"project codec {asset.codec_id!r}."
            )
        return probe.asset_file_hashes(asset.target), info.display_name

    def preview_relink_file(
        self,
        target: str,
        path: str | os.PathLike[str],
    ) -> RelinkPreview:
        """Compare a local file with the saved asset without changing it."""
        asset = self._require_asset(target)
        try:
            raw_path = os.fspath(path)
        except (TypeError, ValueError):
            raw_path = ""
        if not isinstance(raw_path, str) or not raw_path.strip():
            return RelinkPreview(
                target=asset.target,
                source_type="file",
                source_path="",
                expected_files=dict(asset.files),
                actual_files={},
                loadable=False,
                error="Choose a local asset file.",
            )
        file_path = Path(raw_path.strip())
        source_path = str(Path(os.path.abspath(file_path)))
        try:
            actual, _display = self._probe_source(
                asset, file_path=file_path
            )
        except (
            CreatorError,
            ProjectError,
            ContractError,
            OSError,
            ValueError,
        ) as exc:
            return RelinkPreview(
                target=asset.target,
                source_type="file",
                source_path=source_path,
                expected_files=dict(asset.files),
                actual_files={},
                loadable=False,
                error=str(exc),
            )
        return RelinkPreview(
            target=asset.target,
            source_type="file",
            source_path=source_path,
            expected_files=dict(asset.files),
            actual_files=actual,
            loadable=True,
        )

    def preview_relink_bundle(
        self,
        target: str,
        bundle: AssetBundle,
        *,
        cache_root: str | os.PathLike[str],
        cache_asset_path: str | None = None,
    ) -> RelinkPreview:
        """Compare a cache bundle with the saved asset without changing it."""
        asset = self._require_asset(target)
        try:
            root = Path(os.fspath(cache_root))
        except (TypeError, ValueError):
            root = Path()
        source_path = str(Path(os.path.abspath(root)))
        cache_key = cache_asset_path or asset.target
        try:
            if not isinstance(bundle, AssetBundle):
                raise ProjectError("Asset bundle must be an AssetBundle.")
            actual, _display = self._probe_source(
                asset,
                bundle=bundle,
                cache_root=root,
                cache_asset_path=cache_key,
            )
        except (
            CreatorError,
            ProjectError,
            ContractError,
            OSError,
            ValueError,
        ) as exc:
            return RelinkPreview(
                target=asset.target,
                source_type="cache",
                source_path=source_path,
                expected_files=dict(asset.files),
                actual_files={},
                loadable=False,
                error=str(exc),
            )
        return RelinkPreview(
            target=asset.target,
            source_type="cache",
            source_path=source_path,
            expected_files=dict(asset.files),
            actual_files=actual,
            loadable=True,
        )

    def _finish_relink(
        self,
        asset: ProjectAsset,
        info: Any,
        *,
        source_type: str,
        source_path: str,
        cache_asset_path: str | None,
    ) -> ProjectAsset:
        actual = self._session.asset_file_hashes(info.target)
        updated = replace(
            asset,
            kind=info.kind,
            codec_id=info.codec_id,
            display_name=info.display_name,
            source_type=source_type,
            source_path=source_path,
            cache_asset_path=cache_asset_path,
            files=actual,
        )
        self._assets[asset.target] = updated
        self._asset_status[asset.target] = (ASSET_LOADED, "")
        self._rebind_all()
        self._push_history()
        return updated

    def relink_asset_file(
        self,
        target: str,
        path: str | os.PathLike[str],
        *,
        accept_changed: bool = False,
    ) -> ProjectAsset:
        """Relink one asset to a local file after verifying its hashes.

        Content that differs from the saved SHA-256 pins is never accepted
        unless ``accept_changed`` is true. Existing edits are preserved and
        become ``stale`` when they were saved against different bytes.
        """
        asset = self._require_asset(target)
        preview = self.preview_relink_file(target, path)
        if not preview.loadable:
            raise ProjectError(preview.error or "Cannot load the asset file.")
        if not preview.exact_match and not accept_changed:
            raise ProjectError(
                "Replacement content differs from the saved asset hashes "
                f"({preview.summary()}). Confirm the changed content "
                "explicitly before relinking."
            )
        try:
            info = self._session.replace_asset_file(
                asset.target, preview.source_path
            )
        except (
            CreatorError,
            ContractError,
            OSError,
            ValueError,
        ) as exc:
            raise ProjectError(f"Cannot relink asset: {exc}") from exc
        return self._finish_relink(
            asset,
            info,
            source_type="file",
            source_path=preview.source_path,
            cache_asset_path=None,
        )

    def relink_asset_bundle(
        self,
        target: str,
        bundle: AssetBundle,
        *,
        cache_root: str | os.PathLike[str],
        cache_asset_path: str | None = None,
        accept_changed: bool = False,
    ) -> ProjectAsset:
        """Relink one asset to a cache bundle after verifying its hashes."""
        asset = self._require_asset(target)
        preview = self.preview_relink_bundle(
            target,
            bundle,
            cache_root=cache_root,
            cache_asset_path=cache_asset_path,
        )
        if not preview.loadable:
            raise ProjectError(preview.error or "Cannot load the asset bundle.")
        if not preview.exact_match and not accept_changed:
            raise ProjectError(
                "Replacement content differs from the saved asset hashes "
                f"({preview.summary()}). Confirm the changed content "
                "explicitly before relinking."
            )
        try:
            info = self._session.replace_asset_bundle(asset.target, bundle)
        except (
            CreatorError,
            ContractError,
            OSError,
            ValueError,
        ) as exc:
            raise ProjectError(f"Cannot relink asset: {exc}") from exc
        return self._finish_relink(
            asset,
            info,
            source_type="cache",
            source_path=preview.source_path,
            cache_asset_path=cache_asset_path or asset.target,
        )

    # -- edits ------------------------------------------------------------

    def _find_field(self, edit: ProjectEdit) -> CreatorField | None:
        if edit.asset not in self._loaded_targets():
            return None
        wanted = edit.key
        try:
            fields = self._session.fields(edit.asset)
        except CreatorError:
            return None
        for field in fields:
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

    # -- stale edit review ------------------------------------------------

    def _require_edit(self, key: str) -> ProjectEdit:
        try:
            return self._edits[key]
        except KeyError as exc:
            raise ProjectError(f"Unknown project edit: {key!r}") from exc

    def review_edit(self, key: str) -> EditReview:
        """Return the saved, current, and proposed values for one edit."""
        edit = self._require_edit(key)
        field = self._find_field(edit)
        state, _detail = self._asset_status.get(
            edit.asset, (ASSET_MISSING, "Asset is not loaded.")
        )
        can_reapply = (
            field is not None
            and state != ASSET_MISSING
            and edit.status != EDIT_ACTIVE
        )
        detail = edit.detail
        if can_reapply and field is not None:
            try:
                self._session.operation_for(field.field_id, edit.value)
            except (CreatorError, ContractError, ValueError) as exc:
                can_reapply = False
                detail = str(exc)
        return EditReview(
            key=edit.key,
            status=edit.status,
            asset=edit.asset,
            display_path=edit.display_path,
            saved_original=edit.original,
            current_source=field.original if field is not None else None,
            proposed_value=edit.value,
            can_reapply=can_reapply,
            detail=detail,
        )

    def reviews(self) -> tuple[EditReview, ...]:
        return tuple(self.review_edit(key) for key in self._edit_order)

    def reapply_edit(self, key: str) -> ProjectEdit | None:
        """Explicitly reapply one stale edit against the current source."""
        edit = self._require_edit(key)
        field = self._find_field(edit)
        if field is None:
            raise ProjectError(
                "This edit is orphaned: its saved field no longer exists."
            )
        state, detail = self._asset_status.get(
            edit.asset, (ASSET_MISSING, "Asset is not loaded.")
        )
        if state == ASSET_MISSING:
            raise ProjectError(
                detail or "The asset for this edit is not loaded."
            )
        try:
            expected = self._session.operation_for(
                field.field_id, edit.value
            )
            updated = self._session.set_field_value(
                field.field_id, edit.value
            )
        except (CreatorError, ContractError, ValueError) as exc:
            raise ProjectError(f"Cannot reapply edit: {exc}") from exc
        provenance = dict(edit.provenance)
        provenance["asset_digest"] = _asset_digest(
            self._session.asset_file_hashes(edit.asset)
        )
        if not updated.edited:
            self._drop_edit(key)
            self._push_history()
            return None
        reapplied = replace(
            edit,
            display_path=field.display_path,
            type_label=field.type_label,
            control=field.control,
            original=field.original,
            value=updated.value,
            params=expected["params"],
            provenance=provenance,
            status=EDIT_ACTIVE,
            detail="",
        )
        self._edits[key] = reapplied
        self._push_history()
        return reapplied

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

    def health(self) -> ProjectHealth:
        """Summarize asset, edit, conflict, and export problems."""
        assets: list[HealthIssue] = []
        for asset in self.assets():
            state, detail = self.asset_status(asset.target)
            if state not in (ASSET_MISSING, ASSET_CHANGED):
                continue
            has_active = any(
                edit.status == EDIT_ACTIVE and edit.asset == asset.target
                for edit in self._edits.values()
            )
            message = f"{asset.target}: {state}"
            if detail:
                message += f" ({detail})"
            assets.append(
                HealthIssue(
                    category="asset",
                    code=f"asset-{state}",
                    message=message,
                    action="relink",
                    severity="blocker" if has_active else "warning",
                    asset=asset.target,
                )
            )
        edits: list[HealthIssue] = []
        for edit in self.edits():
            if edit.status == EDIT_ACTIVE:
                continue
            message = f"{edit.status}: {edit.asset} {edit.display_path}"
            if edit.detail:
                message += f" ({edit.detail})"
            edits.append(
                HealthIssue(
                    category="edit",
                    code=f"edit-{edit.status}",
                    message=message,
                    action="review",
                    asset=edit.asset,
                    edit_key=edit.key,
                )
            )
        try:
            conflict_messages = self.conflicts()
        except (CreatorError, ContractError, KeyError, ValueError) as exc:
            conflict_messages = (f"Cannot check conflicts: {exc}",)
        conflicts = tuple(
            HealthIssue(
                category="conflict",
                code="operation-conflict",
                message=message,
                action="resolve",
            )
            for message in conflict_messages
        )
        export: list[HealthIssue] = []
        if not self._session.modified_count:
            export.append(
                HealthIssue(
                    category="export",
                    code="no-edits",
                    message="Add at least one edit before exporting.",
                    action="edit",
                )
            )
        for edit in self._edits.values():
            if edit.status != EDIT_ACTIVE:
                continue
            state, _detail = self._asset_status.get(
                edit.asset, (ASSET_MISSING, "Asset is not loaded.")
            )
            if state == ASSET_LOADED:
                continue
            export.append(
                HealthIssue(
                    category="export",
                    code="active-edit-asset",
                    message=(
                        f"Asset {edit.asset} is {state}; reload it before "
                        "exporting."
                    ),
                    action="relink",
                    asset=edit.asset,
                    edit_key=edit.key,
                )
            )
        return ProjectHealth(
            assets=tuple(assets),
            edits=tuple(edits),
            conflicts=conflicts,
            export=tuple(export),
        )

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
            "assets": [
                copy.deepcopy(self._assets[target])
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
        if len(self._history) > MAX_PROJECT_HISTORY:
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
        self._sync_assets(
            tuple(snapshot.get("assets", ()))  # type: ignore[arg-type]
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
        self._discard_recovery_after_save()
        return destination

    # -- crash recovery ---------------------------------------------------

    @staticmethod
    def _recovery_path_for(path: Path | None) -> Path | None:
        if path is None:
            return None
        return path.with_name(path.name + RECOVERY_SUFFIX)

    def recovery_path(self) -> Path | None:
        return self._recovery_path_for(self._path)

    @property
    def recovery(self) -> RecoveryInfo | None:
        return self._recovery

    def _inspect_recovery(self) -> RecoveryInfo | None:
        return self._read_recovery_info()

    def _read_recovery_info(self) -> RecoveryInfo | None:
        path = self.recovery_path()
        if path is None or not path.exists():
            return None
        fingerprint = _file_digest(path) or ""

        def _info(*args: Any, **kwargs: Any) -> RecoveryInfo:
            return RecoveryInfo(*args, **kwargs, fingerprint=fingerprint)

        try:
            raw = _read_recovery_bytes(path)
            fingerprint = _sha256(raw)
            document = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_reject_duplicate_keys,
            )
        except ProjectError as exc:
            return _info(path, RECOVERY_CORRUPT, str(exc))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _info(
                path, RECOVERY_CORRUPT, f"Invalid recovery JSON: {exc}"
            )
        if not isinstance(document, dict):
            return _info(
                path, RECOVERY_CORRUPT, "Recovery JSON root must be an object."
            )
        try:
            _exact_keys(
                document,
                "Recovery snapshot",
                {
                    "recovery_format",
                    "project_format",
                    "saved_at",
                    "base_digest",
                    "project",
                },
            )
            recovery_format = _text(
                document.get("recovery_format"), "Recovery format"
            )
            project_format = _text(
                document.get("project_format"), "Recovery project format"
            )
            saved_at = _text(document.get("saved_at"), "Recovery saved at")
            base_digest = document.get("base_digest")
            snapshot = document.get("project")
        except ProjectError as exc:
            return _info(path, RECOVERY_CORRUPT, str(exc))
        if recovery_format != RECOVERY_FORMAT_VERSION:
            return _info(
                path,
                RECOVERY_UNSUPPORTED,
                f"Unsupported recovery format {recovery_format!r}; this "
                f"build supports {RECOVERY_FORMAT_VERSION}.",
                saved_at,
            )
        if project_format != PROJECT_FORMAT_VERSION:
            return _info(
                path,
                RECOVERY_OBSOLETE,
                f"Recovery snapshot uses project format "
                f"{project_format!r}; this build supports "
                f"{PROJECT_FORMAT_VERSION}.",
                saved_at,
            )
        if not isinstance(base_digest, str) or not _SHA256_RE.fullmatch(
            base_digest
        ):
            return _info(
                path,
                RECOVERY_CORRUPT,
                "Recovery snapshot has an invalid base digest.",
                saved_at,
            )
        if not isinstance(snapshot, dict):
            return _info(
                path,
                RECOVERY_CORRUPT,
                "Recovery snapshot has no project document.",
                saved_at,
            )
        if snapshot.get("format_version") != PROJECT_FORMAT_VERSION:
            return _info(
                path,
                RECOVERY_OBSOLETE,
                "Recovery snapshot uses an obsolete project format.",
                saved_at,
            )
        saved_digest = _document_digest(self._saved_document)
        if _document_digest(snapshot) == saved_digest:
            return _info(
                path,
                RECOVERY_OBSOLETE,
                "Recovery snapshot matches the saved project.",
                saved_at,
            )
        if base_digest != saved_digest:
            return _info(
                path,
                RECOVERY_OBSOLETE,
                "The saved project changed after this recovery snapshot "
                "was written.",
                saved_at,
            )
        return _info(
            path,
            RECOVERY_AVAILABLE,
            "Unsaved changes are available for recovery.",
            saved_at,
            snapshot,
        )

    def write_recovery(self) -> Path | None:
        """Atomically store unsaved references and edit metadata locally."""
        path = self.recovery_path()
        if path is None or not self.dirty:
            return None
        with _recovery_lock(path):
            return self._write_recovery_locked(path)

    def _write_recovery_locked(self, path: Path) -> Path:
        if path.exists():
            current = _file_digest(path)
            if (
                self._recovery_fingerprint is None
                or current != self._recovery_fingerprint
            ):
                if self._recovery is None:
                    self._recovery = self._inspect_recovery()
                raise ProjectError(
                    "A recovery snapshot already exists for this project. "
                    "Recover or dismiss it before autosave can replace it."
                )
        saved_at = _utc_now()
        document = {
            "recovery_format": RECOVERY_FORMAT_VERSION,
            "project_format": PROJECT_FORMAT_VERSION,
            "saved_at": saved_at,
            "base_digest": _document_digest(self._saved_document),
            "project": self.to_dict(),
        }
        encoded = (
            json.dumps(document, indent=2, ensure_ascii=False) + "\n"
        ).encode("utf-8")
        if len(encoded) > MAX_RECOVERY_BYTES:
            raise ProjectError(
                "Recovery snapshot is too large (limit "
                f"{MAX_RECOVERY_BYTES} bytes)."
            )
        _atomic_write(path, encoded, suffix=RECOVERY_SUFFIX)
        # Fingerprint the bytes we wrote, never a re-read of the path: a
        # concurrent writer may have replaced the file in between.
        fingerprint = _sha256(encoded)
        self._recovery = RecoveryInfo(
            path,
            RECOVERY_AVAILABLE,
            "Unsaved changes are available for recovery.",
            saved_at,
            fingerprint=fingerprint,
        )
        self._recovery_fingerprint = fingerprint or None
        return path

    def discard_recovery_if_clean(self) -> bool:
        """Remove an owned snapshot after undo/redo returns to saved state."""
        if self.dirty:
            return False
        info = self._recovery
        if info is None or info.status != RECOVERY_AVAILABLE:
            return False
        return self.discard_owned_recovery()

    def discard_owned_recovery(self) -> bool:
        """Remove this session's snapshot, never another writer's file."""
        fingerprint = self._recovery_fingerprint
        path = (
            self._recovery.path
            if self._recovery is not None
            else self.recovery_path()
        )
        if fingerprint is None or path is None:
            return False
        try:
            with _recovery_lock(path):
                if not path.exists():
                    return False
                if _file_digest(path) != fingerprint:
                    return False
                try:
                    path.unlink()
                except OSError as exc:
                    raise ProjectError(
                        f"Cannot remove recovery snapshot {path}: {exc}"
                    ) from exc
        except ProjectError:
            return False
        self._recovery = None
        self._recovery_fingerprint = None
        return True

    def dismiss_recovery(self) -> bool:
        """Delete the recovery snapshot without touching the saved project."""
        info = self._recovery
        path = info.path if info is not None else self.recovery_path()
        if path is None:
            self._recovery = None
            self._recovery_fingerprint = None
            return False
        with _recovery_lock(path):
            if not path.exists():
                self._recovery = None
                self._recovery_fingerprint = None
                return False
            if (
                info is not None
                and info.fingerprint
                and _file_digest(path) != info.fingerprint
            ):
                raise ProjectError(
                    "The recovery snapshot changed since it was read; "
                    "reopen the project before dismissing it."
                )
            try:
                path.unlink()
            except OSError as exc:
                raise ProjectError(
                    f"Cannot remove recovery snapshot {path}: {exc}"
                ) from exc
        self._recovery = None
        self._recovery_fingerprint = None
        return True

    def recover(self) -> WorkbenchProject:
        """Load the recovery snapshot as unsaved project changes."""
        info = self._recovery
        if info is None or not info.available or info.document is None:
            raise ProjectError("No recovery snapshot is available.")
        if self._path is None:
            raise ProjectError(
                "Recovery needs the project's saved file location."
            )
        try:
            project = type(self)._from_document(
                info.document,
                path=self._path,
                repak_path=self._session.repak_path,
                env=self._session.env,
                repak=self._repak,
            )
        except ProjectError as exc:
            self._recovery = replace(
                info,
                status=RECOVERY_CORRUPT,
                detail=f"Cannot read recovery snapshot: {exc}",
            )
            raise
        project._saved_document = copy.deepcopy(self._saved_document)
        project._recovery = info
        project._recovery_fingerprint = info.fingerprint or None
        return project

    def _discard_recovery_after_save(self) -> None:
        # The project was written successfully; recovery cleanup is best
        # effort and must not turn Save into a failure.
        try:
            self.discard_owned_recovery()
        except ProjectError:
            pass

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
        document = _parse_project_document(
            _read_project_bytes(project_path)
        )
        project = cls._from_document(
            document,
            path=project_path,
            repak_path=repak_path,
            env=env,
            repak=repak,
        )
        project._recovery = project._inspect_recovery()
        return project

    @classmethod
    def _from_document(
        cls,
        document: Mapping[str, Any],
        *,
        path: Path,
        repak_path: str | os.PathLike[str] | None = None,
        env: Mapping[str, str] | None = None,
        repak: RepakCli | None = None,
    ) -> WorkbenchProject:
        document = _validate_project_document(document)
        project = cls(
            profile=_text(document.get("profile"), "Project profile"),
            repak_path=repak_path,
            env=env,
            repak=repak,
            path=path,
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

    def _load_asset_reference(self, asset: ProjectAsset) -> None:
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
            self._asset_status[asset.target] = (ASSET_MISSING, str(exc))
            return
        actual = self._session.asset_file_hashes(asset.target)
        if actual != dict(asset.files):
            self._asset_status[asset.target] = (
                ASSET_CHANGED,
                "Source asset files differ from the saved hashes.",
            )
        else:
            self._asset_status[asset.target] = (ASSET_LOADED, "")

    def _load_assets(self) -> None:
        for target in self._asset_order:
            self._load_asset_reference(self._assets[target])

    def _sync_assets(self, assets: tuple[ProjectAsset, ...]) -> None:
        """Make the creator session match one history asset set."""
        wanted = {asset.target: asset for asset in assets}
        for info in list(self._session.assets()):
            current = self._assets.get(info.target)
            target = wanted.get(info.target)
            if target is None or current is None or current != target:
                self._session.remove_asset(info.target)
        self._assets = {asset.target: asset for asset in assets}
        self._asset_order = [asset.target for asset in assets]
        self._asset_status = {}
        loaded = {info.target for info in self._session.assets()}
        for asset in assets:
            if asset.target in loaded:
                actual = self._session.asset_file_hashes(asset.target)
                if actual != dict(asset.files):
                    self._asset_status[asset.target] = (
                        ASSET_CHANGED,
                        "Source asset files differ from the saved hashes.",
                    )
                else:
                    self._asset_status[asset.target] = (ASSET_LOADED, "")
            else:
                self._load_asset_reference(asset)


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


def _read_recovery_bytes(path: Path) -> bytes:
    if path.is_symlink():
        raise ProjectError(
            "Recovery snapshot must not be a symbolic link."
        )
    try:
        info = path.stat()
    except OSError as exc:
        raise ProjectError(
            f"Cannot open recovery snapshot {path}: {exc}"
        ) from exc
    if not path.is_file():
        raise ProjectError(
            f"Recovery snapshot path is not a file: {path}"
        )
    if info.st_size > MAX_RECOVERY_BYTES:
        raise ProjectError(
            "Recovery snapshot is too large (limit "
            f"{MAX_RECOVERY_BYTES} bytes)."
        )
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ProjectError(
            f"Cannot read recovery snapshot {path}: {exc}"
        ) from exc


def _parse_project_document(raw: bytes) -> dict[str, Any]:
    try:
        document = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
        )
    except ProjectError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProjectError(f"Invalid project JSON: {exc}") from exc
    return _validate_project_document(document)


def _validate_project_document(document: object) -> dict[str, Any]:
    if not isinstance(document, dict):
        raise ProjectError("Project JSON root must be an object.")
    version = document.get("format_version")
    if not isinstance(version, str) or _version_tuple(version) is None:
        raise ProjectError("Project is missing a valid 'format_version'.")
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
    return document


def _require_object(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ProjectError(f"{label} must be an object.")
    return value


__all__ = [
    "ASSET_CHANGED",
    "ASSET_LOADED",
    "ASSET_MISSING",
    "EDIT_ACTIVE",
    "EDIT_INVALID",
    "EDIT_MISSING_ASSET",
    "EDIT_ORPHANED",
    "EDIT_STALE",
    "MAX_PROJECT_BYTES",
    "MAX_PROJECT_HISTORY",
    "PROJECT_FORMAT_VERSION",
    "PROJECT_PROFILE_RECORD",
    "PROJECT_SUFFIX",
    "RECOVERY_AVAILABLE",
    "RECOVERY_CORRUPT",
    "RECOVERY_FORMAT_VERSION",
    "RECOVERY_OBSOLETE",
    "RECOVERY_SUFFIX",
    "RECOVERY_UNSUPPORTED",
    "EditReview",
    "HealthIssue",
    "ProjectAsset",
    "ProjectEdit",
    "ProjectError",
    "ProjectHealth",
    "ProjectPreset",
    "RecoveryInfo",
    "RelinkPreview",
    "WorkbenchProject",
    "edit_key",
    "field_edit_key",
]
