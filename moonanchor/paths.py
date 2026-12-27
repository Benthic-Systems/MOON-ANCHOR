"""Default per-user paths for MOON ANCHOR state outside game installs."""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import os
from pathlib import Path
import stat
import sys
import time

from .contracts import strip_extended_path_prefix

STATE_DIR_ENV = "MOONANCHOR_STATE_DIR"

_TREE_MAX_ENTRIES = 100_000
_TREE_MAX_DEPTH = 64
_TREE_MAX_SECONDS = 10


class _InspectionLimitError(OSError):
    """The remaining tree cannot be inspected within the configured bounds."""


def iter_inspection_files(root: Path, *, reject_links: bool = False, on_error=None):
    """Yield file metadata within bounded, non-linked directory traversal.

    Errors propagate unless on_error is supplied to record an incomplete
    inspection and continue. Limit exhaustion always stops traversal.
    No files are opened or modified.
    """
    def linked(path, info):
        return (stat.S_ISLNK(info.st_mode)
                or bool(getattr(info, "st_file_attributes", 0) & 0x400)
                or path.is_junction())

    def check_encoding(path):
        try:
            str(path).encode("utf-8")
        except UnicodeError as exc:
            raise OSError("directory inspection encountered an invalid Unicode path") from exc

    check_encoding(root)
    info = root.lstat()
    if linked(root, info):
        raise OSError("inspection root is a link or junction")
    if not stat.S_ISDIR(info.st_mode):
        raise OSError("inspection root is not a directory")
    pending = [(root, 0)]
    count = 0
    deadline = time.monotonic() + _TREE_MAX_SECONDS
    while pending:
        directory, depth = pending.pop()
        if time.monotonic() > deadline:
            raise _InspectionLimitError("directory inspection time limit exceeded")
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if time.monotonic() > deadline:
                        raise _InspectionLimitError("directory inspection time limit exceeded")
                    count += 1
                    if count > _TREE_MAX_ENTRIES:
                        raise _InspectionLimitError("directory inspection entry limit exceeded")
                    try:
                        path = Path(entry.path)
                        check_encoding(path)
                        info = path.lstat()
                        if linked(path, info):
                            if reject_links:
                                raise OSError("directory inspection encountered a link or junction")
                            continue
                    except (OSError, UnicodeError, ValueError) as exc:
                        if on_error is None:
                            raise
                        on_error(exc)
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        if depth >= _TREE_MAX_DEPTH:
                            raise _InspectionLimitError("directory inspection depth limit exceeded")
                        pending.append((path, depth + 1))
                    else:
                        yield path, info
        except _InspectionLimitError:
            raise
        except (OSError, UnicodeError, ValueError) as exc:
            if on_error is None:
                raise
            on_error(exc)


def _root_digest(game_root: str | os.PathLike[str]) -> str:
    if not isinstance(game_root, (str, os.PathLike)):
        raise ValueError("game root must be a non-empty path")
    text = os.fspath(game_root)
    if not isinstance(text, str) or not text or "\x00" in text:
        raise ValueError("game root must be a non-empty path")
    try:
        resolved = Path(text).resolve(strict=False)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError(f"cannot resolve game root: {exc}") from exc
    normalized = os.path.normcase(
        str(strip_extended_path_prefix(resolved))
    )
    return hashlib.sha256(
        normalized.encode("utf-8", "surrogatepass")
    ).hexdigest()[:16]


def default_state_dir(
    game_root: str | os.PathLike[str],
    env: Mapping[str, str] | None = None,
    *,
    platform: str | None = None,
    home: str | os.PathLike[str] | None = None,
) -> Path:
    """Return the default install-state directory for ``game_root``.

    ``MOONANCHOR_STATE_DIR`` overrides the platform default verbatim. Without
    the override, the directory is scoped to the normalized game root under
    the per-user application state directory so records for different game
    installs never collide. The directory is always outside the game root
    (``Installer`` rejects any overlap) and is not created by this function.
    """
    values = os.environ if env is None else env
    override = values.get(STATE_DIR_ENV)
    if override:
        if not isinstance(override, str) or "\x00" in override or not override.strip():
            raise ValueError(f"{STATE_DIR_ENV} must be a non-empty path")
        return Path(override)
    root_digest = _root_digest(game_root)
    plat = sys.platform if platform is None else platform
    home_path = Path.home() if home is None else Path(home)
    if plat.startswith("win"):
        local = values.get("LOCALAPPDATA")
        if (
            isinstance(local, str)
            and local
            and Path(local).is_absolute()
        ):
            app_dir = Path(local) / "MOON ANCHOR"
        else:
            app_dir = home_path / "AppData" / "Local" / "MOON ANCHOR"
    elif plat == "darwin":
        app_dir = (
            home_path / "Library" / "Application Support" / "MOON ANCHOR"
        )
    else:
        xdg_state_home = values.get("XDG_STATE_HOME")
        if (
            isinstance(xdg_state_home, str)
            and xdg_state_home
            and Path(xdg_state_home).is_absolute()
        ):
            base = Path(xdg_state_home)
        else:
            base = home_path / ".local" / "state"
        app_dir = base / "moonanchor"
    return app_dir / "roots" / root_digest


__all__ = ["STATE_DIR_ENV", "default_state_dir"]
