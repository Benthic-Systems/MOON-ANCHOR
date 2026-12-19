"""Catalog-backed asset source that fills a local cache on demand."""
from __future__ import annotations

from collections.abc import Callable, Iterable

from ...cache import AssetCache
from ...contracts import AssetBundle, AssetInfo, ContractError, validate_asset_path
from .catalog import AssetCatalog


class CatalogAssetSource:
    """Serve cached assets and populate the cache from an optional fetcher.

    The fetcher is only called when an asset is in the private catalog but not
    yet cached. It receives the validated archive path and must return an
    :class:`AssetBundle`; the result is stored in the cache before returning.
    """

    def __init__(
        self,
        catalog: AssetCatalog,
        cache: AssetCache,
        *,
        fetcher: Callable[[str], AssetBundle] | None = None,
    ) -> None:
        if not isinstance(catalog, AssetCatalog):
            raise ContractError("catalog must be an AssetCatalog")
        if not isinstance(cache, AssetCache):
            raise ContractError("cache must be an AssetCache")
        if fetcher is not None and not callable(fetcher):
            raise ContractError("fetcher must be callable or None")
        self.catalog = catalog
        self.cache = cache
        self._fetcher = fetcher

    def list_assets(self) -> Iterable[AssetInfo]:
        return self.catalog.list_assets()

    def read_asset(self, path: str) -> AssetBundle:
        validate_asset_path(path)
        # Raises ContractError for paths missing from the private catalog so
        # the cache cannot be populated with arbitrary names.
        self.catalog.get(path)
        if self.cache.contains(path):
            return self.cache.read_asset(path)
        if self._fetcher is None:
            raise ContractError(f"asset is not cached and no fetcher is configured: {path!r}")
        bundle = self._fetcher(path)
        if not isinstance(bundle, AssetBundle):
            raise ContractError("asset fetcher must return an AssetBundle")
        self.cache.write_asset(path, bundle)
        return bundle


__all__ = ["CatalogAssetSource"]
