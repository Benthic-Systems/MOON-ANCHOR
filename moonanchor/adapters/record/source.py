"""Catalog-backed asset source that fills a local cache on demand."""
from __future__ import annotations

from collections.abc import Callable, Iterable
import hashlib
import json

from ...cache import AssetCache
from ...contracts import AssetBundle, AssetInfo, ContractError, validate_asset_path
from .catalog import AssetCatalog, CatalogEntry, CatalogError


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
    the installation. When neither a source fingerprint nor per-entry catalog
    SHA-256 metadata is available, reads fail rather than risk returning a
    stale cached asset. The fetcher receives the validated archive path and
    must return an :class:`AssetBundle` containing the requested file and any
    catalogued companion files; fetched bundles are validated against catalog
    size/SHA-256 metadata before being cached.
    """

    def __init__(
        self,
        catalog: AssetCatalog,
        cache: AssetCache,
        *,
        fetcher: Callable[[str], AssetBundle] | None = None,
        source_fingerprint: str | Callable[[], str | None] | None = None,
    ) -> None:
        if not isinstance(catalog, AssetCatalog):
            raise ContractError("catalog must be an AssetCatalog")
        if not isinstance(cache, AssetCache):
            raise ContractError("cache must be an AssetCache")
        if fetcher is not None and not callable(fetcher):
            raise ContractError("fetcher must be callable or None")
        if source_fingerprint is not None and not callable(source_fingerprint):
            source_fingerprint = _validate_source_fingerprint(source_fingerprint)
        self.catalog = catalog
        self.cache = cache
        self._fetcher = fetcher
        self._source_fingerprint = source_fingerprint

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

    def _entry_fingerprint(self, entry: CatalogEntry, source_fingerprint: str | None) -> str:
        payload = {
            "entry": entry.to_dict(),
            "source": source_fingerprint,
        }
        encoded = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def _validate_bundle(self, asset_path: str, bundle: AssetBundle) -> None:
        directory, separator, basename = asset_path.rpartition("/")
        prefix = directory + "/" if separator else ""
        if basename not in bundle.files:
            raise CatalogError(
                f"asset bundle for {asset_path!r} is missing the requested file {basename!r}"
            )
        if asset_path.endswith(".uasset"):
            companion = asset_path[: -len(".uasset")] + ".uexp"
            if companion in self.catalog:
                companion_name = companion.rsplit("/", 1)[-1]
                if companion_name not in bundle.files:
                    raise CatalogError(
                        f"asset bundle for {asset_path!r} is missing catalogued companion "
                        f"{companion_name!r}"
                    )
        for bundle_path in bundle.paths:
            catalog_path = prefix + bundle_path
            if catalog_path not in self.catalog:
                raise CatalogError(
                    f"asset bundle for {asset_path!r} contains uncatalogued file {bundle_path!r}"
                )
            file_entry = self.catalog.get(catalog_path)
            data = bundle.files[bundle_path]
            if file_entry.sha256 is not None:
                actual = hashlib.sha256(data).hexdigest()
                if actual != file_entry.sha256:
                    raise CatalogError(
                        f"catalog SHA-256 mismatch for {catalog_path!r}"
                    )
            if file_entry.size and len(data) != file_entry.size:
                raise CatalogError(
                    f"catalog size mismatch for {catalog_path!r}: "
                    f"expected {file_entry.size}, got {len(data)}"
                )

    def read_asset(self, path: str) -> AssetBundle:
        validate_asset_path(path)
        # Raises ContractError for paths missing from the private catalog so
        # the cache cannot be populated with arbitrary names.
        entry = self.catalog.get(path)
        current_source_fingerprint = self._current_source_fingerprint()
        if current_source_fingerprint is None and entry.sha256 is None:
            raise CatalogError(
                "cache freshness cannot be verified: configure source_fingerprint "
                "or provide catalog SHA-256 metadata"
            )
        fingerprint = self._entry_fingerprint(entry, current_source_fingerprint)
        if self.cache.matches_fingerprint(path, fingerprint):
            cached = self.cache.read_asset(path)
            try:
                self._validate_bundle(path, cached)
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
        self._validate_bundle(path, bundle)
        self.cache.write_asset(path, bundle, fingerprint=fingerprint)
        return bundle


__all__ = ["CatalogAssetSource"]
