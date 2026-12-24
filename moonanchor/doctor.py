"""Read-only installation diagnostics for the moonanchor doctor command.

Every check only reads local metadata and files. Doctor never writes to the
game installation or the asset cache, never installs dependencies, never runs
a cleanup, and never performs network requests. Its only subprocess is a
bounded repak version probe run with a sanitized environment and without an
encryption key; raw tool output is never included in the report.

Readiness is an explicit, conservative model over check impact:

- Ready: every required check is OK and every optional check is OK.
- Degraded: required checks are OK but an optional check is not OK, or a
  required check is a warning.
- Not ready: a required check failed or is unavailable.
- Undetermined: a required check is unknown or was skipped, so the
  installation cannot be judged.

Installation detection, asset catalog availability, script archive
availability, and script editing support remain separate states. Detecting an
installation does not establish game compatibility, and script archive
availability does not imply script or bytecode editing support.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
import os
import stat
import threading
from pathlib import Path
import re
import subprocess
import sys

from .adapters.record.catalog import AssetCatalog, CatalogError
from .adapters.record.profile import (
    ProfileError,
    RecordProfile,
    available_script_archive,
    discover_record_game_root,
    record_layout,
)
from .adapters.record.repak import RepakError, find_repak_executable
from .cache import (
    BLOB_CORRUPT,
    BLOB_INACCESSIBLE,
    BLOB_MISSING,
    AssetCache,
    CacheError,
)
from .contracts import ContractError
from .install import Installer, InstallError
from .paths import default_state_dir
from .processes import ProcessCheckError, scan_running_game_processes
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

IMPACT_REQUIRED = "required"
IMPACT_OPTIONAL = "optional"
IMPACT_INFO = "info"
_IMPACTS = (IMPACT_REQUIRED, IMPACT_OPTIONAL, IMPACT_INFO)

READINESS_READY = "ready"
READINESS_DEGRADED = "degraded"
READINESS_NOT_READY = "not-ready"
READINESS_UNDETERMINED = "undetermined"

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
_CATALOG_ENV = "MOONANCHOR_RECORD_CATALOG"
_REPAK_ENV = "MOONANCHOR_REPAK"
_MINIMUM_PYTHON = (3, 12)
_TOOL_TIMEOUT_SECONDS = 10
_MAX_TOOL_OUTPUT = 4096
_REPAK_VERSION_RE = re.compile(
    r"repak +v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})", re.IGNORECASE
)
_SENSITIVE_ENV_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")
_ENVIRONMENT: Mapping[str, str] | None = None


@dataclass(frozen=True)
class DiagnosticCheck:
    """One read-only diagnostic result.

    impact decides how the result feeds the readiness model: required checks
    gate readiness, optional checks can degrade it, and informational checks
    are reported but never change it.
    """

    category: str
    name: str
    status: str
    detail: str = ""
    impact: str = IMPACT_OPTIONAL

    def __post_init__(self) -> None:
        if self.category not in _CATEGORY_ORDER:
            raise ValueError(f"unknown diagnostic category: {self.category!r}")
        if self.status not in _MARKERS:
            raise ValueError(f"unknown diagnostic status: {self.status!r}")
        if self.impact not in _IMPACTS:
            raise ValueError(f"unknown diagnostic impact: {self.impact!r}")
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("diagnostic check name must be a non-empty string")
        if not isinstance(self.detail, str):
            raise ValueError("diagnostic check detail must be a string")
        # Defense in depth: secrets from the injected environment must never
        # appear in any check detail, regardless of which helper produced it.
        object.__setattr__(
            self, "detail", _bounded(self.detail, limit=1000)
        )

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
    def readiness(self) -> str:
        required = tuple(
            check for check in self.checks if check.impact == IMPACT_REQUIRED
        )
        optional = tuple(
            check for check in self.checks if check.impact == IMPACT_OPTIONAL
        )
        if not required:
            return READINESS_UNDETERMINED
        if any(
            check.status in (STATUS_FAILED, STATUS_UNAVAILABLE)
            for check in required
        ):
            return READINESS_NOT_READY
        if any(
            check.status in (STATUS_UNKNOWN, STATUS_SKIPPED)
            for check in required
        ):
            return READINESS_UNDETERMINED
        if any(check.status != STATUS_OK for check in required + optional):
            return READINESS_DEGRADED
        return READINESS_READY

    def readiness_text(self) -> str:
        readiness = self.readiness
        if readiness == READINESS_READY:
            return (
                "Ready for supported demo workflows. "
                "Full-release compatibility is not verified."
            )
        if readiness == READINESS_DEGRADED:
            return (
                "Degraded: core requirements are met, but some capabilities "
                "are unavailable or unverified. Review the non-[OK] entries "
                "above."
            )
        if readiness == READINESS_NOT_READY:
            return "Not ready: a required check failed. Fix the [FAIL] entries above."
        return (
            "Undetermined: essential checks could not establish whether the "
            "installation is usable."
        )

    def render(self) -> str:
        lines = ["MOON ANCHOR DOCTOR", ""]
        for category in _CATEGORY_ORDER:
            checks = self.checks_for(category)
            if not checks:
                continue
            lines.append(category)
            lines.extend(check.render() for check in checks)
            lines.append("")
        lines.append(f"Overall: {self.readiness_text()}")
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


def _environment_for_redaction(
    env: Mapping[str, str] | None = None,
) -> Mapping[str, str] | None:
    if env is not None:
        return env
    return _ENVIRONMENT if _ENVIRONMENT is not None else os.environ


def _redact_sensitive(text: object, env: Mapping[str, str] | None = None) -> str:
    """Remove configured secrets from diagnostic text.

    Returns a generic placeholder rather than raw text when the environment
    cannot be inspected reliably, so raw exception messages are never
    exposed without established safe redaction.
    """
    value = str(text)
    values = _environment_for_redaction(env)
    if not isinstance(values, Mapping):
        return "[redacted diagnostic detail]"
    secret_values: set[str] = set()
    for name, item in values.items():
        if not isinstance(name, str):
            return "[redacted diagnostic detail]"
        if name == _PAK_KEY_ENV or any(
            marker in name.upper() for marker in _SENSITIVE_ENV_MARKERS
        ):
            if item is None:
                continue
            if not isinstance(item, str):
                return "[redacted diagnostic detail]"
            if item:
                secret_values.add(item)
                secret_values.add(item.strip())
    for secret in sorted(secret_values, key=len, reverse=True):
        if not secret:
            continue
        # Tolerate whitespace/formatting variations around multi-character
        # secrets without requiring the exact byte sequence.
        tokens = [re.escape(part) for part in secret.split() if part]
        pattern = (
            r"\s*".join(tokens)
            if len(tokens) > 1
            else re.escape(secret)
        )
        flags = re.IGNORECASE if len(secret.strip()) >= 6 else 0
        value = re.sub(pattern, "[redacted]", value, flags=flags)
    return value


def _bounded(
    text: object, limit: int = 300, env: Mapping[str, str] | None = None
) -> str:
    value = " ".join(_redact_sensitive(text, env).split())
    if len(value) <= limit:
        return value
    return value[: limit - 3] + "..."


def _safe_exception(exc: object, env: Mapping[str, str] | None = None) -> str:
    """Render an exception for diagnostics only after established redaction."""
    return _bounded(exc, env=env)


def _find_game_root(game_root, env, platform, steam_roots):
    if game_root is not None:
        candidate = Path(game_root)
        try:
            return candidate.resolve(strict=False), None
        except (OSError, RuntimeError, ValueError) as exc:
            return None, _bounded(f"invalid game root {candidate}: {exc}")
    try:
        return (
            discover_record_game_root(
                env=env, platform=platform, steam_roots=steam_roots
            ),
            None,
        )
    except (ProfileError, OSError, ValueError) as exc:
        return None, _bounded(exc)


def _installation_checks(
    root: Path | None, root_error: str | None
) -> list[DiagnosticCheck]:
    if root is None:
        detail = root_error or "no Record installation was found"
        return [
            DiagnosticCheck(
                CATEGORY_INSTALLATION,
                "Game root",
                STATUS_FAILED,
                detail,
                impact=IMPACT_REQUIRED,
            ),
            DiagnosticCheck(
                CATEGORY_INSTALLATION,
                "Game files",
                STATUS_SKIPPED,
                "no game root was found",
                impact=IMPACT_REQUIRED,
            ),
        ]
    checks = [
        DiagnosticCheck(
            CATEGORY_INSTALLATION,
            "Game root",
            STATUS_OK,
            str(root),
            impact=IMPACT_REQUIRED,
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
                f"cannot inspect {root}: {_bounded(exc)}",
                impact=IMPACT_REQUIRED,
            )
        )
        return checks
    if not is_directory:
        checks[0] = DiagnosticCheck(
            CATEGORY_INSTALLATION,
            "Game root",
            STATUS_FAILED,
            f"not a directory: {root}",
            impact=IMPACT_REQUIRED,
        )
        checks.append(
            DiagnosticCheck(
                CATEGORY_INSTALLATION,
                "Game files",
                STATUS_SKIPPED,
                "game root is not a directory",
                impact=IMPACT_REQUIRED,
            )
        )
        return checks
    try:
        layout = record_layout(root)
    except ProfileError as exc:
        checks.append(
            DiagnosticCheck(
                CATEGORY_INSTALLATION,
                "Game files",
                STATUS_FAILED,
                _bounded(exc),
                impact=IMPACT_REQUIRED,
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
                impact=IMPACT_INFO,
            )
        )
    else:
        checks.append(
            DiagnosticCheck(
                CATEGORY_INSTALLATION,
                "Optional Script.uep",
                STATUS_UNAVAILABLE,
                f"not available at {layout.script_archive} (missing, linked, "
                "or over the size limit); ordinary mod workflows do not need it",
                impact=IMPACT_INFO,
            )
        )
    return checks


def _required_file_check(name: str, path: Path) -> DiagnosticCheck:
    try:
        if not path.exists():
            return DiagnosticCheck(
                CATEGORY_INSTALLATION,
                name,
                STATUS_FAILED,
                f"missing: {path}",
                impact=IMPACT_REQUIRED,
            )
        if not path.is_file():
            return DiagnosticCheck(
                CATEGORY_INSTALLATION,
                name,
                STATUS_FAILED,
                f"not a regular file: {path}",
                impact=IMPACT_REQUIRED,
            )
    except OSError as exc:
        return DiagnosticCheck(
            CATEGORY_INSTALLATION,
            name,
            STATUS_FAILED,
            f"cannot inspect {path}: {_bounded(exc)}",
            impact=IMPACT_REQUIRED,
        )
    return DiagnosticCheck(
        CATEGORY_INSTALLATION,
        name,
        STATUS_OK,
        str(path),
        impact=IMPACT_REQUIRED,
    )


def _sanitized_environment(
    env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Environment for diagnostic subprocesses without likely secrets."""
    values = _environment_for_redaction(env)
    secret_values: set[str] = set()
    pak_key = values.get(_PAK_KEY_ENV) if isinstance(values, Mapping) else None
    if isinstance(pak_key, str) and pak_key.strip():
        secret_values.add(pak_key.strip())
    if isinstance(values, Mapping):
        for name, value in values.items():
            if any(marker in name.upper() for marker in _SENSITIVE_ENV_MARKERS):
                if value:
                    secret_values.add(value)

    environment: dict[str, str] = {}
    for name, value in (values.items() if isinstance(values, Mapping) else ()):
        if any(marker in name.upper() for marker in _SENSITIVE_ENV_MARKERS):
            continue
        if value and any(secret and secret in value for secret in secret_values):
            continue
        environment[name] = value
    return environment


def _bounded_stream_read(pipe, limit, result, on_overflow=None):
    """Read at most ``limit`` bytes from ``pipe`` into ``result"."""
    chunks: list[bytes] = []
    size = 0
    oversized = False
    while True:
        chunk = pipe.read(4096)
        if not chunk:
            break
        if size + len(chunk) > limit:
            remaining = limit - size
            if remaining > 0:
                chunks.append(chunk[:remaining])
            oversized = True
            break
        chunks.append(chunk)
        size += len(chunk)
    result["data"] = b"".join(chunks)
    result["oversized"] = oversized
    if oversized and on_overflow is not None:
        on_overflow()


def _terminate_process_tree(process: subprocess.Popen) -> None:
    """Kill only the subprocess tree spawned by this diagnostic probe."""
    if sys.platform == "win32":
        # A .bat/.cmd launcher can spawn a grandchild holding the pipes open.
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                shell=False,
                timeout=2,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(process.pid, 15)
        except (OSError, AttributeError, ProcessLookupError):
            pass
    try:
        process.kill()
    except OSError:
        pass
    try:
        process.wait(timeout=1)
    except subprocess.SubprocessError:
        pass


def _tool_version(
    executable: str, env: Mapping[str, str] | None = None
) -> tuple[str | None, str | None]:
    """Return (repak version, safe note) without exposing raw tool output."""
    environment = _sanitized_environment(env)
    try:
        process = subprocess.Popen(
            [executable, "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            env=environment,
        )
    except (OSError, ValueError):
        return None, "version check could not run"
    stdout_result = {"data": b"", "oversized": False}
    stderr_result = {"data": b"", "oversized": False}
    terminated = threading.Event()
    def stop_child():
        if not terminated.is_set():
            terminated.set()
            _terminate_process_tree(process)

    stdout_thread = threading.Thread(
        target=_bounded_stream_read,
        args=(process.stdout, _MAX_TOOL_OUTPUT, stdout_result, stop_child),
        daemon=True,
    )
    stderr_thread = threading.Thread(
        target=_bounded_stream_read,
        args=(process.stderr, _MAX_TOOL_OUTPUT, stderr_result, stop_child),
        daemon=True,
    )
    stdout_thread.start()
    stderr_thread.start()
    timed_out = False
    try:
        process.wait(timeout=_TOOL_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        timed_out = True
        stop_child()
    # Join readers before inspecting captured bytes so buffered pipe content
    # is always accounted for, including when the child exited quickly.
    stdout_thread.join(timeout=1)
    stderr_thread.join(timeout=1)
    oversized = (
        stdout_result["oversized"]
        or stderr_result["oversized"]
        or stdout_thread.is_alive()
        or stderr_thread.is_alive()
    )
    if oversized:
        stop_child()
    if timed_out:
        return None, f"version check timed out after {_TOOL_TIMEOUT_SECONDS}s"
    if oversized:
        return None, "version output exceeded the diagnostic size limit"
    if process.returncode != 0:
        return None, f"version check exited with status {process.returncode}"
    output = stdout_result["data"]
    try:
        text = output.decode("utf-8")
    except UnicodeDecodeError:
        return None, "version output was not valid UTF-8"
    match = _REPAK_VERSION_RE.fullmatch(text.strip())
    if match is None:
        return None, "version output was not recognized"
    return (
        f"{match.group(1)}.{match.group(2)}.{match.group(3)}",
        None,
    )

def _make_profile(context: _DoctorContext) -> RecordProfile:
    # Construct explicitly so a bad catalog is reported by _catalog_checks
    # instead of failing profile initialization first.
    key = context.env.get(_PAK_KEY_ENV)
    return RecordProfile(
        context.game_root,
        cache_root=context.cache_root,
        pak_key=key if isinstance(key, str) and key.strip() else None,
        repak_path=context.repak,
    )


def _asset_checks(context: _DoctorContext) -> list[DiagnosticCheck]:
    checks = [
        DiagnosticCheck(
            CATEGORY_ASSET_ACCESS,
            "Cache location",
            STATUS_OK,
            str(context.cache_root),
            impact=IMPACT_INFO,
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
            impact=IMPACT_OPTIONAL,
        )
    )
    if context.game_root is None:
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Profile initialized",
                STATUS_SKIPPED,
                "no game root was found",
                impact=IMPACT_REQUIRED,
            )
        )
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Asset catalog",
                STATUS_SKIPPED,
                "no game root was found",
                impact=IMPACT_REQUIRED,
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
                _bounded(exc),
                impact=IMPACT_REQUIRED,
            )
        )
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Asset catalog",
                STATUS_SKIPPED,
                "profile did not initialize",
                impact=IMPACT_REQUIRED,
            )
        )
        return checks
    checks.append(
        DiagnosticCheck(
            CATEGORY_ASSET_ACCESS,
            "Profile initialized",
            STATUS_OK,
            str(profile.root),
            impact=IMPACT_REQUIRED,
        )
    )
    checks.extend(_catalog_checks(context))
    return checks


def _catalog_checks(context: _DoctorContext) -> list[DiagnosticCheck]:
    checks: list[DiagnosticCheck] = []
    configured = context.env.get(_CATALOG_ENV)
    if not configured:
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Asset catalog",
                STATUS_UNAVAILABLE,
                "no catalog is configured; set MOONANCHOR_RECORD_CATALOG "
                "(build and preflight can also list the pak when repak is "
                "available)",
                impact=IMPACT_REQUIRED,
            )
        )
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Pak correspondence",
                STATUS_SKIPPED,
                "no catalog is configured",
                impact=IMPACT_INFO,
            )
        )
        return checks
    checks.append(
        DiagnosticCheck(
            CATEGORY_ASSET_ACCESS,
            "Catalog source",
            STATUS_OK,
            f"configured file: {configured}",
            impact=IMPACT_INFO,
        )
    )
    try:
        catalog = AssetCatalog.load(configured)
    except (CatalogError, OSError, ValueError) as exc:
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Asset catalog",
                STATUS_FAILED,
                _bounded(exc),
                impact=IMPACT_REQUIRED,
            )
        )
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Catalog contents",
                STATUS_SKIPPED,
                "the catalog could not be parsed",
                impact=IMPACT_REQUIRED,
            )
        )
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Pak correspondence",
                STATUS_SKIPPED,
                "the catalog could not be parsed",
                impact=IMPACT_INFO,
            )
        )
        return checks
    count = len(catalog)
    if count == 0:
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Asset catalog",
                STATUS_UNAVAILABLE,
                "the configured catalog is empty",
                impact=IMPACT_REQUIRED,
            )
        )
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Pak correspondence",
                STATUS_SKIPPED,
                "the catalog is empty",
                impact=IMPACT_INFO,
            )
        )
        return checks
    checks.append(
        DiagnosticCheck(
            CATEGORY_ASSET_ACCESS,
            "Asset catalog",
            STATUS_OK,
            f"{count} entries parsed",
            impact=IMPACT_REQUIRED,
        )
    )
    outside = tuple(
        path for path in catalog.paths if not path.startswith("Record/")
    )
    if outside:
        examples = ", ".join(outside[:3])
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Catalog contents",
                STATUS_WARN,
                f"{len(outside)} of {count} entries are outside the Record "
                f"mount (for example: {examples})",
                impact=IMPACT_REQUIRED,
            )
        )
    else:
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Catalog contents",
                STATUS_OK,
                f"{count} entries, all under the Record mount",
                impact=IMPACT_REQUIRED,
            )
        )
    if context.repak is None:
        if context.repak_error is None:
            checks.append(
                DiagnosticCheck(
                    CATEGORY_ASSET_ACCESS,
                    "Asset backend",
                    STATUS_UNAVAILABLE,
                    "repak was not found; cached assets can still be read, "
                    "but pak-backed fetches need it",
                    impact=IMPACT_OPTIONAL,
                )
            )
        else:
            checks.append(
                DiagnosticCheck(
                    CATEGORY_ASSET_ACCESS,
                    "Asset backend",
                    STATUS_FAILED,
                    context.repak_error,
                    impact=IMPACT_OPTIONAL,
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
                    CATEGORY_ASSET_ACCESS,
                    "Asset backend",
                    STATUS_FAILED,
                    f"not a file: {executable}",
                    impact=IMPACT_OPTIONAL,
                )
            )
        else:
            checks.append(
                DiagnosticCheck(
                    CATEGORY_ASSET_ACCESS,
                    "Asset backend",
                    STATUS_OK,
                    str(executable),
                    impact=IMPACT_OPTIONAL,
                )
            )

    readable_path = next(
        (path for path in catalog.paths if path.startswith("Record/")),
        None,
    )
    if readable_path is None:
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Asset readability",
                STATUS_UNAVAILABLE,
                "no catalog entry is under the Record mount",
                impact=IMPACT_REQUIRED,
            )
        )
    elif False:
        checks.append(
            DiagnosticCheck(
                CATEGORY_ASSET_ACCESS,
                "Asset readability",
                STATUS_UNAVAILABLE,
                "asset backend is unavailable",
                impact=IMPACT_REQUIRED,
            )
        )
    else:
        try:
            cache_root = context.cache_root
            cache_ready = cache_root.exists() and cache_root.is_dir()
        except OSError as exc:
            cache_ready = False
            cache_error = _bounded(exc)
        else:
            cache_error = ""
        if not cache_ready:
            detail = (
                f"cache is unavailable: {cache_error}"
                if cache_error
                else f"cache is unavailable: {cache_root}"
            )
            checks.append(
                DiagnosticCheck(
                    CATEGORY_ASSET_ACCESS,
                    "Asset readability",
                    STATUS_UNAVAILABLE,
                    detail,
                    impact=IMPACT_REQUIRED,
                )
            )
        else:
            try:
                key = context.env.get(_PAK_KEY_ENV)
                profile = RecordProfile(
                    context.game_root,
                    cache_root=cache_root,
                    pak_key=key if isinstance(key, str) and key.strip() else None,
                    repak_path=None,
                    catalog=catalog,
                )
                bundle = profile.asset_source().read_asset(readable_path)
                if not bundle.files:
                    raise ValueError("asset bundle is empty")
                checks.append(
                    DiagnosticCheck(
                        CATEGORY_ASSET_ACCESS,
                        "Asset readability",
                        STATUS_OK,
                        f"read {readable_path} ({len(bundle.files)} file(s))",
                        impact=IMPACT_REQUIRED,
                    )
                )
            except (ProfileError, CatalogError, ContractError, CacheError, OSError, ValueError) as exc:
                checks.append(
                    DiagnosticCheck(
                        CATEGORY_ASSET_ACCESS,
                        "Asset readability",
                        STATUS_FAILED,
                        _bounded(exc),
                        impact=IMPACT_REQUIRED,
                    )
                )


    checks.append(
        DiagnosticCheck(
            CATEGORY_ASSET_ACCESS,
            "Pak correspondence",
            STATUS_UNKNOWN,
            "not verified: doctor does not invoke repak to list the pak; "
            "asset compatibility is still checked per codec at build time",
            impact=IMPACT_INFO,
        )
    )
    return checks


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
                impact=IMPACT_REQUIRED,
            )
        )
    else:
        checks.append(
            DiagnosticCheck(
                CATEGORY_DEPENDENCIES,
                "Python",
                STATUS_FAILED,
                f"{version}; Python 3.12 or newer is required",
                impact=IMPACT_REQUIRED,
            )
        )
    if context.repak_error is not None:
        checks.append(
            DiagnosticCheck(
                CATEGORY_DEPENDENCIES,
                "repak",
                STATUS_FAILED,
                context.repak_error,
                impact=IMPACT_OPTIONAL,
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
                impact=IMPACT_OPTIONAL,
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
                    impact=IMPACT_OPTIONAL,
                )
            )
        else:
            tool_version, note = _tool_version(context.repak, context.env)
            if tool_version is None:
                checks.append(
                    DiagnosticCheck(
                        CATEGORY_DEPENDENCIES,
                        "repak",
                        STATUS_WARN,
                        f"{executable} ({note}); reinstall repak or check "
                        "that it runs",
                        impact=IMPACT_OPTIONAL,
                    )
                )
            else:
                checks.append(
                    DiagnosticCheck(
                        CATEGORY_DEPENDENCIES,
                        "repak",
                        STATUS_OK,
                        f"{executable} (repak {tool_version})",
                        impact=IMPACT_OPTIONAL,
                    )
                )
    return checks

def _measure_directory(root: Path) -> tuple[int, bool, str | None]:
    """Measure regular files below ``root`` without repairing anything."""
    total = 0
    complete = True
    reasons: list[str] = []
    try:
        for dirpath, dirnames, filenames in os.walk(
            root, onerror=lambda exc: reasons.append(_bounded(exc)), followlinks=False
        ):
            retained_dirs: list[str] = []
            for name in dirnames:
                candidate = Path(dirpath) / name
                try:
                    if candidate.is_symlink():
                        continue
                    retained_dirs.append(name)
                except OSError as exc:
                    complete = False
                    reasons.append(f"cannot inspect {candidate}: {_bounded(exc)}")
            dirnames[:] = retained_dirs
            for filename in filenames:
                path = Path(dirpath) / filename
                try:
                    if path.is_symlink():
                        continue
                    info = path.stat()
                except FileNotFoundError:
                    complete = False
                    reasons.append(f"{path} disappeared during traversal")
                    continue
                except OSError as exc:
                    complete = False
                    reasons.append(f"cannot inspect {path}: {_bounded(exc)}")
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                total += info.st_size
    except OSError as exc:
        complete = False
        reasons.append(_bounded(exc))
    if reasons:
        complete = False
    reason = "; ".join(reasons) if reasons else None
    return total, complete, reason


def _directory_size(root: Path) -> int:
    total, complete, reason = _measure_directory(root)
    if not complete:
        raise OSError(reason or 'incomplete')
    return total


def _local_state_checks(context: _DoctorContext) -> list[DiagnosticCheck]:
    checks: list[DiagnosticCheck] = []
    cache_root = context.cache_root
    try:
        cache_exists = cache_root.exists()
        cache_is_dir = cache_exists and cache_root.is_dir()
    except OSError as exc:
        checks.append(
            DiagnosticCheck(
                CATEGORY_LOCAL_STATE,
                "Cache directory",
                STATUS_FAILED,
                f"cannot inspect {cache_root}: {_bounded(exc)}",
                impact=IMPACT_OPTIONAL,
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
                    impact=IMPACT_INFO,
                )
            )
        elif not cache_is_dir:
            checks.append(
                DiagnosticCheck(
                    CATEGORY_LOCAL_STATE,
                    "Cache directory",
                    STATUS_FAILED,
                    f"{cache_root} exists but is not a directory",
                    impact=IMPACT_OPTIONAL,
                )
            )
        else:
            try:
                verification = AssetCache(cache_root).verify()
            except (CacheError, ContractError, OSError) as exc:
                checks.append(
                    DiagnosticCheck(
                        CATEGORY_LOCAL_STATE,
                        "Cache directory",
                        STATUS_FAILED,
                        _bounded(exc),
                        impact=IMPACT_OPTIONAL,
                    )
                )
            else:
                counts = verification.state_counts()
                problems = [
                    f"{counts[state]} {state}"
                    for state in (BLOB_MISSING, BLOB_CORRUPT, BLOB_INACCESSIBLE)
                    if counts.get(state)
                ]
                if verification.complete:
                    checks.append(
                        DiagnosticCheck(
                            CATEGORY_LOCAL_STATE,
                            "Cache directory",
                            STATUS_OK,
                            f"{cache_root} ({verification.asset_count} "
                            f"asset(s), {verification.references} "
                            f"reference(s), {len(verification.blobs)} unique "
                            f"blob(s), "
                            f"{_format_size(verification.physical_bytes)})",
                            impact=IMPACT_OPTIONAL,
                        )
                    )
                else:
                    detail = f"{cache_root}: "
                    detail += (
                        verification.detail or "integrity scan incomplete"
                    )
                    if problems:
                        detail += "; " + ", ".join(problems) + " blob(s)"
                    checks.append(
                        DiagnosticCheck(
                            CATEGORY_LOCAL_STATE,
                            "Cache directory",
                            STATUS_WARN,
                            detail,
                            impact=IMPACT_OPTIONAL,
                        )
                    )
    if context.state_error is not None:
        checks.append(
            DiagnosticCheck(
                CATEGORY_LOCAL_STATE,
                "Install state",
                STATUS_FAILED,
                context.state_error,
                impact=IMPACT_OPTIONAL,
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
                impact=IMPACT_INFO,
            )
        )
        return checks
    state = context.state_dir
    try:
        state_exists = state.exists()
        state_is_dir = state_exists and state.is_dir()
    except OSError as exc:
        checks.append(
            DiagnosticCheck(
                CATEGORY_LOCAL_STATE,
                "Install state",
                STATUS_FAILED,
                f"cannot inspect {state}: {_bounded(exc)}",
                impact=IMPACT_OPTIONAL,
            )
        )
        return checks
    if not state_exists:
        checks.append(
            DiagnosticCheck(
                CATEGORY_LOCAL_STATE,
                "Install state",
                STATUS_UNAVAILABLE,
                f"{state} does not exist yet; no mods are installed through "
                "MOON ANCHOR",
                impact=IMPACT_INFO,
            )
        )
        return checks
    if not state_is_dir:
        checks.append(
            DiagnosticCheck(
                CATEGORY_LOCAL_STATE,
                "Install state",
                STATUS_FAILED,
                f"{state} exists but is not a directory",
                impact=IMPACT_OPTIONAL,
            )
        )
        return checks
    try:
        installer = Installer(context.game_root, state)
        records = installer.list_installs()
    except (InstallError, ValueError, OSError) as exc:
        checks.append(
            DiagnosticCheck(
                CATEGORY_LOCAL_STATE,
                "Install state",
                STATUS_FAILED,
                _bounded(exc),
                impact=IMPACT_OPTIONAL,
            )
        )
        return checks
    checks.append(
        DiagnosticCheck(
            CATEGORY_LOCAL_STATE,
            "Install state",
            STATUS_OK,
            f"{state} ({len(records)} installed mod(s))",
            impact=IMPACT_OPTIONAL,
        )
    )
    failures: list[str] = []
    verified = 0
    for record in records:
        try:
            installer.verify_install(record.mod_id)
        except (InstallError, ValueError, OSError) as exc:
            failures.append(f"{record.mod_id}: {_bounded(exc, 120)}")
        else:
            verified += 1
    if failures:
        checks.append(
            DiagnosticCheck(
                CATEGORY_LOCAL_STATE,
                "Install integrity",
                STATUS_UNKNOWN,
                f"could not verify {len(failures)} mod(s): "
                + "; ".join(failures[:3]),
                impact=IMPACT_OPTIONAL,
            )
        )
    else:
        checks.append(
            DiagnosticCheck(
                CATEGORY_LOCAL_STATE,
                "Install integrity",
                STATUS_OK,
                f"{verified} mod(s) verified, including backup files",
                impact=IMPACT_OPTIONAL,
            )
        )
    declared: dict[str, int] = {}
    for record in records:
        for item in record.files:
            if (
                item.existed_before
                and item.original_sha256
                and item.original_size is not None
            ):
                declared.setdefault(item.original_sha256, item.original_size)
    metadata_bytes = sum(declared.values())
    physical, storage_complete, storage_reason = _measure_directory(state)
    if not storage_complete:
        checks.append(
            DiagnosticCheck(
                CATEGORY_LOCAL_STATE,
                "Backup storage",
                STATUS_UNKNOWN,
                f"incomplete enumeration of {state}: {storage_reason}; "
                f"{_format_size(physical)} known in files under the state "
                f"directory; {_format_size(metadata_bytes)} declared across "
                f"{len(declared)} unique original file(s)",
                impact=IMPACT_OPTIONAL,
            )
        )
    elif failures:
        checks.append(
            DiagnosticCheck(
                CATEGORY_LOCAL_STATE,
                "Backup storage",
                STATUS_UNKNOWN,
                f"incomplete: {_format_size(physical)} in files under the "
                f"state directory; {_format_size(metadata_bytes)} declared "
                f"across {len(declared)} unique original file(s)",
                impact=IMPACT_OPTIONAL,
            )
        )
    else:
        checks.append(
            DiagnosticCheck(
                CATEGORY_LOCAL_STATE,
                "Backup storage",
                STATUS_OK,
                f"{_format_size(physical)} in files under the state "
                f"directory; {_format_size(metadata_bytes)} declared "
                f"across {len(declared)} unique original file(s)",
                impact=IMPACT_INFO,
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
                impact=IMPACT_INFO,
            )
        ]
    try:
        scan = scan_running_game_processes(
            context.game_root, processes=context.processes
        )
    except Exception as exc:
        return [
            DiagnosticCheck(
                CATEGORY_RUNTIME,
                "Game process",
                STATUS_UNKNOWN,
                f"cannot determine whether the game is running: "
                f"{_bounded(exc)}",
                impact=IMPACT_REQUIRED,
            )
        ]
    if not scan.complete:
        reason = scan.reason or "process enumeration was incomplete"
        identified = ""
        if scan.matches:
            pids = ", ".join(str(item.pid) for item in scan.matches)
            identified = f" (identified process(es): {pids})"
        return [
            DiagnosticCheck(
                CATEGORY_RUNTIME,
                "Game process",
                STATUS_UNKNOWN,
                f"{reason}{identified}; install and removal safety cannot be "
                "confirmed",
                impact=IMPACT_REQUIRED,
            )
        ]
    if scan.matches:
        pids = ", ".join(str(item.pid) for item in scan.matches[:5])
        more = (
            f" and {len(scan.matches) - 5} more"
            if len(scan.matches) > 5
            else ""
        )
        return [
            DiagnosticCheck(
                CATEGORY_RUNTIME,
                "Game process",
                STATUS_WARN,
                f"running process(es): {pids}{more}; close the game before "
                "installing or removing mods",
                impact=IMPACT_OPTIONAL,
            )
        ]
    return [
        DiagnosticCheck(
            CATEGORY_RUNTIME,
            "Game process",
            STATUS_OK,
            "no Record process is running; install and removal operations "
            "can proceed",
            impact=IMPACT_REQUIRED,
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
            impact=IMPACT_INFO,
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
    global _ENVIRONMENT
    previous_environment = _ENVIRONMENT
    _ENVIRONMENT = values = os.environ if env is None else env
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
                f"cannot resolve the default state directory: {_bounded(exc)}"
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
        repak_error = _bounded(exc) if explicit_repak is not None else None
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
    try:
        checks: list[DiagnosticCheck] = []
        checks.extend(_installation_checks(root, root_error))
        checks.extend(_asset_checks(context))
        checks.extend(_dependency_checks(context))
        checks.extend(_local_state_checks(context))
        checks.extend(_runtime_checks(context))
        checks.extend(_compatibility_checks())
        return DoctorReport(root=root, checks=tuple(checks))
    finally:
        _ENVIRONMENT = previous_environment


__all__ = [
    "DiagnosticCheck",
    "DoctorReport",
    "run_doctor",
]
