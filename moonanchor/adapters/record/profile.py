"""Fate/EXTRA Record demo profile: install discovery, secrets, and sources.

Secrets come only from the caller or a local environment variable. The profile
never writes into the game installation; the asset cache must live outside it.
"""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
import os
from pathlib import Path

from ...cache import AssetCache
from ...contracts import (
    API_VERSION,
    AssetBundle,
    ContractError,
    strip_extended_path_prefix,
)
from .catalog import AssetCatalog, CatalogError
from .repak import RepakCli
from .source import CatalogAssetSource


class ProfileError(ValueError):
    """Raised when a game installation or profile configuration is invalid."""


_ENV_ROOT = "MOONANCHOR_RECORD_DIR"
_ENV_CACHE = "MOONANCHOR_RECORD_CACHE"
_ENV_KEY = "MOONANCHOR_RECORD_PAK_KEY"
_ENV_REPAK = "MOONANCHOR_REPAK"
_ENV_CATALOG = "MOONANCHOR_RECORD_CATALOG"

_EXE_RELATIVE = Path("Record/Binaries/Win64/Record-Win64-Shipping.exe")
_PAK_RELATIVE = Path("Record/Content/Paks/Record-WindowsNoEditor.pak")
_SCRIPT_RELATIVE = Path("Record/Content/Script.uep")


def _is_within(candidate: Path, root: Path) -> bool:
    try:
        strip_extended_path_prefix(candidate).relative_to(
            strip_extended_path_prefix(root)
        )
    except ValueError:
        return False
    return True


class RecordProfile:
    """Game profile for the installed Fate/EXTRA Record demo layout."""

    profile_id = "record.pc"
    api_version = API_VERSION

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        cache_root: str | os.PathLike[str] | None = None,
        pak_key: str | None = None,
        repak_path: str | os.PathLike[str] | None = None,
        catalog: AssetCatalog | None = None,
    ) -> None:
        if not isinstance(root, (str, os.PathLike)) or not str(root):
            raise ProfileError("game root must be a non-empty path")
        self.root = Path(root)
        if not self.root.is_dir():
            raise ProfileError(f"game root is not a directory: {self.root}")
        self.root = self.root.resolve()
        if cache_root is None:
            cache_root = Path.cwd() / ".cache" / "record"
        if not isinstance(cache_root, (str, os.PathLike)) or not str(cache_root):
            raise ProfileError("cache root must be a non-empty path")
        self.cache_root = Path(cache_root)
        resolved_cache = self.cache_root.resolve(strict=False)
        if _is_within(resolved_cache, self.root):
            raise ProfileError("cache root must be outside the game installation")
        if self.cache_root.exists() and not self.cache_root.is_dir():
            raise ProfileError(f"cache root is not a directory: {self.cache_root}")

        self._pak_key = pak_key.strip() if isinstance(pak_key, str) and pak_key.strip() else None
        if pak_key is not None and not isinstance(pak_key, str):
            raise ProfileError("pak key must be a string or None")
        self.repak_path = Path(repak_path) if repak_path is not None else None
        if catalog is not None and not isinstance(catalog, AssetCatalog):
            raise ProfileError("catalog must be an AssetCatalog or None")
        self._catalog = catalog

        required = {
            "executable": self.root / _EXE_RELATIVE,
            "pak": self.root / _PAK_RELATIVE,
            "script archive": self.root / _SCRIPT_RELATIVE,
        }
        for label, path in required.items():
            if not path.is_file():
                raise ProfileError(f"missing {label}: {path}")
        self.executable_path = required["executable"]
        self.pak_path = required["pak"]
        self.script_archive_path = required["script archive"]
        self._catalog_fingerprint: str | None = None
        if self._catalog is not None and self._can_refresh_catalog():
            self._catalog_fingerprint = self.installation_fingerprint()

    def __repr__(self) -> str:
        key_state = "configured" if self._pak_key else "none"
        return (
            f"RecordProfile({str(self.root)!r}, cache_root={str(self.cache_root)!r}, "
            f"pak_key={key_state})"
        )

    @property
    def has_pak_key(self) -> bool:
        return self._pak_key is not None

    @classmethod
    def from_environment(cls, env: Mapping[str, str] | None = None) -> "RecordProfile":
        values = os.environ if env is None else env
        root = values.get(_ENV_ROOT)
        if not root:
            raise ProfileError(f"{_ENV_ROOT} is not set")
        cache_root = values.get(_ENV_CACHE) or None
        catalog = None
        catalog_path = values.get(_ENV_CATALOG)
        if catalog_path:
            try:
                catalog = AssetCatalog.load(catalog_path)
            except CatalogError as exc:
                raise ProfileError(f"cannot load catalog: {exc}") from exc
        return cls(
            root,
            cache_root=cache_root,
            pak_key=values.get(_ENV_KEY) or None,
            repak_path=values.get(_ENV_REPAK) or None,
            catalog=catalog,
        )

    def _can_refresh_catalog(self) -> bool:
        return self.repak_path is not None

    def load_catalog(self) -> AssetCatalog:
        if self.repak_path is None:
            if self._catalog is not None:
                return self._catalog
            raise ProfileError(
                "a catalog is required unless both a repak backend and pak key are configured"
            )
        if self._catalog is None and self._pak_key is None:
            raise ProfileError(
                "a catalog is required unless both a repak backend and pak key are configured"
            )
        current_fingerprint = self.installation_fingerprint()
        if self._catalog is not None and self._catalog_fingerprint == current_fingerprint:
            return self._catalog
        # Listing the archive does not require the pak key; a supplied catalog
        # can still be refreshed on updates by a keyless repak backend.
        backend = RepakCli(self.repak_path, aes_key=self._pak_key)
        catalog = backend.list_catalog(self.pak_path)
        self._catalog = catalog
        self._catalog_fingerprint = current_fingerprint
        return catalog

    def installation_fingerprint(self) -> str:
        """Digest identifying this installation and its key archive files.

        Uses the resolved install path plus size/mtime of the executable, pak,
        and script archive so a replaced install or updated pak invalidates
        cached assets without hashing the multi-gigabyte pak.
        """
        files = (
            ("exe", self.executable_path),
            ("pak", self.pak_path),
            ("script", self.script_archive_path),
        )
        records = []
        for label, path in files:
            try:
                stat = path.stat()
            except OSError as exc:
                raise ProfileError(f"cannot stat {label} file {path}: {exc}") from exc
            records.append(
                {
                    "kind": label,
                    "size": stat.st_size,
                    "mtime_ns": stat.st_mtime_ns,
                }
            )
        payload = {"root": str(self.root), "files": records}
        encoded = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def _make_fetcher(self):
        if self.repak_path is None:
            return None
        backend = RepakCli(self.repak_path, aes_key=self._pak_key)

        def fetch(asset_path: str) -> AssetBundle:
            catalog = self.load_catalog()
            files: dict[str, bytes] = {}
            basename = asset_path.rsplit("/", 1)[-1]
            files[basename] = backend.get_file(self.pak_path, asset_path)
            if asset_path.endswith(".uasset"):
                companion = asset_path[: -len(".uasset")] + ".uexp"
                if companion in catalog:
                    companion_name = companion.rsplit("/", 1)[-1]
                    files[companion_name] = backend.get_file(self.pak_path, companion)
            return AssetBundle(files)

        return fetch

    def asset_source(self) -> CatalogAssetSource:
        self.load_catalog()
        cache = AssetCache(self.cache_root)
        fetcher = self._make_fetcher()
        return CatalogAssetSource(
            self.load_catalog,
            cache,
            fetcher=fetcher,
            source_fingerprint=self.installation_fingerprint,
        )


__all__ = ["ProfileError", "RecordProfile"]
