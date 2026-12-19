"""Default per-user paths for MOON ANCHOR state outside game installs."""
from __future__ import annotations

from collections.abc import Mapping
import os
from pathlib import Path
import sys

STATE_DIR_ENV = "MOONANCHOR_STATE_DIR"


def default_state_dir(
    env: Mapping[str, str] | None = None,
    *,
    platform: str | None = None,
    home: str | os.PathLike[str] | None = None,
) -> Path:
    """Return the default install-state directory for the current user.

    ``MOONANCHOR_STATE_DIR`` overrides the platform default. The directory is
    always outside a game installation; ``Installer`` rejects any overlap with
    the chosen game root. The directory is not created by this function.
    """
    values = os.environ if env is None else env
    override = values.get(STATE_DIR_ENV)
    if override:
        if not isinstance(override, str) or "\x00" in override or not override.strip():
            raise ValueError(f"{STATE_DIR_ENV} must be a non-empty path")
        return Path(override)
    plat = sys.platform if platform is None else platform
    home_path = Path.home() if home is None else Path(home)
    if plat.startswith("win"):
        local = values.get("LOCALAPPDATA")
        if local:
            base = Path(local)
        else:
            base = home_path / "AppData" / "Local"
        return base / "MOON ANCHOR"
    if plat == "darwin":
        return home_path / "Library" / "Application Support" / "MOON ANCHOR"
    xdg_state_home = values.get("XDG_STATE_HOME")
    if xdg_state_home:
        base = Path(xdg_state_home)
    else:
        base = home_path / ".local" / "state"
    return base / "moonanchor"


__all__ = ["STATE_DIR_ENV", "default_state_dir"]
