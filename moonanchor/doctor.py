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
import signal
import stat
import threading
from pathlib import Path
import re
from urllib.parse import unquote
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
from .paths import default_state_dir, iter_inspection_files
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
_SIGKILL = getattr(signal, "SIGKILL", 9)
_REPAK_VERSION_RE = re.compile(
    r"repak +v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})", re.IGNORECASE
)
_SENSITIVE_ENV_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL", "AUTH")
# Explicit allowlist of environment variables genuinely needed for a
# keyless version probe. Never inherit arbitrary host variables.
_CHILD_ENV_ALLOWLIST_WINDOWS = (
    "SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "COMSPEC",
    "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
)
_CHILD_ENV_ALLOWLIST_POSIX = (
    "PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "USER", "LOGNAME",
)
_REDACTED_DETAIL = "[redacted diagnostic detail]"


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
        # No truncation here: long secrets must reach the redaction policy
        # intact. Bounded output is applied only *after* redaction in
        # _seal_check, so no unredacted prefix or suffix can survive.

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


def _snapshot_env(
    env: Mapping[str, str] | None = None,
) -> dict[str, str] | None:
    """Snapshot the environment once, failing closed on hostile mappings."""
    values = os.environ if env is None else env
    try:
        if not isinstance(values, Mapping):
            return None
        snapshot: dict[str, str] = {}
        for name, value in values.items():
            if not isinstance(name, str) or not isinstance(value, str):
                return None
            snapshot[name] = value
        return snapshot
    except Exception:
        return None


_STRUCTURAL_CATEGORIES = frozenset(_CATEGORY_ORDER)
_STRUCTURAL_STATUSES = frozenset(_MARKERS)
_STRUCTURAL_IMPACTS = frozenset(_IMPACTS)

# Credential-bearing URL / structured-value patterns (case-insensitive).
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*$")


def _url_userinfo_matches(item: str) -> list[str]:
    """Find URL userinfo in linear time without quadratic scheme backtracking."""
    found: list[str] = []
    start = 0
    while True:
        idx = item.find("://", start)
        if idx < 0:
            break
        scheme_start = idx
        while scheme_start > 0 and item[scheme_start - 1] in (
            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
            "0123456789+-."
        ):
            scheme_start -= 1
        scheme = item[scheme_start:idx]
        if scheme and _SCHEME_RE.fullmatch(scheme):
            tail = item[idx + 3:]
            at = tail.find("@")
            userinfo = tail[:at] if at >= 0 else ""
            if userinfo and not any(ch.isspace() or ch in "/?" for ch in userinfo):
                found.append(userinfo)
        start = idx + 3
    return found

_QUERY_CREDENTIAL_RE = re.compile(
    r"[?&;]([^=&#;\s]*(?:pass|pwd|token|secret|key|auth|credential|apikey)"
    r"[^=&#;\s]*)=([^&#;\s]+)",
    re.IGNORECASE,
)
_QUERY_PARAM_RE = re.compile(r"[?&;]([^=&#;\s]+)=([^&#;\s]+)", re.IGNORECASE)
_STRUCTURED_CREDENTIAL_RE = re.compile(
    r"(?:^|[\s,&;])([^=\s:&;]{0,40}(?:pass|pwd|token|secret|key|auth|"
    r"credential|apikey)[^=\s:&;]{0,40})=([^\s,&;]+)",
    re.IGNORECASE,
)
# Bounds keep preprocessing linear and regex construction bounded without
# truncating secrets before redaction.
_MAX_REDACTION_INPUT = 2 * 1024 * 1024
_MAX_POLICY_CHARS = 2 * 1024 * 1024
_MAX_DECODE_ROUNDS = 3
_MAX_COMPONENTS_PER_ENV = 64
_MIN_CREDENTIAL_COMPONENT = 3
_CREDENTIAL_HINT_RE = re.compile(
    r"(?:://|pass|pwd|token|secret|key|auth|credential|apikey)",
    re.IGNORECASE,
)
_MAX_CREDENTIAL_SCAN = 65536


def _expand_credential_value(value: str) -> set[str]:
    """Collect a credential value plus decoded and nested components."""
    found: set[str] = set()
    if len(value) > 4096:
        # Very long values are preserved verbatim (whitespace-compact and
        # percent-decoded); splitting them into many large substrings would
        # make policy construction quadratic. Shorter nested credentials are
        # still extracted by the outer regexes over the full env value.
        found.add(value.strip())
        compact = "".join(value.split())
        if compact:
            found.add(compact)
        decoded = unquote(value.strip())
        if decoded != value.strip():
            found.add(decoded)
            compact_decoded = "".join(decoded.split())
            if compact_decoded:
                found.add(compact_decoded)
        return found
    pending = [value]
    for _ in range(_MAX_DECODE_ROUNDS):
        nxt: list[str] = []
        for item in pending:
            stripped = item.strip()
            if not stripped:
                continue
            found.add(stripped)
            compact = "".join(stripped.split())
            if compact:
                found.add(compact)
            if len(found) >= _MAX_COMPONENTS_PER_ENV:
                return found
            decoded = unquote(stripped)
            if decoded != stripped:
                nxt.append(decoded)
            # Recurse into nested query / structured values such as
            # redirect=https%3A%2F%2Fhost%2F%3Ftoken%3Dsynthetic
            for piece in re.split(r"[?&;=,\s]+", decoded):
                if len(piece) >= _MIN_CREDENTIAL_COMPONENT:
                    nxt.append(piece)
            # Also cover percent-encoded URI delimiters inside a token.
            for piece in re.split(r"(?:%3[Dd]|%26|%3[Bb]|%3[Ff]|%3[Cc])", stripped):
                if len(piece) >= _MIN_CREDENTIAL_COMPONENT:
                    nxt.append(piece)
        pending = nxt
    return found


def _credential_components(item: str) -> set[str]:
    """Extract userinfo, passwords, tokens and nested query credentials.

    Long values are inspected in overlapping bounded windows so a credential
    positioned beyond _MAX_CREDENTIAL_SCAN is still extracted; total regex
    work stays linear in the length of the input.
    """
    if not _CREDENTIAL_HINT_RE.search(item):
        return set()
    parts: set[str] = set()
    if len(item) > _MAX_CREDENTIAL_SCAN:
        stride = _MAX_CREDENTIAL_SCAN - 4096
        for start in range(0, len(item), stride):
            parts.update(_credential_components_window(item[start:start + _MAX_CREDENTIAL_SCAN]))
        return parts
    return _credential_components_window(item)


def _credential_components_window(item: str) -> set[str]:
    parts: set[str] = set()
    for userinfo in _url_userinfo_matches(item):
        parts.update(_expand_credential_value(userinfo))
        for component in userinfo.split(":"):
            if len(component.strip()) >= _MIN_CREDENTIAL_COMPONENT:
                parts.update(_expand_credential_value(component))
    for pattern in (_QUERY_CREDENTIAL_RE, _STRUCTURED_CREDENTIAL_RE):
        for match in pattern.finditer(item):
            for group in match.groups():
                if group and len(group.strip()) >= _MIN_CREDENTIAL_COMPONENT:
                    parts.update(_expand_credential_value(group.strip()))
    # Nested URL-encoded query values may hide credential parameters behind
    # a benign outer name such as "next" or "redirect".
    if "%3D" in item.lower() or "%26" in item.lower() or "://" in item:
        for match in _QUERY_PARAM_RE.finditer(item):
            value = match.group(2)
            if len(value) < _MIN_CREDENTIAL_COMPONENT:
                continue
            decoded = unquote(value)
            if _CREDENTIAL_HINT_RE.search(decoded) or "%3D" in decoded.lower():
                for nested in _QUERY_CREDENTIAL_RE.finditer("?" + decoded):
                    for group in nested.groups():
                        if group and len(group.strip()) >= _MIN_CREDENTIAL_COMPONENT:
                            parts.update(_expand_credential_value(group.strip()))
    return parts


_COMMON_PATH_SEGMENTS = frozenset({
    "bin", "usr", "lib", "lib64", "etc", "var", "tmp", "home", "users",
    "root", "opt", "srv", "dev", "proc", "sys", "mnt", "media", "boot",
    "windows", "system32", "syswow64", "program files", "program files (x86)",
    "appdata", "local", "roaming", "temp", "scripts", "site-packages",
    "python312", "python311", "python310", "python313", "venv", ".venv",
    "include", "share", "doc", "docs", "src", "test", "tests", "dist",
    "build", "cache", "game", "games", "moon anchor", "moon-anchor",
})


def _path_credential_segments(value: str) -> set[str]:
    """Collect credential-looking path components from path-typed env values.

    Ordinary system directory names are excluded so benign diagnostics are
    never mangled, while segments with digits, hyphens, mixed case or
    underscores (for example 'root-secret-5566') are protected even when they
    appear only as a path component in an environment variable.
    """
    if "/" not in value and "\\" not in value:
        return set()
    found: set[str] = set()
    for segment in re.split(r"[/\\]+", value):
        cleaned = segment.strip()
        if (
            len(cleaned) < _MIN_CREDENTIAL_COMPONENT
            or cleaned.casefold() in _COMMON_PATH_SEGMENTS
        ):
            continue
        if _CREDENTIAL_HINT_RE.search(cleaned):
            found.add(cleaned)
            continue
        # Only segments explicitly carrying a credential hint (for example
        # 'root-secret-5566') are treated as secrets; ordinary directory names
        # and random temp folder names must never corrupt diagnostic text.
    return found

class _RedactionPolicy:
    """Immutable, per-invocation redaction engine built once from env.

    Uses a whitespace-projected index map and one compiled alternation of all
    known secrets, so arbitrarily long secrets with embedded whitespace match
    in linear time without building pathological per-character regexes and
    without re-scanning the entire secret set for every report field.
    """

    __slots__ = ("_pattern", "_long_patterns", "_safe")

    _MAX_ALTERNATION_SECRET = 512

    def __init__(self, env: Mapping[str, str]):
        self._safe = False
        self._pattern = None
        self._long_patterns: tuple[re.Pattern[str], ...] = ()
        try:
            secrets: set[str] = set()
            for name, item in env.items():
                if not isinstance(name, str) or not isinstance(item, str):
                    return
                if not item:
                    continue
                candidates = [item, item.strip()]
                if len(item) <= _MAX_REDACTION_INPUT:
                    candidates.extend(_credential_components(item))
                    candidates.extend(_path_credential_segments(item))
                for candidate in candidates:
                    compact = "".join(candidate.split())
                    # Short generic fragments such as "app" or "P" are not
                    # credentials; retaining them would corrupt benign text and
                    # structural fields without improving confidentiality.
                    if len(compact) >= _MIN_CREDENTIAL_COMPONENT:
                        secrets.add(compact)
                if len(secrets) > _MAX_COMPONENTS_PER_ENV * 4096:
                    return
            if not secrets:
                self._safe = True
                self._pattern = re.compile(r"(?!x)x")
                return
            ordered = sorted(secrets, key=len, reverse=True)
            total = sum(len(secret) for secret in ordered)
            if total > _MAX_POLICY_CHARS:
                # Environment exceeds the documented preprocessing bound;
                # fail closed rather than emit unredacted diagnostic text.
                return
            # Python's regex compiler scales poorly with very long literal
            # alternatives; keep long secrets as individual single-literal
            # patterns searched linearly on the whitespace-projected text.
            short = [secret for secret in ordered if len(secret) <= self._MAX_ALTERNATION_SECRET]
            long = [secret for secret in ordered if len(secret) > self._MAX_ALTERNATION_SECRET]
            if short:
                combined = "|".join(re.escape(secret) for secret in short)
                self._pattern = re.compile(combined, re.IGNORECASE)
            else:
                self._pattern = re.compile(r"(?!x)x")
            self._long_patterns = tuple(
                re.compile(re.escape(secret), re.IGNORECASE) for secret in long
            )
            self._safe = True
        except Exception:
            self._safe = False
            self._pattern = None

    @property
    def safe(self) -> bool:
        return self._safe

    def redact(self, text: object) -> str:
        """Redact every known secret, tolerating whitespace/newlines anywhere."""
        if not self._safe:
            return _REDACTED_DETAIL
        value = str(text)
        if not value or self._pattern is None:
            return value
        if len(value) > _MAX_REDACTION_INPUT:
            return _REDACTED_DETAIL
        compact_chars: list[str] = []
        positions: list[int] = []
        for index, char in enumerate(value):
            if not char.isspace():
                compact_chars.append(char)
                positions.append(index)
        if not compact_chars:
            return value
        compact = "".join(compact_chars)
        spans = [match.span() for match in self._pattern.finditer(compact)]
        for long_pattern in self._long_patterns:
            for match in long_pattern.finditer(compact):
                start, end = match.span()
                if start < end:
                    spans.append((start, end))
        if not spans:
            return value
        spans.sort()
        pieces: list[str] = []
        cursor = 0
        for start, end in spans:
            original_start = positions[start]
            original_end = positions[end - 1] + 1
            if original_start < cursor:
                continue
            pieces.append(value[cursor:original_start])
            pieces.append("[redacted]")
            cursor = original_end
        pieces.append(value[cursor:])
        return "".join(pieces)


def _secret_values(env: Mapping[str, str]) -> set[str]:
    """Collect every non-empty env value plus credential components."""
    values: set[str] = set()
    for name, item in env.items():
        if not isinstance(name, str) or not isinstance(item, str):
            raise ValueError("invalid environment entry")
        if item.strip():
            values.add(item.strip())
        if item:
            values.add(item)
        values.update(_credential_components(item))
    return {value for value in values if value}


def _secret_pattern(secret: str) -> re.Pattern[str]:
    """Match a secret with arbitrary whitespace/newlines inserted anywhere."""
    compact = "".join(secret.split())
    if not compact:
        return re.compile(r"(?!)")
    pattern = r"\s*".join(re.escape(char) for char in compact)
    return re.compile(pattern, re.IGNORECASE if len(compact) >= 6 else 0)


def _redact_sensitive(text: object, env: Mapping[str, str] | None = None) -> str:
    """Remove every environment-derived secret from diagnostic text."""
    if env is None or not isinstance(env, Mapping):
        return _REDACTED_DETAIL
    return _RedactionPolicy(env).redact(text)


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


@dataclass(frozen=True)
class _DoctorContext:
    """Immutable per-invocation diagnostic context (never a module global)."""

    env: Mapping[str, str]
    platform: str
    game_root: Path | None
    cache_root: Path
    state_dir: Path | None
    state_error: str | None
    repak: str | None
    repak_error: str | None
    processes: Callable[[], Iterable[tuple[int, object]]] | None
    policy: _RedactionPolicy

    def redact(self, text: object) -> str:
        return self.policy.redact(text)

    def bound(self, text: object, limit: int = 300) -> str:
        value = " ".join(self.redact(text).split())
        if len(value) <= limit:
            return value
        return value[: limit - 3] + "..."


def _seal_check(check: DiagnosticCheck, context: _DoctorContext) -> DiagnosticCheck:
    """Validate structural fields and redact every free-text field."""
    category = check.category if check.category in _STRUCTURAL_CATEGORIES else CATEGORY_RUNTIME
    status = check.status if check.status in _STRUCTURAL_STATUSES else STATUS_UNKNOWN
    impact = check.impact if check.impact in _STRUCTURAL_IMPACTS else IMPACT_REQUIRED
    name = context.bound(check.name, 1000) or "Diagnostic check"
    detail = context.bound(check.detail, 1000)
    try:
        return DiagnosticCheck(category, name, status, detail, impact)
    except (TypeError, ValueError):
        return DiagnosticCheck(
            CATEGORY_RUNTIME,
            "Diagnostic check",
            STATUS_UNKNOWN,
            _REDACTED_DETAIL,
            impact=IMPACT_REQUIRED,
        )


def _seal_root(root: Path | None, context: _DoctorContext) -> Path | None:
    if root is None:
        return None
    sealed = context.redact(str(root))
    if sealed == _REDACTED_DETAIL or "[redacted]" in sealed or "\x00" in sealed:
        return None
    try:
        return Path(sealed)
    except (OSError, TypeError, ValueError):
        return None


def _find_game_root(game_root, env, platform, steam_roots):
    if game_root is not None:
        candidate = Path(game_root)
        try:
            return candidate.resolve(strict=False), None
        except (OSError, RuntimeError, ValueError) as exc:
            return None, _bounded(f"invalid game root {candidate}: {exc}", env=env)
    try:
        return (
            discover_record_game_root(
                env=env, platform=platform, steam_roots=steam_roots
            ),
            None,
        )
    except (ProfileError, OSError, ValueError) as exc:
        return None, _bounded(exc, env=env)


def _installation_checks(
    root: Path | None, root_error: str | None, context: _DoctorContext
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
                f"cannot inspect {root}: {context.bound(exc)}",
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
                context.bound(exc),
                impact=IMPACT_REQUIRED,
            )
        )
        return checks
    for name, path in (
        ("Game executable", layout.executable),
        ("Main pak", layout.pak),
    ):
        checks.append(_required_file_check(name, path, context))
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


def _required_file_check(
    name: str, path: Path, context: _DoctorContext
) -> DiagnosticCheck:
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
            f"cannot inspect {path}: {context.bound(exc)}",
            impact=IMPACT_REQUIRED,
        )
    return DiagnosticCheck(
        CATEGORY_INSTALLATION,
        name,
        STATUS_OK,
        str(path),
        impact=IMPACT_REQUIRED,
    )


def _child_env_allowlist(platform: str) -> tuple[str, ...]:
    if platform == "win32" or platform.startswith("win"):
        return _CHILD_ENV_ALLOWLIST_WINDOWS
    return _CHILD_ENV_ALLOWLIST_POSIX


def _sanitized_environment(
    env: Mapping[str, str] | None = None,
    *,
    platform: str | None = None,
) -> dict[str, str] | None:
    """Explicit allowlist environment for the keyless version probe."""
    values = _snapshot_env(env)
    if values is None:
        return None
    allowlist = _child_env_allowlist(
        sys.platform if platform is None else platform
    )
    environment: dict[str, str] = {}
    for name in allowlist:
        if name not in values:
            continue
        if any(marker in name.upper() for marker in _SENSITIVE_ENV_MARKERS):
            continue
        value = values[name]
        if not isinstance(value, str):
            return None
        # Exclude any value that also appears in another environment
        # variable (e.g. a credential-bearing variable or PATH duplication).
        # The variable's own value is not a secret against itself.
        if any(
            other_name != name
            and isinstance(other_value, str)
            and other_value
            and other_value in value
            for other_name, other_value in values.items()
        ):
            continue
        environment[name] = value
    return environment


def _bounded_stream_read(pipe, limit, result, on_overflow=None):
    """Read at most limit bytes from pipe into result."""
    chunks: list[bytes] = []
    size = 0
    oversized = False
    try:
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
    except Exception as exc:
        result["error"] = type(exc).__name__
        oversized = True
    finally:
        result["data"] = b"".join(chunks)
        result["oversized"] = oversized
        # Pipe closure is owned by _tool_version so stdout/stderr close
        # outcomes are tracked independently after both readers finish.
        if oversized and on_overflow is not None:
            on_overflow()


def _windows_handle_exited(kernel32, process_or_pid) -> bool:
    """Verify a Windows process has exited using a held handle when available."""
    import ctypes
    from ctypes import wintypes

    handle = getattr(process_or_pid, "_handle", None)
    owned = False
    if not handle:
        pid = (
            process_or_pid if isinstance(process_or_pid, int)
            else getattr(process_or_pid, "pid", 0)
        )
        if pid <= 0:
            return False
        handle = kernel32.OpenProcess(0x1000 | 0x00100000, 0, pid)
        owned = True
    if not handle or handle == ctypes.c_void_p(-1).value:
        # Failed OpenProcess is never proof of termination.
        return False
    try:
        code = wintypes.DWORD(0)
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return int(code.value) != 259  # STILL_ACTIVE
    finally:
        if owned:
            kernel32.CloseHandle(handle)


class _WindowsJob:
    """Private Job Object with KILL_ON_JOB_CLOSE owning one probe process tree."""

    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION = 1
    _WAIT_OBJECT_0 = 0
    _WAIT_TIMEOUT = 258

    def __init__(self, kernel32, ctypes, wintypes):
        self.kernel32 = kernel32
        self.ctypes = ctypes
        self.wintypes = wintypes
        self.job = None
        self.closed = False
        self._accounting_type = None
        self._last_active_zero = False

    @classmethod
    def create(cls):
        import ctypes
        from ctypes import wintypes

        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
            ]
            kernel32.SetInformationJobObject.restype = wintypes.BOOL
            kernel32.AssignProcessToJobObject.argtypes = [
                wintypes.HANDLE, wintypes.HANDLE,
            ]
            kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
            kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
            kernel32.TerminateJobObject.restype = wintypes.BOOL
            kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel32.WaitForSingleObject.restype = wintypes.DWORD
            kernel32.QueryInformationJobObject.argtypes = [
                wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                ctypes.POINTER(wintypes.DWORD),
            ]
            kernel32.QueryInformationJobObject.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.OpenProcess.argtypes = [
                wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
            ]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.GetExitCodeProcess.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD),
            ]
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        except (AttributeError, OSError, ValueError):
            return None
        job = cls(kernel32, ctypes, wintypes)

        # Windows DWORD fields are always 32 bits, including in synthetic
        # ABI tests hosted on systems where C unsigned long is 64 bits.
        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                (name, ctypes.c_ulonglong)
                for name in (
                    "ReadOperationCount", "WriteOperationCount",
                    "OtherOperationCount", "ReadTransferCount",
                    "WriteTransferCount", "OtherTransferCount",
                )
            ]

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_void_p),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        class JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
            # Exact winnt.h order: ActiveProcesses precedes
            # TotalTerminatedProcesses. Size is 48 bytes on 32/64-bit.
            _fields_ = [
                ("TotalUserTime", ctypes.c_longlong),
                ("TotalKernelTime", ctypes.c_longlong),
                ("ThisPeriodTotalUserTime", ctypes.c_longlong),
                ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                ("TotalPageFaultCount", ctypes.c_uint32),
                ("TotalProcesses", ctypes.c_uint32),
                ("ActiveProcesses", ctypes.c_uint32),
                ("TotalTerminatedProcesses", ctypes.c_uint32),
            ]

        accounting = JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
        assert ctypes.sizeof(accounting) == 48
        assert {
            name: getattr(accounting, name).offset
            for name, _ in accounting._fields_
        } == {
            "TotalUserTime": 0,
            "TotalKernelTime": 8,
            "ThisPeriodTotalUserTime": 16,
            "ThisPeriodTotalKernelTime": 24,
            "TotalPageFaultCount": 32,
            "TotalProcesses": 36,
            "ActiveProcesses": 40,
            "TotalTerminatedProcesses": 44,
        }

        job._accounting_type = JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
        handle = kernel32.CreateJobObjectW(None, None)
        if not handle or handle == ctypes.c_void_p(-1).value:
            return None
        job.job = handle
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = (
            job._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        if not kernel32.SetInformationJobObject(
            handle, 9, ctypes.byref(info), ctypes.sizeof(info)
        ):
            job.close()
            return None
        return job

    def assign(self, process) -> bool:
        handle = getattr(process, "_handle", None)
        if not handle:
            return False
        return bool(
            self.kernel32.AssignProcessToJobObject(self.job, handle)
        )

    def active_processes(self) -> int | None:
        """Query the job for its active descendant count (None if unverifiable)."""
        if self.job is None or self._accounting_type is None:
            return None
        info = self._accounting_type()
        needed = self.wintypes.DWORD(0)
        try:
            ok = self.kernel32.QueryInformationJobObject(
                self.job,
                self._JOBOBJECT_BASIC_ACCOUNTING_INFORMATION,
                self.ctypes.byref(info),
                self.ctypes.sizeof(info),
                self.ctypes.byref(needed),
            )
        except (AttributeError, OSError, ValueError):
            return None
        if not ok:
            return None
        return int(info.ActiveProcesses)

    def close(self) -> bool:
        """Terminate every process in the job, verify, then close the handle."""
        if self.closed:
            return False
        self.closed = True
        if self.job is None:
            return False
        kernel32 = self.kernel32
        try:
            kernel32.TerminateJobObject(self.job, 1)
        except (AttributeError, OSError, ValueError):
            pass
        try:
            waited = kernel32.WaitForSingleObject(self.job, 3000)
        except (AttributeError, OSError, ValueError):
            waited = self._WAIT_TIMEOUT
        active = self.active_processes()
        self._last_active_zero = active == 0
        handle = self.job
        self.job = None
        closed = False
        try:
            closed = bool(kernel32.CloseHandle(handle))
        except (AttributeError, OSError, ValueError):
            closed = False
        # Success requires verified job signal, zero active processes from
        # job accounting, and a successful CloseHandle. Failed process
        # inspection never counts as proof of termination.
        return bool(
            closed
            and waited == self._WAIT_OBJECT_0
            and active == 0
        )

    def verify_exited(self, process) -> bool:
        """Verify root termination via the retained handle and job accounting."""
        if self.closed and self.job is None and not self._last_active_zero:
            return False
        return _windows_handle_exited(self.kernel32, process)



def _posix_group_members(
    leader: int, proc_root: Path | None = None
) -> tuple[bool, tuple[int, ...]]:
    """Inspect an isolated process group without treating uncertainty as empty.

    Returns ``(confirmed, members)``. ``confirmed`` is True only when the
    platform inspection conclusively established the group's membership;
    ``()`` then means no members remain. A failed or unreadable inspection
    returns ``(False, ())`` so callers fail closed.
    """
    if leader <= 0:
        return False, ()
    if sys.platform.startswith("linux"):
        proc = Path("/proc") if proc_root is None else proc_root
        try:
            entries = list(proc.iterdir())
        except OSError:
            return False, ()
        members: list[int] = []
        for entry in entries:
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            try:
                stat_text = (entry / "stat").read_text(
                    encoding="utf-8", errors="replace"
                )
            except (FileNotFoundError, ProcessLookupError):
                # A process that vanished during enumeration is gone, not an
                # inspection failure; its group membership no longer exists.
                continue
            except OSError:
                return False, ()
            # comm is parenthesized and may contain spaces or parentheses;
            # fields after the final ')' are space-separated starting at state.
            closing = stat_text.rfind(")")
            if closing < 0:
                return False, ()
            fields = stat_text[closing + 1:].split()
            if len(fields) < 3:
                return False, ()
            try:
                # field 3 after comm is pgrp (state=0, ppid=1, pgrp=2)
                if int(fields[2]) == leader:
                    members.append(pid)
            except ValueError:
                return False, ()
        return True, tuple(sorted(members))
    # macOS and other POSIX hosts: signal 0 probes group existence directly.
    try:
        os.killpg(leader, 0)
    except ProcessLookupError:
        return True, ()
    except OSError:
        return False, ()
    return True, (-1,)


class _PosixGroupContainment:
    """Isolated POSIX process-group containment for a bounded probe.

    The child is spawned with start_new_session=True and confirmed to lead
    its own process group before any group signal is sent. Termination signals
    are restricted to that leader's PGID; root reaping and group-membership
    inspection are separate conditions, and an unavailable inspection is never
    treated as proof of termination.

    Containment boundary: a descendant that deliberately calls setsid() or
    setpgid() escapes the original process group and is outside the reach
    of killpg. Such an escape cannot be proven absent from group inspection
    alone; it is documented as a limitation rather than claimed as contained.
    """

    def __init__(self, leader: int) -> None:
        self.leader = int(leader)
        self.closed = False

    @classmethod
    def create(cls, process: subprocess.Popen) -> "_PosixGroupContainment":
        leader = int(process.pid)
        if os.getpgid(leader) != leader:
            raise OSError("child was not isolated into its own process group")
        return cls(leader)

    def close(self) -> bool:
        """Signal only this isolated group; does not by itself prove exit."""
        self.closed = True
        try:
            os.killpg(self.leader, _SIGKILL)
        except ProcessLookupError:
            return True
        except OSError:
            return False
        return True

    def verify_exited(self, pid: int | None = None) -> bool:
        """Confirm no members remain in the isolated process group."""
        confirmed, members = _posix_group_members(self.leader)
        return confirmed and not members

    def terminate(self, process: subprocess.Popen, *, timeout: float = 2.0) -> bool:
        """Signal the group, reap the root, and confirm the group is empty."""
        signaled = self.close()
        try:
            process.wait(timeout=timeout)
        except subprocess.SubprocessError:
            return False
        if process.poll() is None:
            return False
        return signaled and self.verify_exited()

class _ContainmentError(Exception):
    """Raised when an isolated probe could not be safely terminated."""


def _terminate_process_tree(process: subprocess.Popen) -> bool:
    """Kill only this probe's tree using native handles and verify termination."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        handle = getattr(process, "_handle", None)
        if not handle:
            return False
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
            kernel32.TerminateProcess.restype = wintypes.BOOL
            terminated = bool(kernel32.TerminateProcess(handle, 1))
            try:
                process.wait(timeout=2)
            except subprocess.SubprocessError:
                return False
            return terminated and _windows_handle_exited(kernel32, process)
        except (AttributeError, OSError, ValueError):
            return False
    leader = int(getattr(process, "pid", 0) or 0)
    signaled = False
    try:
        # Never signal a process group this probe does not own.
        if os.getpgid(leader) == leader:
            try:
                os.killpg(leader, _SIGKILL)
            except ProcessLookupError:
                pass
            signaled = True
        else:
            # Root-only fallback; never killpg a foreign group. Group
            # verification below will fail closed for surviving descendants.
            try:
                process.kill()
            except OSError:
                pass
    except (OSError, AttributeError):
        signaled = False
    try:
        process.wait(timeout=2)
    except subprocess.SubprocessError:
        return False
    if process.poll() is not None:
        try:
            os.kill(process.pid, 0)
        except ProcessLookupError:
            root_gone = True
        except OSError:
            root_gone = False
        else:
            root_gone = False
    else:
        root_gone = False
    confirmed, members = _posix_group_members(leader)
    return signaled and root_gone and confirmed and not members


def _windows_resume_process(kernel32, process) -> bool:
    """Resume a CREATE_SUSPENDED probe via its primary thread handle."""
    import ctypes
    from ctypes import wintypes

    thread_handle = getattr(process, "_thread_handle", None)
    if thread_handle is None:
        # CPython on some Windows builds exposes only a process Handle, not
        # the thread handle. Discover the suspended initial thread natively.
        class THREADENTRY32(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ThreadID", wintypes.DWORD),
                ("th32OwnerProcessID", wintypes.DWORD),
                ("tpBasePri", ctypes.c_long),
                ("tpDeltaPri", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
            ]

        kernel32.CreateToolhelp32Snapshot.argtypes = [
            wintypes.DWORD, wintypes.DWORD,
        ]
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.Thread32First.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(THREADENTRY32),
        ]
        kernel32.Thread32First.restype = wintypes.BOOL
        kernel32.Thread32Next.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(THREADENTRY32),
        ]
        kernel32.Thread32Next.restype = wintypes.BOOL
        kernel32.OpenThread.argtypes = [
            wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
        ]
        kernel32.OpenThread.restype = wintypes.HANDLE
        kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
        kernel32.ResumeThread.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        snapshot = kernel32.CreateToolhelp32Snapshot(0x00000004, process.pid)
        if not snapshot or snapshot == ctypes.c_void_p(-1).value:
            return False
        try:
            entry = THREADENTRY32()
            entry.dwSize = ctypes.sizeof(THREADENTRY32)
            ok = kernel32.Thread32First(snapshot, ctypes.byref(entry))
            tid = 0
            while ok:
                if int(entry.th32OwnerProcessID) == process.pid:
                    tid = int(entry.th32ThreadID)
                    break
                ok = kernel32.Thread32Next(snapshot, ctypes.byref(entry))
            if not tid:
                return False
            thread_handle = kernel32.OpenThread(0x0002, 0, tid)
            if not thread_handle:
                return False
            try:
                return kernel32.ResumeThread(thread_handle) != 0xFFFFFFFF
            finally:
                kernel32.CloseHandle(thread_handle)
        finally:
            kernel32.CloseHandle(snapshot)
    kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
    kernel32.ResumeThread.restype = wintypes.DWORD
    return kernel32.ResumeThread(thread_handle) != 0xFFFFFFFF


def _contained_popen(executable: str, environment: dict[str, str]):
    """Launch one isolated probe process and return (process, containment)."""
    if sys.platform == "win32":
        job = _WindowsJob.create()
        if job is None:
            return None, None
        creationflags = getattr(subprocess, "CREATE_SUSPENDED", 0x00000004)
        try:
            process = subprocess.Popen(
                [executable, "--version"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                env=environment,
                creationflags=creationflags,
            )
        except (OSError, ValueError):
            job.close()
            return None, None
        # The suspended child has exactly one owner: this job or verified
        # termination via its retained process handle before any handle closes.
        try:
            if not job.assign(process):
                raise OSError("could not assign probe to Job Object")
            if not _windows_resume_process(job.kernel32, process):
                raise OSError("could not resume suspended probe")
        except (AttributeError, OSError, ValueError) as exc:
            terminated = _terminate_process_tree(process)
            handle = getattr(process, "_handle", None)
            if handle:
                try:
                    if hasattr(handle, "Close"):
                        handle.Close()
                    else:
                        job.kernel32.CloseHandle(handle)
                    process._handle = None
                except (AttributeError, OSError, ValueError):
                    terminated = False
            job_closed = job.close()
            for pipe in (process.stdout, process.stderr):
                try:
                    pipe.close()
                except (AttributeError, OSError, ValueError):
                    terminated = False
            if not (terminated and job_closed):
                raise _ContainmentError(
                    "suspended probe cleanup could not be verified"
                ) from exc
            return None, None
        return process, job
    try:
        process = subprocess.Popen(
            [executable, "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            env=environment,
            start_new_session=True,
        )
    except (OSError, ValueError):
        return None, None
    try:
        # Verify the child leads its own process group before any killpg.
        containment = _PosixGroupContainment.create(process)
    except OSError as exc:
        terminated = _terminate_process_tree(process)
        for pipe in (process.stdout, process.stderr):
            try:
                pipe.close()
            except (AttributeError, OSError, ValueError):
                terminated = False
        if not terminated:
            raise _ContainmentError(
                "isolated probe cleanup could not be verified"
            ) from exc
        return None, None
    return process, containment


def _cleanup_contained(process, containment, *, timeout: float = 2.0) -> bool:
    """Close containment, reap the child, and verify whole-tree termination."""
    verified = True
    if containment is not None and sys.platform == "win32":
        job_closed = containment.close()
        root_exited = containment.verify_exited(process)
        if not (job_closed and root_exited):
            verified = False
        try:
            process.wait(timeout=timeout)
        except subprocess.SubprocessError:
            verified = False
        if process.poll() is None:
            verified = False
        return verified
    if containment is not None:
        if not containment.close():
            verified = False
        try:
            process.wait(timeout=timeout)
        except subprocess.SubprocessError:
            verified = False
        if process.poll() is not None:
            try:
                os.kill(process.pid, 0)
            except ProcessLookupError:
                pass
            except OSError:
                verified = False
            else:
                verified = False
        else:
            verified = False
        if not containment.verify_exited(process.pid):
            verified = False
        return verified
    try:
        os.killpg(process.pid, _SIGKILL)
    except ProcessLookupError:
        pass
    except (OSError, AttributeError):
        verified = False
    try:
        process.wait(timeout=timeout)
    except subprocess.SubprocessError:
        verified = False
    if process.poll() is None:
        verified = False
    if sys.platform != "win32":
        try:
            os.kill(process.pid, 0)
        except ProcessLookupError:
            pass
        except OSError:
            verified = False
        else:
            verified = False
        confirmed, members = _posix_group_members(process.pid)
        if not confirmed or members:
            verified = False
    return verified


def _tool_version(
    executable: str, env: Mapping[str, str] | None = None
) -> tuple[str | None, str | None]:
    """Return (repak version, safe note) without exposing raw tool output."""
    environment = _sanitized_environment(env)
    if environment is None or _snapshot_env(env) is None:
        return None, "version check could not run safely"
    try:
        process, containment = _contained_popen(executable, environment)
    except _ContainmentError as exc:
        return None, _redact_sensitive(str(exc), environment)
    except Exception:
        return None, "version check could not be safely contained"
    if process is None:
        return None, "version check could not be safely contained"
    stdout_result = {"data": b"", "oversized": False, "error": None, "closed": False}
    stderr_result = {"data": b"", "oversized": False, "error": None, "closed": False}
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
    stdout_thread.join(timeout=2)
    stderr_thread.join(timeout=2)
    oversized = (
        stdout_result["oversized"]
        or stderr_result["oversized"]
        or stdout_thread.is_alive()
        or stderr_thread.is_alive()
    )
    reader_error = bool(stdout_result["error"] or stderr_result["error"])
    if oversized or reader_error:
        stop_child()
    cleaned = _cleanup_contained(process, containment)
    # Close each pipe independently and record the outcome; a failure to close
    # either stream is a containment failure, never a successful version check.
    stdout_pipe_closed = False
    stderr_pipe_closed = False
    for label, pipe in (("stdout", process.stdout), ("stderr", process.stderr)):
        try:
            closer = getattr(pipe, "close", None)
            if closer is not None:
                closer()
            if label == "stdout":
                stdout_pipe_closed = True
            else:
                stderr_pipe_closed = True
        except Exception as exc:
            if label == "stdout":
                stdout_result["error"] = stdout_result["error"] or type(exc).__name__
            else:
                stderr_result["error"] = stderr_result["error"] or type(exc).__name__
    pipes_closed = bool(stdout_pipe_closed and stderr_pipe_closed)
    workers_done = not (stdout_thread.is_alive() or stderr_thread.is_alive())
    if not (cleaned and pipes_closed and workers_done):
        return None, "version check cleanup could not be verified"
    if reader_error:
        return None, "version output could not be read safely"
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
                context.bound(exc),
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
                context.bound(exc),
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
            cache_error = context.bound(exc)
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
                        context.bound(exc),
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

def _measure_directory(
    root: Path, env: Mapping[str, str] | None = None
) -> tuple[int, bool, str | None]:
    """Measure regular files within the bounded, read-only inspection tree."""
    total = 0
    errors = 0
    reasons: list[str] = []

    def record_error(exc):
        nonlocal errors
        errors += 1
        if len(reasons) < 5:
            reasons.append(
                "file or directory disappeared during traversal"
                if isinstance(exc, FileNotFoundError) else _bounded(exc, env=env)
            )

    try:
        for _, info in iter_inspection_files(root, on_error=record_error):
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
    except (OSError, UnicodeError, ValueError) as exc:
        record_error(exc)
    if errors:
        return total, False, "; ".join(reasons)
    return total, True, None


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
                f"cannot inspect {cache_root}: {context.bound(exc)}",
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
                        context.bound(exc),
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
                f"cannot inspect {state}: {context.bound(exc)}",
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
                context.bound(exc),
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
            failures.append(f"{record.mod_id}: {context.bound(exc, 120)}")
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
    physical, storage_complete, storage_reason = _measure_directory(
        state, context.env
    )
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
                f"{context.bound(exc)}",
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
                STATUS_FAILED,
                f"running process(es): {pids}{more}; close the game before "
                "installing or removing mods",
                impact=IMPACT_REQUIRED,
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
    for tests. Each invocation uses an immutable snapshot of env passed
    explicitly into every check; concurrent calls never share mutable state.
    Nothing is written, installed, cleaned, or fetched.
    """
    values = _snapshot_env(env)
    plat = sys.platform if platform is None else platform
    if values is None:
        # Fail closed: no environment means no established safe redaction.
        sealed = DiagnosticCheck(
            CATEGORY_RUNTIME,
            "Diagnostic environment",
            STATUS_UNKNOWN,
            _REDACTED_DETAIL,
            impact=IMPACT_REQUIRED,
        )
        return DoctorReport(root=None, checks=(sealed,))
    path_inputs = {
        "game root": game_root if game_root is not None else values.get("MOONANCHOR_RECORD_DIR"),
        "state directory": state_dir if state_dir is not None else values.get("MOONANCHOR_STATE_DIR"),
        "cache directory": cache_root if cache_root is not None else values.get(_CACHE_ENV),
        "repak": repak_path if repak_path is not None else values.get(_REPAK_ENV),
        "catalog": values.get(_CATALOG_ENV),
    }
    for name, value in path_inputs.items():
        if value is None:
            continue
        try:
            text = os.fspath(value)
            if not isinstance(text, str) or "\0" in text:
                raise ValueError("invalid path")
            text.encode("utf-8")
        except (TypeError, ValueError, UnicodeError):
            check = DiagnosticCheck(
                CATEGORY_RUNTIME, "Path configuration", STATUS_FAILED,
                f"invalid {name} path encoding or format",
                impact=IMPACT_REQUIRED,
            )
            return DoctorReport(root=None, checks=(check,))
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
                f"cannot resolve the default state directory: "
                f"{_bounded(exc, env=values)}"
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
        repak_error = (
            _bounded(exc, env=values) if explicit_repak is not None else None
        )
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
        policy=_RedactionPolicy(values),
    )
    checks: list[DiagnosticCheck] = []
    checks.extend(_installation_checks(root, root_error, context))
    checks.extend(_asset_checks(context))
    checks.extend(_dependency_checks(context))
    checks.extend(_local_state_checks(context))
    checks.extend(_runtime_checks(context))
    checks.extend(_compatibility_checks())
    sealed_checks = tuple(_seal_check(check, context) for check in checks)
    return DoctorReport(root=_seal_root(root, context), checks=sealed_checks)
