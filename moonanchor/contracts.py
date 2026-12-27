"""Versioned contracts between the MOON ANCHOR core and game adapters.

Adapters (game profiles, asset sources, codecs, and operation handlers) expose
``api_version = API_VERSION``. The core validates that version during
registration so incompatible community plugins fail loudly instead of running
against an unexpected contract.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import sys
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable

API_VERSION = 1

_IDENTIFIER_RE = re.compile(r"[a-z][a-z0-9_.-]{0,63}")
_MOD_ID_RE = re.compile(r"[a-z][a-z0-9-]{0,63}\Z")
_RESERVED_WINDOWS_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
)
_FORBIDDEN_PATH_CHARS = frozenset('<>:"|?*\\')


class ContractError(ValueError):
    """Raised when an adapter or value violates a framework contract."""


def validate_identifier(value: object, kind: str) -> str:
    """Validate a lowercase adapter/operation identifier."""
    if not isinstance(value, str) or not _IDENTIFIER_RE.fullmatch(value):
        raise ContractError(f"invalid {kind} identifier: {value!r}")
    return value


def validate_mod_id(value: object) -> str:
    """Validate a lowercase portable mod identifier."""
    if not isinstance(value, str) or not _MOD_ID_RE.fullmatch(value):
        raise ContractError(f"invalid mod id: {value!r}")
    if value.upper() in _RESERVED_WINDOWS_NAMES:
        raise ContractError(
            f"invalid mod id: {value!r} uses a reserved Windows name"
        )
    return value


def validate_asset_path(path: object, *, allow_reserved: bool = False) -> str:
    """Validate a relative, portable virtual asset path.

    Paths use forward slashes, have no empty/``.``/``..`` segments, and avoid
    characters and device names that are unsafe on Windows.
    """
    if not isinstance(path, str) or not path or len(path) > 1024:
        raise ContractError("asset path must be a non-empty string up to 1024 characters")
    try:
        path.encode("utf-8")
    except UnicodeError as exc:
        raise ContractError("asset path must be valid UTF-8 text") from exc
    if any(ord(char) < 32 or ord(char) == 127 for char in path):
        raise ContractError("asset path contains control characters")
    if any(char in _FORBIDDEN_PATH_CHARS for char in path):
        raise ContractError(f"asset path contains forbidden characters: {path!r}")
    if path.startswith("/") or path.endswith("/"):
        raise ContractError(f"asset path must be relative: {path!r}")
    for part in path.split("/"):
        if part in ("", ".", ".."):
            raise ContractError(f"asset path contains an unsafe segment: {path!r}")
        if part.endswith((" ", ".")):
            raise ContractError(f"asset path segment has a trailing space or dot: {path!r}")
        if (
            not allow_reserved
            and part.split(".", 1)[0].upper() in _RESERVED_WINDOWS_NAMES
        ):
            raise ContractError(f"asset path uses a reserved Windows name: {path!r}")
    return path


def is_platform_root_system_link(path: Path) -> bool:
    """Return whether path is an OS-owned root symlink (macOS /etc, /tmp, /var)."""
    if sys.platform != "darwin":
        return False
    try:
        candidate = Path(path)
        return (
            candidate.parent == Path(candidate.anchor)
            and candidate.name in {"etc", "tmp", "var"}
        )
    except (OSError, ValueError):
        return False


def strip_extended_path_prefix(path: Path) -> Path:
    """Normalize Windows drive and UNC extended-length paths for checks."""
    text = str(path)
    if text[:8].upper() == "\\\\?\\UNC\\":
        return Path("\\\\" + text[8:])
    if (
        text[:4] == "\\\\?\\"
        and len(text) >= 7
        and text[4].isascii()
        and text[4].isalpha()
        and text[5] == ":"
        and text[6] in ("\\", "/")
    ):
        return Path(text[4:])
    return path


@dataclass(frozen=True)
class AssetInfo:
    """Catalog metadata for one logical asset."""

    path: str
    size: int = 0
    stored_size: int | None = None
    compression: str | None = None
    encrypted: bool = False

    def __post_init__(self) -> None:
        validate_asset_path(self.path)
        if isinstance(self.size, bool) or not isinstance(self.size, int) or self.size < 0:
            raise ContractError("asset size must be a nonnegative integer")
        if self.stored_size is not None and (
            isinstance(self.stored_size, bool)
            or not isinstance(self.stored_size, int)
            or self.stored_size < 0
        ):
            raise ContractError("stored asset size must be a nonnegative integer or None")
        if self.compression is not None and not isinstance(self.compression, str):
            raise ContractError("compression must be a string or None")
        if not isinstance(self.encrypted, bool):
            raise ContractError("encrypted must be a boolean")


@dataclass(frozen=True)
class AssetBundle:
    """One logical asset represented by relative file paths and their bytes.

    A DataTable is a bundle of ``.uasset`` and ``.uexp`` files; a localization
    table or raw asset can be a one-file bundle.
    """

    files: Mapping[str, bytes] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.files, Mapping) or not self.files:
            raise ContractError("asset bundle must contain at least one file")
        copies: dict[str, bytes] = {}
        for path, data in self.files.items():
            validate_asset_path(path)
            if not isinstance(data, (bytes, bytearray, memoryview)):
                raise ContractError(f"asset bundle file {path!r} must contain bytes")
            copies[path] = bytes(data)
        object.__setattr__(self, "files", MappingProxyType(copies))

    @property
    def paths(self) -> tuple[str, ...]:
        return tuple(sorted(self.files))

    @property
    def digest(self) -> str:
        """Deterministic content digest independent of insertion order."""
        hasher = hashlib.sha256()
        for path in self.paths:
            encoded = path.encode("utf-8")
            data = self.files[path]
            hasher.update(len(encoded).to_bytes(4, "big"))
            hasher.update(encoded)
            hasher.update(len(data).to_bytes(8, "big"))
            hasher.update(data)
        return hasher.hexdigest()

    def read(self, path: str) -> bytes:
        validate_asset_path(path)
        try:
            return self.files[path]
        except KeyError as exc:
            raise ContractError(f"asset bundle has no file {path!r}") from exc

    def with_file(self, path: str, data: bytes) -> "AssetBundle":
        validate_asset_path(path)
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise ContractError(f"asset bundle file {path!r} must contain bytes")
        updated = dict(self.files)
        updated[path] = bytes(data)
        return AssetBundle(updated)


def _to_plain_json(value: Any, seen: set[int]) -> Any:
    """Copy a JSON-like value while rejecting non-string mapping keys."""
    if isinstance(value, Mapping):
        identifier = id(value)
        if identifier in seen:
            raise ContractError("operation params must not contain circular references")
        seen.add(identifier)
        try:
            copied: dict[str, Any] = {}
            for key, item in value.items():
                if not isinstance(key, str):
                    raise ContractError(
                        f"operation param keys must be strings at every nesting level: {key!r}"
                    )
                copied[key] = _to_plain_json(item, seen)
            return copied
        finally:
            seen.remove(identifier)
    if isinstance(value, (list, tuple)):
        identifier = id(value)
        if identifier in seen:
            raise ContractError("operation params must not contain circular references")
        seen.add(identifier)
        try:
            return [_to_plain_json(item, seen) for item in value]
        finally:
            seen.remove(identifier)
    return value


def _freeze_json(value: Any) -> Any:
    """Recursively freeze plain JSON data with read-only mappings and tuples."""
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze_json(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze_json(item) for item in value)
    return value


def _thaw_json(value: Any) -> Any:
    """Return mutable plain JSON data with mappings and lists."""
    if isinstance(value, Mapping):
        return {key: _thaw_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw_json(item) for item in value]
    return value


@dataclass(frozen=True)
class ModOperation:
    """A declarative edit to one asset, interpreted by an operation handler."""

    op: str
    target: str
    params: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        validate_identifier(self.op, "operation")
        validate_asset_path(self.target)
        if not isinstance(self.params, Mapping):
            raise ContractError("operation params must be a mapping")
        if any(not isinstance(key, str) or not key for key in self.params):
            raise ContractError("operation param keys must be non-empty strings")
        try:
            plain = _to_plain_json(self.params, set())
            copied = json.loads(json.dumps(plain, allow_nan=False))
        except ContractError:
            raise
        except (TypeError, ValueError) as exc:
            raise ContractError(f"operation params must be JSON-compatible: {exc}") from exc
        object.__setattr__(self, "params", _freeze_json(copied))

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.op,
            "target": self.target,
            "params": _thaw_json(self.params),
        }


@runtime_checkable
class AssetSource(Protocol):
    """Read-only source of vanilla assets."""

    def list_assets(self) -> Iterable[AssetInfo]:
        ...

    def read_asset(self, path: str) -> AssetBundle:
        ...


@runtime_checkable
class Codec(Protocol):
    """Lossless decode/encode adapter for one asset family."""

    codec_id: str
    api_version: int

    def decode(self, bundle: AssetBundle) -> object:
        ...

    def encode(self, value: object, original: AssetBundle) -> AssetBundle:
        ...


@runtime_checkable
class OperationHandler(Protocol):
    """Validate and apply one declarative operation to a decoded value."""

    op: str
    api_version: int

    def validate(self, operation: ModOperation) -> None:
        ...

    def apply(self, value: object, operation: ModOperation) -> object:
        ...


@runtime_checkable
class OperationConflictHandler(Protocol):
    """Optional handler extension describing one logical edit location.

    A handler may implement ``conflict_key(operation)`` returning a stable,
    non-empty string that identifies the edited location inside the
    operation's target (for example one DataTable cell). The build pipeline
    rejects two operations with the same target and conflict key before
    applying either, even when their parameters differ. Handlers whose
    locations form a hierarchy may also implement
    ``conflict_path(operation)`` returning a non-empty tuple of hashable
    path tokens, or ``conflicts_with(operation, other_operation)`` returning
    a boolean for arbitrary pairwise overlap rules; cross-handler comparisons
    check both handlers symmetrically, same-handler hooks run in both
    directions, and pairwise hooks still run between pathful operations on
    distinct paths. Handlers without these methods remain valid
    ``OperationHandler`` adapters.
    """

    def conflict_key(self, operation: ModOperation) -> str:
        ...


@runtime_checkable
class OperationDiagnosticHandler(Protocol):
    """Optional handler extension describing one applied operation.

    A handler may implement ``describe_change(operation, before, after)``
    returning a short, human-readable, non-empty description of the resolved
    edit (for example a DataTable cell's old and new values). The pipeline
    passes the decoded value before the operation and the value returned by
    ``apply()`` as ``before`` and ``after``, and includes the description in
    build and preflight reports. Handlers without this method remain valid
    ``OperationHandler`` adapters. Invalid descriptions or exceptions raised
    by the hook are reported as build errors.
    """

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        ...


@runtime_checkable
class OperationPayloadHandler(Protocol):
    """Optional handler extension receiving verified manifest payload bytes.

    A handler may implement ``apply_with_payloads(value, operation, payloads)``
    where *payloads* is a read-only mapping of manifest-declared payload paths
    to their size- and SHA-256-verified bytes. Build and preflight call this
    method instead of ``apply()`` when it is present. Handlers without it
    remain valid ``OperationHandler`` adapters.
    """

    def apply_with_payloads(
        self,
        value: object,
        operation: ModOperation,
        payloads: Mapping[str, bytes],
    ) -> object:
        ...


@runtime_checkable
class OperationAssetPackHandler(Protocol):
    """Optional handler extension producing multiple opaque asset files.

    A handler may implement ``apply_asset_pack(operation, payloads)`` where
    *payloads* is a read-only mapping of manifest-declared payload paths to
    their size- and SHA-256-verified bytes. Build and preflight call this
    method instead of reading or editing one existing target asset; the method
    returns a non-empty mapping of safe paths relative to the operation's
    target prefix to the exact file bytes to stage beneath that prefix. The
    operation target does not need to exist in the asset source, so handlers
    can add new asset packages as well as replace existing ones. Handlers
    without this method remain valid ``OperationHandler`` adapters.
    """

    def apply_asset_pack(
        self,
        operation: ModOperation,
        payloads: Mapping[str, bytes],
    ) -> Mapping[str, bytes]:
        ...


@runtime_checkable
class GameProfile(Protocol):
    """Configured game installation adapter."""

    profile_id: str
    api_version: int

    def asset_source(self) -> AssetSource:
        ...
