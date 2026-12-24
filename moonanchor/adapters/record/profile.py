"""Fate/EXTRA Record demo profile: install discovery, secrets, and sources.

Secrets come only from the caller or a local environment variable. The profile
never writes into the game installation; the asset cache must live outside it.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

from ...cache import AssetCache
from ...contracts import (
    API_VERSION,
    AssetBundle,
    ContractError,
    strip_extended_path_prefix,
)
from .catalog import AssetCatalog, CatalogError
from .repak import RepakCli
from .source import (
    MAX_SCRIPT_ARCHIVE_BYTES,
    CatalogAssetSource,
    ScriptArchiveAssetSource,
    ScriptArchiveError,
    _assert_no_link_components,
)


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
# The executable and main pak are required; the loose script archive is
# optional and only used by the explicit script-archive route.
_VDF_MAX_BYTES = 1024 * 1024
_VDF_PATH_RE = re.compile(r'^\s*"path"\s+"((?:[^"\\]|\\.)*)"\s*$')


@dataclass(frozen=True)
class RecordLayout:
    """Expected file paths for one Fate/EXTRA Record installation layout."""

    root: Path
    executable: Path
    pak: Path
    script_archive: Path


def record_layout(root: str | os.PathLike[str]) -> RecordLayout:
    """Return the expected Record layout paths without checking the filesystem.

    The executable and main pak are required for profile use; the script
    archive is optional and only used by the explicit script-archive route.
    """
    if not isinstance(root, (str, os.PathLike)) or not str(root):
        raise ProfileError("game root must be a non-empty path")
    base = Path(root)
    return RecordLayout(
        root=base,
        executable=base / _EXE_RELATIVE,
        pak=base / _PAK_RELATIVE,
        script_archive=base / _SCRIPT_RELATIVE,
    )


def available_script_archive(root: str | os.PathLike[str]) -> Path | None:
    """Return the loose script archive path when it is safely usable.

    The archive must be a regular file reached without any link or junction
    component and within the ``ScriptArchiveAssetSource`` size limit.
    """
    candidate = record_layout(root).script_archive
    try:
        _assert_no_link_components(candidate, "loose script archive")
        if not candidate.is_file():
            return None
        if candidate.stat().st_size > MAX_SCRIPT_ARCHIVE_BYTES:
            return None
        return candidate
    except (OSError, ScriptArchiveError):
        return None


def _has_record_layout(root: Path) -> bool:
    try:
        layout = record_layout(root)
        return (
            root.is_dir()
            and layout.executable.is_file()
            and layout.pak.is_file()
        )
    except (OSError, ProfileError):
        return False


def _vdf_unescape(value: str) -> str:
    return re.sub(r'\\(["\\])', r"\1", value)


def _steam_library_roots(steam_root: Path) -> tuple[Path, ...]:
    roots: list[Path] = []
    seen: set[str] = set()

    def add(candidate: Path) -> None:
        try:
            resolved = candidate.resolve(strict=False)
        except (OSError, RuntimeError, ValueError):
            resolved = candidate
        key = os.path.normcase(str(resolved))
        if key not in seen:
            seen.add(key)
            roots.append(resolved)

    add(steam_root)
    library_file = steam_root / "steamapps" / "libraryfolders.vdf"
    raw = b""
    try:
        if library_file.is_file():
            with library_file.open("rb") as handle:
                raw = handle.read(_VDF_MAX_BYTES + 1)
    except OSError:
        raw = b""
    if len(raw) > _VDF_MAX_BYTES:
        raw = b""
    text = raw.decode("utf-8", errors="replace").lstrip("\ufeff")
    for line in text.splitlines():
        match = _VDF_PATH_RE.match(line)
        if match is None:
            continue
        candidate = Path(_vdf_unescape(match.group(1)))
        if candidate.is_absolute() and "\x00" not in str(candidate):
            add(candidate)
    return tuple(roots)


def _default_steam_roots(
    env: Mapping[str, str], platform: str, home: Path
) -> tuple[Path, ...]:
    roots: list[Path] = []
    if platform.startswith("win"):
        if sys.platform == "win32":
            try:
                import winreg

                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"
                ) as key:
                    value, _kind = winreg.QueryValueEx(key, "SteamPath")
                    if isinstance(value, str) and value:
                        roots.append(Path(value))
            except OSError:
                pass
        for variable in ("PROGRAMFILES(X86)", "PROGRAMFILES"):
            value = env.get(variable)
            if value:
                roots.append(Path(value) / "Steam")
    elif platform == "darwin":
        roots.append(home / "Library" / "Application Support" / "Steam")
    else:
        roots.extend(
            (
                home / ".steam" / "steam",
                home / ".local" / "share" / "Steam",
                home / ".var" / "app" / "com.valvesoftware.Steam"
                / ".local" / "share" / "Steam",
            )
        )
    return tuple(roots)


def find_record_game_roots(
    *,
    env: Mapping[str, str] | None = None,
    steam_roots: tuple[Path, ...] | None = None,
    platform: str | None = None,
    home: Path | None = None,
) -> tuple[Path, ...]:
    """Return Record game roots from the env override or Steam libraries."""
    values = os.environ if env is None else env
    override = values.get(_ENV_ROOT)
    if override:
        if not isinstance(override, str) or not override.strip() or "\x00" in override:
            raise ProfileError(f"{_ENV_ROOT} must be a non-empty path")
        root = Path(override)
        if not root.is_dir():
            raise ProfileError(
                f"{_ENV_ROOT} is not an existing directory: {root}"
            )
        if not _has_record_layout(root):
            raise ProfileError(
                f"{_ENV_ROOT} does not contain the Record game layout: {root}"
            )
        return (root.resolve(),)
    plat = sys.platform if platform is None else platform
    home_path = Path.home() if home is None else Path(home)
    roots = (
        _default_steam_roots(values, plat, home_path)
        if steam_roots is None
        else tuple(Path(item) for item in steam_roots)
    )
    found: dict[str, Path] = {}
    for steam_root in roots:
        if not steam_root.is_dir():
            continue
        for library in _steam_library_roots(steam_root):
            common = library / "steamapps" / "common"
            try:
                children = common.iterdir()
            except OSError:
                continue
            try:
                candidates = sorted(
                    children, key=lambda item: item.name.casefold()
                )
            except OSError:
                continue
            for candidate in candidates:
                if not _has_record_layout(candidate):
                    continue
                resolved = candidate.resolve()
                found.setdefault(
                    os.path.normcase(str(resolved)), resolved
                )
    return tuple(sorted(found.values(), key=lambda item: os.path.normcase(str(item))))


def discover_record_game_root(
    *,
    env: Mapping[str, str] | None = None,
    steam_roots: tuple[Path, ...] | None = None,
    platform: str | None = None,
    home: Path | None = None,
) -> Path:
    """Locate the single Record game root or raise a clear ProfileError."""
    roots = find_record_game_roots(
        env=env,
        steam_roots=steam_roots,
        platform=platform,
        home=home,
    )
    if len(roots) == 1:
        return roots[0]
    if not roots:
        raise ProfileError(
            "could not find a Record installation automatically; "
            "pass --game-root or set MOONANCHOR_RECORD_DIR"
        )
    shown = "; ".join(str(item) for item in roots[:5])
    if len(roots) > 5:
        shown += f"; and {len(roots) - 5} more"
    raise ProfileError(
        "multiple Record installations found; pass --game-root or set "
        f"MOONANCHOR_RECORD_DIR: {shown}"
    )


def _is_within(candidate: Path, root: Path) -> bool:
    try:
        strip_extended_path_prefix(candidate).relative_to(
            strip_extended_path_prefix(root)
        )
    except ValueError:
        return False
    return True


class RecordProfile:
    """Game profile for an installed Fate/EXTRA Record demo layout.

    The shipping executable and main pak are required. The loose
    ``Record/Content/Script.uep`` archive is optional and only used by the
    explicit script-archive route; its availability is checked against the
    current filesystem state and its presence does not imply script or
    bytecode editing support. Detecting this layout does not establish
    compatibility with another game build.
    """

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

        layout = record_layout(self.root)
        required = {
            "executable": layout.executable,
            "pak": layout.pak,
        }
        for label, path in required.items():
            if not path.is_file():
                raise ProfileError(f"missing {label}: {path}")
        self.executable_path = required["executable"]
        self.pak_path = required["pak"]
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

    @property
    def script_archive_path(self) -> Path | None:
        """The loose script archive path, or None when it is unavailable.

        This read-only property follows the current filesystem state on every
        access, so adding or removing ``Record/Content/Script.uep`` after the
        profile is constructed is reflected immediately. The archive is
        available only when it is a regular file reached without any link or
        junction component, matching ``ScriptArchiveAssetSource`` validation.
        """
        return available_script_archive(self.root)

    @property
    def has_script_archive(self) -> bool:
        """Whether the optional loose ``Script.uep`` archive is available."""
        return self.script_archive_path is not None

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

    def _fingerprint_script_archive(self) -> Path | None:
        """Return Script.uep for fingerprinting, independent of reader limits.

        Historical fingerprints included any regular loose script archive by
        size and mtime, including archives larger than the reader's 256 MiB
        limit. Fingerprint inclusion is deliberately distinct from
        ``script_archive_path``, which enforces link and size checks for the
        explicit script-archive route.
        """
        candidate = record_layout(self.root).script_archive
        try:
            # Historical M1-A used ``self.script_archive_path``: reject any
            # symlink/junction component, but include any regular file
            # regardless of size. Reader size limits remain separate.
            _assert_no_link_components(candidate, "loose script archive")
            return candidate if candidate.is_file() else None
        except (OSError, ScriptArchiveError):
            return None

    def installation_fingerprint(self) -> str:
        """Digest identifying this installation and its key archive files.

        Uses the resolved install path plus size/mtime of the executable and
        pak, and of any regular script archive at the expected path, so a
        replaced install or updated pak invalidates cached assets without
        hashing the multi-gigabyte pak. An oversized regular Script.uep is
        included here even though the script reader refuses to open it.
        """
        files = [
            ("exe", self.executable_path),
            ("pak", self.pak_path),
        ]
        # Resolve the optional archive exactly once: a second evaluation could
        # observe it disappearing in between. Keep the script entry last so
        # installations that still have the loose archive produce the same
        # fingerprint as before it was optional.
        script_archive = self._fingerprint_script_archive()
        if script_archive is not None:
            files.append(("script", script_archive))
        records = []
        for label, path in files:
            try:
                info = path.stat()
            except OSError as exc:
                if label == "script":
                    # The optional archive disappeared after it was resolved.
                    continue
                raise ProfileError(f"cannot stat {label} file {path}: {exc}") from exc
            if not stat.S_ISREG(info.st_mode):
                if label == "script":
                    # It was replaced by a non-regular file after resolution.
                    continue
                raise ProfileError(
                    f"{label} file is not a regular file: {path}"
                )
            records.append(
                {
                    "kind": label,
                    "size": info.st_size,
                    "mtime_ns": info.st_mtime_ns,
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

    def asset_source(
        self, *, include_script_archive: bool = False
    ) -> CatalogAssetSource | ScriptArchiveAssetSource:
        if not isinstance(include_script_archive, bool):
            raise ProfileError("include_script_archive must be a boolean")
        script_path = None
        if include_script_archive:
            # Validate the archive at request time; the source re-checks it on
            # every read, so a later removal cannot be served from stale state.
            script_path = self.script_archive_path
            if script_path is None:
                raise ProfileError(
                    "the loose script archive is not available: expected a "
                    f"regular file at {self.root / _SCRIPT_RELATIVE}; ordinary "
                    "asset workflows do not require it"
                )
        self.load_catalog()
        cache = AssetCache(self.cache_root)
        fetcher = self._make_fetcher()
        source = CatalogAssetSource(
            self.load_catalog,
            cache,
            fetcher=fetcher,
            source_fingerprint=self.installation_fingerprint,
        )
        if script_path is None:
            return source
        return ScriptArchiveAssetSource(source, script_path)


__all__ = [
    "ProfileError",
    "RecordProfile",
    "discover_record_game_root",
    "find_record_game_roots",
]
