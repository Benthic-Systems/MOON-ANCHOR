"""Private asset catalog reader for a Record-compatible archive listing.

A catalog maps validated virtual archive paths to optional metadata. It can be
loaded from a plain ``repak list`` path listing or from a JSON snapshot that
records richer metadata (size, offsets, compression, encryption, SHA-256).
Catalog files are private/local data and are never required by the core tests.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
from types import MappingProxyType
from typing import Any

from ...contracts import AssetInfo, ContractError, validate_asset_path


class CatalogError(ValueError):
    """Raised when a catalog document cannot be parsed safely."""


_JSON_VERSION = 1
_MAX_CATALOG_BYTES = 64 * 1024 * 1024
_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}\Z")
_IDENTIFIER_RE = re.compile(r"[a-z][a-z0-9_.-]{0,63}\Z")


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise CatalogError(f"duplicate key in catalog JSON: {key!r}")
        result[key] = value
    return result


@dataclass(frozen=True)
class CatalogEntry:
    """Metadata for one archive path."""

    path: str
    size: int = 0
    stored_size: int | None = None
    compression: str | None = None
    encrypted: bool = False
    offset: int | None = None
    sha256: str | None = None
    # Listing-only catalogs omit size metadata; explicit zero-byte sizes stay
    # distinguishable so nonempty payloads are rejected.
    size_known: bool = field(default=True, repr=False)

    def __post_init__(self) -> None:
        validate_asset_path(self.path)
        if not _is_int(self.size) or self.size < 0:
            raise ContractError("catalog entry size must be a nonnegative integer")
        if not isinstance(self.size_known, bool):
            raise ContractError("catalog entry size_known must be a boolean")
        if not self.size_known and self.size != 0:
            raise ContractError("catalog entry without known size must use size 0")
        if self.stored_size is not None and (
            not _is_int(self.stored_size) or self.stored_size < 0
        ):
            raise ContractError("catalog entry stored_size must be a nonnegative integer or None")
        if self.compression is not None:
            if not isinstance(self.compression, str) or not _IDENTIFIER_RE.fullmatch(self.compression.lower()):
                raise ContractError("catalog entry compression must be a short identifier")
            object.__setattr__(self, "compression", self.compression.lower())
        if not isinstance(self.encrypted, bool):
            raise ContractError("catalog entry encrypted must be a boolean")
        if self.offset is not None and (not _is_int(self.offset) or self.offset < 0):
            raise ContractError("catalog entry offset must be a nonnegative integer or None")
        if self.sha256 is not None:
            if not isinstance(self.sha256, str) or not _SHA256_RE.fullmatch(self.sha256):
                raise ContractError("catalog entry sha256 must be a 64-character hex string")
            object.__setattr__(self, "sha256", self.sha256.lower())

    def as_asset_info(self) -> AssetInfo:
        return AssetInfo(
            path=self.path,
            size=self.size,
            stored_size=self.stored_size,
            compression=self.compression,
            encrypted=self.encrypted,
        )

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "path": self.path,
            "stored_size": self.stored_size,
            "compression": self.compression,
            "encrypted": self.encrypted,
            "offset": self.offset,
            "sha256": self.sha256,
        }
        if self.size_known:
            result["size"] = self.size
        return result

    @classmethod
    def from_dict(cls, value: object) -> "CatalogEntry":
        if not isinstance(value, dict):
            raise CatalogError("catalog entry must be an object")
        allowed = {
            "path",
            "size",
            "stored_size",
            "compression",
            "encrypted",
            "offset",
            "sha256",
        }
        unknown = sorted(set(value) - allowed)
        if unknown:
            raise CatalogError(f"unknown catalog entry field(s): {', '.join(unknown)}")
        if "path" not in value:
            raise CatalogError("catalog entry is missing 'path'")
        try:
            size_known = "size" in value
            return cls(
                path=value["path"],
                size=value["size"] if size_known else 0,
                stored_size=value.get("stored_size"),
                compression=value.get("compression"),
                encrypted=value.get("encrypted", False),
                offset=value.get("offset"),
                sha256=value.get("sha256"),
                size_known=size_known,
            )
        except ContractError as exc:
            raise CatalogError(f"invalid catalog entry: {exc}") from exc


class AssetCatalog:
    """Immutable sorted mapping of archive paths to :class:`CatalogEntry`."""

    def __init__(self, entries: Iterable[CatalogEntry] = ()) -> None:
        by_path: dict[str, CatalogEntry] = {}
        for entry in entries:
            if not isinstance(entry, CatalogEntry):
                raise CatalogError("catalog entries must be CatalogEntry values")
            if entry.path in by_path:
                raise CatalogError(f"duplicate catalog path: {entry.path!r}")
            by_path[entry.path] = entry
        self._entries = MappingProxyType(dict(sorted(by_path.items())))

    def __len__(self) -> int:
        return len(self._entries)

    def __contains__(self, path: object) -> bool:
        return isinstance(path, str) and path in self._entries

    def __iter__(self):
        return iter(self._entries.values())

    @property
    def entries(self) -> tuple[CatalogEntry, ...]:
        return tuple(self._entries.values())

    @property
    def paths(self) -> tuple[str, ...]:
        return tuple(self._entries)

    def get(self, path: str) -> CatalogEntry:
        validate_asset_path(path)
        try:
            return self._entries[path]
        except KeyError as exc:
            raise ContractError(f"unknown asset: {path!r}") from exc

    def search(self, prefix: str = "") -> tuple[CatalogEntry, ...]:
        if not isinstance(prefix, str):
            raise CatalogError("catalog search prefix must be a string")
        if not prefix:
            return self.entries
        return tuple(entry for entry in self._entries.values() if entry.path.startswith(prefix))

    def list_assets(self) -> tuple[AssetInfo, ...]:
        return tuple(entry.as_asset_info() for entry in self._entries.values())

    def to_json(self) -> str:
        return json.dumps(
            {
                "version": _JSON_VERSION,
                "assets": [entry.to_dict() for entry in self._entries.values()],
            },
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
        ) + "\n"

    @classmethod
    def from_listing(cls, text: str) -> "AssetCatalog":
        """Parse newline-delimited paths from ``repak list`` output."""
        if not isinstance(text, str):
            raise CatalogError("catalog listing must be text")
        entries: list[CatalogEntry] = []
        seen: set[str] = set()
        for line_number, raw in enumerate(text.splitlines(), 1):
            line = raw[:-1] if raw.endswith("\r") else raw
            if not line:
                continue
            try:
                validate_asset_path(line)
            except ContractError as exc:
                raise CatalogError(f"invalid catalog listing path on line {line_number}: {exc}") from exc
            if line in seen:
                raise CatalogError(f"duplicate catalog listing path on line {line_number}: {line!r}")
            seen.add(line)
            entries.append(CatalogEntry(path=line, size_known=False))
        return cls(entries)

    @classmethod
    def from_json(cls, text: str) -> "AssetCatalog":
        if not isinstance(text, str):
            raise CatalogError("catalog JSON must be text")
        try:
            document = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
        except CatalogError:
            raise
        except json.JSONDecodeError as exc:
            raise CatalogError(f"invalid catalog JSON: {exc}") from exc
        if not isinstance(document, dict):
            raise CatalogError("catalog JSON root must be an object")
        if document.get("version") != _JSON_VERSION:
            raise CatalogError("unsupported catalog JSON version")
        raw_assets = document.get("assets")
        if not isinstance(raw_assets, list):
            raise CatalogError("catalog JSON 'assets' must be an array")
        entries: list[CatalogEntry] = []
        for raw in raw_assets:
            entry = CatalogEntry.from_dict(raw)
            entries.append(entry)
        return cls(entries)

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> "AssetCatalog":
        if not isinstance(path, (str, os.PathLike)) or not str(path):
            raise CatalogError("catalog path must be a non-empty path")
        catalog_path = Path(path)
        try:
            raw = catalog_path.read_bytes()
        except OSError as exc:
            raise CatalogError(f"cannot read catalog {catalog_path}: {exc}") from exc
        if len(raw) > _MAX_CATALOG_BYTES:
            raise CatalogError("catalog file is too large")
        encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError as exc:
            raise CatalogError(f"catalog is not valid {encoding}: {exc}") from exc
        if text.lstrip().startswith("{"):
            return cls.from_json(text)
        return cls.from_listing(text)


__all__ = ["AssetCatalog", "CatalogEntry", "CatalogError"]
