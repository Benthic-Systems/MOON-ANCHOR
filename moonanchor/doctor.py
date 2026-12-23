"""Read-only installation diagnostics for the moonanchor doctor command.

Every check only reads local metadata and files. Doctor never writes to the
game installation or the asset cache, never installs dependencies, never runs
a cleanup, and never performs network requests.

Four states stay separate: an installation can be detected, an asset catalog
can be available, the optional script archive can be available, and
script-level editing can be supported. Detecting an installation does not
establish game compatibility, and script archive availability does not imply
script or bytecode editing support.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import sys

from .adapters.record.profile import (
    ProfileError,
    RecordProfile,
    available_script_archive,
    discover_record_game_root,
    record_layout,
)
from .adapters.record.repak import RepakError, find_repak_executable
from .cache import AssetCache, CacheError
from .contracts import ContractError
from .install import Installer, InstallError
from .paths import default_state_dir
from .processes import ProcessCheckError, find_running_game_processes
from .terminal import terminal_text

STATUS_OK = "ok"
STATUS_WARN = "warn"
STATUS_UNAVAILABLE = "unavailable"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"
STATUS_UNKNOWN = "unknown"

_MARKERS = {
    STATUS_OK: "[OK]",
    STATUS_WARN: "[!]",
    STATUS_UNAVAILABLE: "[--]",
    STATUS_FAILED: "[FAIL]",
    STATUS_SKIPPED: "[SKIP]",
    STATUS_UNKNOWN: "[??]",
}

CATEGORY_INSTALLATION = "Installation"
CATEGORY_ASSET_ACCESS = "Asset access"
CATEGORY_DEPENDENCIES = "Dependencies"
CATEGORY_LOCAL_STATE = "Local state"
CATEGORY_RUNTIME = "Runtime"
CATEGORY_COMPATIBILITY = "Compatibility"

_CATEGORY_ORDER = (
    CATEGORY_INSTALLATION,
    CATEGORY_ASSET_ACCESS,
    CATEGORY_DEPENDENCIES,
    CATEGORY_LOCAL_STATE,
    CATEGORY_RUNTIME,
    CATEGORY_COMPATIBILITY,
)

_PAK_KEY_ENV = "MOONANCHOR_RECORD_PAK_KEY"
_CACHE_ENV = "MOONANCHOR_RECORD_CACHE"
_REPAK_ENV = "MOONANCHOR_REPAK"
_MINIMUM_PYTHON = (3, 12)


@dataclass(frozen=True)
class DiagnosticCheck:
    """One read-only diagnostic result."""

    category: str
    name: str
    status: str
    detail: str = ""

    def __post_init__(self) -> None:
        if self.category not in _CATEGORY_ORDER:
            raise ValueError(f"unknown diagnostic category: {self.category!r}")
        if self.status not in _MARKERS:
            raise ValueError(f"unknown diagnostic status: {self.status!r}")
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("diagnostic check name must be a non-empty string")
        if not isinstance(self.detail, str):
            raise ValueError("diagnostic check detail must be a string")

    def render(self) -> str:
        line = f"  {_MARKERS[self.status]} {self.name}"
        if self.detail:
            line += f": {terminal_text(self.detail)}"
        return line


@dataclass(frozen=True)
class DoctorReport:
    """Read-only diagnostic report for one MOON ANCHOR installation."""

    root: Path | None
    checks: tuple[DiagnosticCheck, ...]

    def checks_for(self, category: str) -> tuple[DiagnosticCheck, ...]:
        return tuple(
            check for check in self.checks if check.category == category
        )

    @property
    def overall_status(self) -> str:
        statuses = {check.status for check in self.checks}
        if STATUS_FAILED in statuses:
            return STATUS_FAILED
        if STATUS_WARN in statuses:
            return STATUS_WARN
        return STATUS_OK

    def overall_text(self) -> str:
        status = self.overall_status
        if status == STATUS_FAILED:
            return "Not ready: review the failed checks above."
        if status == STATUS_WARN:
            return "Ready with warnings: review the [!] entries above."
        return "Ready for supported demo workflows."

    def render(self) -> str:
        lines = ["MOON ANCHOR DOCTOR", ""]
        for category in _CATEGORY_ORDER:
            checks = self.checks_for(category)
            if not checks:
                continue
            lines.append(category)
            lines.extend(check.render() for check in checks)
            lines.append("")
        lines.append(f"Overall: {self.overall_text()}")
        return "\n".join(lines) + "\n"

@dataclass(frozen=True)
class _DoctorContext:
    env: Mapping[str, str]
    platform: str
    game_root: Path | None
    cache_root: Path
    state_dir: Path | None
    state_error: str | None
    repak: str | None
    repak_error: str | None
    processes: Callable[[], Iterable[tuple[int, object]]] | None


def _format_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return (
                f"{value:.0f} {unit}"
                if unit == "B"
                else f"{value:.1f} {unit}"
            )
        value /= 1024
    return f"{size} B"


def _find_game_root(game_root, env, platform, steam_roots):
    if game_root is not None:
        candidate = Path(game_root)
        try:
            return candidate.resolve(strict=False), None
        except (OSError, RuntimeError, ValueError) as exc:
            return None, f"invalid game root {candidate}: {exc}"
    try:
        return (
            discover_record_game_root(
                env=env, platform=platform, steam_roots=steam_roots
            ),
            None,
        )
    except (ProfileError, OSError, ValueError) as exc:
        return None, str(exc)


def _installation_checks(
    root: Path | None, root_error: str | None
) -> list[DiagnosticCheck]:
    if root is None:
        detail = root_error or "no Record installation was found"
        return [
            DiagnosticCheck(
                CATEGORY_INSTALLATION, "Game root", STATUS_FAILED, detail
            ),
            DiagnosticCheck(
                CATEGORY_INSTALLATION,
                "Game files",
                STATUS_SKIPPED,
                "no game root was found",
            ),
        ]
    checks = [
        DiagnosticCheck(
            CATEGORY_INSTALLATION, "Game root", STATUS_OK, str(root)
        )
    ]
    try:
        is_directory = root.is_dir()
    except OSError as exc:
        checks.append(
            DiagnosticCheck(
                CATEGORY_INSTALLATION,
                "Game root",
                STATUS_FAILED,
                f"cannot inspect {root}: {exc}",
            )
        )
        return checks
    if not is_directory:
        checks[0] = DiagnosticCheck(
            CATEGORY_INSTALLATION,
            "Game root",
            STATUS_FAILED,
            f"not a directory: {root}",
        )
        checks.append(
            DiagnosticCheck(
                CATEGORY_INSTALLATION,
                "Game files",
                STATUS_SKIPPED,
                "game root is not a directory",
            )
        )
        return checks
    try:
        layout = record_layout(root)
    except ProfileError as exc:
        checks.append(
            DiagnosticCheck(
                CATEGORY_INSTALLATION, "Game files", STATUS_FAILED, str(exc)
            )
        )
        return checks
    for name, path in (
        ("Game executable", layout.executable),
        ("Main pak", layout.pak),
    ):
        checks.append(_required_file_check(name, path))
    script = available_script_archive(root)
    if script is not None:
        checks.append(
            DiagnosticCheck(
                CATEGORY_INSTALLATION,
                "Optional Script.uep",
                STATUS_OK,
                f"{script} (only needed for the explicit script-archive route)",
            )
        )
    else:
        checks.append(
            DiagnosticCheck(
                CATEGORY_INSTALLATION,
                "Optional Script.uep",
                STATUS_UNAVAILABLE,
                f"not available at {layout.script_archive}; ordinary mod "
                "workflows do not need it",
            )
        )
    return checks


def _required_file_check(name: str, path: Path) -> DiagnosticCheck:
    try:
        if not path.exists():
            return DiagnosticCheck(
                CATEGORY_INSTALLATION, name, STATUS_FAILED, f"missing: {path}"
            )
        if not path.is_file():
            return DiagnosticCheck(
                CATEGORY_INSTALLATION,
                name,
                STATUS_FAILED,
                f"not a regular file: {path}",
            )
    except OSError as exc:
        return DiagnosticCheck(
            CATEGORY_INSTALLATION,
            name,
            STATUS_FAILED,
            f"cannot inspect {path}: {exc}",
        )
    return DiagnosticCheck(
        CATEGORY_INSTALLATION, name, STATUS_OK, str(path)
    )

def _make_profile(context: _DoctorContext) -> RecordProfile:
    values = dict(context.env)
    values["MOONANCHOR_RECORD_DIR"] = str(context.game_root)
    values["MOONANCHOR_RECORD_CACHE"] = str(context.cache_root)
    if context.repak is not None:
        values["MOONANCHOR_REPAK"] = context.repak
    return RecordProfile.from_environment(values)


def _asset_checks(context: _DoctorContext) -> list[DiagnosticCheck]:
    checks = [
        DiagnosticCheck(
            CATEGORY_ASSET_ACCESS,
            "Cache location",
            STATUS_OK,
            str(context.cache_root),
        )
    ]
    key = context.env.get(_PAK_KEY_ENV)
    has_key = isinstance(key, str) and bool(key.strip())
    checks.append(
        DiagnosticCheck(
            CATEGORY_ASSET_ACCESS,
            "Encryption key",
            STATUS_OK if has_key else STATUS_UNAVAILABLE,
            "configured"
            if has_key
            else f"not configured ({_PAK_KEY_ENV}); needed to read assets "
            "from the pak",
        )
    )
    if context.game_root is None:
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Profile initialized",
                STATUS_SKIPPED,
                "no game root was found",
            )
        )
        return checks
    try:
        profile = _make_profile(context)
    except (ProfileError, OSError, ValueError, RuntimeError) as exc:
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Profile initialized",
                STATUS_FAILED,
                str(exc),
            )
        )
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Asset catalog",
                STATUS_SKIPPED,
                "profile did not initialize",
            )
        )
        return checks
    checks.append(
        DiagnosticCheck(
            CATEGORY_ASSET_ACCESS,
            "Profile initialized",
            STATUS_OK,
            str(profile.root),
        )
    )
    try:
        catalog = profile.load_catalog()
    except (ProfileError, OSError, ValueError, RuntimeError) as exc:
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Asset catalog",
                STATUS_FAILED,
                str(exc),
            )
        )
    else:
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Asset catalog",
                STATUS_OK,
                f"{len(catalog)} entries",
            )
        )
    return checks


def _tool_version(executable: str) -> str | None:
    try:
        completed = subprocess.run(
            [executable, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if completed.returncode != 0:
        return None
    output = (completed.stdout or completed.stderr or "").strip()
    if not output:
        return None
    return output.splitlines()[0].strip()[:120] or None


def _dependency_checks(context: _DoctorContext) -> list[DiagnosticCheck]:
    checks = []
    version = ".".join(str(part) for part in sys.version_info[:3])
    if sys.version_info[:2] >= _MINIMUM_PYTHON:
        checks.append(
            DiagnosticCheck(
                CATEGORY_DEPENDENCIES,
                "Python",
                STATUS_OK,
                f"{version} ({sys.executable})",
            )
        )
    else:
        checks.append(
            DiagnosticCheck(
                CATEGORY_DEPENDENCIES,
                "Python",
                STATUS_FAILED,
                f"{version}; Python 3.12 or newer is required",
            )
        )
    if context.repak_error is not None:
        checks.append(
            DiagnosticCheck(
                CATEGORY_DEPENDENCIES,
                "repak",
                STATUS_FAILED,
                context.repak_error,
            )
        )
    elif context.repak is None:
        checks.append(
            DiagnosticCheck(
                CATEGORY_DEPENDENCIES,
                "repak",
                STATUS_WARN,
                "not found; packaging, .moonmod installs, and pak "
                "verification need it (set MOONANCHOR_REPAK or add it to PATH)",
            )
        )
    else:
        executable = Path(context.repak)
        try:
            exists = executable.is_file()
        except OSError:
            exists = False
        if not exists:
            checks.append(
                DiagnosticCheck(
                    CATEGORY_DEPENDENCIES,
                    "repak",
                    STATUS_FAILED,
                    f"not a file: {executable}",
                )
            )
        else:
            tool_version = _tool_version(context.repak)
            detail = str(executable)
            if tool_version is not None:
                detail += f" ({tool_version})"
            checks.append(
                DiagnosticCheck(
                    CATEGORY_DEPENDENCIES,
                    "repak",
                    STATUS_OK,
                    detail,
                )
            )
    return checks

def _local_state_checks(context: _DoctorContext) -> list[DiagnosticCheck]:
    checks = []
    cache_root = context.cache_root
    try:
        cache_exists = cache_root.is_dir()
    except OSError as exc:
        checks.append(
            DiagnosticCheck(
                CATEGORY_LOCAL_STATE,
                "Cache directory",
                STATUS_FAILED,
                f"cannot inspect {cache_root}: {exc}",
            )
        )
    else:
        if not cache_exists:
            checks.append(
                DiagnosticCheck(
                    CATEGORY_LOCAL_STATE,
                    "Cache directory",
                    STATUS_UNAVAILABLE,
                    f"{cache_root} does not exist yet; it is created on the "
                    "first asset read",
                )
            )
        else:
            try:
                assets = AssetCache(cache_root).list_assets()
            except (CacheError, ContractError, OSError) as exc:
                checks.append(
                    DiagnosticCheck(
                        CATEGORY_LOCAL_STATE,
                        "Cache directory",
                        STATUS_FAILED,
                        f"{cache_root}: {exc}",
                    )
                )
            else:
                total = sum(asset.size for asset in assets)
                checks.append(
                    DiagnosticCheck(
                        CATEGORY_LOCAL_STATE,
                        "Cache directory",
                        STATUS_OK,
                        f"{cache_root} ({len(assets)} cached asset(s), "
                        f"{_format_size(total)})",
                    )
                )
    if context.state_error is not None:
        checks.append(
            DiagnosticCheck(
                CATEGORY_LOCAL_STATE,
                "Install state",
                STATUS_FAILED,
                context.state_error,
            )
        )
        return checks
    if context.state_dir is None or context.game_root is None:
        checks.append(
            DiagnosticCheck(
                CATEGORY_LOCAL_STATE,
                "Install state",
                STATUS_SKIPPED,
                "no game root or state directory was resolved",
            )
        )
        return checks
    state = context.state_dir
    try:
        state_exists = state.is_dir()
    except OSError as exc:
        checks.append(
            DiagnosticCheck(
                CATEGORY_LOCAL_STATE,
                "Install state",
                STATUS_FAILED,
                f"cannot inspect {state}: {exc}",
            )
        )
        return checks
    if not state_exists:
        checks.append(
            DiagnosticCheck(
                CATEGORY_LOCAL_STATE,
                "Install state",
                STATUS_UNAVAILABLE,
                f"{state} does not exist yet; no mods are installed "
                "through MOON ANCHOR",
            )
        )
        return checks
    try:
        records = Installer(context.game_root, state).list_installs()
    except (InstallError, ValueError, OSError) as exc:
        checks.append(
            DiagnosticCheck(
                CATEGORY_LOCAL_STATE,
                "Install state",
                STATUS_FAILED,
                str(exc),
            )
        )
        return checks
    files = sum(len(record.files) for record in records)
    backups = sum(
        item.original_size or 0
        for record in records
        for item in record.files
    )
    checks.append(
        DiagnosticCheck(
            CATEGORY_LOCAL_STATE,
            "Install state",
            STATUS_OK,
            f"{state} ({len(records)} installed mod(s), {files} file(s), "
            f"{_format_size(backups)} in backups)",
        )
    )
    return checks


def _runtime_checks(context: _DoctorContext) -> list[DiagnosticCheck]:
    if context.game_root is None:
        return [
            DiagnosticCheck(
                CATEGORY_RUNTIME,
                "Game process",
                STATUS_SKIPPED,
                "no game root was found",
            )
        ]
    try:
        running = find_running_game_processes(
            context.game_root, processes=context.processes
        )
    except (ProcessCheckError, OSError) as exc:
        return [
            DiagnosticCheck(
                CATEGORY_RUNTIME,
                "Game process",
                STATUS_FAILED,
                f"cannot determine: {exc}",
            )
        ]
    if running:
        shown = ", ".join(str(item.pid) for item in running[:5])
        more = f" and {len(running) - 5} more" if len(running) > 5 else ""
        return [
            DiagnosticCheck(
                CATEGORY_RUNTIME,
                "Game process",
                STATUS_WARN,
                f"running process(es): {shown}{more}; close the game before "
                "installing or removing mods",
            )
        ]
    return [
        DiagnosticCheck(
            CATEGORY_RUNTIME,
            "Game process",
            STATUS_OK,
            "no Record process is running; install and removal operations "
            "can proceed",
        )
    ]


def _compatibility_checks() -> list[DiagnosticCheck]:
    return [
        DiagnosticCheck(
            CATEGORY_COMPATIBILITY,
            "Full-release validation",
            STATUS_UNKNOWN,
            "pending; support is limited to the documented Fate/EXTRA Record "
            "demo layout. Detecting an installation does not verify game "
            "compatibility.",
        )
    ]

def run_doctor(
    *,
    game_root: str | os.PathLike[str] | None = None,
    state_dir: str | os.PathLike[str] | None = None,
    cache_root: str | os.PathLike[str] | None = None,
    repak_path: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    steam_roots: tuple[Path, ...] | None = None,
    processes: Callable[[], Iterable[tuple[int, object]]] | None = None,
) -> DoctorReport:
    """Run every read-only diagnostic and return the grouped report.

    The env, platform, steam_roots, and processes arguments are injectable
    for tests. Nothing is written, installed, cleaned, or fetched.
    """
    values = os.environ if env is None else env
    plat = sys.platform if platform is None else platform
    root, root_error = _find_game_root(game_root, values, plat, steam_roots)
    if cache_root is not None:
        cache = Path(cache_root)
    else:
        configured_cache = values.get(_CACHE_ENV)
        cache = (
            Path(configured_cache)
            if configured_cache
            else Path.cwd() / ".cache" / "record"
        )
    resolved_state: Path | None = None
    state_error: str | None = None
    if state_dir is not None:
        resolved_state = Path(state_dir)
    elif root is not None:
        try:
            resolved_state = default_state_dir(
                root, env=values, platform=plat
            )
        except (OSError, ValueError) as exc:
            state_error = (
                f"cannot resolve the default state directory: {exc}"
            )
    explicit_repak = (
        repak_path
        if repak_path is not None
        else values.get(_REPAK_ENV)
    )
    try:
        repak = find_repak_executable(repak_path, env=values)
        repak_error = None
    except RepakError as exc:
        # A missing tool is a warning; an invalid configured value is an error.
        repak = None
        repak_error = str(exc) if explicit_repak is not None else None
    context = _DoctorContext(
        env=values,
        platform=plat,
        game_root=root,
        cache_root=cache,
        state_dir=resolved_state,
        state_error=state_error,
        repak=repak,
        repak_error=repak_error,
        processes=processes,
    )
    checks: list[DiagnosticCheck] = []
    checks.extend(_installation_checks(root, root_error))
    checks.extend(_asset_checks(context))
    checks.extend(_dependency_checks(context))
    checks.extend(_local_state_checks(context))
    checks.extend(_runtime_checks(context))
    checks.extend(_compatibility_checks())
    return DoctorReport(root=root, checks=tuple(checks))


__all__ = [
    "DiagnosticCheck",
    "DoctorReport",
    "run_doctor",
]
