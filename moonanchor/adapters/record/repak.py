"""Safe subprocess wrapper around the optional ``repak`` CLI backend.

The AES key is supplied only by the caller (for example from a local
environment variable), passed as a single argv element without a shell, and
redacted from error messages. It is never written to disk by this module.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from ...contracts import ContractError, validate_asset_path
from .catalog import AssetCatalog


class RepakError(RuntimeError):
    """Raised when the external repak backend fails."""


@dataclass(frozen=True)
class PakInfo:
    mount_point: str
    version: str
    file_count: int | None = None


_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}\Z")
_FILE_COUNT_RE = re.compile(r"(\d+) file (?:entry|entries)\Z")
_PAK_VERSIONS = frozenset(
    {
        "V0",
        "V1",
        "V2",
        "V3",
        "V4",
        "V5",
        "V6",
        "V7",
        "V8A",
        "V8B",
        "V9",
        "V10",
        "V11",
    }
)


def _path_argument(value: str | os.PathLike[str], label: str) -> str:
    if not isinstance(value, (str, os.PathLike)):
        raise ContractError(f"repak {label} must be a non-empty path")
    text = os.fspath(value)
    if not isinstance(text, str) or not text or "\x00" in text:
        raise ContractError(f"repak {label} must be a non-empty path")
    return text


_ENV_REPAK = "MOONANCHOR_REPAK"


def _bundled_repak_executable() -> str | None:
    if not getattr(sys, "frozen", False):
        return None
    name = "repak.exe" if os.name == "nt" else "repak"
    candidate = Path(sys.executable).with_name(name)
    try:
        if candidate.is_file():
            return str(candidate)
    except OSError:
        return None
    return None


def find_repak_executable(
    explicit: str | os.PathLike[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve an explicit, environment, bundled, or PATH ``repak`` executable."""
    values = os.environ if env is None else env
    candidate: object = (
        explicit
        if explicit is not None
        else values.get(_ENV_REPAK)
    )
    if candidate is not None:
        if not isinstance(candidate, (str, os.PathLike)):
            raise RepakError(
                "repak executable is required: invalid --repak or "
                f"{_ENV_REPAK} value"
            )
        text = os.fspath(candidate)
        if (
            not isinstance(text, str)
            or not text
            or not text.strip()
            or "\x00" in text
        ):
            raise RepakError(
                "repak executable is required: invalid --repak or "
                f"{_ENV_REPAK} value"
            )
        return text
    bundled = _bundled_repak_executable()
    if bundled is not None:
        return bundled
    search_path = values.get("PATH")
    if search_path is None:
        search_path = os.defpath
    found = shutil.which("repak", path=search_path)
    if found:
        return found
    raise RepakError(
        "repak executable is required: pass --repak <path>, set "
        f"{_ENV_REPAK}, or install repak on PATH"
    )


class RepakCli:
    def __init__(
        self,
        executable: str | os.PathLike[str],
        *,
        aes_key: str | None = None,
        timeout: float = 600.0,
    ) -> None:
        if not isinstance(executable, (str, os.PathLike)) or not str(executable):
            raise ContractError("repak executable must be a non-empty path")
        if aes_key is not None:
            if not isinstance(aes_key, str) or not aes_key.strip():
                raise ContractError("repak AES key must be a non-empty string or None")
            aes_key = aes_key.strip()
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ContractError("repak timeout must be a positive number")
        self.executable = Path(executable)
        self._aes_key = aes_key
        self.timeout = float(timeout)

    def __repr__(self) -> str:
        key_state = "configured" if self._aes_key else "none"
        return f"RepakCli({str(self.executable)!r}, aes_key={key_state})"

    def _redact(self, text: str) -> str:
        if self._aes_key:
            return text.replace(self._aes_key, "[redacted]")
        return text

    def _run(
        self,
        arguments: list[str],
        *,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        command = [str(self.executable)]
        if self._aes_key:
            command.extend(["--aes-key", self._aes_key])
        command.extend(arguments)
        error: RepakError | None = None
        result: subprocess.CompletedProcess[bytes] | None = None
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                check=False,
                timeout=self.timeout,
                shell=False,
                env=env,
            )
        except OSError as exc:
            error = RepakError(
                f"cannot execute repak backend {self.executable}: {self._redact(str(exc))}"
            )
        except subprocess.TimeoutExpired:
            # Do not chain the TimeoutExpired exception: it retains the full
            # command line, including the AES key. Raising a freshly built,
            # sanitized error after leaving the except block drops the context.
            error = RepakError(
                f"repak backend timed out after {self.timeout:g}s"
            )
        if error is not None:
            raise error
        if result is None:
            raise RepakError("repak backend did not produce a result")
        if result.returncode != 0:
            stderr = self._redact(result.stderr.decode("utf-8", errors="replace").strip())
            stdout = self._redact(result.stdout.decode("utf-8", errors="replace").strip())
            detail = stderr or stdout or "no diagnostic output"
            raise RepakError(f"repak backend failed with exit {result.returncode}: {detail}")
        return result

    def list_catalog(self, pak_path: str | os.PathLike[str]) -> AssetCatalog:
        result = self._run(["list", os.fspath(pak_path)])
        try:
            text = result.stdout.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise RepakError(f"repak listing is not valid UTF-8: {exc}") from exc
        return AssetCatalog.from_listing(text)

    def get_file(self, pak_path: str | os.PathLike[str], asset_path: str) -> bytes:
        validate_asset_path(asset_path)
        result = self._run(["get", os.fspath(pak_path), asset_path])
        return result.stdout

    def hash_list(self, pak_path: str | os.PathLike[str]) -> dict[str, str]:
        """Return archive path -> SHA-256 reported by ``repak hash-list``."""
        result = self._run(["hash-list", _path_argument(pak_path, "pak path")])
        try:
            text = result.stdout.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise RepakError(f"repak hash listing is not valid UTF-8: {exc}") from exc
        digests: dict[str, str] = {}
        for number, line in enumerate(text.splitlines(), start=1):
            digest, separator, asset_path = line.partition(" ")
            if (
                not separator
                or not _SHA256_RE.fullmatch(digest)
                or not asset_path
            ):
                raise RepakError(f"malformed repak hash-list line {number}")
            try:
                validated = validate_asset_path(asset_path)
            except ContractError as exc:
                raise RepakError(
                    f"invalid path in repak hash-list line {number}: {exc}"
                ) from exc
            if validated in digests:
                raise RepakError(
                    f"duplicate path in repak hash-list: {validated!r}"
                )
            digests[validated] = digest.lower()
        return digests

    def pak_info(self, pak_path: str | os.PathLike[str]) -> PakInfo:
        """Parse the mount point, version, and entry count from ``repak info``."""
        result = self._run(["info", _path_argument(pak_path, "pak path")])
        try:
            text = result.stdout.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise RepakError(f"repak info is not valid UTF-8: {exc}") from exc
        fields: dict[str, str] = {}
        file_count: int | None = None
        for number, line in enumerate(text.splitlines(), start=1):
            key, separator, value = line.partition(":")
            if separator:
                normalized = key.strip().casefold()
                if not normalized or normalized in fields:
                    raise RepakError(f"malformed repak info line {number}")
                fields[normalized] = value.strip()
                continue
            match = _FILE_COUNT_RE.fullmatch(line.strip())
            if match is not None and file_count is None:
                file_count = int(match.group(1))
                continue
            raise RepakError(f"malformed repak info line {number}")
        mount_point = fields.get("mount point")
        version = fields.get("version")
        if not mount_point or not version:
            raise RepakError("repak info is missing mount point or version")
        return PakInfo(
            mount_point=mount_point,
            version=version,
            file_count=file_count,
        )

    def pack_directory(
        self,
        input_dir: str | os.PathLike[str],
        output_pak: str | os.PathLike[str],
        *,
        version: str = "V11",
        mount_point: str = "../../../",
    ) -> Path:
        """Pack an input directory into a pak without invoking a shell."""
        input_text = _path_argument(input_dir, "input directory")
        output_text = _path_argument(output_pak, "output path")
        if not isinstance(version, str) or version not in _PAK_VERSIONS:
            raise ContractError(f"unsupported repak version: {version!r}")
        if (
            not isinstance(mount_point, str)
            or not mount_point
            or len(mount_point) > 1024
            or any(ord(char) < 32 or ord(char) == 127 for char in mount_point)
        ):
            raise ContractError(
                "repak mount point must be a non-empty string without control characters"
            )
        # repak can traverse input directories in parallel; a single rayon
        # worker keeps archive entry order (and therefore pak bytes) stable.
        env = os.environ.copy()
        env["RAYON_NUM_THREADS"] = "1"
        self._run(
            [
                "pack",
                "--version",
                version,
                "--mount-point",
                mount_point,
                "--quiet",
                input_text,
                output_text,
            ],
            env=env,
        )
        return Path(output_text)


__all__ = [
    "PakInfo",
    "RepakCli",
    "RepakError",
    "find_repak_executable",
]
