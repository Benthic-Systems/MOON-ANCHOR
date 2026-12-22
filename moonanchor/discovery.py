"""Searchable local asset discovery for the MOON ANCHOR Workbench.

The browser wraps the existing :class:`AssetCatalog` and
:class:`AssetSource` contracts used by the Record profile. It classifies
catalog paths by the editor capabilities this build actually exposes, filters
them for search, and opens supported bundles through the same codecs as the
Mod Creator. Extracted game content stays in the caller's local cache or
folder; nothing here writes to a game installation.
"""
from __future__ import annotations

import os
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .adapters.record import AssetCatalog, CatalogAssetSource, CatalogEntry
from .contracts import (
    AssetBundle,
    AssetInfo,
    ContractError,
    validate_asset_path,
)
from .creator import CreatorError, _decode_local_bundle

MAX_DISCOVERY_FILE_BYTES = 256 * 1024 * 1024
MAX_DISCOVERY_ASSETS = 100000


class BrowserError(ValueError):
    """A friendly, author-facing asset browser error."""


@dataclass(frozen=True)
class BrowserAsset:
    """One catalog path and the editing capabilities it advertises."""

    path: str
    name: str
    directory: str
    asset_type: str
    capabilities: tuple[str, ...]
    supported: bool
    reason: str


@dataclass(frozen=True)
class OpenedAsset:
    """A decoded asset ready to be added to a Workbench project."""

    path: str
    bundle: AssetBundle
    kind: str
    codec_id: str
    display_name: str
    target: str | None = None
    source_file: Path | None = None
    cache_root: Path | None = None


def _classify(path: str) -> BrowserAsset:
    directory, _, name = path.rpartition("/")
    suffix = Path(name).suffix.casefold()
    if suffix == ".uasset":
        asset_type = "unreal"
        capabilities = ("parameters",)
        supported = True
        reason = "Open to inspect supported DataTable or DataAsset fields."
    elif suffix == ".locres":
        asset_type = "localization"
        capabilities = ("localization",)
        supported = True
        reason = "Open to edit localized strings."
    elif suffix == ".uexp":
        asset_type = "companion"
        capabilities = ()
        supported = False
        reason = "Companion of a .uasset; open the .uasset instead."
    elif suffix == ".uep" or name.casefold() == "script.uep":
        asset_type = "script"
        capabilities = ()
        supported = False
        reason = (
            "Script archive editing is not supported by the Workbench."
        )
    elif suffix == ".pak":
        asset_type = "pak"
        capabilities = ()
        supported = False
        reason = "Pak archives are installation inputs, not editable assets."
    else:
        asset_type = "other"
        capabilities = ()
        supported = False
        reason = (
            f"Unsupported asset type ({suffix or 'no extension'})."
        )
    return BrowserAsset(
        path=path,
        name=name,
        directory=directory,
        asset_type=asset_type,
        capabilities=capabilities,
        supported=supported,
        reason=reason,
    )


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def catalog_from_directory(
    root: str | os.PathLike[str],
) -> AssetCatalog:
    """Build a catalog from a local folder of extracted assets."""
    directory = Path(root)
    if not directory.is_dir():
        raise BrowserError(f"Asset folder is not a directory: {directory}")
    entries: list[CatalogEntry] = []
    for current, dirnames, filenames in os.walk(directory):
        current_path = Path(current)
        dirnames[:] = sorted(
            name
            for name in dirnames
            if not _is_link(current_path / name)
        )
        for name in sorted(filenames):
            path = current_path / name
            if _is_link(path):
                continue
            try:
                info = path.stat()
            except OSError as exc:
                raise BrowserError(f"Cannot inspect {path}: {exc}") from exc
            if not stat.S_ISREG(info.st_mode):
                continue
            relative = path.relative_to(directory).as_posix()
            try:
                entries.append(
                    CatalogEntry(
                        path=relative,
                        size=info.st_size,
                        size_known=True,
                    )
                )
            except ContractError as exc:
                raise BrowserError(
                    f"Invalid asset path {relative!r}: {exc}"
                ) from exc
            if len(entries) > MAX_DISCOVERY_ASSETS:
                raise BrowserError(
                    "Asset folder has too many files (limit "
                    f"{MAX_DISCOVERY_ASSETS})."
                )
    if not entries:
        raise BrowserError(f"Asset folder is empty: {directory}")
    return AssetCatalog(entries)


class DirectoryAssetSource:
    """Read assets from a local folder catalogued by relative path."""

    def __init__(
        self,
        root: str | os.PathLike[str],
        catalog: AssetCatalog | None = None,
    ) -> None:
        self.root = Path(root)
        if not self.root.is_dir():
            raise BrowserError(
                f"Asset folder is not a directory: {self.root}"
            )
        self.root = self.root.resolve()
        self.catalog = (
            catalog_from_directory(self.root)
            if catalog is None
            else catalog
        )
        if not isinstance(self.catalog, AssetCatalog):
            raise BrowserError("catalog must be an AssetCatalog")

    def list_assets(self) -> Iterable[AssetInfo]:
        return self.catalog.list_assets()

    def read_asset(self, path: str) -> AssetBundle:
        validated = validate_asset_path(path)
        if validated not in self.catalog:
            raise BrowserError(
                f"Asset is not in the folder catalog: {validated!r}"
            )
        files: dict[str, bytes] = {}
        names = [validated]
        if validated.endswith(".uasset"):
            companion = validated[: -len(".uasset")] + ".uexp"
            if companion in self.catalog:
                names.append(companion)
        for item in names:
            candidate = self.root / Path(item)
            try:
                resolved = candidate.resolve()
            except OSError as exc:
                raise BrowserError(
                    f"Cannot resolve asset path {candidate}: {exc}"
                ) from exc
            if resolved != self.root and self.root not in resolved.parents:
                raise BrowserError(
                    f"Asset path escapes the folder: {item!r}"
                )
            if _is_link(candidate):
                raise BrowserError(f"Asset file must not be a link: {item!r}")
            try:
                info = candidate.stat()
            except OSError as exc:
                raise BrowserError(
                    f"Cannot inspect asset file {candidate}: {exc}"
                ) from exc
            if not stat.S_ISREG(info.st_mode):
                raise BrowserError(
                    f"Asset file is not a regular file: {candidate}"
                )
            if info.st_size > MAX_DISCOVERY_FILE_BYTES:
                raise BrowserError(
                    f"Asset file is too large: {candidate}"
                )
            try:
                files[Path(item).name] = candidate.read_bytes()
            except OSError as exc:
                raise BrowserError(
                    f"Cannot read asset file {candidate}: {exc}"
                ) from exc
        return AssetBundle(files)


class AssetBrowser:
    """Search and open assets from an existing catalog and asset source."""

    def __init__(
        self, catalog: AssetCatalog, source: object | None = None
    ) -> None:
        if not isinstance(catalog, AssetCatalog):
            raise BrowserError("catalog must be an AssetCatalog")
        if source is not None and not (
            callable(getattr(source, "list_assets", None))
            and callable(getattr(source, "read_asset", None))
        ):
            raise BrowserError("source must implement list_assets/read_asset")
        self._catalog = catalog
        self._source = source
        self._assets = tuple(_classify(path) for path in catalog.paths)

    @property
    def catalog(self) -> AssetCatalog:
        return self._catalog

    @property
    def source(self) -> object | None:
        return self._source

    def assets(self) -> tuple[BrowserAsset, ...]:
        return self._assets

    def search(
        self,
        query: str = "",
        *,
        asset_type: str | None = None,
        capability: str | None = None,
        supported_only: bool = False,
        limit: int | None = None,
    ) -> tuple[BrowserAsset, ...]:
        if not isinstance(query, str):
            raise BrowserError("search query must be text")
        if limit is not None and (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or limit < 0
        ):
            raise BrowserError("search limit must be a nonnegative integer")
        needle = query.strip().casefold()
        wanted_type = asset_type.strip().casefold() if asset_type else None
        wanted_capability = (
            capability.strip().casefold() if capability else None
        )
        results: list[BrowserAsset] = []
        for asset in self._assets:
            if needle and (
                needle not in asset.name.casefold()
                and needle not in asset.path.casefold()
            ):
                continue
            if wanted_type is not None and (
                asset.asset_type.casefold() != wanted_type
            ):
                continue
            if wanted_capability is not None and wanted_capability not in {
                item.casefold() for item in asset.capabilities
            }:
                continue
            if supported_only and not asset.supported:
                continue
            results.append(asset)
            if limit is not None and len(results) >= limit:
                break
        return tuple(results)

    def open(self, path: str) -> OpenedAsset:
        validated = validate_asset_path(path)
        if validated not in self._catalog:
            raise BrowserError(f"Unknown asset: {validated!r}")
        if self._source is None:
            raise BrowserError(
                "No asset source is configured; choose a local assets "
                "folder or configure the game profile with repak and a pak "
                "key."
            )
        try:
            bundle = self._source.read_asset(validated)  # type: ignore[attr-defined]
        except (ContractError, OSError, ValueError) as exc:
            raise BrowserError(f"Cannot read asset {validated!r}: {exc}") from exc
        try:
            _, kind, codec_id, display_name = _decode_local_bundle(
                bundle, Path(validated)
            )
        except CreatorError as exc:
            raise BrowserError(str(exc)) from exc
        source_file = None
        cache_root = None
        if isinstance(self._source, DirectoryAssetSource):
            source_file = self._source.root / Path(validated)
        elif isinstance(self._source, CatalogAssetSource):
            cache_root = self._source.cache.root
        target = (
            validated if validated.startswith("Record/") else None
        )
        return OpenedAsset(
            path=validated,
            bundle=bundle,
            kind=kind,
            codec_id=codec_id,
            display_name=display_name,
            target=target,
            source_file=source_file,
            cache_root=cache_root,
        )


__all__ = [
    "MAX_DISCOVERY_ASSETS",
    "MAX_DISCOVERY_FILE_BYTES",
    "AssetBrowser",
    "BrowserAsset",
    "BrowserError",
    "DirectoryAssetSource",
    "OpenedAsset",
    "catalog_from_directory",
]
