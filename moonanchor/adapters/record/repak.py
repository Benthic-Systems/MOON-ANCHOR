"""Safe subprocess wrapper around the optional ``repak`` CLI backend.

The AES key is supplied only by the caller (for example from a local
environment variable), passed as a single argv element without a shell, and
redacted from error messages. It is never written to disk by this module.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from ...contracts import ContractError, validate_asset_path
from .catalog import AssetCatalog


class RepakError(RuntimeError):
    """Raised when the external repak backend fails."""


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

    def _run(self, arguments: list[str]) -> subprocess.CompletedProcess[bytes]:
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


__all__ = ["RepakCli", "RepakError"]
