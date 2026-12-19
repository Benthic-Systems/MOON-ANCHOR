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


__all__ = ["CatalogAssetSource"]
