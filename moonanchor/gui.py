"""Desktop mod manager window for installing and removing Record mods.

The Tk widgets are optional: the display-independent session and plan
models below can be imported and tested on systems without Tk or a display.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import json
import os
from pathlib import Path
import queue
import sys
import tempfile
import threading
from typing import Any
import webbrowser

try:  # pragma: no cover - depends on the Python build and platform
    import tkinter as tk
    from tkinter import (
        filedialog,
        font as tkfont,
        messagebox,
        simpledialog,
        ttk,
    )
    _TK_IMPORT_ERROR: BaseException | None = None
except Exception as exc:  # pragma: no cover - e.g. Python built without Tk
    tk = None  # type: ignore[assignment]
    filedialog = None  # type: ignore[assignment]
    tkfont = None  # type: ignore[assignment]
    messagebox = None  # type: ignore[assignment]
    ttk = None  # type: ignore[assignment]
    _TK_IMPORT_ERROR = exc

from . import __version__
from . import updater as updater_module
from .install import (
    InstallPlan,
    InstallPayload,
    InstallRecord,
    Installer,
    UninstallPlan,
)
from .launcher import (
    AP_PLANNER_URL,
    SPLASH_MOD_ID,
    _backup_counts,
    _clean_path_input,
    _discover_game_root,
    _is_file,
    _prepare_bundle,
    _prepare_splash,
    _resolve_repak,
    local_splash_patch_path,
)
from .creator import (
    CreatorError,
    CreatorExportResult,
    CreatorField,
    ModCreatorSession,
    derive_target_path,
    field_input_text,
    format_field_value,
)
from .discovery import (
    AssetBrowser,
    BrowserAsset,
    BrowserError,
    DirectoryAssetSource,
    OpenedAsset,
    catalog_from_directory,
)
from .workbench import (
    RECOVERY_AVAILABLE,
    EditReview,
    HealthIssue,
    ProjectError,
    WorkbenchProject,
)
from .paths import default_state_dir
from .processes import ensure_game_not_running
from .terminal import terminal_text

SPLASH_DISPLAY_NAME = "MOON ANCHOR startup splash"

# Palette shared with the public MOON ANCHOR site.
BG = "#07070a"
SURFACE = "#101016"
SURFACE_ALT = "#17171f"
BORDER = "#2a2a35"
TEXT = "#efeae0"
MUTED = "#a3a0a6"
ACCENT = "#ff4d5e"
ACCENT_HOVER = "#ff6b78"
GOLD = "#e8c27a"
SUCCESS = "#9fd4a7"
ERROR = "#ff8d97"

_OpenerFn = Callable[[str], object]
_Action = str  # "install" or "remove"


class GuiUnavailableError(RuntimeError):
    """Raised when the desktop interface cannot start on this system."""


class ManagerError(ValueError):
    """A friendly, player-facing mod manager operation error."""


@dataclass(frozen=True)
class ModSummary:
    mod_id: str
    display_name: str
    file_count: int
    size: int
    backup_count: int
    backup_size: int
    is_splash: bool


@dataclass(frozen=True)
class ManagerSnapshot:
    game_root: Path
    state_root: Path
    mods: tuple[ModSummary, ...]
    splash_installed: bool
    splash_available: bool
    splash_patch: Path


@dataclass(frozen=True)
class PreparedChange:
    action: _Action
    mod_id: str
    display_name: str
    game_root: Path
    state_root: Path
    title: str
    window_title: str
    warning: str
    confirm_label: str
    plan_lines: tuple[str, ...]
    notes: tuple[str, ...]
    plan: InstallPlan | UninstallPlan
    payload: InstallPayload | None
    is_splash: bool


@dataclass(frozen=True)
class SetupCheck:
    mod_id: str
    ok: bool
    file_count: int
    backup_count: int
    detail: str


@dataclass(frozen=True)
class ModUpdateInfo:
    mod_id: str
    display_name: str
    available_version: str | None
    bundle_size: int
    bundle_sha256: str
    name: str | None = None
    description: str | None = None


def display_name_for(mod_id: str) -> str:
    if mod_id == SPLASH_MOD_ID:
        return SPLASH_DISPLAY_NAME
    return mod_id


def format_size(size: int) -> str:
    value = float(size)
    if value < 1024:
        return f"{size} bytes"
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024.0
        if value < 1024.0 or unit == "TB":
            return f"{value:,.1f} {unit}"
    return f"{size} bytes"


def _format_install_plan_files(plan: InstallPlan) -> tuple[str, ...]:
    lines: list[str] = []
    for index, item in enumerate(plan.files, 1):
        lines.append(f"[{index}] {item.action}: {item.path}")
        lines.append(f"    size: {item.size} bytes")
        lines.append(f"    sha256: {item.new_sha256}")
        if item.current_sha256 is not None:
            lines.append(f"    replaces sha256: {item.current_sha256}")
        lines.append("")
    return tuple(lines)


def _format_uninstall_plan_files(plan: UninstallPlan) -> tuple[str, ...]:
    lines: list[str] = []
    for index, item in enumerate(plan.files, 1):
        lines.append(f"[{index}] {item.action}: {item.path}")
        lines.append(f"    installed sha256: {item.installed_sha256}")
        if item.original_sha256 is not None:
            lines.append(f"    original sha256: {item.original_sha256}")
        lines.append("")
    return tuple(lines)


def _format_update_plan_files(plan: Any) -> tuple[str, ...]:
    lines: list[str] = []
    for index, item in enumerate(plan.files, 1):
        lines.append(f"[{index}] {item.action}: {item.path}")
        if item.current_sha256 is not None:
            lines.append(f"    current sha256: {item.current_sha256}")
        if item.new_sha256 is not None:
            lines.append(f"    new sha256: {item.new_sha256}")
        if item.size is not None:
            lines.append(f"    size: {item.size} bytes")
        lines.append("")
    return tuple(lines)


class ModManagerSession:
    """Display-independent install/remove operations for the desktop UI."""

    def __init__(
        self,
        installer: Installer,
        *,
        repak_path: str | os.PathLike[str] | None = None,
        env: Mapping[str, str] | None = None,
        opener: _OpenerFn | None = None,
    ) -> None:
        self.installer = installer
        self._repak_path = repak_path
        self._env = os.environ if env is None else env
        self._opener = webbrowser.open if opener is None else opener

    @property
    def repak_path(self) -> str | os.PathLike[str] | None:
        return self._repak_path

    @property
    def env(self) -> Mapping[str, str]:
        return self._env

    def snapshot(self) -> ManagerSnapshot:
        try:
            records = self.installer.list_installs()
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            raise ManagerError(str(exc)) from exc
        mods: list[ModSummary] = []
        for record in records:
            backups, backup_size = _backup_counts(record)
            mods.append(
                ModSummary(
                    mod_id=record.mod_id,
                    display_name=display_name_for(record.mod_id),
                    file_count=len(record.files),
                    size=sum(item.size for item in record.files),
                    backup_count=backups,
                    backup_size=backup_size,
                    is_splash=record.mod_id == SPLASH_MOD_ID,
                )
            )
        patch = local_splash_patch_path(
            self.installer.state_root, env=self._env
        )
        installed_ids = {mod.mod_id for mod in mods}
        return ManagerSnapshot(
            game_root=Path(self.installer.root),
            state_root=Path(self.installer.state_root),
            mods=tuple(mods),
            splash_installed=SPLASH_MOD_ID in installed_ids,
            splash_available=_is_file(patch),
            splash_patch=patch,
        )

    def prepare_install_mod(self, path_text: str) -> PreparedChange:
        cleaned = _clean_path_input(path_text)
        if not cleaned:
            raise ManagerError("Choose a .moonmod mod file to install.")
        path = Path(cleaned).expanduser()
        if not _is_file(path):
            raise ManagerError(f"Mod file not found: {terminal_text(str(path))}")
        try:
            repak = _resolve_repak(self._repak_path, self._env)
            bundle, payload = _prepare_bundle(path, repak)
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            raise ManagerError(
                f"Could not read mod file: {terminal_text(str(exc))}"
            ) from exc
        try:
            installed_ids = {
                record.mod_id for record in self.installer.list_installs()
            }
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            raise ManagerError(str(exc)) from exc
        if bundle.mod_id in installed_ids:
            raise ManagerError(
                f"Mod {terminal_text(bundle.mod_id)} is already installed. "
                "Select it and use 'Update selected...' to install a newer "
                ".moonmod file."
            )
        try:
            plan = self.installer.plan_install(payload)
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            raise ManagerError(
                f"Could not prepare install: {terminal_text(str(exc))}"
            ) from exc
        mod_id = bundle.mod_id
        display_name = display_name_for(mod_id)
        lines = [
            f"mod id: {mod_id}",
            f"mod file: {path}",
            f"mod file sha256: {bundle.archive_sha256}",
            f"mod file size: {bundle.archive_size} bytes",
            f"game folder: {plan.root}",
            f"state folder: {self.installer.state_root}",
            "",
            *_format_install_plan_files(plan),
        ]
        return PreparedChange(
            action="install",
            mod_id=mod_id,
            display_name=display_name,
            game_root=Path(plan.root),
            state_root=Path(self.installer.state_root),
            title=f"Install plan: {display_name}",
            window_title="Confirm mod install",
            warning=(
                "Fate/EXTRA Record must be closed. Review the exact "
                "changes below before installing."
            ),
            confirm_label="Install mod",
            plan_lines=tuple(lines),
            notes=(
                "Existing game files are backed up so the mod can be "
                "removed later.",
            ),
            plan=plan,
            payload=payload,
            is_splash=mod_id == SPLASH_MOD_ID,
        )

    def prepare_install_splash(self) -> PreparedChange:
        patch_path = local_splash_patch_path(
            self.installer.state_root, env=self._env
        )
        if not _is_file(patch_path):
            raise ManagerError(
                "No local MOON ANCHOR splash patch is available. This "
                "optional extra requires a locally built splash patch."
            )
        try:
            repak = _resolve_repak(self._repak_path, self._env)
            payload = _prepare_splash(patch_path, repak)
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            raise ManagerError(
                f"Could not read local splash patch: "
                f"{terminal_text(str(exc))}"
            ) from exc
        try:
            plan = self.installer.plan_install(payload)
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            raise ManagerError(
                f"Could not prepare install: {terminal_text(str(exc))}"
            ) from exc
        lines = [
            f"mod id: {SPLASH_MOD_ID}",
            f"local patch: {patch_path}",
            f"game folder: {plan.root}",
            f"state folder: {self.installer.state_root}",
            "",
            *_format_install_plan_files(plan),
        ]
        return PreparedChange(
            action="install",
            mod_id=SPLASH_MOD_ID,
            display_name=SPLASH_DISPLAY_NAME,
            game_root=Path(plan.root),
            state_root=Path(self.installer.state_root),
            title=f"Install plan: {SPLASH_DISPLAY_NAME}",
            window_title="Confirm startup splash install",
            warning=(
                "Fate/EXTRA Record must be closed. Review the exact "
                "changes below before installing."
            ),
            confirm_label="Install splash",
            plan_lines=tuple(lines),
            notes=(
                "Optional local-only extra: shows the MOON ANCHOR emblem "
                "and wordmark on black at the end of the startup logo "
                "sequence, right before the title screen. The game title "
                "stays untouched.",
                "Existing game files are backed up so the splash can be "
                "removed later.",
            ),
            plan=plan,
            payload=payload,
            is_splash=True,
        )

    def prepare_remove(self, mod_id: str) -> PreparedChange:
        try:
            plan = self.installer.plan_uninstall(mod_id)
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            raise ManagerError(
                f"Could not plan removal: {terminal_text(str(exc))}"
            ) from exc
        is_splash = mod_id == SPLASH_MOD_ID
        display_name = display_name_for(mod_id)
        lines = [
            f"mod id: {mod_id}",
            f"game folder: {plan.root}",
            f"state folder: {self.installer.state_root}",
            "",
            *_format_uninstall_plan_files(plan),
        ]
        return PreparedChange(
            action="remove",
            mod_id=mod_id,
            display_name=display_name,
            game_root=Path(plan.root),
            state_root=Path(self.installer.state_root),
            title=f"Uninstall plan: {display_name}",
            window_title="Confirm mod removal",
            warning=(
                "Fate/EXTRA Record must be closed. Review the exact "
                "changes below before removing."
            ),
            confirm_label="Remove splash" if is_splash else "Remove mod",
            plan_lines=tuple(lines),
            notes=(
                "Files with a backup are restored to their original "
                "content; files added by the mod are removed.",
            ),
            plan=plan,
            payload=None,
            is_splash=is_splash,
        )


    def _build_update_change(
        self,
        *,
        mod_id: str,
        bundle: Any,
        payload: InstallPayload,
        header: list[str],
        notes: tuple[str, ...],
    ) -> PreparedChange:
        try:
            plan = self.installer.plan_update(mod_id, payload)
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            raise ManagerError(
                f"Could not prepare update: {terminal_text(str(exc))}"
            ) from exc
        display_name = display_name_for(mod_id)
        lines = [
            *header,
            f"game folder: {plan.root}",
            f"state folder: {self.installer.state_root}",
            "",
            *_format_update_plan_files(plan),
        ]
        return PreparedChange(
            action="update",
            mod_id=mod_id,
            display_name=display_name,
            game_root=Path(plan.root),
            state_root=Path(self.installer.state_root),
            title=f"Update plan: {display_name}",
            window_title="Confirm mod update",
            warning=(
                "Fate/EXTRA Record must be closed. Review the exact "
                "changes below before updating."
            ),
            confirm_label="Update mod",
            plan_lines=tuple(lines),
            notes=notes,
            plan=plan,
            payload=payload,
            is_splash=mod_id == SPLASH_MOD_ID,
        )

    def prepare_update_mod(
        self, mod_id: str, path_text: str
    ) -> PreparedChange:
        cleaned = _clean_path_input(path_text)
        if not cleaned:
            raise ManagerError("Choose a newer .moonmod file to update this mod.")
        path = Path(cleaned).expanduser()
        if not _is_file(path):
            raise ManagerError(f"Mod file not found: {terminal_text(str(path))}")
        try:
            repak = _resolve_repak(self._repak_path, self._env)
            bundle, payload = _prepare_bundle(path, repak)
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            raise ManagerError(
                f"Could not read mod file: {terminal_text(str(exc))}"
            ) from exc
        if bundle.mod_id != mod_id:
            raise ManagerError(
                f"This file is for mod {terminal_text(bundle.mod_id)}, not "
                f"{terminal_text(mod_id)}."
            )
        header = [
            f"mod id: {mod_id}",
            f"mod file: {path}",
            f"mod file sha256: {bundle.archive_sha256}",
            f"mod file size: {bundle.archive_size} bytes",
        ]
        return self._build_update_change(
            mod_id=mod_id,
            bundle=bundle,
            payload=payload,
            header=header,
            notes=(
                "Original game files stay backed up, so the updated mod can "
                "still be removed cleanly.",
            ),
        )

    def check_mod_updates(
        self, catalog_url: str
    ) -> tuple[ModUpdateInfo, ...]:
        url = catalog_url.strip()
        if not url:
            raise ManagerError("Enter a mod catalog https URL first.")
        from .adapters.record import load_mod_catalog_url

        try:
            catalog = load_mod_catalog_url(url)
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            raise ManagerError(
                f"Could not load mod catalog: {terminal_text(str(exc))}"
            ) from exc
        try:
            records = self.installer.list_installs()
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            raise ManagerError(str(exc)) from exc
        entries = {entry.mod_id: entry for entry in catalog.entries}
        updates: list[ModUpdateInfo] = []
        for record in records:
            entry = entries.get(record.mod_id)
            if entry is None:
                continue
            installed_hashes = {item.sha256 for item in record.files}
            if entry.pak_sha256 in installed_hashes:
                continue
            display = entry.display
            updates.append(
                ModUpdateInfo(
                    mod_id=record.mod_id,
                    display_name=display_name_for(record.mod_id),
                    available_version=(
                        display.version if display is not None else None
                    ),
                    bundle_size=entry.bundle_size,
                    bundle_sha256=entry.bundle_sha256,
                    name=display.name if display is not None else None,
                    description=(
                        display.description if display is not None else None
                    ),
                )
            )
        return tuple(updates)

    def prepare_update_from_catalog(
        self, catalog_url: str, mod_id: str
    ) -> PreparedChange:
        url = catalog_url.strip()
        if not url:
            raise ManagerError("Enter a mod catalog https URL first.")
        from .adapters.record import (
            download_catalog_bundle,
            load_mod_catalog_url,
        )

        try:
            catalog = load_mod_catalog_url(url)
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            raise ManagerError(
                f"Could not load mod catalog: {terminal_text(str(exc))}"
            ) from exc
        try:
            catalog.entry(mod_id)
        except (ValueError, KeyError) as exc:
            raise ManagerError(
                f"Mod {terminal_text(mod_id)} is not listed in the catalog."
            ) from exc
        with tempfile.TemporaryDirectory(
            prefix="moonanchor-catalog-update-"
        ) as temp:
            bundle_path = Path(temp) / f"{mod_id}.moonmod"
            try:
                download_catalog_bundle(catalog, mod_id, bundle_path)
            except (ValueError, OSError, RuntimeError, RecursionError) as exc:
                raise ManagerError(
                    f"Could not download mod update: "
                    f"{terminal_text(str(exc))}"
                ) from exc
            try:
                repak = _resolve_repak(self._repak_path, self._env)
                bundle, payload = _prepare_bundle(bundle_path, repak)
            except (ValueError, OSError, RuntimeError, RecursionError) as exc:
                raise ManagerError(
                    f"Could not read downloaded mod update: "
                    f"{terminal_text(str(exc))}"
                ) from exc
        if bundle.mod_id != mod_id:
            raise ManagerError(
                f"Downloaded update is for mod "
                f"{terminal_text(bundle.mod_id)}, not {terminal_text(mod_id)}."
            )
        header = [
            f"mod id: {mod_id}",
            f"catalog: {url}",
            f"mod file sha256: {bundle.archive_sha256}",
            f"mod file size: {bundle.archive_size} bytes",
        ]
        return self._build_update_change(
            mod_id=mod_id,
            bundle=bundle,
            payload=payload,
            header=header,
            notes=(
                "Downloaded and verified from the mod catalog. Original game "
                "files stay backed up, so the updated mod can still be "
                "removed cleanly.",
            ),
        )

    def apply_change(self, change: PreparedChange) -> InstallRecord:
        verb = {
            "install": "install",
            "remove": "remove",
            "update": "update",
        }.get(change.action, "change")
        try:
            ensure_game_not_running(self.installer.root)
            if change.action == "install":
                if not isinstance(change.payload, InstallPayload):
                    raise ManagerError("Install request is incomplete.")
                return self.installer.apply_install(change.payload)
            if change.action == "update":
                if not isinstance(change.payload, InstallPayload):
                    raise ManagerError("Update request is incomplete.")
                return self.installer.apply_update(
                    change.mod_id, change.payload
                )
            return self.installer.apply_uninstall(change.mod_id)
        except ManagerError:
            raise
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            raise ManagerError(
                f"Could not {verb}: {terminal_text(str(exc))}"
            ) from exc

    def check_setup(self) -> tuple[SetupCheck, ...]:
        try:
            records = self.installer.list_installs()
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            raise ManagerError(str(exc)) from exc
        rows: list[SetupCheck] = []
        for record in records:
            backups, _ = _backup_counts(record)
            try:
                self.installer.verify_install(record.mod_id)
            except (ValueError, OSError, RuntimeError, RecursionError) as exc:
                rows.append(
                    SetupCheck(
                        mod_id=record.mod_id,
                        ok=False,
                        file_count=len(record.files),
                        backup_count=backups,
                        detail=terminal_text(str(exc)),
                    )
                )
            else:
                rows.append(
                    SetupCheck(
                        mod_id=record.mod_id,
                        ok=True,
                        file_count=len(record.files),
                        backup_count=backups,
                        detail="Files match the install record.",
                    )
                )
        return tuple(rows)

    def open_planner(self) -> None:
        try:
            opened = self._opener(AP_PLANNER_URL)
        except Exception as exc:
            raise ManagerError(
                f"Could not open a browser automatically: "
                f"{terminal_text(str(exc))}\n"
                f"Open this address manually: {AP_PLANNER_URL}"
            ) from exc
        if opened is False:
            raise ManagerError(
                "No browser was opened automatically. Open this address "
                f"manually: {AP_PLANNER_URL}"
            )


# ---- Tk desktop interface -------------------------------------------------


def _pick_family(
    root: Any, candidates: tuple[str, ...], fallback: str
) -> str:
    try:
        available = {name.casefold() for name in tkfont.families(root)}
    except Exception:
        return fallback
    for candidate in candidates:
        if candidate.casefold() in available:
            return candidate
    return fallback


def _load_photo(root: Any, filename: str) -> Any | None:
    path = Path(__file__).resolve().parent / "assets" / filename
    if not path.is_file():
        return None
    try:
        return tk.PhotoImage(master=root, file=str(path))
    except Exception:
        return None


def _enable_windows_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    import ctypes

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _hide_own_console_if_owned() -> None:
    """Hide the console window created for a double-clicked frozen exe.

    If the executable shares a console with a shell or another process (for
    example when run from an existing terminal), it is left visible.
    """
    if sys.platform != "win32":
        return
    import ctypes

    try:
        kernel32 = ctypes.windll.kernel32
        user32 = ctypes.windll.user32
        kernel32.GetConsoleWindow.restype = ctypes.c_void_p
        hwnd = kernel32.GetConsoleWindow()
        if not hwnd:
            return
        processes = (ctypes.c_uint32 * 4)()
        kernel32.GetConsoleProcessList.argtypes = [
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_uint32,
        ]
        kernel32.GetConsoleProcessList.restype = ctypes.c_uint32
        count = kernel32.GetConsoleProcessList(processes, 4)
        if count == 1:
            user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
            user32.ShowWindow(hwnd, 0)
    except Exception:
        pass


def _apply_dark_titlebar(root: Any) -> None:
    if sys.platform != "win32":
        return
    import ctypes

    try:
        root.update_idletasks()
        user32 = ctypes.windll.user32
        user32.GetParent.argtypes = [ctypes.c_void_p]
        user32.GetParent.restype = ctypes.c_void_p
        hwnd = user32.GetParent(root.winfo_id())
        if not hwnd:
            hwnd = root.winfo_id()
        setter = ctypes.windll.dwmapi.DwmSetWindowAttribute
        setter.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_uint,
        ]
        setter.restype = ctypes.c_long
        value = ctypes.c_int(1)
        for attribute in (20, 19):
            result = setter(
                hwnd,
                attribute,
                ctypes.byref(value),
                ctypes.sizeof(value),
            )
            if result == 0:
                break
    except Exception:
        pass


class ModManagerWindow:
    """Tk desktop window for managing installed Record mods."""

    def __init__(
        self,
        root: Any,
        session: ModManagerSession,
        *,
        settings_path: str | os.PathLike[str] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._root = root
        self._session = session
        self._snapshot: ManagerSnapshot | None = None
        self._status_var = tk.StringVar(master=root, value="")
        self._settings_path = (
            Path(settings_path)
            if settings_path is not None
            else updater_module.default_settings_path(env)
        )
        self._settings_warning: str | None = None
        try:
            self._settings = updater_module.load_settings(
                self._settings_path
            )
        except updater_module.UpdateError as exc:
            self._settings = updater_module.AppSettings()
            self._settings_warning = f"Could not read settings: {exc}"
        self._closing = False
        self._update_poll_active = False
        self._update_check: updater_module.UpdateCheck | None = None
        try:
            default_family = str(
                tkfont.nametofont("TkDefaultFont").actual("family")
            )
        except Exception:
            default_family = "TkDefaultFont"
        self._heading = _pick_family(
            root,
            ("Bahnschrift", "Segoe UI Semibold", "Segoe UI"),
            default_family,
        )
        self._body = _pick_family(
            root,
            ("Segoe UI", "Noto Sans", "DejaVu Sans"),
            default_family,
        )
        self._mono = _pick_family(
            root,
            ("Cascadia Mono", "Consolas", "DejaVu Sans Mono"),
            "TkFixedFont",
        )
        self._path_labels: list[Any] = []
        self._logo_image: Any | None = None
        self._icons: list[Any] = []
        self._creator_window: ModCreatorWindow | None = None
        self._configure_root()
        self._configure_style()
        self._build_layout()
        if self.refresh():
            if self._settings_warning is not None:
                self._set_status(self._settings_warning, "error")
            else:
                self._set_status(self._installed_phrase(), "normal")

    def _configure_root(self) -> None:
        self._root.title("MOON ANCHOR")
        self._root.configure(bg=BG)
        self._root.geometry("980x660")
        self._root.minsize(840, 580)
        icon = _load_photo(self._root, "logo.png")
        if icon is not None:
            self._icons.append(icon)
            try:
                self._root.iconphoto(True, icon)
            except tk.TclError:
                pass

    def _configure_style(self) -> None:
        style = ttk.Style(self._root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        heading = self._heading
        body = self._body

        style.configure(
            "Primary.TButton",
            background=ACCENT,
            foreground=BG,
            bordercolor=ACCENT,
            lightcolor=ACCENT,
            darkcolor=ACCENT,
            focuscolor=BG,
            borderwidth=1,
            relief="flat",
            padding=(16, 8),
            font=(heading, 10, "bold"),
        )
        style.map(
            "Primary.TButton",
            background=[
                ("disabled", "#4a242b"),
                ("pressed", "#e13e50"),
                ("active", ACCENT_HOVER),
            ],
            foreground=[("disabled", "#9b8186")],
            bordercolor=[
                ("disabled", "#4a242b"),
                ("pressed", "#e13e50"),
                ("active", ACCENT_HOVER),
            ],
            lightcolor=[
                ("disabled", "#4a242b"),
                ("pressed", "#e13e50"),
                ("active", ACCENT_HOVER),
            ],
            darkcolor=[
                ("disabled", "#4a242b"),
                ("pressed", "#e13e50"),
                ("active", ACCENT_HOVER),
            ],
        )

        def flat_button(
            name: str,
            *,
            foreground: str,
            border: str,
            active_bg: str,
            active_fg: str,
            active_border: str,
        ) -> None:
            style.configure(
                name,
                background=SURFACE_ALT,
                foreground=foreground,
                bordercolor=border,
                lightcolor=SURFACE_ALT,
                darkcolor=SURFACE_ALT,
                focuscolor=BG,
                borderwidth=1,
                relief="flat",
                padding=(13, 7),
                font=(body, 10),
            )
            style.map(
                name,
                background=[
                    ("disabled", SURFACE_ALT),
                    ("pressed", active_bg),
                    ("active", active_bg),
                ],
                foreground=[
                    ("disabled", "#615f68"),
                    ("active", active_fg),
                    ("pressed", active_fg),
                ],
                bordercolor=[
                    ("disabled", "#202029"),
                    ("active", active_border),
                    ("pressed", active_border),
                ],
                lightcolor=[
                    ("disabled", SURFACE_ALT),
                    ("pressed", active_bg),
                    ("active", active_bg),
                ],
                darkcolor=[
                    ("disabled", SURFACE_ALT),
                    ("pressed", active_bg),
                    ("active", active_bg),
                ],
            )

        flat_button(
            "Secondary.TButton",
            foreground=TEXT,
            border=BORDER,
            active_bg="#1f1f29",
            active_fg=TEXT,
            active_border="#4b4b5a",
        )
        flat_button(
            "Danger.TButton",
            foreground="#ff9aa3",
            border="#5b2c34",
            active_bg="#24141a",
            active_fg=ACCENT_HOVER,
            active_border=ACCENT,
        )
        flat_button(
            "Optional.TButton",
            foreground=GOLD,
            border="#54472c",
            active_bg="#211c13",
            active_fg=GOLD,
            active_border=GOLD,
        )

        style.configure(
            "Mods.Treeview",
            background=SURFACE,
            fieldbackground=SURFACE,
            foreground=TEXT,
            bordercolor=SURFACE,
            lightcolor=SURFACE,
            darkcolor=SURFACE,
            borderwidth=0,
            relief="flat",
            rowheight=36,
            font=(body, 10),
        )
        style.map(
            "Mods.Treeview",
            background=[("selected", "#2b151b")],
            foreground=[("selected", TEXT)],
        )
        style.configure(
            "Mods.Treeview.Heading",
            background="#0c0c12",
            foreground=MUTED,
            bordercolor=BORDER,
            lightcolor="#0c0c12",
            darkcolor="#0c0c12",
            relief="flat",
            borderwidth=0,
            padding=(10, 9),
            font=(self._mono, 8, "bold"),
        )
        style.map(
            "Mods.Treeview.Heading",
            background=[("active", SURFACE_ALT)],
            foreground=[("active", TEXT)],
        )
        style.configure(
            "Mods.Vertical.TScrollbar",
            background=SURFACE_ALT,
            troughcolor=SURFACE,
            bordercolor=SURFACE,
            lightcolor=SURFACE_ALT,
            darkcolor=SURFACE_ALT,
            arrowcolor=MUTED,
            gripcount=0,
            relief="flat",
            borderwidth=0,
        )
        style.map(
            "Mods.Vertical.TScrollbar",
            background=[("active", "#2c2c38")],
            arrowcolor=[("active", TEXT)],
        )

    def _build_layout(self) -> None:
        self._build_header()
        tk.Frame(self._root, bg=BORDER, height=1).pack(fill="x")
        self._build_footer()
        body = tk.Frame(self._root, bg=BG)
        body.pack(fill="both", expand=True, padx=26, pady=(16, 12))
        self._build_info_card(body)
        self._build_section_header(body)
        self._status_label = tk.Label(
            body,
            textvariable=self._status_var,
            bg=BG,
            fg=MUTED,
            font=(self._body, 10),
            anchor="w",
            justify="left",
        )
        self._status_label.pack(side="bottom", fill="x")
        self._build_actions(body)
        self._build_list(body)

    def _build_header(self) -> None:
        header = tk.Frame(self._root, bg=BG)
        header.pack(fill="x", padx=26, pady=(18, 16))
        logo = _load_photo(self._root, "logo-64.png")
        if logo is not None:
            self._logo_image = logo
            tk.Label(header, image=logo, bg=BG, bd=0).pack(
                side="left", padx=(0, 14)
            )
        else:
            tk.Label(
                header,
                text="MA",
                bg=SURFACE,
                fg=ACCENT,
                font=(self._heading, 18, "bold"),
                width=3,
                highlightbackground=BORDER,
                highlightthickness=1,
            ).pack(side="left", padx=(0, 14))
        title_block = tk.Frame(header, bg=BG)
        title_block.pack(side="left", anchor="w")
        wordmark = tk.Frame(title_block, bg=BG)
        wordmark.pack(anchor="w")
        tk.Label(
            wordmark,
            text="MOON",
            bg=BG,
            fg=TEXT,
            font=(self._heading, 21, "bold"),
        ).pack(side="left")
        tk.Label(
            wordmark,
            text=" ANCHOR",
            bg=BG,
            fg=ACCENT,
            font=(self._heading, 21, "bold"),
        ).pack(side="left")
        tk.Label(
            title_block,
            text="Mod manager for Fate/EXTRA Record",
            bg=BG,
            fg=MUTED,
            font=(self._body, 10),
        ).pack(anchor="w")
        header_right = tk.Frame(header, bg=BG)
        header_right.pack(side="right", anchor="n", pady=(2, 0))
        self._updates_button = ttk.Button(
            header_right,
            text="Updates...",
            style="Secondary.TButton",
            command=self.open_updates_dialog,
        )
        self._updates_button.pack(side="left", padx=(0, 8))
        self._creator_button = ttk.Button(
            header_right,
            text="Mod Creator...",
            style="Secondary.TButton",
            command=self.open_mod_creator,
        )
        self._creator_button.pack(side="left", padx=(0, 8))
        tk.Label(
            header_right,
            text=f"v{__version__}",
            bg=SURFACE,
            fg=MUTED,
            font=(self._mono, 9),
            padx=10,
            pady=5,
            highlightbackground=BORDER,
            highlightthickness=1,
        ).pack(side="left")

    def _build_footer(self) -> None:
        footer = tk.Frame(self._root, bg=BG)
        footer.pack(side="bottom", fill="x", padx=26, pady=(0, 14))
        tk.Frame(footer, bg=BORDER, height=1).pack(fill="x", pady=(0, 10))
        tk.Label(
            footer,
            text=(
                "Game files change only after you review the plan and "
                "confirm. Close Fate/EXTRA Record before installing or "
                "removing."
            ),
            bg=BG,
            fg=MUTED,
            font=(self._body, 9),
            anchor="w",
            justify="left",
        ).pack(fill="x")

    def _build_info_card(self, body: Any) -> None:
        card = tk.Frame(
            body,
            bg=SURFACE,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        card.pack(fill="x")
        card.grid_columnconfigure(0, weight=1)
        card.grid_columnconfigure(2, weight=1)
        self._build_path_cell(
            card,
            0,
            "GAME FOLDER",
            terminal_text(str(self._session.installer.root)),
        )
        tk.Frame(card, bg=BORDER, width=1).grid(
            row=0, column=1, sticky="ns", pady=10
        )
        self._build_path_cell(
            card,
            2,
            "STATE & BACKUPS",
            terminal_text(str(self._session.installer.state_root)),
        )
        card.bind("<Configure>", self._resize_path_wrap)
        self._info_card = card

    def _build_path_cell(
        self, parent: Any, column: int, caption: str, text: str
    ) -> None:
        cell = tk.Frame(parent, bg=SURFACE)
        cell.grid(row=0, column=column, sticky="nsew", padx=16, pady=12)
        tk.Label(
            cell,
            text=caption,
            bg=SURFACE,
            fg=MUTED,
            font=(self._mono, 8),
            anchor="w",
        ).pack(fill="x")
        value = tk.Label(
            cell,
            text=text,
            bg=SURFACE,
            fg=TEXT,
            font=(self._mono, 9),
            anchor="w",
            justify="left",
        )
        value.pack(fill="x", pady=(4, 0))
        self._path_labels.append(value)

    def _resize_path_wrap(self, event: Any) -> None:
        wrap = max(180, (int(event.width) - 76) // 2)
        for label in self._path_labels:
            label.configure(wraplength=wrap)

    def _build_section_header(self, body: Any) -> None:
        row = tk.Frame(body, bg=BG)
        row.pack(fill="x", pady=(18, 8))
        tk.Label(
            row,
            text="Installed mods",
            bg=BG,
            fg=TEXT,
            font=(self._heading, 15, "bold"),
        ).pack(side="left")
        self._count_label = tk.Label(
            row, text="", bg=BG, fg=MUTED, font=(self._body, 10)
        )
        self._count_label.pack(side="left", padx=(10, 0), pady=(4, 0))
        self._planner_button = ttk.Button(
            row,
            text="AP Planner (online)",
            style="Secondary.TButton",
            command=self.open_planner,
        )
        self._planner_button.pack(side="right")
        self._check_button = ttk.Button(
            row,
            text="Check setup",
            style="Secondary.TButton",
            command=self.check_setup,
        )
        self._check_button.pack(side="right", padx=(0, 8))
        self._refresh_button = ttk.Button(
            row,
            text="Refresh",
            style="Secondary.TButton",
            command=self._refresh_clicked,
        )
        self._refresh_button.pack(side="right", padx=(0, 8))

    def _build_list(self, body: Any) -> None:
        card = tk.Frame(
            body,
            bg=SURFACE,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        card.pack(fill="both", expand=True)
        inner = tk.Frame(card, bg=SURFACE)
        inner.pack(fill="both", expand=True)
        self._tree = ttk.Treeview(
            inner,
            columns=("mod", "files", "backups", "size"),
            show="headings",
            style="Mods.Treeview",
            selectmode="browse",
            height=8,
        )
        self._tree.heading("mod", text="MOD", anchor="w")
        self._tree.heading("files", text="FILES", anchor="e")
        self._tree.heading("backups", text="BACKUPS", anchor="e")
        self._tree.heading("size", text="SIZE", anchor="e")
        self._tree.column(
            "mod", width=360, minwidth=180, stretch=True, anchor="w"
        )
        self._tree.column(
            "files", width=70, minwidth=60, stretch=False, anchor="e"
        )
        self._tree.column(
            "backups", width=130, minwidth=100, stretch=False, anchor="e"
        )
        self._tree.column(
            "size", width=110, minwidth=90, stretch=False, anchor="e"
        )
        self._tree.tag_configure("splash", foreground=GOLD)
        scroll = ttk.Scrollbar(
            inner,
            orient="vertical",
            command=self._tree.yview,
            style="Mods.Vertical.TScrollbar",
        )
        self._tree.configure(yscrollcommand=scroll.set)
        self._tree.pack(side="left", fill="both", expand=True, padx=(1, 0), pady=1)
        scroll.pack(side="right", fill="y", padx=(0, 1), pady=1)
        self._empty_label = tk.Label(
            self._tree,
            text=(
                "No mods installed yet.\n"
                "Choose Install mod... to add a .moonmod file."
            ),
            bg=SURFACE,
            fg=MUTED,
            font=(self._body, 10),
            justify="center",
        )
        self._tree.bind(
            "<<TreeviewSelect>>", lambda event: self._update_actions()
        )

    def _build_actions(self, body: Any) -> None:
        actions = tk.Frame(body, bg=BG)
        actions.pack(side="bottom", fill="x", pady=(12, 8))
        self._install_button = ttk.Button(
            actions,
            text="Install mod...",
            style="Primary.TButton",
            command=self.install_mod,
        )
        self._install_button.pack(side="left")
        self._update_button = ttk.Button(
            actions,
            text="Update selected...",
            style="Secondary.TButton",
            command=self.update_selected,
            state="disabled",
        )
        self._update_button.pack(side="left", padx=(10, 0))
        self._remove_button = ttk.Button(
            actions,
            text="Remove selected...",
            style="Danger.TButton",
            command=self.remove_selected,
            state="disabled",
        )
        self._remove_button.pack(side="left", padx=(10, 0))
        self._splash_button = ttk.Button(
            actions,
            text="Install startup splash...",
            style="Optional.TButton",
            command=self.install_splash,
        )
        self._actions = actions

    def focus_initial(self) -> None:
        if self._snapshot is not None and self._snapshot.mods:
            self._tree.focus_set()
        else:
            self._install_button.focus_set()

    def _set_status(self, text: str, tone: str = "normal") -> None:
        colors = {
            "normal": MUTED,
            "ok": SUCCESS,
            "error": ERROR,
            "info": GOLD,
        }
        self._status_label.configure(fg=colors.get(tone, MUTED))
        self._status_var.set(text)

    def _set_busy(self, busy: bool) -> None:
        self._root.configure(cursor="watch" if busy else "")
        try:
            self._root.update_idletasks()
        except tk.TclError:
            pass

    def _selected_mod_id(self) -> str | None:
        selection = self._tree.selection()
        if not selection:
            return None
        return str(selection[0])

    def _update_actions(self) -> None:
        state = "normal" if self._selected_mod_id() else "disabled"
        self._remove_button.configure(state=state)
        self._update_button.configure(state=state)

    def _update_splash_button(self) -> None:
        snapshot = self._snapshot
        if snapshot is None:
            self._splash_button.pack_forget()
            return
        if snapshot.splash_installed:
            text = "Remove startup splash..."
            command = self.remove_splash
        elif snapshot.splash_available:
            text = "Install startup splash..."
            command = self.install_splash
        else:
            self._splash_button.pack_forget()
            return
        self._splash_button.configure(text=text, command=command)
        if not self._splash_button.winfo_manager():
            self._splash_button.pack(side="right")

    def _installed_phrase(self) -> str:
        count = 0 if self._snapshot is None else len(self._snapshot.mods)
        if count == 0:
            return "No mods are installed."
        if count == 1:
            return "1 mod installed."
        return f"{count} mods installed."

    def refresh(self) -> bool:
        try:
            snapshot = self._session.snapshot()
        except ManagerError as exc:
            self._report_error("Could not read installed mods", str(exc))
            return False
        self._snapshot = snapshot
        self._tree.delete(*self._tree.get_children())
        for mod in snapshot.mods:
            backups = "0"
            if mod.backup_count:
                backups = (
                    f"{mod.backup_count} ({format_size(mod.backup_size)})"
                )
            tags = ("splash",) if mod.is_splash else ()
            self._tree.insert(
                "",
                "end",
                iid=mod.mod_id,
                values=(
                    terminal_text(mod.display_name),
                    str(mod.file_count),
                    backups,
                    format_size(mod.size),
                ),
                tags=tags,
            )
        count = len(snapshot.mods)
        self._count_label.configure(
            text="1 installed" if count == 1 else f"{count} installed"
        )
        if count:
            self._empty_label.place_forget()
        else:
            self._empty_label.place(relx=0.5, rely=0.52, anchor="center")
        self._update_actions()
        self._update_splash_button()
        return True

    def _refresh_clicked(self) -> None:
        if self.refresh():
            self._set_status(f"Refreshed. {self._installed_phrase()}", "normal")

    def _report_error(self, title: str, message: str) -> None:
        summary = " ".join(str(message).splitlines()).strip()
        self._set_status(summary, "error")
        messagebox.showerror(title, str(message), parent=self._root)

    def install_mod(self) -> None:
        path = filedialog.askopenfilename(
            parent=self._root,
            title="Choose a .moonmod mod file",
            filetypes=(
                ("MOON ANCHOR mod files", "*.moonmod"),
                ("All files", "*.*"),
            ),
        )
        if not path:
            return
        self._prepare_and_confirm(
            lambda: self._session.prepare_install_mod(path),
            "Could not install mod",
        )

    def install_splash(self) -> None:
        self._prepare_and_confirm(
            self._session.prepare_install_splash,
            "Could not install startup splash",
        )

    def remove_splash(self) -> None:
        self.remove_mod(SPLASH_MOD_ID)

    def remove_selected(self) -> None:
        mod_id = self._selected_mod_id()
        if mod_id is None:
            return
        self.remove_mod(mod_id)

    def remove_mod(self, mod_id: str) -> None:
        self._prepare_and_confirm(
            lambda: self._session.prepare_remove(mod_id),
            "Could not remove mod",
        )

    def update_selected(self) -> None:
        mod_id = self._selected_mod_id()
        if mod_id is None:
            return
        path = filedialog.askopenfilename(
            parent=self._root,
            title="Choose a newer .moonmod file for this mod",
            filetypes=(
                ("MOON ANCHOR mod files", "*.moonmod"),
                ("All files", "*.*"),
            ),
        )
        if not path:
            return
        self._prepare_and_confirm(
            lambda: self._session.prepare_update_mod(mod_id, path),
            "Could not update mod",
        )

    def update_mod_from_catalog(
        self, catalog_url: str, mod_id: str
    ) -> None:
        self._prepare_and_confirm(
            lambda: self._session.prepare_update_from_catalog(
                catalog_url, mod_id
            ),
            "Could not update mod",
        )

    def _prepare_and_confirm(self, prepare: Any, error_title: str) -> None:
        self._set_busy(True)
        self._set_status("Preparing change plan...", "normal")
        try:
            change = prepare()
        except ManagerError as exc:
            self._set_busy(False)
            self._report_error(error_title, str(exc))
            return
        self._set_busy(False)
        self._confirm_and_apply(change)

    def _confirm_and_apply(self, change: PreparedChange) -> None:
        if not self._show_plan_dialog(change):
            self._set_status(
                "Cancelled. No game files were changed.", "normal"
            )
            return
        self._set_busy(True)
        try:
            record = self._session.apply_change(change)
        except ManagerError as exc:
            self._set_busy(False)
            title = {
                "install": "Could not install mod",
                "remove": "Could not remove mod",
                "update": "Could not update mod",
            }.get(change.action, "Could not complete the change")
            if self.refresh():
                self._report_error(title, str(exc))
            return
        self._set_busy(False)
        if not self.refresh():
            return
        verb = {
            "install": "Installed",
            "remove": "Removed",
            "update": "Updated",
        }.get(change.action, "Changed")
        self._set_status(
            f"{verb} {terminal_text(change.display_name)} "
            f"({len(record.files)} file(s)).",
            "ok",
        )

    def check_setup(self) -> None:
        self._set_busy(True)
        try:
            results = self._session.check_setup()
        except ManagerError as exc:
            self._set_busy(False)
            self._report_error("Setup check failed", str(exc))
            return
        self._set_busy(False)
        lines = [
            f"Game folder: {self._session.installer.root}",
            f"State folder: {self._session.installer.state_root}",
            "",
        ]
        if not results:
            lines.append("No mods are installed. Nothing to verify.")
            self._set_status(
                "Setup check: no installed mods to verify.", "normal"
            )
        else:
            failed = sum(1 for row in results if not row.ok)
            for row in results:
                name = terminal_text(display_name_for(row.mod_id))
                status = "ok" if row.ok else "failed"
                lines.append(
                    f"[{status}] {name} "
                    f"({row.file_count} file(s), "
                    f"{row.backup_count} backup(s))"
                )
                lines.append(f"    {row.detail}")
            if failed:
                self._set_status(
                    f"Setup check found problems in {failed} of "
                    f"{len(results)} installed mod(s).",
                    "error",
                )
            else:
                self._set_status(
                    f"Setup check passed for {len(results)} installed mod(s).",
                    "ok",
                )
        self._show_report("Setup check", "Game setup check", "\n".join(lines))

    def open_planner(self) -> None:
        try:
            self._session.open_planner()
        except ManagerError as exc:
            self._report_error("AP Planner", str(exc))
            return
        self._set_status(
            "Opened AP Planner in your browser (online).", "ok"
        )

    def open_mod_creator(self) -> None:
        if self._creator_window is not None:
            try:
                if self._creator_window.exists():
                    self._creator_window.show()
                    return
            except tk.TclError:
                pass
            self._creator_window = None
        try:
            project = WorkbenchProject(
                repak_path=self._session.repak_path,
                env=self._session.env,
            )
        except (CreatorError, ProjectError, ValueError) as exc:
            self._report_error("Mod Creator", str(exc))
            return
        self._creator_window = ModCreatorWindow(
            self._root,
            project.session,
            project=project,
            on_close=self._creator_closed,
        )
        self._creator_window.show()
        self._set_status(
            "Opened Mod Creator. Editing and exporting never modify game "
            "files.",
            "info",
        )

    def _creator_closed(self) -> None:
        self._creator_window = None

    def close(self) -> None:
        """Close the manager, confirming pending Mod Creator edits."""
        creator = self._creator_window
        if creator is not None:
            creator.close()
            if self._creator_window is not None and creator.exists():
                return
            self._creator_window = None
        self._closing = True
        try:
            self._root.destroy()
        except tk.TclError:
            pass

    def _save_settings(
        self, settings: updater_module.AppSettings, *, parent: Any = None
    ) -> bool:
        try:
            updater_module.save_settings(self._settings_path, settings)
        except updater_module.UpdateError as exc:
            messagebox.showerror(
                "Could not save settings",
                str(exc),
                parent=parent if parent is not None else self._root,
            )
            return False
        self._settings = settings
        return True

    def startup_update_check(self) -> None:
        if self._closing or not self._settings.auto_check_updates:
            return
        if self._update_poll_active:
            return
        self._update_poll_active = True
        results: queue.Queue = queue.Queue(maxsize=1)

        def worker() -> None:
            try:
                check = updater_module.check_for_update()
            except Exception as exc:
                results.put((None, str(exc)))
            else:
                results.put((check, None))

        threading.Thread(
            target=worker, name="moonanchor-update-check", daemon=True
        ).start()

        def poll() -> None:
            if self._closing:
                self._update_poll_active = False
                return
            try:
                check, error = results.get_nowait()
            except queue.Empty:
                try:
                    self._root.after(120, poll)
                except tk.TclError:
                    self._update_poll_active = False
                return
            self._update_poll_active = False
            if error is not None or check is None:
                return
            if check.update_available:
                self._prompt_app_update(check)

        try:
            self._root.after(120, poll)
        except tk.TclError:
            self._update_poll_active = False

    def _prompt_app_update(self, check: updater_module.UpdateCheck) -> None:
        if self._closing:
            return
        notes = (check.notes or "").strip()
        if len(notes) > 900:
            notes = notes[:900].rstrip() + "..."
        message = (
            f"MOON ANCHOR {check.latest_version} is available "
            f"(you have {check.current_version}).\n\n"
            f"Download size: {format_size(check.asset_size or 0)}\n"
        )
        if notes:
            message += f"\n{notes}\n"
        message += (
            "\nDownload, verify SHA-256, install, and restart now?"
        )
        if messagebox.askyesno(
            "MOON ANCHOR update available", message, parent=self._root
        ):
            self._install_app_update(check)

    def _install_app_update(self, check: updater_module.UpdateCheck) -> bool:
        if not check.update_available:
            return False
        try:
            target_dir = updater_module.self_update_install_dir()
        except updater_module.UpdateError as exc:
            self._set_status(str(exc), "error")
            messagebox.showinfo(
                "Updates",
                f"{exc}.\n\nDownload manually: {check.release_url}",
                parent=self._root,
            )
            return False
        creator = self._creator_window
        if creator is not None and not creator.confirm_discard(
            "Install the update and restart MOON ANCHOR"
        ):
            self._set_status("Update cancelled.", "normal")
            return False
        self._set_busy(True)
        self._set_status(
            f"Downloading MOON ANCHOR {check.latest_version}...", "info"
        )
        try:
            self._root.update_idletasks()
        except tk.TclError:
            pass

        def progress(done: int, total: int) -> None:
            percent = 0 if not total else min(100, int(done * 100 / total))
            self._set_status(
                f"Downloading MOON ANCHOR {check.latest_version}... "
                f"{percent}%",
                "info",
            )
            try:
                self._root.update_idletasks()
            except tk.TclError:
                pass

        try:
            staged = updater_module.stage_update(
                check, target_dir.parent, progress=progress
            )
            self._set_status(
                "Verified update. Restarting to finish installing...", "info"
            )
            try:
                self._root.update_idletasks()
            except tk.TclError:
                pass
            updater_module.launch_update_helper(
                staged,
                target_dir=target_dir,
                old_pid=os.getpid(),
                relaunch=True,
            )
        except updater_module.UpdateError as exc:
            self._set_busy(False)
            self._report_error("Could not install update", str(exc))
            return False
        self._closing = True
        self._set_busy(False)
        try:
            self._root.destroy()
        except tk.TclError:
            pass
        return True

    def open_updates_dialog(self) -> None:
        window = tk.Toplevel(self._root)
        window.withdraw()
        window.title("Updates - MOON ANCHOR")
        window.configure(bg=BG)
        window.transient(self._root)
        window.resizable(True, True)
        window.minsize(640, 540)
        content = tk.Frame(window, bg=BG)
        content.pack(fill="both", expand=True, padx=24, pady=20)
        tk.Label(
            content,
            text="Updates",
            bg=BG,
            fg=TEXT,
            font=(self._heading, 17, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            content,
            text=(
                "Check for a newer MOON ANCHOR release and manage mod "
                "update sources."
            ),
            bg=BG,
            fg=MUTED,
            font=(self._body, 10),
            anchor="w",
        ).pack(fill="x", pady=(2, 0))

        app_card = tk.Frame(
            content,
            bg=SURFACE,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        app_card.pack(fill="x", pady=(14, 0))
        app_inner = tk.Frame(app_card, bg=SURFACE)
        app_inner.pack(fill="x", padx=16, pady=14)
        tk.Label(
            app_inner,
            text="MOON ANCHOR APPLICATION",
            bg=SURFACE,
            fg=MUTED,
            font=(self._mono, 8),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            app_inner,
            text=f"Current version: v{__version__}",
            bg=SURFACE,
            fg=TEXT,
            font=(self._body, 10),
            anchor="w",
        ).pack(fill="x", pady=(6, 0))
        app_status_var = tk.StringVar(
            master=window,
            value="Select Check now to look for an application update.",
        )
        app_status_label = tk.Label(
            app_inner,
            textvariable=app_status_var,
            bg=SURFACE,
            fg=MUTED,
            font=(self._body, 10),
            anchor="w",
            justify="left",
            wraplength=570,
        )
        app_status_label.pack(fill="x", pady=(6, 0))
        app_buttons = tk.Frame(app_inner, bg=SURFACE)
        app_buttons.pack(fill="x", pady=(10, 0))
        app_check_btn = ttk.Button(
            app_buttons,
            text="Check now",
            style="Secondary.TButton",
            command=lambda: check_app_now(),
        )
        app_check_btn.pack(side="left")
        app_install_btn = ttk.Button(
            app_buttons,
            text="Install update",
            style="Primary.TButton",
            state="disabled",
            command=lambda: install_app_now(),
        )
        app_install_btn.pack(side="left", padx=(10, 0))
        auto_var = tk.BooleanVar(
            master=window, value=self._settings.auto_check_updates
        )

        def toggle_auto_check() -> None:
            desired = bool(auto_var.get())
            candidate = updater_module.AppSettings(
                auto_check_updates=desired,
                mod_catalog_url=self._settings.mod_catalog_url,
            )
            if not self._save_settings(candidate, parent=window):
                auto_var.set(self._settings.auto_check_updates)

        tk.Checkbutton(
            app_inner,
            text=(
                "Check for updates automatically when MOON ANCHOR starts"
            ),
            variable=auto_var,
            command=toggle_auto_check,
            bg=SURFACE,
            fg=TEXT,
            activebackground=SURFACE,
            activeforeground=TEXT,
            selectcolor=SURFACE_ALT,
            highlightthickness=0,
            bd=0,
            font=(self._body, 10),
            anchor="w",
            justify="left",
        ).pack(fill="x", pady=(10, 0))

        def close_dialog() -> None:
            if window.winfo_exists():
                window.destroy()

        close_button = ttk.Button(
            content,
            text="Close",
            style="Secondary.TButton",
            command=close_dialog,
        )
        close_button.pack(side="bottom", anchor="e", pady=(8, 0))
        mod_card = tk.Frame(
            content,
            bg=SURFACE,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        mod_card.pack(fill="both", expand=True, pady=(14, 10))
        mod_inner = tk.Frame(mod_card, bg=SURFACE)
        mod_inner.pack(fill="both", expand=True, padx=16, pady=14)
        tk.Label(
            mod_inner,
            text="MOD UPDATES",
            bg=SURFACE,
            fg=MUTED,
            font=(self._mono, 8),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            mod_inner,
            text=(
                "Optional static mod catalog URL (https) for one-click "
                "updates. You can also select an installed mod in the main "
                "window and use Update selected... with a downloaded "
                ".moonmod file."
            ),
            bg=SURFACE,
            fg=MUTED,
            font=(self._body, 10),
            anchor="w",
            justify="left",
            wraplength=570,
        ).pack(fill="x", pady=(6, 0))
        catalog_var = tk.StringVar(
            master=window, value=self._settings.mod_catalog_url or ""
        )
        entry_row = tk.Frame(mod_inner, bg=SURFACE)
        entry_row.pack(fill="x", pady=(10, 0))
        catalog_entry = tk.Entry(
            entry_row,
            textvariable=catalog_var,
            bg=BG,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=ACCENT,
            font=(self._mono, 9),
        )
        catalog_entry.pack(side="left", fill="x", expand=True, ipady=6)
        mod_check_btn = ttk.Button(
            entry_row,
            text="Check mod updates",
            style="Secondary.TButton",
            command=lambda: check_mod_updates(),
        )
        mod_check_btn.pack(side="left", padx=(10, 0))
        mod_status_var = tk.StringVar(
            master=window,
            value="Enter a catalog URL to check installed mods for updates.",
        )
        mod_status_label = tk.Label(
            mod_inner,
            textvariable=mod_status_var,
            bg=SURFACE,
            fg=MUTED,
            font=(self._body, 10),
            anchor="w",
            justify="left",
            wraplength=570,
        )
        mod_status_label.pack(fill="x", pady=(8, 0))
        mod_buttons = tk.Frame(mod_inner, bg=SURFACE)
        mod_buttons.pack(side="bottom", fill="x", pady=(10, 0))
        update_mod_btn = ttk.Button(
            mod_buttons,
            text="Update selected mod...",
            style="Primary.TButton",
            state="disabled",
            command=lambda: update_catalog_mod(),
        )
        update_mod_btn.pack(side="left")
        list_frame = tk.Frame(mod_inner, bg=SURFACE)
        list_frame.pack(fill="both", expand=True, pady=(8, 0))
        mod_listbox = tk.Listbox(
            list_frame,
            bg=BG,
            fg=TEXT,
            selectbackground="#2b151b",
            selectforeground=TEXT,
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=ACCENT,
            relief="flat",
            font=(self._body, 10),
            height=4,
            activestyle="none",
            exportselection=False,
        )
        mod_scroll = ttk.Scrollbar(
            list_frame,
            orient="vertical",
            command=mod_listbox.yview,
            style="Mods.Vertical.TScrollbar",
        )
        mod_listbox.configure(yscrollcommand=mod_scroll.set)
        mod_scroll.pack(side="right", fill="y")
        mod_listbox.pack(side="left", fill="both", expand=True)
        dialog_state: dict[str, Any] = {"updates": [], "check": None}

        def check_app_now() -> None:
            if not window.winfo_exists():
                return
            app_check_btn.configure(state="disabled")
            app_install_btn.configure(state="disabled")
            app_status_label.configure(fg=MUTED)
            app_status_var.set("Checking GitHub Releases...")
            window.update_idletasks()
            try:
                check = updater_module.check_for_update()
            except updater_module.UpdateError as exc:
                app_status_label.configure(fg=ERROR)
                app_status_var.set(f"Could not check for updates: {exc}")
                app_check_btn.configure(state="normal")
                return
            dialog_state["check"] = check
            if check.update_available:
                app_status_label.configure(fg=GOLD)
                app_status_var.set(
                    f"Update available: v{check.latest_version} "
                    f"(you have v{check.current_version}, download "
                    f"{format_size(check.asset_size or 0)})."
                )
                app_install_btn.configure(state="normal")
            else:
                app_status_label.configure(fg=SUCCESS)
                app_status_var.set(
                    f"MOON ANCHOR {check.current_version} is up to date."
                )
            app_check_btn.configure(state="normal")

        def install_app_now() -> None:
            check = dialog_state.get("check")
            if check is None or not check.update_available:
                return
            self._install_app_update(check)

        def check_mod_updates() -> None:
            if not window.winfo_exists():
                return
            url = catalog_var.get().strip()
            if not url:
                mod_status_label.configure(fg=ERROR)
                mod_status_var.set("Enter a mod catalog https URL first.")
                return
            candidate = updater_module.AppSettings(
                auto_check_updates=self._settings.auto_check_updates,
                mod_catalog_url=url,
            )
            if not self._save_settings(candidate, parent=window):
                mod_status_label.configure(fg=ERROR)
                mod_status_var.set(
                    "Could not save the mod catalog URL; see the error."
                )
                return
            mod_check_btn.configure(state="disabled")
            update_mod_btn.configure(state="disabled")
            mod_status_label.configure(fg=MUTED)
            mod_status_var.set("Checking mod catalog...")
            window.update_idletasks()
            try:
                updates = self._session.check_mod_updates(url)
            except ManagerError as exc:
                dialog_state["updates"] = []
                mod_listbox.delete(0, "end")
                mod_status_label.configure(fg=ERROR)
                mod_status_var.set(str(exc))
                mod_check_btn.configure(state="normal")
                return
            mod_check_btn.configure(state="normal")
            dialog_state["updates"] = list(updates)
            mod_listbox.delete(0, "end")
            if not updates:
                mod_status_label.configure(fg=SUCCESS)
                mod_status_var.set(
                    "No updates found for installed mods in this catalog."
                )
                return
            for info in updates:
                version = info.available_version or "newer bundle"
                mod_listbox.insert(
                    "end",
                    f"{info.display_name} -> {version} "
                    f"({format_size(info.bundle_size)})",
                )
            mod_status_label.configure(fg=GOLD)
            mod_status_var.set(
                f"{len(updates)} mod update(s) available. Select one and "
                "choose Update selected mod..."
            )
            mod_listbox.selection_set(0)
            mod_listbox.see(0)
            update_mod_btn.configure(state="normal")

        def on_mod_select(_event: Any = None) -> None:
            state = (
                "normal"
                if mod_listbox.curselection()
                and dialog_state["updates"]
                else "disabled"
            )
            update_mod_btn.configure(state=state)

        mod_listbox.bind("<<ListboxSelect>>", on_mod_select)

        def update_catalog_mod() -> None:
            selection = mod_listbox.curselection()
            updates = dialog_state["updates"]
            if not selection or not updates:
                return
            info = updates[selection[0]]
            url = (
                self._settings.mod_catalog_url
                or catalog_var.get().strip()
            )
            window.destroy()
            if url:
                self.update_mod_from_catalog(url, info.mod_id)

        window.protocol("WM_DELETE_WINDOW", close_dialog)
        window.bind("<Escape>", lambda event: close_dialog())
        screen_w = self._root.winfo_screenwidth()
        screen_h = self._root.winfo_screenheight()
        width = min(700, screen_w - 60)
        height = min(640, screen_h - 100)
        self._center_dialog(window, width, height)
        window.deiconify()
        window.update_idletasks()
        _apply_dark_titlebar(window)
        close_button.focus_set()
        try:
            window.grab_set()
        except tk.TclError:
            pass
        self._root.wait_window(window)

    def _center_dialog(self, window: Any, width: int, height: int) -> None:
        self._root.update_idletasks()
        screen_w = self._root.winfo_screenwidth()
        screen_h = self._root.winfo_screenheight()
        if self._root.winfo_width() <= 1:
            x = (screen_w - width) // 2
            y = (screen_h - height) // 2
        else:
            x = (
                self._root.winfo_rootx()
                + (self._root.winfo_width() - width) // 2
            )
            y = (
                self._root.winfo_rooty()
                + (self._root.winfo_height() - height) // 2
            )
        x = max(0, min(x, max(0, screen_w - width)))
        y = max(0, min(y, max(0, screen_h - height - 40)))
        window.geometry(f"{width}x{height}+{x}+{y}")

    def _make_text_box(self, parent: Any, content: str) -> Any:
        box = tk.Frame(
            parent,
            bg=SURFACE,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        box.pack(fill="both", expand=True, pady=(14, 16))
        text = tk.Text(
            box,
            bg=SURFACE,
            fg=TEXT,
            relief="flat",
            bd=0,
            highlightthickness=0,
            wrap="char",
            font=(self._mono, 9),
            padx=14,
            pady=12,
            insertbackground=TEXT,
            selectbackground="#3a2028",
            selectforeground=TEXT,
        )
        scroll = ttk.Scrollbar(
            box,
            orient="vertical",
            command=text.yview,
            style="Mods.Vertical.TScrollbar",
        )
        text.configure(yscrollcommand=scroll.set)
        text.insert("1.0", content)
        text.configure(state="disabled")
        scroll.pack(side="right", fill="y", padx=(0, 1), pady=1)
        text.pack(side="left", fill="both", expand=True, padx=(1, 0), pady=1)
        return box

    def _show_plan_dialog(self, change: PreparedChange) -> bool:
        window = tk.Toplevel(self._root)
        window.withdraw()
        window.title(f"{change.window_title} - MOON ANCHOR")
        window.configure(bg=BG)
        window.transient(self._root)
        window.resizable(True, True)
        window.minsize(680, 480)
        content = tk.Frame(window, bg=BG)
        content.pack(fill="both", expand=True, padx=24, pady=20)
        tk.Label(
            content,
            text=change.title,
            bg=BG,
            fg=TEXT,
            font=(self._heading, 17, "bold"),
            anchor="w",
            justify="left",
        ).pack(fill="x")
        tk.Label(
            content,
            text=change.warning,
            bg=BG,
            fg=GOLD,
            font=(self._body, 10),
            anchor="w",
            justify="left",
            wraplength=660,
        ).pack(fill="x", pady=(8, 0))
        for note in change.notes:
            tk.Label(
                content,
                text=note,
                bg=BG,
                fg=MUTED,
                font=(self._body, 10),
                anchor="w",
                justify="left",
                wraplength=660,
            ).pack(fill="x", pady=(6, 0))
        result = {"confirmed": False}

        def cancel() -> None:
            window.destroy()

        def confirm() -> None:
            result["confirmed"] = True
            window.destroy()

        buttons = tk.Frame(content, bg=BG)
        buttons.pack(side="bottom", fill="x", pady=(10, 0))
        confirm_button = ttk.Button(
            buttons,
            text=change.confirm_label,
            style="Primary.TButton",
            command=confirm,
        )
        cancel_button = ttk.Button(
            buttons,
            text="Cancel",
            style="Secondary.TButton",
            command=cancel,
        )
        cancel_button.pack(side="right")
        confirm_button.pack(side="right", padx=(0, 10))
        self._make_text_box(content, "\n".join(change.plan_lines))
        window.protocol("WM_DELETE_WINDOW", cancel)
        window.bind("<Escape>", lambda event: cancel())
        screen_w = self._root.winfo_screenwidth()
        screen_h = self._root.winfo_screenheight()
        width = min(780, screen_w - 60)
        height = min(600, screen_h - 100)
        self._center_dialog(window, width, height)
        window.deiconify()
        window.update_idletasks()
        _apply_dark_titlebar(window)
        cancel_button.focus_set()
        try:
            window.grab_set()
        except tk.TclError:
            pass
        self._root.wait_window(window)
        return bool(result["confirmed"])

    def _show_report(self, title: str, heading: str, body: str) -> None:
        window = tk.Toplevel(self._root)
        window.withdraw()
        window.title(f"{title} - MOON ANCHOR")
        window.configure(bg=BG)
        window.transient(self._root)
        window.resizable(True, True)
        window.minsize(560, 360)
        content = tk.Frame(window, bg=BG)
        content.pack(fill="both", expand=True, padx=24, pady=20)
        tk.Label(
            content,
            text=heading,
            bg=BG,
            fg=TEXT,
            font=(self._heading, 17, "bold"),
            anchor="w",
            justify="left",
        ).pack(fill="x")
        def close() -> None:
            window.destroy()

        buttons = tk.Frame(content, bg=BG)
        buttons.pack(side="bottom", fill="x", pady=(10, 0))
        close_button = ttk.Button(
            buttons,
            text="Close",
            style="Primary.TButton",
            command=close,
        )
        close_button.pack(side="right")
        self._make_text_box(content, body)
        window.protocol("WM_DELETE_WINDOW", close)
        window.bind("<Escape>", lambda event: close())
        window.bind("<Return>", lambda event: close())
        screen_w = self._root.winfo_screenwidth()
        screen_h = self._root.winfo_screenheight()
        width = min(700, screen_w - 60)
        height = min(500, screen_h - 100)
        self._center_dialog(window, width, height)
        window.deiconify()
        window.update_idletasks()
        _apply_dark_titlebar(window)
        close_button.focus_set()
        try:
            window.grab_set()
        except tk.TclError:
            pass
        self._root.wait_window(window)


def _field_tree_label(kind: str, field: CreatorField) -> str:
    text = field.display_path if kind == "dataasset" else field.path
    if field.array_index != 0:
        suffix = f"(array_index {field.array_index})"
        if suffix not in text:
            text = f"{text} {suffix}"
    return text


class ModCreatorWindow:
    """Tk window for editing supported asset parameters and exporting .moonmod."""

    def __init__(
        self,
        root: Any,
        session: ModCreatorSession | None = None,
        *,
        project: WorkbenchProject | None = None,
        standalone: bool = False,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        if project is not None:
            if not isinstance(project, WorkbenchProject):
                raise CreatorError("project must be a WorkbenchProject")
            if session is not None and session is not project.session:
                raise CreatorError(
                    "session must be the project's creator session"
                )
            session = project.session
        if not isinstance(session, ModCreatorSession):
            raise CreatorError("a creator session or project is required")
        if tk is None or ttk is None or filedialog is None:
            detail = (
                str(_TK_IMPORT_ERROR)
                if _TK_IMPORT_ERROR
                else "Tk is unavailable"
            )
            raise GuiUnavailableError(f"desktop UI is not available ({detail})")
        self._root = root
        self._session = session
        self._project = project
        self._studio_preview = None
        self._browser_window: AssetBrowserWindow | None = None
        self._health_window: ProjectHealthWindow | None = None
        self._review_window: EditReviewWindow | None = None
        self._metadata_history_job: str | None = None
        self._recovery_job: str | None = None
        self._recovery_enabled = False
        self._standalone = standalone
        self._on_close = on_close
        self._window = root if standalone else tk.Toplevel(root)
        self._field_items: dict[str, str] = {}
        self._item_fields: dict[str, str] = {}
        self._selected_field_id: str | None = None
        self._editor_var: Any = None
        self._editor_control: str | None = None
        self._counter = 0
        self._syncing_selection = False
        self._closed = False
        try:
            default_family = str(
                tkfont.nametofont("TkDefaultFont").actual("family")
            )
        except Exception:
            default_family = "TkDefaultFont"
        self._heading = _pick_family(
            root,
            ("Bahnschrift", "Segoe UI Semibold", "Segoe UI"),
            default_family,
        )
        self._body = _pick_family(
            root,
            ("Segoe UI", "Noto Sans", "DejaVu Sans"),
            default_family,
        )
        self._mono = _pick_family(
            root,
            ("Cascadia Mono", "Consolas", "DejaVu Sans Mono"),
            "TkFixedFont",
        )
        self._configure_window()
        self._configure_style()
        self._build_layout()
        self._populate_initial_state()
        self._window.protocol("WM_DELETE_WINDOW", self.close)

    def exists(self) -> bool:
        try:
            return bool(self._window.winfo_exists())
        except tk.TclError:
            return False

    def show(self) -> None:
        if not self.exists():
            return
        try:
            self._window.deiconify()
            self._window.update_idletasks()
            _apply_dark_titlebar(self._window)
            self._window.lift()
            self._window.focus_set()
        except tk.TclError:
            pass

    def confirm_discard(self, action: str = "Close Mod Creator") -> bool:
        """Return true when pending edits or project changes may be discarded."""
        count = self._session.modified_count
        dirty = self._project is not None and self._project.dirty
        if (not count and not dirty) or messagebox is None:
            return True
        if count and dirty:
            detail = (
                f"{count} edit(s) are still loaded and the project has "
                "unsaved changes"
            )
        elif count:
            detail = f"{count} edit(s) are still loaded"
        else:
            detail = "The project has unsaved changes"
        return bool(
            messagebox.askyesno(
                "Discard changes?",
                f"{detail} that will be discarded. {action} anyway?",
                parent=self._window,
            )
        )

    def _cancel_metadata_history(self) -> None:
        if self._metadata_history_job is None:
            return
        try:
            self._window.after_cancel(self._metadata_history_job)
        except tk.TclError:
            pass
        self._metadata_history_job = None

    def close(self, *, confirm: bool = True) -> None:
        if self._closed:
            return
        if confirm and not self.confirm_discard():
            return
        self._cancel_metadata_history()
        self._cancel_recovery()
        if confirm and self._project is not None:
            try:
                self._project.discard_owned_recovery()
            except ProjectError:
                pass
        self._close_aux_windows()
        self._closed = True
        try:
            if self.exists():
                self._window.destroy()
        except tk.TclError:
            pass
        callback = self._on_close
        self._on_close = None
        if callback is not None:
            callback()

    def _configure_window(self) -> None:
        self._window.title("MOON ANCHOR Mod Creator")
        self._window.configure(bg=BG)
        self._window.geometry("1180x860")
        self._window.minsize(960, 700)
        icon = _load_photo(self._window, "logo.png")
        if icon is not None:
            self._icon = icon
            try:
                self._window.iconphoto(True, icon)
            except tk.TclError:
                pass

    def _configure_style(self) -> None:
        style = ttk.Style(self._window)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        heading = self._heading
        body = self._body
        style.configure(
            "CreatorPrimary.TButton",
            background=ACCENT,
            foreground=BG,
            bordercolor=ACCENT,
            lightcolor=ACCENT,
            darkcolor=ACCENT,
            focuscolor=BG,
            borderwidth=1,
            relief="flat",
            padding=(14, 7),
            font=(heading, 10, "bold"),
        )
        style.map(
            "CreatorPrimary.TButton",
            background=[
                ("disabled", "#4a242b"),
                ("pressed", "#e13e50"),
                ("active", ACCENT_HOVER),
            ],
            foreground=[("disabled", "#9b8186")],
            bordercolor=[
                ("disabled", "#4a242b"),
                ("pressed", "#e13e50"),
                ("active", ACCENT_HOVER),
            ],
            lightcolor=[
                ("disabled", "#4a242b"),
                ("pressed", "#e13e50"),
                ("active", ACCENT_HOVER),
            ],
            darkcolor=[
                ("disabled", "#4a242b"),
                ("pressed", "#e13e50"),
                ("active", ACCENT_HOVER),
            ],
        )
        for name, foreground, border in (
            ("CreatorSecondary.TButton", TEXT, BORDER),
            ("CreatorDanger.TButton", "#ff9aa3", "#5b2c34"),
        ):
            style.configure(
                name,
                background=SURFACE_ALT,
                foreground=foreground,
                bordercolor=border,
                lightcolor=SURFACE_ALT,
                darkcolor=SURFACE_ALT,
                focuscolor=BG,
                borderwidth=1,
                relief="flat",
                padding=(12, 6),
                font=(body, 10),
            )
            style.map(
                name,
                background=[
                    ("disabled", SURFACE_ALT),
                    ("pressed", "#1f1f29"),
                    ("active", "#1f1f29"),
                ],
                foreground=[
                    ("disabled", "#615f68"),
                    ("active", TEXT),
                    ("pressed", TEXT),
                ],
                bordercolor=[
                    ("disabled", "#202029"),
                    ("active", "#4b4b5a"),
                    ("pressed", "#4b4b5a"),
                ],
                lightcolor=[
                    ("disabled", SURFACE_ALT),
                    ("pressed", "#1f1f29"),
                    ("active", "#1f1f29"),
                ],
                darkcolor=[
                    ("disabled", SURFACE_ALT),
                    ("pressed", "#1f1f29"),
                    ("active", "#1f1f29"),
                ],
            )
        style.configure(
            "Creator.Treeview",
            background=SURFACE,
            fieldbackground=SURFACE,
            foreground=TEXT,
            bordercolor=SURFACE,
            lightcolor=SURFACE,
            darkcolor=SURFACE,
            borderwidth=0,
            relief="flat",
            rowheight=28,
            font=(body, 9),
        )
        style.map(
            "Creator.Treeview",
            background=[("selected", "#2b151b")],
            foreground=[("selected", TEXT)],
        )
        style.configure(
            "Creator.Treeview.Heading",
            background="#0c0c12",
            foreground=MUTED,
            bordercolor=BORDER,
            lightcolor="#0c0c12",
            darkcolor="#0c0c12",
            relief="flat",
            borderwidth=0,
            padding=(8, 7),
            font=(self._mono, 8, "bold"),
        )
        style.map(
            "Creator.Treeview.Heading",
            background=[("active", SURFACE_ALT)],
            foreground=[("active", TEXT)],
        )
        style.configure(
            "Creator.Vertical.TScrollbar",
            background=SURFACE_ALT,
            troughcolor=SURFACE,
            bordercolor=SURFACE,
            lightcolor=SURFACE_ALT,
            darkcolor=SURFACE_ALT,
            arrowcolor=MUTED,
            gripcount=0,
            relief="flat",
            borderwidth=0,
        )
        style.map(
            "Creator.Vertical.TScrollbar",
            background=[("active", "#2c2c38")],
            arrowcolor=[("active", TEXT)],
        )
        style.configure(
            "Creator.TEntry",
            fieldbackground=SURFACE_ALT,
            foreground=TEXT,
            insertcolor=TEXT,
            bordercolor=BORDER,
            lightcolor=BORDER,
            darkcolor=BORDER,
            padding=(6, 5),
            font=(self._mono, 9),
        )
        style.map(
            "Creator.TEntry",
            fieldbackground=[("disabled", SURFACE)],
            foreground=[("disabled", MUTED)],
            bordercolor=[("focus", ACCENT)],
        )
        style.configure(
            "Creator.TCheckbutton",
            background=SURFACE_ALT,
            foreground=TEXT,
            font=(body, 10),
            focuscolor=BG,
        )
        style.map(
            "Creator.TCheckbutton",
            background=[("active", SURFACE_ALT)],
            foreground=[("active", TEXT)],
        )
        style.configure(
            "Creator.TNotebook",
            background=SURFACE,
            borderwidth=0,
            tabmargins=(0, 0, 0, 0),
        )
        style.configure(
            "Creator.TNotebook.Tab",
            background=SURFACE_ALT,
            foreground=MUTED,
            padding=(12, 6),
            font=(body, 9),
        )
        style.map(
            "Creator.TNotebook.Tab",
            background=[("selected", "#0c0c12")],
            foreground=[("selected", TEXT)],
        )

    def _build_layout(self) -> None:
        header = tk.Frame(self._window, bg=BG)
        header.pack(fill="x", padx=22, pady=(16, 6))
        tk.Label(
            header,
            text="Mod Creator",
            bg=BG,
            fg=TEXT,
            font=(self._heading, 19, "bold"),
            anchor="w",
        ).pack(anchor="w")
        tk.Label(
            header,
            text=(
                "Edit supported local DataTable and DataAsset parameters, "
                "then export a .moonmod bundle. Editing and exporting never "
                "modify game files or install the mod."
            ),
            bg=BG,
            fg=MUTED,
            font=(self._body, 10),
            anchor="w",
            justify="left",
            wraplength=1080,
        ).pack(anchor="w", pady=(2, 0))
        if self._project is not None:
            self._build_project_bar(header)
        body = tk.Frame(self._window, bg=BG)
        body.pack(fill="both", expand=True, padx=22, pady=(6, 12))
        self._build_asset_card(body)
        self._build_metadata_card(body)
        self._build_bottom_panel(body)
        self._build_parameters_card(body)

    def _build_project_bar(self, header: Any) -> None:
        bar = tk.Frame(header, bg=BG)
        bar.pack(fill="x", pady=(8, 0))
        self._project_path_var = tk.StringVar(
            master=self._window, value=self._project_path_text()
        )
        tk.Label(
            bar,
            textvariable=self._project_path_var,
            bg=BG,
            fg=MUTED,
            font=(self._mono, 8),
            anchor="w",
        ).pack(side="left", fill="x", expand=True)
        self._redo_button = ttk.Button(
            bar,
            text="Redo",
            style="CreatorSecondary.TButton",
            command=self.redo_project,
            state="disabled",
        )
        self._redo_button.pack(side="right")
        self._undo_button = ttk.Button(
            bar,
            text="Undo",
            style="CreatorSecondary.TButton",
            command=self.undo_project,
            state="disabled",
        )
        self._undo_button.pack(side="right", padx=(0, 6))
        save_as = ttk.Button(
            bar,
            text="Save As",
            style="CreatorSecondary.TButton",
            command=self.save_project_as,
        )
        save_as.pack(side="right", padx=(0, 6))
        save = ttk.Button(
            bar,
            text="Save",
            style="CreatorSecondary.TButton",
            command=self.save_project,
        )
        save.pack(side="right", padx=(0, 6))
        open_button = ttk.Button(
            bar,
            text="Open",
            style="CreatorSecondary.TButton",
            command=self.open_project,
        )
        open_button.pack(side="right", padx=(0, 6))
        new = ttk.Button(
            bar,
            text="New project",
            style="CreatorSecondary.TButton",
            command=self.new_project,
        )
        new.pack(side="right", padx=(0, 6))
        health_row = tk.Frame(header, bg=BG)
        health_row.pack(fill="x", pady=(4, 0))
        self._health_var = tk.StringVar(master=self._window, value="")
        self._health_label = tk.Label(
            health_row,
            textvariable=self._health_var,
            bg=BG,
            fg=MUTED,
            font=(self._mono, 8),
            anchor="w",
        )
        self._health_label.pack(side="left", fill="x", expand=True)
        review = ttk.Button(
            health_row,
            text="Review edits",
            style="CreatorSecondary.TButton",
            command=self.open_edit_review,
        )
        review.pack(side="right")
        from .studio_preview import studio_preview_available
        studio_row = tk.Frame(header, bg=BG)
        studio_row.pack(fill="x", pady=(4, 0))
        studio_available = studio_preview_available()
        ttk.Button(
            studio_row, text="Studio preview", style="CreatorSecondary.TButton",
            command=self.open_studio_preview,
            state="normal" if studio_available else "disabled",
        ).pack(side="left", padx=(0, 8))
        tk.Label(
            studio_row,
            text=("Read-only Spine 3.8 JSON, atlas and image preview" if studio_available
                  else "Studio resources unavailable. Run creator --check-studio to verify the package."),
            bg=BG, fg=MUTED, anchor="w", font=(self._mono, 8),
        ).pack(side="left", fill="x", expand=True)
        health = ttk.Button(
            health_row,
            text="Health",
            style="CreatorSecondary.TButton",
            command=self.open_project_health,
        )
        health.pack(side="right", padx=(0, 6))

    def open_studio_preview(self) -> None:
        """Open a read-only preview of explicitly selected synthetic files."""
        from .studio_preview import PreviewError, PreviewSession, read_selection

        paths = filedialog.askopenfilenames(
            parent=self._window, title="Select synthetic Studio JSON, atlas and image pages",
            filetypes=(("Studio inputs", "*.json *.atlas *.png *.jpg *.jpeg *.webp"),
                       ("All files", "*.*")),
        )
        if not paths:
            return
        if not messagebox.askyesno(
            "Read-only Studio preview",
            "Open snapshots of these selected synthetic files in your browser? "
            "They will be available to a temporary loopback preview for up to 15 minutes. "
            "No project or export files will be changed.",
            parent=self._window,
        ):
            return
        try:
            preview = PreviewSession(read_selection(paths))
        except (PreviewError, OSError) as exc:
            messagebox.showerror("Studio preview", str(exc), parent=self._window)
            return
        if self._studio_preview is not None:
            self._studio_preview.close()
        self._studio_preview = preview
        try:
            opened = webbrowser.open(preview.url)
        except (OSError, webbrowser.Error):
            opened = False
        if not opened:
            preview.close()
            self._studio_preview = None
            messagebox.showerror("Studio preview", "Could not open a browser.", parent=self._window)

    def _project_path_text(self) -> str:
        if self._project is None:
            return ""
        path = self._project.path
        if path is None:
            return "Untitled project"
        marker = " *" if self._project.dirty else ""
        return f"Project: {path}{marker}"

    def _refresh_project_state(self) -> None:
        project = self._project
        if project is None:
            return
        self._project_path_var.set(self._project_path_text())
        self._undo_button.configure(
            state="normal" if project.can_undo else "disabled"
        )
        self._redo_button.configure(
            state="normal" if project.can_redo else "disabled"
        )
        if hasattr(self, "_preset_combo"):
            names = tuple(preset.name for preset in project.presets())
            self._preset_combo.configure(values=names)
            if self._preset_var.get() not in names:
                self._preset_var.set(names[0] if names else "")
            self._apply_preset_button.configure(
                state="normal" if names else "disabled"
            )
        if hasattr(self, "_health_var"):
            health = project.health()
            self._health_var.set("Project health: " + health.summary())
            self._health_label.configure(
                fg=SUCCESS if health.ok else ERROR
            )
        if not project.dirty:
            try:
                project.discard_recovery_if_clean()
            except ProjectError:
                pass
        self._schedule_recovery()
        for window in (self._health_window, self._review_window):
            if window is not None and window.exists():
                window.refresh()

    def _adopt_project(self, project: WorkbenchProject) -> None:
        self._cancel_metadata_history()
        self._cancel_recovery()
        self._recovery_enabled = False
        self._close_aux_windows()
        self._project = project
        self._session = project.session
        metadata = project.metadata
        self._mod_id_var.set(metadata.mod_id)
        self._title_var.set(metadata.title)
        self._description_var.set(metadata.description)
        self._asset_file_var.set("")
        self._asset_target_var.set("")
        self._asset_error_var.set("")
        self._rebuild_tree()
        self._refresh_manifest_preview()
        self._refresh_project_state()
        if project.path is None:
            self._set_status("Created a new Workbench project.", "ok")
        else:
            self._set_status(f"Opened project {project.path}.", "ok")
        self._recovery_enabled = True
        self._schedule_recovery()

    def _confirm_project_discard(self, action: str) -> bool:
        if self._project is None or not self._project.dirty:
            return True
        return bool(
            messagebox.askyesno(
                "Discard project changes?",
                f"{action} and discard unsaved changes to the current "
                "project?",
                parent=self._window,
            )
        )

    def new_project(self) -> None:
        if self._project is None:
            return
        if not self._confirm_project_discard("Create a new project"):
            return
        previous = self._project
        project = WorkbenchProject.create(
            repak_path=self._session.repak_path,
            env=self._session.env,
        )
        self._adopt_project(project)
        self._discard_owned_recovery_for(previous)

    def open_project(self) -> None:
        if self._project is None:
            return
        if not self._confirm_project_discard("Open another project"):
            return
        path = filedialog.askopenfilename(
            parent=self._window,
            title="Open Workbench project",
            filetypes=(
                ("MOON ANCHOR project", "*.moonproject"),
                ("JSON files", "*.json"),
                ("All files", "*.*"),
            ),
        )
        if not path:
            return
        self._open_project_path(path)

    def _open_project_path(self, path: str | os.PathLike[str]) -> bool:
        previous = self._project
        try:
            project = WorkbenchProject.load(
                path,
                repak_path=self._session.repak_path,
                env=self._session.env,
            )
        except (ProjectError, ValueError, OSError) as exc:
            messagebox.showerror(
                "Open project", str(exc), parent=self._window
            )
            return False
        project = self._resolve_recovery(project)
        self._adopt_project(project)
        if previous is not None and previous is not project:
            old_recovery = previous.recovery_path()
            new_recovery = project.recovery_path()
            same_recovery = (
                old_recovery is not None
                and new_recovery is not None
                and _same_path(old_recovery, new_recovery)
            )
            if not same_recovery:
                self._discard_owned_recovery_for(previous)
        return True

    def _discard_owned_recovery_for(
        self, project: WorkbenchProject | None
    ) -> None:
        if project is None:
            return
        try:
            project.discard_owned_recovery()
        except ProjectError as exc:
            self._set_status(str(exc), "error")

    def _resolve_recovery(
        self, project: WorkbenchProject
    ) -> WorkbenchProject:
        info = project.recovery
        if info is None:
            return project
        if info.status == RECOVERY_AVAILABLE:
            when = f" from {info.saved_at}" if info.saved_at else ""
            if messagebox.askyesno(
                "Recover unsaved changes?",
                f"A recovery snapshot{when} exists for "
                f"{project.path}.\n\nRecover the unsaved changes? The saved "
                "project file is not modified until you save.",
                parent=self._window,
            ):
                try:
                    return project.recover()
                except ProjectError as exc:
                    messagebox.showerror(
                        "Recovery", str(exc), parent=self._window
                    )
                    return project
            self._dismiss_recovery(project)
            return project
        if messagebox.askyesno(
            "Recovery snapshot",
            f"{info.detail}\n\nDiscard this recovery snapshot?",
            parent=self._window,
        ):
            self._dismiss_recovery(project)
        return project

    def _dismiss_recovery(self, project: WorkbenchProject) -> None:
        try:
            project.dismiss_recovery()
        except ProjectError as exc:
            messagebox.showerror(
                "Recovery", str(exc), parent=self._window
            )

    def _cancel_recovery(self) -> None:
        if self._recovery_job is None:
            return
        try:
            self._window.after_cancel(self._recovery_job)
        except tk.TclError:
            pass
        self._recovery_job = None

    def _schedule_recovery(self) -> None:
        self._cancel_recovery()
        if not self._recovery_enabled or self._closed:
            return
        project = self._project
        if project is None or project.path is None or not project.dirty:
            return
        self._recovery_job = self._window.after(1200, self._write_recovery)

    def _write_recovery(self) -> None:
        self._recovery_job = None
        if self._closed:
            return
        project = self._project
        if project is None or project.path is None or not project.dirty:
            return
        try:
            project.write_recovery()
        except (ProjectError, OSError, ValueError) as exc:
            self._set_status(
                f"Could not write a recovery snapshot: {exc}", "error"
            )

    def _close_aux_windows(self) -> None:
        if self._studio_preview is not None:
            self._studio_preview.close()
            self._studio_preview = None
        for name in ("_health_window", "_review_window"):
            window = getattr(self, name)
            if window is not None and window.exists():
                window.close()
            setattr(self, name, None)

    def open_project_health(self) -> None:
        if self._project is None:
            return
        if self._health_window is not None and self._health_window.exists():
            self._health_window.refresh()
            self._health_window.show()
            return
        self._health_window = ProjectHealthWindow(
            self._window,
            self._project,
            on_relink=self.relink_asset,
            on_review=self.open_edit_review,
        )
        self._health_window.show()

    def open_edit_review(self, key: str | None = None) -> None:
        if self._project is None:
            return
        if self._review_window is not None and self._review_window.exists():
            self._review_window.refresh(key)
            self._review_window.show()
            return
        self._review_window = EditReviewWindow(
            self._window,
            self._project,
            on_change=self._after_edit_review,
        )
        self._review_window.show(key)

    def _after_edit_review(self) -> None:
        self._rebuild_tree()
        self._refresh_manifest_preview()
        self._refresh_project_state()

    def relink_asset(self, target: str) -> bool:
        if self._project is None:
            return False
        suffix = Path(target).suffix.casefold()
        if suffix == ".locres":
            filetypes = (
                ("Localization files", "*.locres"),
                ("All files", "*.*"),
            )
        else:
            filetypes = (
                ("Unreal asset files", "*.uasset"),
                ("All files", "*.*"),
            )
        path = filedialog.askopenfilename(
            parent=self._window,
            title=f"Relink {target}",
            filetypes=filetypes,
        )
        if not path:
            return False
        return self._relink_asset_path(target, path)

    def _relink_detail(self, preview: Any) -> str:
        lines = [preview.summary(), ""]
        for name in sorted(
            set(preview.expected_files) | set(preview.actual_files)
        ):
            saved = preview.expected_files.get(name, "(missing)")
            current = preview.actual_files.get(name, "(missing)")
            lines.append(name)
            lines.append(f"  saved:   {saved}")
            lines.append(f"  current: {current}")
        return "\n".join(lines)
    def _relink_asset_path(self, target: str, path: str) -> bool:
        assert self._project is not None
        try:
            preview = self._project.preview_relink_file(target, path)
        except ProjectError as exc:
            messagebox.showerror(
                "Relink asset", str(exc), parent=self._window
            )
            return False
        if not preview.loadable:
            messagebox.showerror(
                "Relink asset",
                preview.error or "The selected file cannot be loaded.",
                parent=self._window,
            )
            return False
        accept_changed = False
        if not preview.exact_match:
            if not messagebox.askyesno(
                "Changed asset content",
                self._relink_detail(preview)
                + "\n\nAccept the changed content? Existing edits are kept "
                "and will be flagged for review.",
                parent=self._window,
            ):
                return False
            accept_changed = True
        try:
            self._project.relink_asset_file(
                target, path, accept_changed=accept_changed
            )
        except (ProjectError, ValueError, OSError) as exc:
            messagebox.showerror(
                "Relink asset", str(exc), parent=self._window
            )
            return False
        self._rebuild_tree()
        self._refresh_manifest_preview()
        self._refresh_project_state()
        if accept_changed:
            self._set_status(
                f"Relinked {target}; changed content was accepted and "
                "affected edits are flagged for review.",
                "info",
            )
        else:
            self._set_status(f"Relinked {target} from {path}.", "ok")
        return True

    def _existing_asset_target(self, target: str) -> str | None:
        if self._project is None:
            return None
        folded = target.casefold()
        return next(
            (
                asset.target
                for asset in self._project.assets()
                if asset.target.casefold() == folded
            ),
            None,
        )

    def _project_asset_info(self, target: str) -> Any:
        return next(
            item for item in self._session.assets() if item.target == target
        )

    def _load_project_asset_file(
        self, file_text: str, target_text: str
    ) -> Any | None:
        assert self._project is not None
        effective = target_text or derive_target_path(file_text)
        existing = self._existing_asset_target(effective)
        if existing is not None:
            if not self._relink_asset_path(existing, file_text):
                return None
            return self._project_asset_info(existing)
        asset = self._project.add_asset_file(
            file_text, target=target_text or None
        )
        return self._project_asset_info(asset.target)

    def _load_project_asset_bundle(
        self,
        target: str,
        bundle: Any,
        cache_root: str | os.PathLike[str],
        cache_asset_path: str | None,
    ) -> Any | None:
        assert self._project is not None
        existing = self._existing_asset_target(target)
        if existing is not None:
            preview = self._project.preview_relink_bundle(
                existing,
                bundle,
                cache_root=cache_root,
                cache_asset_path=cache_asset_path,
            )
            if not preview.loadable:
                raise ProjectError(
                    preview.error or "The selected bundle cannot be loaded."
                )
            accept_changed = False
            if not preview.exact_match:
                if not messagebox.askyesno(
                    "Changed asset content",
                    self._relink_detail(preview)
                    + "\n\nAccept the changed content? Existing edits are "
                    "kept and will be flagged for review.",
                    parent=self._window,
                ):
                    return None
                accept_changed = True
            self._project.relink_asset_bundle(
                existing,
                bundle,
                cache_root=cache_root,
                cache_asset_path=cache_asset_path,
                accept_changed=accept_changed,
            )
            return self._project_asset_info(existing)
        asset = self._project.add_asset_bundle(
            target,
            bundle,
            cache_root=cache_root,
            cache_asset_path=cache_asset_path,
        )
        return self._project_asset_info(asset.target)
    def save_project(self) -> None:
        if self._project is None:
            return
        if self._project.path is None:
            self.save_project_as()
            return
        try:
            path = self._project.save()
        except (ProjectError, ValueError, OSError) as exc:
            messagebox.showerror(
                "Save project", str(exc), parent=self._window
            )
            return
        self._refresh_project_state()
        self._set_status(f"Saved project {path}.", "ok")

    def save_project_as(self) -> None:
        if self._project is None:
            return
        path = filedialog.asksaveasfilename(
            parent=self._window,
            title="Save Workbench project",
            defaultextension=".moonproject",
            filetypes=(
                ("MOON ANCHOR project", "*.moonproject"),
                ("All files", "*.*"),
            ),
        )
        if not path:
            return
        try:
            saved = self._project.save(path, overwrite=True)
        except (ProjectError, ValueError, OSError) as exc:
            messagebox.showerror(
                "Save project", str(exc), parent=self._window
            )
            return
        self._refresh_project_state()
        self._set_status(f"Saved project {saved}.", "ok")

    def _after_project_restore(self, action: str) -> None:
        assert self._project is not None
        metadata = self._project.metadata
        self._mod_id_var.set(metadata.mod_id)
        self._title_var.set(metadata.title)
        self._description_var.set(metadata.description)
        self._rebuild_tree()
        self._refresh_manifest_preview()
        self._refresh_project_state()
        self._set_status(action, "info")

    def undo_project(self) -> None:
        if self._project is not None and self._project.undo():
            self._after_project_restore("Undid the last project change.")

    def redo_project(self) -> None:
        if self._project is not None and self._project.redo():
            self._after_project_restore("Redid the last project change.")

    def _build_asset_card(self, body: Any) -> None:
        card = tk.Frame(
            body,
            bg=SURFACE,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        card.pack(fill="x")
        tk.Label(
            card,
            text=(
                "LOCAL ASSET - .uasset with its matching .uexp beside it, "
                "or .locres"
            ),
            bg=SURFACE,
            fg=MUTED,
            font=(self._mono, 8),
            anchor="w",
        ).pack(fill="x", padx=14, pady=(9, 3))
        self._asset_file_var = tk.StringVar(master=self._window, value="")
        self._asset_target_var = tk.StringVar(master=self._window, value="")
        self._asset_error_var = tk.StringVar(master=self._window, value="")
        row1 = tk.Frame(card, bg=SURFACE)
        row1.pack(fill="x", padx=14, pady=(0, 4))
        tk.Label(
            row1,
            text="Asset file",
            bg=SURFACE,
            fg=TEXT,
            font=(self._body, 9),
            width=10,
            anchor="w",
        ).pack(side="left")
        self._browse_asset_button = ttk.Button(
            row1,
            text="Browse",
            style="CreatorSecondary.TButton",
            command=self.browse_asset_file,
        )
        self._browse_asset_button.pack(side="right")
        self._asset_file_entry = ttk.Entry(
            row1,
            textvariable=self._asset_file_var,
            style="Creator.TEntry",
        )
        self._asset_file_entry.pack(
            side="left", fill="x", expand=True, padx=(6, 8)
        )
        row2 = tk.Frame(card, bg=SURFACE)
        row2.pack(fill="x", padx=14, pady=(0, 4))
        tk.Label(
            row2,
            text="Target path",
            bg=SURFACE,
            fg=TEXT,
            font=(self._body, 9),
            width=10,
            anchor="w",
        ).pack(side="left")
        self._add_asset_button = ttk.Button(
            row2,
            text="Add asset",
            style="CreatorPrimary.TButton",
            command=self.add_asset,
        )
        self._add_asset_button.pack(side="right")
        self._browse_assets_button = ttk.Button(
            row2,
            text="Asset browser",
            style="CreatorSecondary.TButton",
            command=self.open_asset_browser,
        )
        self._browse_assets_button.pack(side="right", padx=(0, 8))
        self._asset_target_entry = ttk.Entry(
            row2,
            textvariable=self._asset_target_var,
            style="Creator.TEntry",
        )
        self._asset_target_entry.pack(
            side="left", fill="x", expand=True, padx=(6, 8)
        )
        tk.Label(
            card,
            textvariable=self._asset_error_var,
            bg=SURFACE,
            fg=ERROR,
            font=(self._body, 9),
            anchor="w",
            justify="left",
            wraplength=1080,
        ).pack(fill="x", padx=14, pady=(0, 8))

    def _build_metadata_card(self, body: Any) -> None:
        card = tk.Frame(
            body,
            bg=SURFACE,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        card.pack(fill="x", pady=(8, 0))
        tk.Label(
            card,
            text="MOD METADATA",
            bg=SURFACE,
            fg=MUTED,
            font=(self._mono, 8),
            anchor="w",
        ).pack(fill="x", padx=14, pady=(9, 3))
        meta = self._session.metadata
        self._mod_id_var = tk.StringVar(
            master=self._window, value=meta.mod_id
        )
        self._title_var = tk.StringVar(master=self._window, value=meta.title)
        self._description_var = tk.StringVar(
            master=self._window, value=meta.description
        )
        grid = tk.Frame(card, bg=SURFACE)
        grid.pack(fill="x", padx=14, pady=(0, 4))
        grid.grid_columnconfigure(1, weight=1)
        grid.grid_columnconfigure(4, weight=2)
        tk.Label(
            grid,
            text="Mod ID",
            bg=SURFACE,
            fg=TEXT,
            font=(self._body, 9),
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=(0, 6))
        self._mod_id_entry = ttk.Entry(
            grid, textvariable=self._mod_id_var, style="Creator.TEntry"
        )
        self._mod_id_entry.grid(
            row=0, column=1, sticky="ew", padx=(0, 14)
        )
        tk.Label(
            grid,
            text="Title",
            bg=SURFACE,
            fg=TEXT,
            font=(self._body, 9),
            anchor="w",
        ).grid(row=0, column=3, sticky="w", padx=(0, 6))
        self._title_entry = ttk.Entry(
            grid, textvariable=self._title_var, style="Creator.TEntry"
        )
        self._title_entry.grid(row=0, column=4, sticky="ew")
        tk.Label(
            grid,
            text="Description",
            bg=SURFACE,
            fg=TEXT,
            font=(self._body, 9),
            anchor="w",
        ).grid(row=1, column=0, sticky="w", padx=(0, 6), pady=(6, 0))
        self._description_entry = ttk.Entry(
            grid, textvariable=self._description_var, style="Creator.TEntry"
        )
        self._description_entry.grid(
            row=1, column=1, columnspan=4, sticky="ew", pady=(6, 0)
        )
        tk.Label(
            card,
            text=(
                "Mod ID uses lowercase letters, digits, and hyphens "
                "(for example my-first-mod). Title and description are "
                "required and must be 1 to 2000 characters."
            ),
            bg=SURFACE,
            fg=MUTED,
            font=(self._body, 8),
            anchor="w",
            justify="left",
            wraplength=1080,
        ).pack(fill="x", padx=14, pady=(0, 8))

    def _build_parameters_card(self, body: Any) -> None:
        card = tk.Frame(
            body,
            bg=SURFACE,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        card.pack(fill="both", expand=True, pady=(8, 0))
        tk.Label(
            card,
            text=(
                "PARAMETERS — select an editable field below; unsupported "
                "fields are listed with a reason"
            ),
            bg=SURFACE,
            fg=MUTED,
            font=(self._mono, 8),
            anchor="w",
        ).pack(fill="x", padx=14, pady=(9, 4))
        tree_frame = tk.Frame(card, bg=SURFACE)
        tree_frame.pack(fill="both", expand=True, padx=12, pady=(0, 6))
        self._tree = ttk.Treeview(
            tree_frame,
            columns=("type", "original", "current", "status"),
            show="tree headings",
            style="Creator.Treeview",
            selectmode="browse",
            height=9,
        )
        self._tree.heading("#0", text="LOCATION", anchor="w")
        self._tree.heading("type", text="TYPE", anchor="w")
        self._tree.heading("original", text="ORIGINAL", anchor="w")
        self._tree.heading("current", text="CURRENT", anchor="w")
        self._tree.heading("status", text="STATUS", anchor="w")
        self._tree.column(
            "#0", width=390, minwidth=220, stretch=True, anchor="w"
        )
        self._tree.column(
            "type", width=150, minwidth=100, stretch=False, anchor="w"
        )
        self._tree.column(
            "original", width=150, minwidth=90, stretch=False, anchor="w"
        )
        self._tree.column(
            "current", width=150, minwidth=90, stretch=False, anchor="w"
        )
        self._tree.column(
            "status", width=95, minwidth=80, stretch=False, anchor="w"
        )
        self._tree.tag_configure("group", foreground=GOLD)
        self._tree.tag_configure("modified", foreground=GOLD)
        self._tree.tag_configure("unsupported", foreground=MUTED)
        scroll = ttk.Scrollbar(
            tree_frame,
            orient="vertical",
            command=self._tree.yview,
            style="Creator.Vertical.TScrollbar",
        )
        self._tree.configure(yscrollcommand=scroll.set)
        self._tree.pack(
            side="left", fill="both", expand=True, padx=(1, 0), pady=1
        )
        scroll.pack(side="right", fill="y", padx=(0, 1), pady=1)
        self._tree.bind("<<TreeviewSelect>>", self._on_tree_select)

        detail = tk.Frame(
            card,
            bg=SURFACE_ALT,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        detail.pack(fill="x", padx=12, pady=(0, 10))
        inner = tk.Frame(detail, bg=SURFACE_ALT)
        inner.pack(fill="x", padx=10, pady=8)
        self._selected_path_var = tk.StringVar(
            master=self._window, value="Select a parameter"
        )
        self._selected_type_var = tk.StringVar(master=self._window, value="")
        self._original_value_var = tk.StringVar(master=self._window, value="")
        self._current_value_var = tk.StringVar(master=self._window, value="")
        self._field_hint_var = tk.StringVar(master=self._window, value="")
        self._field_error_var = tk.StringVar(master=self._window, value="")
        tk.Label(
            inner,
            textvariable=self._selected_path_var,
            bg=SURFACE_ALT,
            fg=TEXT,
            font=(self._mono, 10, "bold"),
            anchor="w",
            justify="left",
            wraplength=1080,
        ).pack(fill="x")
        tk.Label(
            inner,
            textvariable=self._selected_type_var,
            bg=SURFACE_ALT,
            fg=MUTED,
            font=(self._body, 9),
            anchor="w",
            justify="left",
            wraplength=1080,
        ).pack(fill="x", pady=(1, 5))
        values = tk.Frame(inner, bg=SURFACE_ALT)
        values.pack(fill="x")
        values.grid_columnconfigure(0, weight=1)
        values.grid_columnconfigure(1, weight=1)
        tk.Label(
            values,
            text="ORIGINAL",
            bg=SURFACE_ALT,
            fg=MUTED,
            font=(self._mono, 8),
            anchor="w",
        ).grid(row=0, column=0, sticky="w")
        tk.Label(
            values,
            text="CURRENT",
            bg=SURFACE_ALT,
            fg=MUTED,
            font=(self._mono, 8),
            anchor="w",
        ).grid(row=0, column=1, sticky="w")
        self._original_value_label = tk.Label(
            values,
            textvariable=self._original_value_var,
            bg=SURFACE_ALT,
            fg=TEXT,
            font=(self._mono, 10),
            anchor="w",
            justify="left",
            wraplength=520,
        )
        self._original_value_label.grid(
            row=1, column=0, sticky="w", padx=(0, 12)
        )
        self._current_value_label = tk.Label(
            values,
            textvariable=self._current_value_var,
            bg=SURFACE_ALT,
            fg=TEXT,
            font=(self._mono, 10),
            anchor="w",
            justify="left",
            wraplength=520,
        )
        self._current_value_label.grid(row=1, column=1, sticky="w")
        editor_row = tk.Frame(inner, bg=SURFACE_ALT)
        editor_row.pack(fill="x", pady=(6, 2))
        tk.Label(
            editor_row,
            text="New value",
            bg=SURFACE_ALT,
            fg=MUTED,
            font=(self._body, 9),
            width=10,
            anchor="w",
        ).pack(side="left")
        self._editor_holder = tk.Frame(editor_row, bg=SURFACE_ALT)
        self._editor_holder.pack(
            side="left", fill="x", expand=True, padx=(6, 0)
        )
        tk.Label(
            inner,
            textvariable=self._field_hint_var,
            bg=SURFACE_ALT,
            fg=MUTED,
            font=(self._body, 8),
            anchor="w",
            justify="left",
            wraplength=1080,
        ).pack(fill="x")
        tk.Label(
            inner,
            textvariable=self._field_error_var,
            bg=SURFACE_ALT,
            fg=ERROR,
            font=(self._body, 9),
            anchor="w",
            justify="left",
            wraplength=1080,
        ).pack(fill="x")
        buttons = tk.Frame(inner, bg=SURFACE_ALT)
        buttons.pack(fill="x", pady=(5, 0))
        self._apply_button = ttk.Button(
            buttons,
            text="Apply change",
            style="CreatorPrimary.TButton",
            command=self.apply_field_change,
            state="disabled",
        )
        self._apply_button.pack(side="left")
        self._reset_selected_button = ttk.Button(
            buttons,
            text="Reset selected",
            style="CreatorSecondary.TButton",
            command=self.reset_selected,
            state="disabled",
        )
        self._reset_selected_button.pack(side="left", padx=(8, 0))
        self._reset_all_button = ttk.Button(
            buttons,
            text="Reset all",
            style="CreatorSecondary.TButton",
            command=self.reset_all,
            state="disabled",
        )
        self._reset_all_button.pack(side="left", padx=(8, 0))
        if self._project is not None:
            preset_row = tk.Frame(inner, bg=SURFACE_ALT)
            preset_row.pack(fill="x", pady=(5, 0))
            self._preset_var = tk.StringVar(master=self._window, value="")
            self._preset_combo = ttk.Combobox(
                preset_row,
                textvariable=self._preset_var,
                state="readonly",
                values=(),
                width=30,
            )
            self._preset_combo.pack(side="left")
            self._apply_preset_button = ttk.Button(
                preset_row,
                text="Apply preset",
                style="CreatorSecondary.TButton",
                command=self.apply_preset,
                state="disabled",
            )
            self._apply_preset_button.pack(side="left", padx=(8, 0))
            self._save_preset_button = ttk.Button(
                preset_row,
                text="Save preset",
                style="CreatorSecondary.TButton",
                command=self.save_preset,
            )
            self._save_preset_button.pack(side="left", padx=(8, 0))

    def _build_bottom_panel(self, body: Any) -> None:
        card = tk.Frame(
            body,
            bg=SURFACE,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        card.pack(side="bottom", fill="x", pady=(8, 0))
        toolbar = tk.Frame(card, bg=SURFACE)
        toolbar.pack(fill="x", padx=12, pady=(8, 6))
        self._preflight_button = ttk.Button(
            toolbar,
            text="Validate & preflight",
            style="CreatorSecondary.TButton",
            command=self.run_preflight,
        )
        self._preflight_button.pack(side="left")
        self._export_button = ttk.Button(
            toolbar,
            text="Export .moonmod",
            style="CreatorPrimary.TButton",
            command=self.export_bundle_dialog,
        )
        self._export_button.pack(side="left", padx=(8, 0))
        self._status_var = tk.StringVar(master=self._window, value="")
        self._status_label = tk.Label(
            toolbar,
            textvariable=self._status_var,
            bg=SURFACE,
            fg=MUTED,
            font=(self._body, 9),
            anchor="w",
            justify="left",
            wraplength=620,
        )
        self._status_label.pack(side="left", fill="x", expand=True, padx=(12, 0))
        self._notebook = ttk.Notebook(card, style="Creator.TNotebook")
        self._notebook.pack(fill="x", padx=12, pady=(0, 10))
        manifest_tab = tk.Frame(self._notebook, bg=SURFACE_ALT)
        report_tab = tk.Frame(self._notebook, bg=SURFACE_ALT)
        self._notebook.add(manifest_tab, text="Manifest preview")
        self._notebook.add(report_tab, text="Validation / build report")
        self._manifest_text = self._make_code_box(manifest_tab, 8)
        self._report_text = self._make_code_box(report_tab, 8)
        self._set_text(
            self._report_text,
            "Validate & preflight checks the generated manifest and edits "
            "without writing package files. Export .moonmod writes only the "
            "bundle you choose; it does not install the mod or modify game "
            "files.\n",
        )

    def _make_code_box(self, parent: Any, height: int) -> Any:
        frame = tk.Frame(parent, bg=SURFACE_ALT)
        frame.pack(fill="both", expand=True)
        text = tk.Text(
            frame,
            height=height,
            wrap="word",
            bg=SURFACE_ALT,
            fg=TEXT,
            insertbackground=TEXT,
            font=(self._mono, 9),
            relief="flat",
            borderwidth=0,
            padx=8,
            pady=6,
            state="disabled",
        )
        scroll = ttk.Scrollbar(
            frame,
            orient="vertical",
            command=text.yview,
            style="Creator.Vertical.TScrollbar",
        )
        text.configure(yscrollcommand=scroll.set)
        text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        return text

    def _set_text(self, widget: Any, text: str) -> None:
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", text)
        widget.configure(state="disabled")

    def _set_status(self, text: str, tone: str = "normal") -> None:
        colors = {
            "normal": MUTED,
            "ok": SUCCESS,
            "error": ERROR,
            "info": GOLD,
        }
        self._status_label.configure(fg=colors.get(tone, MUTED))
        self._status_var.set(text)

    def _set_busy(self, busy: bool) -> None:
        try:
            self._window.configure(cursor="watch" if busy else "")
            self._window.update_idletasks()
        except tk.TclError:
            pass

    def _populate_initial_state(self) -> None:
        self._mod_id_var.trace_add("write", self._on_metadata_changed)
        self._title_var.trace_add("write", self._on_metadata_changed)
        self._description_var.trace_add("write", self._on_metadata_changed)
        self._rebuild_tree()
        self._refresh_manifest_preview()
        self._refresh_project_state()

    def _on_metadata_changed(self, *_args: Any) -> None:
        try:
            self._session.set_metadata(
                mod_id=self._mod_id_var.get(),
                title=self._title_var.get(),
                description=self._description_var.get(),
            )
        except CreatorError as exc:
            self._set_status(str(exc), "error")
        if self._project is not None:
            self._cancel_metadata_history()
            self._metadata_history_job = self._window.after(
                600, self._commit_metadata_history
            )
        self._refresh_manifest_preview()

    def _commit_metadata_history(self) -> None:
        self._metadata_history_job = None
        if self._closed or self._project is None:
            return
        self._project.commit_history()
        self._refresh_project_state()

    def _refresh_manifest_preview(self) -> None:
        try:
            text = (
                self._project.manifest_json()
                if self._project is not None
                else self._session.manifest_json()
            )
        except ValueError as exc:
            text = (
                "Manifest preview\n\n"
                f"{exc}\n\n"
                "Load an asset, add metadata, and edit at least one "
                "supported parameter to generate a valid manifest."
            )
        self._set_text(self._manifest_text, text)

    def _field_row_values(
        self, field: CreatorField
    ) -> tuple[str, str, str, str]:
        if not field.editable:
            summary = format_field_value(field, field.original)
            return (field.type_label, summary, summary, "unsupported")
        original = format_field_value(field, field.original)
        if field.edited:
            current = format_field_value(field, field.value)
            status = "modified"
        else:
            current = original
            status = "unchanged"
        return (field.type_label, original, current, status)

    def _field_tags(self, field: CreatorField) -> tuple[str, ...]:
        if not field.editable:
            return ("unsupported",)
        if field.edited:
            return ("modified",)
        return ()

    def _rebuild_tree(self) -> None:
        selection = self._tree.selection()
        selected_field = None
        if selection:
            selected_field = self._item_fields.get(selection[0])
        self._tree.delete(*self._tree.get_children())
        self._field_items.clear()
        self._item_fields.clear()
        assets = self._session.assets()
        fields_by_asset: dict[str, list[CreatorField]] = {}
        for field in self._session.fields():
            fields_by_asset.setdefault(field.asset_target, []).append(field)
        for asset in assets:
            root_iid = f"asset::{self._counter}"
            self._counter += 1
            self._tree.insert(
                "",
                "end",
                iid=root_iid,
                text=f"{asset.target}  —  {asset.display_name}",
                values=("", "", "", ""),
                tags=("group",),
                open=True,
            )
            groups: dict[str, str] = {}
            for field in fields_by_asset.get(asset.target, []):
                if field.group not in groups:
                    group_iid = f"group::{self._counter}"
                    self._counter += 1
                    if asset.kind == "dataasset":
                        label = "Properties"
                    elif asset.kind == "locres":
                        label = (
                            f"Namespace: {field.group or '(default)'}"
                        )
                    else:
                        label = f"Row: {field.group}"
                    self._tree.insert(
                        root_iid,
                        "end",
                        iid=group_iid,
                        text=label,
                        values=("", "", "", ""),
                        tags=("group",),
                        open=True,
                    )
                    groups[field.group] = group_iid
                leaf_iid = f"param::{self._counter}"
                self._counter += 1
                leaf_text = _field_tree_label(asset.kind, field)
                self._tree.insert(
                    groups[field.group],
                    "end",
                    iid=leaf_iid,
                    text=leaf_text,
                    values=self._field_row_values(field),
                    tags=self._field_tags(field),
                )
                self._field_items[field.field_id] = leaf_iid
                self._item_fields[leaf_iid] = field.field_id
        self._syncing_selection = True
        try:
            if selected_field and selected_field in self._field_items:
                self._tree.selection_set(self._field_items[selected_field])
                self._tree.see(self._field_items[selected_field])
            else:
                self._tree.selection_remove(*self._tree.selection())
        except tk.TclError:
            pass
        finally:
            self._syncing_selection = False
        if selected_field and selected_field in self._field_items:
            self._select_field(selected_field)
        else:
            self._selected_field_id = None
            self._show_no_selection()

    def _refresh_field_item(self, field: CreatorField) -> None:
        iid = self._field_items.get(field.field_id)
        if iid is None:
            return
        try:
            if self._tree.exists(iid):
                self._tree.item(
                    iid,
                    values=self._field_row_values(field),
                    tags=self._field_tags(field),
                )
        except tk.TclError:
            pass

    def _on_tree_select(self, _event: Any = None) -> None:
        if self._syncing_selection:
            return
        selection = self._tree.selection()
        if not selection:
            self._selected_field_id = None
            self._show_no_selection()
            return
        field_id = self._item_fields.get(selection[0])
        self._select_field(field_id)

    def _clear_editor(self) -> None:
        for child in self._editor_holder.winfo_children():
            child.destroy()
        self._editor_var = None
        self._editor_control = None

    def _show_no_selection(self) -> None:
        self._selected_path_var.set("Select a parameter")
        self._selected_type_var.set(
            "Choose a row/property in the tree above to edit it."
        )
        self._original_value_var.set("")
        self._current_value_var.set("")
        self._field_hint_var.set("")
        self._field_error_var.set("")
        self._current_value_label.configure(fg=TEXT)
        self._clear_editor()
        self._apply_button.configure(state="disabled")
        self._reset_selected_button.configure(state="disabled")
        self._reset_all_button.configure(
            state="normal" if self._session.modified_count else "disabled"
        )

    def _select_field(self, field_id: str | None) -> None:
        if field_id is None:
            self._selected_field_id = None
            self._show_no_selection()
            return
        try:
            field = self._session.field(field_id)
        except CreatorError as exc:
            self._selected_field_id = None
            self._show_no_selection()
            self._set_status(str(exc), "error")
            return
        self._selected_field_id = field_id
        self._display_field(field)
        if not field.editable:
            self._set_status(
                f"Unsupported field: {field.reason}", "info"
            )

    def _display_field(self, field: CreatorField) -> None:
        self._selected_path_var.set(field.display_path)
        self._selected_type_var.set(
            f"{field.type_label}  ·  {field.asset_target}"
        )
        original = format_field_value(field, field.original)
        current = format_field_value(field, field.value)
        self._original_value_var.set(original)
        self._current_value_var.set(current if field.editable else original)
        self._current_value_label.configure(
            fg=GOLD if field.edited else TEXT
        )
        self._field_error_var.set("")
        self._clear_editor()
        if not field.editable:
            self._field_hint_var.set(
                "Unsupported field. It is shown for reference and cannot be "
                "edited in Mod Creator."
            )
            tk.Label(
                self._editor_holder,
                text=field.reason,
                bg=SURFACE_ALT,
                fg=ERROR,
                font=(self._body, 9),
                anchor="w",
                justify="left",
                wraplength=900,
            ).pack(side="left", fill="x", expand=True)
            self._apply_button.configure(state="disabled")
            self._reset_selected_button.configure(state="disabled")
            self._reset_all_button.configure(
                state="normal" if self._session.modified_count else "disabled"
            )
            return
        self._field_hint_var.set(field.hint)
        self._editor_control = field.control
        if field.control == "bool":
            var = tk.BooleanVar(master=self._window, value=bool(field.value))
            self._editor_var = var
            widget = ttk.Checkbutton(
                self._editor_holder,
                text="true",
                variable=var,
                style="Creator.TCheckbutton",
            )
            widget.pack(side="left")
        else:
            var = tk.StringVar(
                master=self._window, value=field_input_text(field)
            )
            self._editor_var = var
            widget = ttk.Entry(
                self._editor_holder,
                textvariable=var,
                style="Creator.TEntry",
                width=42,
            )
            widget.pack(side="left", fill="x", expand=True)
            widget.bind(
                "<Return>", lambda _event: self.apply_field_change()
            )
        self._apply_button.configure(state="normal")
        self._reset_selected_button.configure(
            state="normal" if field.edited else "disabled"
        )
        self._reset_all_button.configure(
            state="normal" if self._session.modified_count else "disabled"
        )

    def browse_asset_file(self) -> None:
        path = filedialog.askopenfilename(
            parent=self._window,
            title="Choose a local .uasset or .locres file",
            filetypes=(
                ("Unreal asset files", "*.uasset"),
                ("Localization files", "*.locres"),
                ("All files", "*.*"),
            ),
        )
        if not path:
            return
        self._asset_file_var.set(path)
        try:
            self._asset_target_var.set(derive_target_path(path))
        except CreatorError as exc:
            self._asset_error_var.set(str(exc))
        else:
            self._asset_error_var.set("")

    def add_asset(self) -> Any:
        file_text = self._asset_file_var.get().strip()
        target_text = self._asset_target_var.get().strip()
        self._asset_error_var.set("")
        try:
            if self._project is not None:
                info = self._load_project_asset_file(
                    file_text, target_text
                )
                if info is None:
                    return None
            else:
                info = self._session.load_asset_file(
                    file_text, target=target_text or None
                )
        except (CreatorError, ProjectError, ValueError, OSError) as exc:
            self._asset_error_var.set(str(exc))
            self._set_status(str(exc), "error")
            return None
        self._asset_file_var.set("")
        self._asset_target_var.set("")
        self._asset_error_var.set("")
        self._rebuild_tree()
        self._refresh_manifest_preview()
        self._refresh_project_state()
        self._set_status(
            f"Loaded {info.display_name}: {info.editable_count} editable "
            f"of {info.field_count} field(s).",
            "ok",
        )
        return info

    def apply_field_change(self) -> bool:
        field_id = self._selected_field_id
        if field_id is None or self._editor_var is None:
            return False
        try:
            field = self._session.field(field_id)
        except CreatorError as exc:
            self._field_error_var.set(str(exc))
            self._set_status(str(exc), "error")
            return False
        if not field.editable:
            self._field_error_var.set(f"Unsupported field: {field.reason}")
            self._set_status(f"Unsupported field: {field.reason}", "error")
            return False
        try:
            if self._project is not None:
                if field.control == "bool":
                    text: object = (
                        "true" if bool(self._editor_var.get()) else "false"
                    )
                else:
                    text = self._editor_var.get()
                updated = self._project.set_field_text(field_id, text)
            elif field.control == "bool":
                updated = self._session.set_field_value(
                    field_id, bool(self._editor_var.get())
                )
            else:
                updated = self._session.set_field_text(
                    field_id, self._editor_var.get()
                )
        except (CreatorError, ProjectError) as exc:
            self._field_error_var.set(str(exc))
            self._set_status(f"Invalid value: {exc}", "error")
            return False
        self._field_error_var.set("")
        self._refresh_field_item(updated)
        self._display_field(updated)
        self._refresh_manifest_preview()
        self._refresh_project_state()
        if updated.edited:
            self._set_status(
                f"Updated {updated.display_path}; manifest preview refreshed.",
                "ok",
            )
        else:
            self._set_status(
                f"No change for {updated.display_path}; value matches the "
                "original.",
                "normal",
            )
        return True

    def reset_selected(self) -> bool:
        field_id = self._selected_field_id
        if field_id is None:
            return False
        try:
            field = self._session.field(field_id)
            if not field.editable:
                return False
            if self._project is not None:
                updated = self._project.reset_field(field_id)
            else:
                updated = self._session.reset_field(field_id)
        except (CreatorError, ProjectError) as exc:
            self._field_error_var.set(str(exc))
            self._set_status(str(exc), "error")
            return False
        self._refresh_field_item(updated)
        self._display_field(updated)
        self._refresh_manifest_preview()
        self._refresh_project_state()
        self._set_status(
            f"Reset {updated.display_path} to its original value.", "info"
        )
        return True

    def reset_all(self) -> int:
        if self._project is not None:
            count = self._project.reset_all()
        else:
            count = self._session.reset_all()
        if count == 0:
            self._set_status("No edits to reset.", "normal")
            return 0
        for field in self._session.fields():
            self._refresh_field_item(field)
        if self._selected_field_id is not None:
            try:
                field = self._session.field(self._selected_field_id)
            except CreatorError:
                self._selected_field_id = None
                self._show_no_selection()
            else:
                self._display_field(field)
        else:
            self._show_no_selection()
        self._refresh_manifest_preview()
        self._refresh_project_state()
        self._set_status(f"Reset {count} edit(s).", "info")
        return count

    def save_preset(self) -> None:
        if self._project is None or self._selected_field_id is None:
            return
        name = simpledialog.askstring(
            "Save preset",
            "Preset name:",
            parent=self._window,
        )
        if not name:
            return
        try:
            self._project.add_preset(name, self._selected_field_id)
        except (CreatorError, ProjectError, ValueError) as exc:
            messagebox.showerror(
                "Save preset", str(exc), parent=self._window
            )
            return
        self._refresh_project_state()
        self._preset_var.set(name)
        self._set_status(f"Saved preset {name!r}.", "ok")

    def apply_preset(self) -> None:
        if self._project is None or self._selected_field_id is None:
            return
        name = self._preset_var.get()
        if not name:
            return
        try:
            updated = self._project.apply_preset(
                name, self._selected_field_id
            )
        except (CreatorError, ProjectError, ValueError) as exc:
            messagebox.showerror(
                "Apply preset", str(exc), parent=self._window
            )
            return
        self._refresh_field_item(updated)
        self._display_field(updated)
        self._refresh_manifest_preview()
        self._refresh_project_state()
        self._set_status(f"Applied preset {name!r}.", "ok")

    def open_asset_browser(self) -> None:
        if self._browser_window is not None:
            try:
                if self._browser_window.exists():
                    self._browser_window.show()
                    return
            except tk.TclError:
                pass
            self._browser_window = None
        self._browser_window = AssetBrowserWindow(
            self._window,
            self._add_opened_asset,
            env=self._session.env,
            repak_path=self._session.repak_path,
        )
        self._browser_window.show()

    def _add_opened_asset(self, opened: OpenedAsset) -> None:
        try:
            if opened.source_file is not None:
                if self._project is not None:
                    info = self._load_project_asset_file(
                        str(opened.source_file), opened.target or ""
                    )
                    if info is None:
                        return
                else:
                    info = self._session.load_asset_file(
                        opened.source_file, target=opened.target
                    )
            else:
                target = opened.target
                if target is None:
                    raise CreatorError(
                        "The asset path is not a Record target path."
                    )
                if self._project is not None:
                    if opened.cache_root is None:
                        raise CreatorError(
                            "This asset source has no local cache; choose a "
                            "local folder or configure the game profile."
                        )
                    info = self._load_project_asset_bundle(
                        target,
                        opened.bundle,
                        opened.cache_root,
                        opened.path,
                    )
                    if info is None:
                        return
                else:
                    info = self._session.load_asset_bundle(
                        target, opened.bundle
                    )
        except (CreatorError, ProjectError, ValueError, OSError) as exc:
            messagebox.showerror(
                "Open asset", str(exc), parent=self._window
            )
            return
        self._rebuild_tree()
        self._refresh_manifest_preview()
        self._refresh_project_state()
        self._set_status(
            f"Loaded {info.display_name} from the asset browser.", "ok"
        )

    def _show_report(self, title: str, message: str) -> None:
        text = f"{title}\n\n{message}\n"
        self._set_text(self._report_text, text)
        try:
            self._notebook.select(1)
        except tk.TclError:
            pass

    def run_preflight(self) -> Any:
        self._set_busy(True)
        try:
            result = (
                self._project.preflight()
                if self._project is not None
                else self._session.preflight()
            )
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            self._set_busy(False)
            self._show_report("Preflight failed", str(exc))
            self._set_status(
                "Preflight failed: " + " ".join(str(exc).splitlines()),
                "error",
            )
            return None
        self._set_busy(False)
        report = (
            result.report()
            + "\nPreflight only: no build artifacts, game files, or mod "
            "installs were written.\n"
        )
        self._set_text(self._report_text, report)
        try:
            self._notebook.select(1)
        except tk.TclError:
            pass
        self._set_status(
            f"Preflight passed for {result.mod_id} "
            f"({len(result.operations)} operation(s)).",
            "ok",
        )
        return result

    def export_bundle_dialog(self) -> CreatorExportResult | None:
        metadata = self._session.metadata
        suggested = metadata.mod_id.strip() or "my-mod"
        if not all(
            char.isalnum() or char in "-_" for char in suggested
        ):
            suggested = "my-mod"
        path = filedialog.asksaveasfilename(
            parent=self._window,
            title="Export .moonmod bundle",
            defaultextension=".moonmod",
            initialfile=f"{suggested}.moonmod",
            filetypes=(
                ("MOON ANCHOR mod bundle", "*.moonmod"),
                ("All files", "*.*"),
            ),
        )
        if not path:
            self._set_status("Export cancelled.", "normal")
            return None
        if not Path(path).suffix:
            path = f"{path}.moonmod"
        return self.export_to_path(path)

    def export_to_path(
        self, path: str | os.PathLike[str]
    ) -> CreatorExportResult | None:
        self._set_busy(True)
        try:
            result = (
                self._project.export_bundle(path)
                if self._project is not None
                else self._session.export_bundle(path)
            )
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            self._set_busy(False)
            self._show_report("Export failed", str(exc))
            self._set_status(
                "Export failed: " + " ".join(str(exc).splitlines()),
                "error",
            )
            return None
        self._set_busy(False)
        report = (
            f"Exported {result.mod_id}\n"
            f"Bundle: {result.path}\n"
            f"SHA-256: {result.sha256}\n"
            f"Size: {result.size} bytes\n\n"
            f"{result.preflight_report.rstrip()}\n\n"
            f"{result.build_report.rstrip()}\n\n"
            "The bundle was exported only. No mod was installed and no game "
            "files were changed.\n"
        )
        self._set_text(self._report_text, report)
        try:
            self._notebook.select(1)
        except tk.TclError:
            pass
        self._set_status(
            f"Exported {result.mod_id} to {result.path}.", "ok"
        )
        return result


def _same_path(left: Path, right: Path) -> bool:
    try:
        return os.path.normcase(
            os.path.realpath(left)
        ) == os.path.normcase(os.path.realpath(right))
    except (OSError, ValueError):
        return False


def _review_value_text(value: Any, limit: int = 80) -> str:
    if value is None:
        return "-"
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            text = repr(value)
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 1] + "\u2026"
    return text


class ProjectHealthWindow:
    """Read-only project health summary with review and relink actions."""

    def __init__(
        self,
        parent: Any,
        project: WorkbenchProject,
        *,
        on_relink: Callable[[str], object] | None = None,
        on_review: Callable[[str | None], object] | None = None,
    ) -> None:
        self._project = project
        self._on_relink = on_relink
        self._on_review = on_review
        self._issues: dict[str, HealthIssue] = {}
        self._window = tk.Toplevel(parent)
        self._window.title("Project health - MOON ANCHOR")
        self._window.configure(bg=BG)
        self._window.geometry("1040x620")
        self._window.minsize(780, 460)
        self._summary_var = tk.StringVar(master=self._window, value="")
        self._detail_var = tk.StringVar(master=self._window, value="")
        header = tk.Frame(self._window, bg=BG)
        header.pack(fill="x", padx=20, pady=(16, 6))
        tk.Label(
            header,
            text="Project health",
            bg=BG,
            fg=TEXT,
            font=(self._heading_font(), 16, "bold"),
            anchor="w",
        ).pack(anchor="w")
        tk.Label(
            header,
            textvariable=self._summary_var,
            bg=BG,
            fg=MUTED,
            font=(self._body_font(), 9),
            anchor="w",
        ).pack(anchor="w", pady=(2, 0))
        body = tk.Frame(self._window, bg=BG)
        body.pack(fill="both", expand=True, padx=20, pady=(4, 8))
        columns = ("category", "severity", "issue")
        self._tree = ttk.Treeview(
            body,
            columns=columns,
            show="headings",
            selectmode="browse",
        )
        for name, label, width in (
            ("category", "Category", 110),
            ("severity", "Severity", 90),
            ("issue", "Issue", 780),
        ):
            self._tree.heading(name, text=label)
            self._tree.column(name, width=width, anchor="w")
        scroll = ttk.Scrollbar(
            body, orient="vertical", command=self._tree.yview
        )
        self._tree.configure(yscrollcommand=scroll.set)
        self._tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self._tree.bind("<<TreeviewSelect>>", self._on_select)
        detail = tk.Label(
            self._window,
            textvariable=self._detail_var,
            bg=SURFACE,
            fg=MUTED,
            font=(self._mono_font(), 8),
            anchor="w",
            justify="left",
            wraplength=980,
            padx=10,
            pady=6,
        )
        detail.pack(fill="x", padx=20)
        buttons = tk.Frame(self._window, bg=BG)
        buttons.pack(fill="x", padx=20, pady=(8, 14))
        self._relink_button = ttk.Button(
            buttons,
            text="Relink asset",
            style="CreatorSecondary.TButton",
            command=self._relink_selected,
            state="disabled",
        )
        self._relink_button.pack(side="left")
        self._review_button = ttk.Button(
            buttons,
            text="Review edit",
            style="CreatorSecondary.TButton",
            command=self._review_selected,
            state="disabled",
        )
        self._review_button.pack(side="left", padx=(6, 0))
        ttk.Button(
            buttons,
            text="Close",
            style="CreatorSecondary.TButton",
            command=self.close,
        ).pack(side="right")
        ttk.Button(
            buttons,
            text="Refresh",
            style="CreatorSecondary.TButton",
            command=self.refresh,
        ).pack(side="right", padx=(0, 6))
        self._window.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()

    def _heading_font(self) -> str:
        return "Segoe UI Semibold"

    def _body_font(self) -> str:
        return "Segoe UI"

    def _mono_font(self) -> str:
        return "Consolas"

    def exists(self) -> bool:
        try:
            return bool(self._window.winfo_exists())
        except tk.TclError:
            return False

    def show(self) -> None:
        if not self.exists():
            return
        try:
            self._window.deiconify()
            self._window.lift()
            self._window.focus_set()
        except tk.TclError:
            pass

    def close(self) -> None:
        try:
            if self.exists():
                self._window.destroy()
        except tk.TclError:
            pass

    def refresh(self) -> None:
        health = self._project.health()
        self._summary_var.set(
            health.summary()
            + (" - ready to export" if health.can_export else "")
        )
        for iid in self._tree.get_children():
            self._tree.delete(iid)
        self._issues = {}
        for index, issue in enumerate(health.issues, 1):
            iid = f"issue-{index}"
            self._issues[iid] = issue
            self._tree.insert(
                "",
                "end",
                iid=iid,
                values=(issue.category, issue.severity, issue.message),
            )
        self._detail_var.set("")
        self._update_buttons()

    def _selected(self) -> HealthIssue | None:
        selection = self._tree.selection()
        if not selection:
            return None
        return self._issues.get(selection[0])

    def _on_select(self, _event: object = None) -> None:
        issue = self._selected()
        if issue is None:
            self._detail_var.set("")
        else:
            self._detail_var.set(
                f"{issue.message}  |  suggested action: {issue.action}"
            )
        self._update_buttons()

    def _update_buttons(self) -> None:
        issue = self._selected()
        relink = bool(issue and issue.asset and issue.action == "relink")
        review = bool(
            issue
            and (
                issue.edit_key
                or issue.action == "review"
                or issue.category == "edit"
            )
        )
        self._relink_button.configure(
            state="normal" if relink else "disabled"
        )
        self._review_button.configure(
            state="normal" if review else "disabled"
        )

    def _relink_selected(self) -> None:
        issue = self._selected()
        if issue is None or not issue.asset or self._on_relink is None:
            return
        self._on_relink(issue.asset)
        self.refresh()

    def _review_selected(self) -> None:
        issue = self._selected()
        if issue is None or self._on_review is None:
            return
        self._on_review(issue.edit_key or None)
        self.refresh()


class EditReviewWindow:
    """Review, reapply, or remove saved project edits."""

    def __init__(
        self,
        parent: Any,
        project: WorkbenchProject,
        *,
        on_change: Callable[[], object] | None = None,
    ) -> None:
        self._project = project
        self._on_change = on_change
        self._reviews: dict[str, EditReview] = {}
        self._window = tk.Toplevel(parent)
        self._window.title("Review project edits - MOON ANCHOR")
        self._window.configure(bg=BG)
        self._window.geometry("1180x640")
        self._window.minsize(860, 480)
        header = tk.Frame(self._window, bg=BG)
        header.pack(fill="x", padx=20, pady=(16, 6))
        tk.Label(
            header,
            text="Review project edits",
            bg=BG,
            fg=TEXT,
            font=("Segoe UI Semibold", 16, "bold"),
            anchor="w",
        ).pack(anchor="w")
        tk.Label(
            header,
            text=(
                "Saved original, current source value, and proposed edit. "
                "Orphaned and invalid edits stay listed until removed."
            ),
            bg=BG,
            fg=MUTED,
            font=("Segoe UI", 9),
            anchor="w",
        ).pack(anchor="w", pady=(2, 0))
        body = tk.Frame(self._window, bg=BG)
        body.pack(fill="both", expand=True, padx=20, pady=(4, 8))
        columns = ("status", "field", "saved", "current", "proposed")
        self._tree = ttk.Treeview(
            body,
            columns=columns,
            show="headings",
            selectmode="browse",
        )
        for name, label, width in (
            ("status", "Status", 120),
            ("field", "Field", 260),
            ("saved", "Saved original", 220),
            ("current", "Current source", 220),
            ("proposed", "Proposed edit", 220),
        ):
            self._tree.heading(name, text=label)
            self._tree.column(name, width=width, anchor="w")
        scroll = ttk.Scrollbar(
            body, orient="vertical", command=self._tree.yview
        )
        self._tree.configure(yscrollcommand=scroll.set)
        self._tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self._tree.bind("<<TreeviewSelect>>", self._on_select)
        self._detail = tk.Text(
            self._window,
            height=7,
            bg=SURFACE,
            fg=MUTED,
            font=("Consolas", 9),
            relief="flat",
            wrap="word",
            padx=10,
            pady=8,
        )
        self._detail.pack(fill="x", padx=20)
        self._detail.configure(state="disabled")
        buttons = tk.Frame(self._window, bg=BG)
        buttons.pack(fill="x", padx=20, pady=(8, 14))
        self._reapply_button = ttk.Button(
            buttons,
            text="Reapply edit",
            style="CreatorSecondary.TButton",
            command=self._reapply,
            state="disabled",
        )
        self._reapply_button.pack(side="left")
        self._remove_button = ttk.Button(
            buttons,
            text="Remove edit",
            style="CreatorDanger.TButton",
            command=self._remove,
            state="disabled",
        )
        self._remove_button.pack(side="left", padx=(6, 0))
        ttk.Button(
            buttons,
            text="Close",
            style="CreatorSecondary.TButton",
            command=self.close,
        ).pack(side="right")
        ttk.Button(
            buttons,
            text="Refresh",
            style="CreatorSecondary.TButton",
            command=lambda: self.refresh(),
        ).pack(side="right", padx=(0, 6))
        self._window.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()

    def exists(self) -> bool:
        try:
            return bool(self._window.winfo_exists())
        except tk.TclError:
            return False

    def show(self, key: str | None = None) -> None:
        if not self.exists():
            return
        if key is not None:
            self.refresh(key)
        try:
            self._window.deiconify()
            self._window.lift()
            self._window.focus_set()
        except tk.TclError:
            pass

    def close(self) -> None:
        try:
            if self.exists():
                self._window.destroy()
        except tk.TclError:
            pass

    def refresh(self, select_key: str | None = None) -> None:
        for iid in self._tree.get_children():
            self._tree.delete(iid)
        self._reviews = {}
        chosen = None
        for index, review in enumerate(self._project.reviews(), 1):
            iid = f"review-{index}"
            self._reviews[iid] = review
            self._tree.insert(
                "",
                "end",
                iid=iid,
                values=(
                    review.status,
                    review.display_path,
                    _review_value_text(review.saved_original),
                    _review_value_text(review.current_source),
                    _review_value_text(review.proposed_value),
                ),
            )
            if select_key is not None and review.key == select_key:
                chosen = iid
        if chosen is not None:
            self._tree.selection_set(chosen)
            self._tree.see(chosen)
        self._on_select()

    def _selected(self) -> EditReview | None:
        selection = self._tree.selection()
        if not selection:
            return None
        return self._reviews.get(selection[0])

    def _on_select(self, _event: object = None) -> None:
        review = self._selected()
        if review is None:
            text = ""
            self._reapply_button.configure(state="disabled")
            self._remove_button.configure(state="disabled")
        else:
            text = (
                f"Asset: {review.asset}\n"
                f"Field: {review.display_path}\n"
                f"Status: {review.status}\n"
                f"Saved original: {_review_value_text(review.saved_original, 400)}\n"
                f"Current source: {_review_value_text(review.current_source, 400)}\n"
                f"Proposed edit: {_review_value_text(review.proposed_value, 400)}\n"
                f"Detail: {review.detail or '-'}\n"
            )
            self._reapply_button.configure(
                state="normal" if review.can_reapply else "disabled"
            )
            self._remove_button.configure(state="normal")
        self._detail.configure(state="normal")
        self._detail.delete("1.0", "end")
        self._detail.insert("1.0", text)
        self._detail.configure(state="disabled")

    def _reapply(self) -> None:
        review = self._selected()
        if review is None:
            return
        try:
            self._project.reapply_edit(review.key)
        except (ProjectError, ValueError, OSError) as exc:
            messagebox.showerror(
                "Reapply edit", str(exc), parent=self._window
            )
            return
        if self._on_change is not None:
            self._on_change()
        self.refresh(review.key)

    def _remove(self) -> None:
        review = self._selected()
        if review is None:
            return
        if not messagebox.askyesno(
            "Remove edit",
            f"Remove the saved edit for {review.display_path}?",
            parent=self._window,
        ):
            return
        try:
            self._project.remove_edit(review.key)
        except (ProjectError, ValueError, OSError) as exc:
            messagebox.showerror(
                "Remove edit", str(exc), parent=self._window
            )
            return
        if self._on_change is not None:
            self._on_change()
        self.refresh()

class AssetBrowserWindow:
    """Search local assets and open one in the Mod Creator."""

    def __init__(
        self,
        root: Any,
        on_open: Callable[[OpenedAsset], None],
        *,
        env: Mapping[str, str] | None = None,
        repak_path: str | os.PathLike[str] | None = None,
    ) -> None:
        if tk is None or ttk is None or filedialog is None:
            detail = (
                str(_TK_IMPORT_ERROR)
                if _TK_IMPORT_ERROR
                else "Tk is unavailable"
            )
            raise GuiUnavailableError(
                f"desktop UI is not available ({detail})"
            )
        if not callable(on_open):
            raise CreatorError("on_open must be callable")
        self._root = root
        self._on_open = on_open
        self._env = dict(os.environ if env is None else env)
        if repak_path is not None and not self._env.get(
            "MOONANCHOR_REPAK"
        ):
            self._env["MOONANCHOR_REPAK"] = os.fspath(repak_path)
        self._window = tk.Toplevel(root)
        self._window.title("Asset Browser - MOON ANCHOR")
        self._window.configure(bg=BG)
        self._window.geometry("1020x640")
        self._window.minsize(760, 480)
        self._browser: AssetBrowser | None = None
        self._items: dict[str, BrowserAsset] = {}
        self._heading_family = _pick_family(
            root,
            ("Bahnschrift", "Segoe UI Semibold", "Segoe UI"),
            "Segoe UI",
        )
        self._body_family = _pick_family(
            root,
            ("Segoe UI", "Noto Sans", "DejaVu Sans"),
            "Segoe UI",
        )
        self._build()
        self._window.protocol("WM_DELETE_WINDOW", self.close)

    def _build(self) -> None:
        header = tk.Frame(self._window, bg=BG)
        header.pack(fill="x", padx=20, pady=(14, 6))
        tk.Label(
            header,
            text="Asset Browser",
            bg=BG,
            fg=TEXT,
            font=(self._heading_family, 17, "bold"),
            anchor="w",
        ).pack(anchor="w")
        tk.Label(
            header,
            text=(
                "Search supported local assets and open them in the Mod "
                "Creator. Extracted game content stays in your local folder "
                "or cache."
            ),
            bg=BG,
            fg=MUTED,
            font=(self._body_family, 9),
            anchor="w",
            justify="left",
            wraplength=960,
        ).pack(anchor="w", pady=(2, 0))

        source = tk.Frame(
            self._window,
            bg=SURFACE,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        source.pack(fill="x", padx=20, pady=(4, 8))
        self._folder_var = tk.StringVar(master=self._window, value="")
        row = tk.Frame(source, bg=SURFACE)
        row.pack(fill="x", padx=12, pady=(10, 4))
        tk.Label(
            row,
            text="Assets folder",
            bg=SURFACE,
            fg=TEXT,
            font=(self._body_family, 9),
            width=12,
            anchor="w",
        ).pack(side="left")
        entry = ttk.Entry(row, textvariable=self._folder_var)
        entry.pack(side="left", fill="x", expand=True, padx=(6, 8))
        load = ttk.Button(row, text="Load", command=self._load_folder)
        load.pack(side="left")
        browse = ttk.Button(
            row, text="Browse", command=self._browse_folder
        )
        browse.pack(side="left", padx=(6, 0))
        row2 = tk.Frame(source, bg=SURFACE)
        row2.pack(fill="x", padx=12, pady=(0, 10))
        profile = ttk.Button(
            row2,
            text="Use game profile",
            command=self._load_profile,
        )
        profile.pack(side="left")
        catalog = ttk.Button(
            row2,
            text="Open catalog file",
            command=self._load_catalog,
        )
        catalog.pack(side="left", padx=(6, 0))
        self._source_status = tk.StringVar(
            master=self._window,
            value=(
                "Choose a local assets folder, a catalog file, or the "
                "configured game profile."
            ),
        )
        tk.Label(
            row2,
            textvariable=self._source_status,
            bg=SURFACE,
            fg=MUTED,
            font=(self._body_family, 8),
            anchor="w",
        ).pack(side="left", fill="x", expand=True, padx=(10, 0))

        filters = tk.Frame(self._window, bg=BG)
        filters.pack(fill="x", padx=20, pady=(0, 6))
        tk.Label(
            filters,
            text="Search",
            bg=BG,
            fg=TEXT,
            font=(self._body_family, 9),
        ).pack(side="left")
        self._search_var = tk.StringVar(master=self._window, value="")
        search = ttk.Entry(filters, textvariable=self._search_var)
        search.pack(side="left", fill="x", expand=True, padx=(6, 8))
        search.bind("<KeyRelease>", lambda event: self._refresh())
        self._type_var = tk.StringVar(
            master=self._window, value="All types"
        )
        type_box = ttk.Combobox(
            filters,
            textvariable=self._type_var,
            state="readonly",
            values=(
                "All types",
                "unreal",
                "localization",
                "companion",
                "script",
                "pak",
                "other",
            ),
            width=14,
        )
        type_box.pack(side="left")
        type_box.bind("<<ComboboxSelected>>", lambda event: self._refresh())
        self._capability_var = tk.StringVar(
            master=self._window, value="All capabilities"
        )
        capability_box = ttk.Combobox(
            filters,
            textvariable=self._capability_var,
            state="readonly",
            values=(
                "All capabilities",
                "parameters",
                "localization",
            ),
            width=16,
        )
        capability_box.pack(side="left", padx=(6, 0))
        capability_box.bind(
            "<<ComboboxSelected>>", lambda event: self._refresh()
        )
        self._supported_var = tk.BooleanVar(master=self._window, value=False)
        ttk.Checkbutton(
            filters,
            text="Supported only",
            variable=self._supported_var,
            command=self._refresh,
        ).pack(side="left", padx=(8, 0))

        tree_frame = tk.Frame(
            self._window,
            bg=SURFACE,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        tree_frame.pack(
            fill="both", expand=True, padx=20, pady=(0, 6)
        )
        self._tree = ttk.Treeview(
            tree_frame,
            columns=("type", "capabilities", "status"),
            show="tree headings",
            selectmode="browse",
            height=12,
        )
        self._tree.heading("#0", text="ASSET PATH", anchor="w")
        self._tree.heading("type", text="TYPE", anchor="w")
        self._tree.heading(
            "capabilities", text="CAPABILITIES", anchor="w"
        )
        self._tree.heading("status", text="STATUS", anchor="w")
        self._tree.column(
            "#0", width=560, minwidth=280, stretch=True, anchor="w"
        )
        self._tree.column(
            "type", width=130, minwidth=90, stretch=False, anchor="w"
        )
        self._tree.column(
            "capabilities",
            width=170,
            minwidth=100,
            stretch=False,
            anchor="w",
        )
        self._tree.column(
            "status", width=110, minwidth=90, stretch=False, anchor="w"
        )
        scroll = ttk.Scrollbar(
            tree_frame, orient="vertical", command=self._tree.yview
        )
        self._tree.configure(yscrollcommand=scroll.set)
        self._tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self._tree.bind("<<TreeviewSelect>>", self._on_select)

        self._detail_var = tk.StringVar(
            master=self._window, value="Select an asset to inspect it."
        )
        tk.Label(
            self._window,
            textvariable=self._detail_var,
            bg=BG,
            fg=MUTED,
            font=(self._body_family, 9),
            anchor="w",
            justify="left",
            wraplength=960,
        ).pack(fill="x", padx=20)

        bottom = tk.Frame(self._window, bg=BG)
        bottom.pack(fill="x", padx=20, pady=(4, 12))
        self._status_var = tk.StringVar(
            master=self._window, value="No assets loaded."
        )
        tk.Label(
            bottom,
            textvariable=self._status_var,
            bg=BG,
            fg=MUTED,
            font=(self._body_family, 9),
            anchor="w",
        ).pack(side="left", fill="x", expand=True)
        close = ttk.Button(bottom, text="Close", command=self.close)
        close.pack(side="right")
        open_button = ttk.Button(
            bottom,
            text="Open in Mod Creator",
            command=self._open_selected,
        )
        open_button.pack(side="right", padx=(0, 8))

    def exists(self) -> bool:
        try:
            return bool(self._window.winfo_exists())
        except tk.TclError:
            return False

    def show(self) -> None:
        if not self.exists():
            return
        try:
            self._window.deiconify()
            self._window.update_idletasks()
            _apply_dark_titlebar(self._window)
            self._window.lift()
            self._window.focus_set()
        except tk.TclError:
            pass

    def close(self) -> None:
        try:
            if self.exists():
                self._window.destroy()
        except tk.TclError:
            pass

    def _browse_folder(self) -> None:
        path = filedialog.askdirectory(
            parent=self._window,
            title="Choose a folder of extracted assets",
        )
        if path:
            self._folder_var.set(path)
            self._load_folder()

    def _load_folder(self) -> None:
        path = self._folder_var.get().strip()
        if not path:
            self._browse_folder()
            return
        try:
            catalog = catalog_from_directory(path)
            source = DirectoryAssetSource(path, catalog)
            self._browser = AssetBrowser(catalog, source)
        except (BrowserError, ValueError, OSError) as exc:
            messagebox.showerror(
                "Asset browser", str(exc), parent=self._window
            )
            return
        self._source_status.set(f"Local folder: {path}")
        self._refresh()

    def _load_catalog(self) -> None:
        path = filedialog.askopenfilename(
            parent=self._window,
            title="Choose an asset catalog",
            filetypes=(
                ("Catalog files", "*.json *.txt"),
                ("All files", "*.*"),
            ),
        )
        if not path:
            return
        try:
            from .adapters.record import AssetCatalog

            catalog = AssetCatalog.load(path)
            self._browser = AssetBrowser(catalog, None)
        except (ValueError, OSError) as exc:
            messagebox.showerror(
                "Asset browser", str(exc), parent=self._window
            )
            return
        self._source_status.set(
            f"Catalog: {path} (configure a game profile to open assets)"
        )
        self._refresh()

    def _load_profile(self) -> None:
        try:
            from .adapters.record import RecordProfile

            profile = RecordProfile.from_environment(self._env)
            source = profile.asset_source()
            catalog = profile.load_catalog()
            self._browser = AssetBrowser(catalog, source)
        except (ValueError, OSError, RuntimeError) as exc:
            messagebox.showerror(
                "Asset browser",
                "The game profile is not configured: " + str(exc),
                parent=self._window,
            )
            return
        self._source_status.set(f"Game profile: {profile.root}")
        self._refresh()

    def _refresh(self) -> None:
        try:
            self._tree.delete(*self._tree.get_children())
        except tk.TclError:
            return
        self._items.clear()
        if self._browser is None:
            self._status_var.set("No assets loaded.")
            return
        asset_type = self._type_var.get()
        capability = self._capability_var.get()
        try:
            results = self._browser.search(
                self._search_var.get(),
                asset_type=(
                    None if asset_type == "All types" else asset_type
                ),
                capability=(
                    None
                    if capability == "All capabilities"
                    else capability
                ),
                supported_only=bool(self._supported_var.get()),
                limit=2000,
            )
        except BrowserError as exc:
            self._status_var.set(str(exc))
            return
        for asset in results:
            iid = f"asset::{len(self._items)}"
            self._items[iid] = asset
            self._tree.insert(
                "",
                "end",
                iid=iid,
                text=asset.path,
                values=(
                    asset.asset_type,
                    ", ".join(asset.capabilities) or "-",
                    "supported" if asset.supported else "unsupported",
                ),
            )
        self._status_var.set(
            f"{len(results)} asset(s) shown; "
            f"{len(self._browser.assets())} in catalog."
        )

    def _on_select(self, _event: Any = None) -> None:
        selection = self._tree.selection()
        if not selection:
            return
        asset = self._items.get(selection[0])
        if asset is None:
            return
        self._detail_var.set(f"{asset.path} - {asset.reason}")

    def _open_selected(self) -> None:
        selection = self._tree.selection()
        if not selection or self._browser is None:
            return
        asset = self._items.get(selection[0])
        if asset is None:
            return
        if not asset.supported:
            messagebox.showinfo(
                "Asset browser", asset.reason, parent=self._window
            )
            return
        try:
            opened = self._browser.open(asset.path)
        except BrowserError as exc:
            messagebox.showerror(
                "Asset browser", str(exc), parent=self._window
            )
            return
        self._on_open(opened)


def run_gui(
    *,
    game_root: str | os.PathLike[str] | None = None,
    state_dir: str | os.PathLike[str] | None = None,
    repak_path: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    opener: _OpenerFn | None = None,
    hide_console_if_owned: bool = False,
) -> int:
    """Open the desktop mod manager window and return a process status."""
    if tk is None or ttk is None or messagebox is None:
        detail = (
            str(_TK_IMPORT_ERROR) if _TK_IMPORT_ERROR else "Tk is unavailable"
        )
        raise GuiUnavailableError(f"desktop UI is not available ({detail})")
    values = os.environ if env is None else env
    _enable_windows_dpi_awareness()
    try:
        root = tk.Tk()
    except Exception as exc:
        raise GuiUnavailableError(
            f"desktop UI could not start ({terminal_text(str(exc))})"
        ) from exc
    root.withdraw()
    try:
        if hide_console_if_owned:
            _hide_own_console_if_owned()
        try:
            if game_root is None:
                resolved_root = _discover_game_root()
            else:
                resolved_root = Path(game_root)
            if state_dir is None:
                resolved_state = default_state_dir(resolved_root, env=values)
            else:
                resolved_state = Path(state_dir)
            installer = Installer(resolved_root, resolved_state)
        except (ValueError, OSError, RecursionError) as exc:
            messagebox.showerror(
                "MOON ANCHOR",
                f"MOON ANCHOR {__version__}\nCannot start: "
                f"{terminal_text(str(exc))}",
                parent=root,
            )
            return 1
        session = ModManagerSession(
            installer,
            repak_path=repak_path,
            env=values,
            opener=opener,
        )
        settings_path = updater_module.default_settings_path(values)
        window = ModManagerWindow(
            root, session, settings_path=settings_path, env=values
        )
        root.protocol("WM_DELETE_WINDOW", window.close)
        root.deiconify()
        root.update_idletasks()
        _apply_dark_titlebar(root)
        window.focus_initial()
        if window._settings.auto_check_updates:
            root.after(700, window.startup_update_check)
        root.mainloop()
        return 0
    finally:
        try:
            root.destroy()
        except Exception:
            pass


def run_creator(
    *,
    repak_path: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    hide_console_if_owned: bool = False,
) -> int:
    """Open the desktop Mod Creator window directly and return a status."""
    if tk is None or ttk is None or messagebox is None:
        detail = (
            str(_TK_IMPORT_ERROR) if _TK_IMPORT_ERROR else "Tk is unavailable"
        )
        raise GuiUnavailableError(f"desktop UI is not available ({detail})")
    values = os.environ if env is None else env
    _enable_windows_dpi_awareness()
    try:
        root = tk.Tk()
    except Exception as exc:
        raise GuiUnavailableError(
            f"desktop UI could not start ({terminal_text(str(exc))})"
        ) from exc
    root.withdraw()
    try:
        if hide_console_if_owned:
            _hide_own_console_if_owned()
        try:
            project = WorkbenchProject(
                repak_path=repak_path,
                env=values,
            )
            window = ModCreatorWindow(
                root,
                project.session,
                project=project,
                standalone=True,
            )
        except (
            CreatorError,
            ProjectError,
            ValueError,
            OSError,
            RecursionError,
        ) as exc:
            messagebox.showerror(
                "MOON ANCHOR Mod Creator",
                f"MOON ANCHOR {__version__}\nCannot start: "
                f"{terminal_text(str(exc))}",
                parent=root,
            )
            return 1
        window.show()
        root.mainloop()
        return 0
    finally:
        try:
            root.destroy()
        except Exception:
            pass


__all__ = [
    "AssetBrowserWindow",
    "CreatorError",
    "CreatorExportResult",
    "CreatorField",
    "GuiUnavailableError",
    "ManagerError",
    "ManagerSnapshot",
    "ModCreatorSession",
    "ModCreatorWindow",
    "ModManagerSession",
    "ModManagerWindow",
    "ModSummary",
    "ModUpdateInfo",
    "PreparedChange",
    "SPLASH_DISPLAY_NAME",
    "SetupCheck",
    "display_name_for",
    "format_size",
    "run_creator",
    "run_gui",
]
