"""Desktop mod manager window for installing and removing Record mods.

The Tk widgets are optional: the display-independent session and plan
models below can be imported and tested on systems without Tk or a display.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import os
from pathlib import Path
import sys
from typing import Any
import webbrowser

try:  # pragma: no cover - depends on the Python build and platform
    import tkinter as tk
    from tkinter import filedialog, font as tkfont, messagebox, ttk
    _TK_IMPORT_ERROR: BaseException | None = None
except Exception as exc:  # pragma: no cover - e.g. Python built without Tk
    tk = None  # type: ignore[assignment]
    filedialog = None  # type: ignore[assignment]
    tkfont = None  # type: ignore[assignment]
    messagebox = None  # type: ignore[assignment]
    ttk = None  # type: ignore[assignment]
    _TK_IMPORT_ERROR = exc

from . import __version__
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

    def apply_change(self, change: PreparedChange) -> InstallRecord:
        verb = "install" if change.action == "install" else "remove"
        try:
            ensure_game_not_running(self.installer.root)
            if change.action == "install":
                if not isinstance(change.payload, InstallPayload):
                    raise ManagerError("Install request is incomplete.")
                return self.installer.apply_install(change.payload)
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

    def __init__(self, root: Any, session: ModManagerSession) -> None:
        self._root = root
        self._session = session
        self._snapshot: ManagerSnapshot | None = None
        self._status_var = tk.StringVar(master=root, value="")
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
        self._configure_root()
        self._configure_style()
        self._build_layout()
        if self.refresh():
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
        tk.Label(
            header,
            text=f"v{__version__}",
            bg=SURFACE,
            fg=MUTED,
            font=(self._mono, 9),
            padx=10,
            pady=5,
            highlightbackground=BORDER,
            highlightthickness=1,
        ).pack(side="right", anchor="n", pady=(4, 0))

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
            title = (
                "Could not install mod"
                if change.action == "install"
                else "Could not remove mod"
            )
            if self.refresh():
                self._report_error(title, str(exc))
            return
        self._set_busy(False)
        if not self.refresh():
            return
        verb = "Installed" if change.action == "install" else "Removed"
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
        self._make_text_box(content, "\n".join(change.plan_lines))
        buttons = tk.Frame(content, bg=BG)
        buttons.pack(fill="x")
        result = {"confirmed": False}

        def cancel() -> None:
            window.destroy()

        def confirm() -> None:
            result["confirmed"] = True
            window.destroy()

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
        self._make_text_box(content, body)
        buttons = tk.Frame(content, bg=BG)
        buttons.pack(fill="x")

        def close() -> None:
            window.destroy()

        close_button = ttk.Button(
            buttons,
            text="Close",
            style="Primary.TButton",
            command=close,
        )
        close_button.pack(side="right")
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
        window = ModManagerWindow(root, session)
        root.deiconify()
        root.update_idletasks()
        _apply_dark_titlebar(root)
        window.focus_initial()
        root.mainloop()
        return 0
    finally:
        try:
            root.destroy()
        except Exception:
            pass


__all__ = [
    "GuiUnavailableError",
    "ManagerError",
    "ManagerSnapshot",
    "ModManagerSession",
    "ModManagerWindow",
    "ModSummary",
    "PreparedChange",
    "SPLASH_DISPLAY_NAME",
    "SetupCheck",
    "display_name_for",
    "format_size",
    "run_gui",
]
