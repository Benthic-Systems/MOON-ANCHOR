"""Catalog-backed asset source that fills a local cache on demand."""
from __future__ import annotations

from collections.abc import Callable, Iterable
import hashlib
import json
import os
from pathlib import Path
import stat

from ...cache import AssetCache
from ...contracts import (
    AssetBundle,
    AssetInfo,
    AssetSource,
    ContractError,
    is_platform_root_system_link,
    validate_asset_path,
)
from .catalog import AssetCatalog, CatalogEntry, CatalogError

SCRIPT_ARCHIVE_TARGET = "Record/Content/Script.uep"
_SCRIPT_ARCHIVE_FILE = "Script.uep"
MAX_SCRIPT_ARCHIVE_BYTES = 256 * 1024 * 1024


class ScriptArchiveError(ContractError):
    """Raised when the explicit loose script archive source is unsafe or invalid."""


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _assert_no_link_components(path: Path, label: str) -> None:
    candidate = Path(os.fspath(path))
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    parts = candidate.parts
    if not parts:
        return
    current = Path(parts[0])
    for part in parts[1:]:
        if part in ("", "."):
            continue
        if part == "..":
            current = current.parent
            continue
        current = current / part
        try:
            linked = _is_link(current)
        except OSError as exc:
            raise ScriptArchiveError(
                f"cannot inspect {label} path {path}: {exc}"
            ) from exc
        if linked and not is_platform_root_system_link(current):
            raise ScriptArchiveError(f"{label} must not traverse or be a link: {path}")


def _validate_source_fingerprint(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 1024
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise ContractError(
            "source_fingerprint must be a non-empty string without control characters"
        )
    return value


class CatalogAssetSource:
    """Serve cached assets and populate the cache from an optional fetcher.

    Cache freshness is tied to the catalog entry metadata and an optional
    ``source_fingerprint`` (for example the installation's pak/exe/script
    identity). ``source_fingerprint`` may be a string or a zero-argument
    callable evaluated on every read, so an existing source notices updates to
    the installation. The catalog itself may also be a callable returning the
    current :class:`AssetCatalog`, allowing a profile to refresh its catalog
    after an update. When no source fingerprint is available, every file in
    the returned bundle must have catalog SHA-256 metadata; otherwise reads
    fail rather than risk returning a stale cached asset. The fetcher receives
    the validated archive path and must return an :class:`AssetBundle`
    containing the requested file and any
    catalogued companion files; fetched bundles are validated against catalog
    size/SHA-256 metadata before being cached.
    """

    def __init__(
        self,
        catalog: AssetCatalog | Callable[[], AssetCatalog],
        cache: AssetCache,
        *,
        fetcher: Callable[[str], AssetBundle] | None = None,
        source_fingerprint: str | Callable[[], str | None] | None = None,
    ) -> None:
        if callable(catalog):
            self._catalog: AssetCatalog | None = None
            self._catalog_provider: Callable[[], AssetCatalog] | None = catalog
        elif isinstance(catalog, AssetCatalog):
            self._catalog = catalog
            self._catalog_provider = None
        else:
            raise ContractError("catalog must be an AssetCatalog or a callable returning one")
        if not isinstance(cache, AssetCache):
            raise ContractError("cache must be an AssetCache")
        if fetcher is not None and not callable(fetcher):
            raise ContractError("fetcher must be callable or None")
        if source_fingerprint is not None and not callable(source_fingerprint):
            source_fingerprint = _validate_source_fingerprint(source_fingerprint)
        self.cache = cache
        self._fetcher = fetcher
        self._source_fingerprint = source_fingerprint

    @property
    def catalog(self) -> AssetCatalog:
        if self._catalog_provider is not None:
            catalog = self._catalog_provider()
            if not isinstance(catalog, AssetCatalog):
                raise ContractError("catalog provider must return an AssetCatalog")
            return catalog
        if self._catalog is None:
            raise ContractError("asset source has no catalog")
        return self._catalog

    @property
    def source_fingerprint(self) -> str | None:
        return self._current_source_fingerprint()

    def _current_source_fingerprint(self) -> str | None:
        value = self._source_fingerprint
        if callable(value):
            value = value()
        if value is None:
            return None
        return _validate_source_fingerprint(value)

    def list_assets(self) -> Iterable[AssetInfo]:
        return self.catalog.list_assets()

    def _expected_entries(
        self, catalog: AssetCatalog, asset_path: str
    ) -> tuple[CatalogEntry, ...]:
        paths = [asset_path]
        if asset_path.endswith(".uasset"):
            companion = asset_path[: -len(".uasset")] + ".uexp"
            if companion in catalog:
                paths.append(companion)
        return tuple(catalog.get(item) for item in paths)

    def _bundle_fingerprint(
        self, entries: Iterable[CatalogEntry], source_fingerprint: str | None
    ) -> str:
        payload = {
            "entries": [entry.to_dict() for entry in entries],
            "source": source_fingerprint,
        }
        encoded = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def _entry_fingerprint(self, entry: CatalogEntry, source_fingerprint: str | None) -> str:
        return self._bundle_fingerprint((entry,), source_fingerprint)

    def _validate_bundle(
        self,
        catalog: AssetCatalog,
        asset_path: str,
        bundle: AssetBundle,
        *,
        require_hashes: bool,
    ) -> None:
        directory, separator, basename = asset_path.rpartition("/")
        prefix = directory + "/" if separator else ""
        if basename not in bundle.files:
            raise CatalogError(
                f"asset bundle for {asset_path!r} is missing the requested file {basename!r}"
            )
        if asset_path.endswith(".uasset"):
            companion = asset_path[: -len(".uasset")] + ".uexp"
            if companion in catalog:
                companion_name = companion.rsplit("/", 1)[-1]
                if companion_name not in bundle.files:
                    raise CatalogError(
                        f"asset bundle for {asset_path!r} is missing catalogued companion "
                        f"{companion_name!r}"
                    )
        for bundle_path in bundle.paths:
            catalog_path = prefix + bundle_path
            if catalog_path not in catalog:
                raise CatalogError(
                    f"asset bundle for {asset_path!r} contains uncatalogued file {bundle_path!r}"
                )
            file_entry = catalog.get(catalog_path)
            data = bundle.files[bundle_path]
            if require_hashes and file_entry.sha256 is None:
                raise CatalogError(
                    f"catalog SHA-256 metadata is required for {catalog_path!r} "
                    "when no source_fingerprint is configured"
                )
            if file_entry.sha256 is not None:
                actual = hashlib.sha256(data).hexdigest()
                if actual != file_entry.sha256:
                    raise CatalogError(
                        f"catalog SHA-256 mismatch for {catalog_path!r}"
                    )
            if file_entry.size_known and len(data) != file_entry.size:
                raise CatalogError(
                    f"catalog size mismatch for {catalog_path!r}: "
                    f"expected {file_entry.size}, got {len(data)}"
                )

    def read_asset(self, path: str) -> AssetBundle:
        validate_asset_path(path)
        catalog = self.catalog
        # Raises ContractError for paths missing from the private catalog so
        # the cache cannot be populated with arbitrary names.
        entries = self._expected_entries(catalog, path)
        current_source_fingerprint = self._current_source_fingerprint()
        if current_source_fingerprint is None and any(
            entry.sha256 is None for entry in entries
        ):
            raise CatalogError(
                "cache freshness cannot be verified: configure source_fingerprint "
                "or provide catalog SHA-256 metadata"
            )
        fingerprint = self._bundle_fingerprint(entries, current_source_fingerprint)
        require_hashes = current_source_fingerprint is None
        cached = self.cache.read_asset_matching(path, fingerprint)
        if cached is not None:
            try:
                self._validate_bundle(
                    catalog, path, cached, require_hashes=require_hashes
                )
            except CatalogError:
                if self._fetcher is None:
                    raise
            else:
                return cached
        if self._fetcher is None:
            raise ContractError(
                f"asset is not cached at the current source revision and no fetcher "
                f"is configured: {path!r}"
            )
        bundle = self._fetcher(path)
        if not isinstance(bundle, AssetBundle):
            raise ContractError("asset fetcher must return an AssetBundle")
        self._validate_bundle(catalog, path, bundle, require_hashes=require_hashes)
        self.cache.write_asset(path, bundle, fingerprint=fingerprint)
        return bundle


class ScriptArchiveAssetSource:
    """Explicit opt-in source exposing the loose ``Script.uep`` build target.

    Wraps an existing :class:`AssetSource` and adds
    ``Record/Content/Script.uep`` as a read-only, single-file asset bundle.
    The archive is read as bounded regular-file bytes with link/junction
    rejection; the source never writes to the game installation.
    """

    def __init__(
        self,
        base: AssetSource,
        script_path: str | os.PathLike[str],
        *,
        max_bytes: int = MAX_SCRIPT_ARCHIVE_BYTES,
    ) -> None:
        if not isinstance(base, AssetSource):
            raise ScriptArchiveError("base must be an AssetSource")
        if (
            not isinstance(script_path, (str, os.PathLike))
            or not str(script_path)
            or "\x00" in os.fspath(script_path)
        ):
            raise ScriptArchiveError("script path must be a non-empty path")
        if (
            isinstance(max_bytes, bool)
            or not isinstance(max_bytes, int)
            or max_bytes < 0
        ):
            raise ScriptArchiveError("max_bytes must be a nonnegative integer")
        self.base = base
        self.script_path = Path(script_path)
        self.max_bytes = max_bytes

    def _inspect_archive(self) -> int:
        path = self.script_path
        _assert_no_link_components(path, "loose script archive")
        try:
            info = path.stat()
        except OSError as exc:
            raise ScriptArchiveError(
                f"cannot inspect loose script archive {path}: {exc}"
            ) from exc
        if not stat.S_ISREG(info.st_mode):
            raise ScriptArchiveError(
                f"loose script archive must be a regular file: {path}"
            )
        if info.st_size > self.max_bytes:
            raise ScriptArchiveError(
                f"loose script archive is too large: {path}"
            )
        return info.st_size

    def _read_archive(self) -> bytes:
        self._inspect_archive()
        path = self.script_path
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            raise ScriptArchiveError(
                f"cannot open loose script archive {path}: {exc}"
            ) from exc
        try:
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode):
                raise ScriptArchiveError(
                    f"loose script archive must be a regular file: {path}"
                )
            if opened.st_size > self.max_bytes:
                raise ScriptArchiveError(
                    f"loose script archive is too large: {path}"
                )
            with os.fdopen(descriptor, "rb", closefd=False) as handle:
                data = handle.read(self.max_bytes + 1)
        except ScriptArchiveError:
            raise
        except OSError as exc:
            raise ScriptArchiveError(
                f"cannot read loose script archive {path}: {exc}"
            ) from exc
        finally:
            try:
                os.close(descriptor)
            except OSError:
                pass
        if len(data) > self.max_bytes:
            raise ScriptArchiveError(
                f"loose script archive is too large: {path}"
            )
        return data

    def list_assets(self) -> Iterable[AssetInfo]:
        infos = tuple(self.base.list_assets())
        for info in infos:
            if info.path.casefold() == SCRIPT_ARCHIVE_TARGET.casefold():
                raise ScriptArchiveError(
                    "base asset source already lists "
                    f"{SCRIPT_ARCHIVE_TARGET!r}; cannot also expose the loose "
                    "script archive"
                )
        size = self._inspect_archive()
        return infos + (
            AssetInfo(path=SCRIPT_ARCHIVE_TARGET, size=size),
        )

    def read_asset(self, path: str) -> AssetBundle:
        validated = validate_asset_path(path)
        if validated == SCRIPT_ARCHIVE_TARGET:
            return AssetBundle({_SCRIPT_ARCHIVE_FILE: self._read_archive()})
        return self.base.read_asset(validated)


__all__ = [
    "CatalogAssetSource",
    "MAX_SCRIPT_ARCHIVE_BYTES",
    "SCRIPT_ARCHIVE_TARGET",
    "ScriptArchiveAssetSource",
    "ScriptArchiveError",
]
