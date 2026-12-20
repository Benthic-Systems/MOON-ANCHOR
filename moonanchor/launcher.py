"""Guided interactive menu for installing and managing Record mods."""
from __future__ import annotations

from collections.abc import Callable, Mapping
import os
from pathlib import Path
import webbrowser

from . import __version__
from .install import Installer
from .paths import default_state_dir
from .processes import ensure_game_not_running
from .terminal import terminal_text

SPLASH_MOD_ID = "live-moon-anchor-splash"
SPLASH_PATCH_ENV = "MOONANCHOR_SPLASH_PATCH"
AP_PLANNER_URL = "https://benthic-systems.github.io/MOON-ANCHOR/AP-PLANNER/"

_InputFn = Callable[[str], str]
_OutputFn = Callable[[str], None]
_OpenerFn = Callable[[str], object]


def local_splash_patch_path(
    state_root: str | os.PathLike[str],
    *,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Return the expected path of the optional local splash patch pak."""
    values = os.environ if env is None else env
    override = values.get(SPLASH_PATCH_ENV)
    if isinstance(override, str) and override.strip():
        return Path(override)
    root = Path(state_root)
    if root.parent.name.casefold() == "roots":
        base = root.parent.parent
    else:
        base = root.parent
    return base / "extras" / SPLASH_MOD_ID / f"{SPLASH_MOD_ID}.pak"


def _discover_game_root() -> Path:
    from .adapters.record import discover_record_game_root

    return discover_record_game_root()


def _resolve_repak(
    repak_path: str | os.PathLike[str] | None,
    env: Mapping[str, str] | None = None,
) -> str:
    from .adapters.record import find_repak_executable

    try:
        return find_repak_executable(repak_path, env=env)
    except RuntimeError as exc:
        raise ValueError(str(exc)) from exc


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _prepare_bundle(path: Path, repak_path: str):
    from .adapters.record import (
        RepakCli,
        load_mod_bundle,
        verify_mod_bundle,
    )

    bundle = load_mod_bundle(path)
    payload = verify_mod_bundle(bundle, RepakCli(repak_path))
    return bundle, payload


def _prepare_splash(path: Path, repak_path: str):
    from .adapters.record import (
        RepakCli,
        patch_pak_install_payload,
        verify_patch_pak,
    )

    verified = verify_patch_pak(
        path, RepakCli(repak_path), mod_id=SPLASH_MOD_ID
    )
    return patch_pak_install_payload(verified)


def _clean_path_input(value: str) -> str:
    text = value.strip()
    if (
        len(text) >= 2
        and text[0] == text[-1]
        and text[0] in ('"', "'")
    ):
        text = text[1:-1].strip()
    return text


def _backup_counts(record) -> tuple[int, int]:
    backups = [item for item in record.files if item.existed_before]
    backup_size = sum(item.original_size or 0 for item in backups)
    return len(backups), backup_size


class _GuidedMenu:
    def __init__(
        self,
        *,
        installer: Installer,
        repak_path: str | os.PathLike[str] | None,
        input_fn: _InputFn,
        output_fn: _OutputFn,
        opener: _OpenerFn,
        env: Mapping[str, str],
    ) -> None:
        self._installer = installer
        self._repak_path = repak_path
        self._input_fn = input_fn
        self._output_fn = output_fn
        self._opener = opener
        self._env = env

    def _out(self, text: str = "") -> None:
        self._output_fn(text)

    def _ask(self, prompt: str) -> str:
        return self._input_fn(prompt)

    def _confirm(self, prompt: str) -> bool:
        answer = self._ask(prompt).strip().casefold()
        return answer in ("y", "yes")

    def _render_install_plan(self, plan, state_root: Path) -> None:
        self._out(f"Install plan: {terminal_text(plan.mod_id)}")
        self._out(f"  game folder: {terminal_text(str(plan.root))}")
        for item in plan.files:
            self._out(
                f"  {item.action}: {terminal_text(item.path)} "
                f"sha256={item.new_sha256} size={item.size}"
            )
        self._out(f"  state folder: {terminal_text(str(state_root))}")

    def _render_uninstall_plan(self, plan) -> None:
        self._out(f"Uninstall plan: {terminal_text(plan.mod_id)}")
        self._out(f"  game folder: {terminal_text(str(plan.root))}")
        for item in plan.files:
            self._out(f"  {item.action}: {terminal_text(item.path)}")

    def _apply_install_payload(self, payload, *, what: str) -> bool:
        try:
            plan = self._installer.plan_install(payload)
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            self._out(f"Could not prepare {what}: {terminal_text(str(exc))}")
            return False
        self._render_install_plan(plan, self._installer.state_root)
        self._out(
            "Close Fate/EXTRA Record before installing. Backups let you "
            "remove the mod and restore the original files."
        )
        if not self._confirm("Install this mod? [y/N]: "):
            self._out("Cancelled.")
            return False
        try:
            ensure_game_not_running(self._installer.root)
            record = self._installer.apply_install(payload)
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            self._out(f"Could not install: {terminal_text(str(exc))}")
            return False
        self._out(
            f"Installed {terminal_text(record.mod_id)}: "
            f"{len(record.files)} file(s)"
        )
        return True

    def _install_mod(self) -> None:
        raw = self._ask(
            "Path to the .moonmod mod file "
            "(drag it into this window, or 0 to cancel): "
        )
        cleaned = _clean_path_input(raw)
        if not cleaned or cleaned == "0":
            self._out("Cancelled.")
            return
        path = Path(cleaned).expanduser()
        if not _is_file(path):
            self._out(f"Mod file not found: {terminal_text(str(path))}")
            return
        try:
            repak = _resolve_repak(self._repak_path, self._env)
            bundle, payload = _prepare_bundle(path, repak)
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            self._out(f"Could not read mod file: {terminal_text(str(exc))}")
            return
        self._out(
            f"Mod: {terminal_text(bundle.mod_id)} "
            f"sha256={bundle.archive_sha256} size={bundle.archive_size}"
        )
        self._apply_install_payload(payload, what="mod")

    def _install_splash(self, patch_path: Path) -> None:
        if not _is_file(patch_path):
            self._out(
                "No local MOON ANCHOR splash patch is available. This "
                "optional extra requires a locally built splash patch."
            )
            return
        try:
            repak = _resolve_repak(self._repak_path, self._env)
            payload = _prepare_splash(patch_path, repak)
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            self._out(
                f"Could not read local splash patch: "
                f"{terminal_text(str(exc))}"
            )
            return
        self._out(
            "Optional local MOON ANCHOR splash: shows the MOON ANCHOR emblem "
            "and wordmark on black at the end of the startup logo sequence, "
            "right before the title screen. The game title stays untouched."
        )
        self._apply_install_payload(payload, what="splash patch")

    def _remove_mod(self, mod_id: str) -> None:
        try:
            plan = self._installer.plan_uninstall(mod_id)
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            self._out(f"Could not plan removal: {terminal_text(str(exc))}")
            return
        self._render_uninstall_plan(plan)
        if not self._confirm(
            "Remove this mod and restore backups? Close Fate/EXTRA Record "
            "first. [y/N]: "
        ):
            self._out("Cancelled.")
            return
        try:
            ensure_game_not_running(self._installer.root)
            record = self._installer.apply_uninstall(mod_id)
        except (ValueError, OSError, RuntimeError, RecursionError) as exc:
            self._out(f"Could not remove mod: {terminal_text(str(exc))}")
            return
        self._out(
            f"Uninstalled {terminal_text(record.mod_id)}: "
            f"{len(record.files)} file(s)"
        )

    def _manage_mods(self, records) -> None:
        if not records:
            self._out("No mods are installed. Nothing to remove.")
            return
        self._out("Installed mods:")
        for index, record in enumerate(records, 1):
            size = sum(item.size for item in record.files)
            backups, backup_size = _backup_counts(record)
            self._out(
                f"  {index}. {terminal_text(record.mod_id)}: "
                f"{len(record.files)} file(s), {size} bytes; "
                f"backups: {backups} file(s), {backup_size} bytes"
            )
        answer = self._ask(
            "Enter a mod number to remove, or 0 to go back: "
        ).strip()
        if answer == "0":
            return
        if (
            not answer.isascii()
            or not answer.isdigit()
            or len(answer) > 9
        ):
            self._out("Please choose a listed number.")
            return
        index = int(answer)
        if not 1 <= index <= len(records):
            self._out("Please choose a listed number.")
            return
        record = records[index - 1]
        self._remove_mod(record.mod_id)

    def _check_setup(self, records) -> None:
        self._out(
            f"Game folder: {terminal_text(str(self._installer.root))}"
        )
        self._out(
            f"State folder: {terminal_text(str(self._installer.state_root))}"
        )
        self._out(f"Installed mods: {len(records)}")
        if not records:
            self._out("No installed mods are recorded.")
            return
        for record in records:
            try:
                self._installer.verify_install(record.mod_id)
            except (ValueError, OSError, RecursionError) as exc:
                self._out(
                    f"  [failed] {terminal_text(record.mod_id)}: "
                    f"{terminal_text(str(exc))}"
                )
            else:
                backups, _ = _backup_counts(record)
                self._out(
                    f"  [ok] {terminal_text(record.mod_id)}: "
                    f"{len(record.files)} file(s), {backups} backup(s)"
                )

    def _open_planner(self) -> None:
        self._out(
            f"Opening AP Planner in your browser (needs internet): "
            f"{AP_PLANNER_URL}"
        )
        try:
            opened = self._opener(AP_PLANNER_URL)
        except Exception as exc:
            self._out(
                f"Could not open a browser automatically: "
                f"{terminal_text(str(exc))}"
            )
            self._out(
                f"Open this address manually: {AP_PLANNER_URL}"
            )
            return
        if opened is False:
            self._out(
                f"No browser was opened automatically. Open this address "
                f"manually: {AP_PLANNER_URL}"
            )

    def run(self) -> int:
        self._out(f"MOON ANCHOR {__version__} - guided player menu")
        self._out(
            f"Game folder: {terminal_text(str(self._installer.root))}"
        )
        self._out(
            f"State folder: {terminal_text(str(self._installer.state_root))}"
        )
        self._out(
            "Game files are changed only after you confirm an install or "
            "removal."
        )
        while True:
            records = self._installer.list_installs()
            installed_ids = {record.mod_id for record in records}
            splash_installed = SPLASH_MOD_ID in installed_ids
            splash_patch = local_splash_patch_path(
                self._installer.state_root, env=self._env
            )
            splash_available = _is_file(splash_patch)
            self._out("")
            self._out(f"Installed mods: {len(records)}")
            self._out("  1) Install a mod (.moonmod file)")
            self._out("  2) List or remove installed mods")
            self._out("  3) Check game setup")
            self._out("  4) Open AP Planner website (online)")
            if splash_installed:
                self._out("  5) Remove MOON ANCHOR startup splash")
            elif splash_available:
                self._out(
                    "  5) Install MOON ANCHOR startup splash "
                    "(optional local patch)"
                )
            self._out("  0) Exit")
            choice = self._ask("Choose an option: ").strip()
            if choice == "0":
                return 0
            if choice == "1":
                self._install_mod()
            elif choice == "2":
                self._manage_mods(records)
            elif choice == "3":
                self._check_setup(records)
            elif choice == "4":
                self._open_planner()
            elif choice == "5" and splash_installed:
                self._remove_mod(SPLASH_MOD_ID)
            elif choice == "5" and splash_available:
                self._install_splash(splash_patch)
            else:
                self._out("Please choose a number from the menu.")


def _pause_if_needed(pause_on_exit: bool, input_fn: _InputFn) -> None:
    if not pause_on_exit:
        return
    try:
        input_fn("Press Enter to close...")
    except (EOFError, KeyboardInterrupt):
        pass


def run_launcher(
    *,
    game_root: str | os.PathLike[str] | None = None,
    state_dir: str | os.PathLike[str] | None = None,
    repak_path: str | os.PathLike[str] | None = None,
    input_fn: _InputFn | None = None,
    output_fn: _OutputFn | None = None,
    opener: _OpenerFn | None = None,
    pause_on_exit: bool = False,
    env: Mapping[str, str] | None = None,
) -> int:
    """Run the guided interactive player menu."""
    values = os.environ if env is None else env
    ask = input if input_fn is None else input_fn
    write = print if output_fn is None else output_fn
    open_url = webbrowser.open if opener is None else opener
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
        write(f"MOON ANCHOR {__version__} - guided player menu")
        write(f"Cannot start: {terminal_text(str(exc))}")
        _pause_if_needed(pause_on_exit, ask)
        return 1
    try:
        status = _GuidedMenu(
            installer=installer,
            repak_path=repak_path,
            input_fn=ask,
            output_fn=write,
            opener=open_url,
            env=values,
        ).run()
    except EOFError:
        write("")
        status = 0
    except KeyboardInterrupt:
        write("")
        status = 0
    except (ValueError, OSError, RuntimeError, RecursionError) as exc:
        write(f"Error: {terminal_text(str(exc))}")
        status = 1
    _pause_if_needed(pause_on_exit, ask)
    return status


__all__ = [
    "AP_PLANNER_URL",
    "SPLASH_MOD_ID",
    "SPLASH_PATCH_ENV",
    "local_splash_patch_path",
    "run_launcher",
]
