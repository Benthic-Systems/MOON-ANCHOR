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
import re
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable

API_VERSION = 1

_IDENTIFIER_RE = re.compile(r"[a-z][a-z0-9_.-]{0,63}")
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


def validate_asset_path(path: object) -> str:
    """Validate a relative, portable virtual asset path.

    Paths use forward slashes, have no empty/``.``/``..`` segments, and avoid
    characters and device names that are unsafe on Windows.
    """
    if not isinstance(path, str) or not path or len(path) > 1024:
        raise ContractError("asset path must be a non-empty string up to 1024 characters")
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
        if part.split(".", 1)[0].upper() in _RESERVED_WINDOWS_NAMES:
            raise ContractError(f"asset path uses a reserved Windows name: {path!r}")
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
            copied = json.loads(json.dumps(dict(self.params), allow_nan=False))
        except (TypeError, ValueError) as exc:
            raise ContractError(f"operation params must be JSON-compatible: {exc}") from exc
        object.__setattr__(self, "params", MappingProxyType(copied))

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.op,
            "target": self.target,
            "params": json.loads(json.dumps(dict(self.params))),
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
class GameProfile(Protocol):
    """Configured game installation adapter."""

    profile_id: str
    api_version: int

    def asset_source(self) -> AssetSource:
        ...
