"""Verified update checks and safe self-update helpers for MOON ANCHOR.

The updater talks only to HTTPS URLs, downloads release metadata and files
with size limits, verifies the published SHA-256 checksum before extracting,
and replaces an installed Windows standalone build only from a running
detached helper. No game files are touched.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import hashlib
import http.client
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import urljoin, urlsplit
import zipfile

from . import __version__

RELEASES_LATEST_URL = (
    "https://api.github.com/repos/Benthic-Systems/MOON-ANCHOR/releases/latest"
)
_UPDATE_USER_AGENT = f"MOON-ANCHOR/{__version__}"
_API_TIMEOUT = 15.0
_DOWNLOAD_TIMEOUT = 30.0
_MAX_JSON_BYTES = 1024 * 1024
_MAX_CHECKSUM_BYTES = 64 * 1024
_MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
_MAX_EXTRACTED_BYTES = 512 * 1024 * 1024
_MAX_EXTRACTED_FILES = 5000
_MAX_SETTINGS_BYTES = 64 * 1024
_CHUNK_SIZE = 64 * 1024
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_VERSION_RE = re.compile(r"v?(\d+)\.(\d+)\.(\d+)\Z")


class UpdateError(ValueError):
    """Raised when an update check, download, or installation fails."""


@dataclass(frozen=True)
class UpdateCheck:
    current_version: str
    latest_version: str
    update_available: bool
    tag_name: str
    release_url: str
    notes: str
    asset_name: str | None = None
    asset_size: int | None = None
    asset_url: str | None = None
    checksum_url: str | None = None


@dataclass(frozen=True)
class StagedUpdate:
    version: str
    staging_dir: Path
    source_dir: Path
    archive_path: Path
    archive_sha256: str
    archive_size: int


@dataclass(frozen=True)
class AppSettings:
    auto_check_updates: bool = True
    mod_catalog_url: str | None = None


def parse_version(value: str) -> tuple[int, int, int]:
    if not isinstance(value, str):
        raise UpdateError("version must be a string")
    match = _VERSION_RE.fullmatch(value.strip())
    if match is None:
        raise UpdateError(f"unsupported version string: {value!r}")
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def is_newer_version(latest: str, current: str) -> bool:
    return parse_version(latest) > parse_version(current)


def _validate_https_url(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 2048:
        raise UpdateError(f"{label} must be an https URL")
    if any(ord(char) <= 0x20 or ord(char) == 0x7F for char in value):
        raise UpdateError(f"{label} contains unsafe characters")
    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        raise UpdateError(f"{label} is not a valid URL") from exc
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise UpdateError(f"{label} must be a plain https URL")
    return value


class _HttpsOnlyRedirectHandler(urlrequest.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urljoin(req.full_url, newurl)
        try:
            _validate_https_url(target, "redirect URL")
        except UpdateError:
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_https(url: str, *, timeout: float):
    _validate_https_url(url, "update URL")
    request = urlrequest.Request(
        url,
        headers={
            "User-Agent": _UPDATE_USER_AGENT,
            "Accept": "application/octet-stream, application/json;q=0.9, */*;q=0.5",
        },
    )
    opener = urlrequest.build_opener(_HttpsOnlyRedirectHandler())
    return opener.open(request, timeout=timeout)


def _read_limited(stream, limit: int, label: str) -> bytes:
    chunks = bytearray()
    while True:
        chunk = stream.read(_CHUNK_SIZE)
        if not chunk:
            break
        if len(chunks) + len(chunk) > limit:
            raise UpdateError(f"{label} exceeds the {limit}-byte limit")
        chunks.extend(chunk)
    return bytes(chunks)


def _parse_release(
    payload: object, current_version: str
) -> UpdateCheck:
    if not isinstance(payload, dict):
        raise UpdateError("release metadata is not a JSON object")
    if payload.get("draft") is True or payload.get("prerelease") is True:
        raise UpdateError("latest release metadata points to a draft/prerelease")
    tag = payload.get("tag_name")
    if not isinstance(tag, str):
        raise UpdateError("release metadata is missing tag_name")
    latest = ".".join(str(part) for part in parse_version(tag))
    current = ".".join(str(part) for part in parse_version(current_version))
    html_url = payload.get("html_url")
    if html_url is None:
        html_url = f"https://github.com/Benthic-Systems/MOON-ANCHOR/releases/tag/{tag}"
    release_url = _validate_https_url(html_url, "release URL")
    body = payload.get("body")
    notes = body[:12000] if isinstance(body, str) else ""
    update_available = is_newer_version(latest, current)
    if not update_available:
        return UpdateCheck(
            current_version=current,
            latest_version=latest,
            update_available=False,
            tag_name=tag,
            release_url=release_url,
            notes=notes,
        )
    assets = payload.get("assets")
    if not isinstance(assets, list):
        raise UpdateError("release metadata is missing assets")
    by_name: dict[str, dict] = {}
    for item in assets:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            by_name[item["name"]] = item
    asset_name = f"moonanchor-{latest}-win64.zip"
    asset = by_name.get(asset_name)
    checksum = by_name.get("SHA256SUMS-windows-exe")
    if asset is None or checksum is None:
        raise UpdateError(
            "latest release is missing the Windows archive or checksum asset"
        )
    asset_url = _validate_https_url(asset.get("browser_download_url"), "archive URL")
    checksum_url = _validate_https_url(
        checksum.get("browser_download_url"), "checksum URL"
    )
    size = asset.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= _MAX_ARCHIVE_BYTES:
        raise UpdateError("release archive size is invalid or too large")
    return UpdateCheck(
        current_version=current,
        latest_version=latest,
        update_available=True,
        tag_name=tag,
        release_url=release_url,
        notes=notes,
        asset_name=asset_name,
        asset_size=size,
        asset_url=asset_url,
        checksum_url=checksum_url,
    )


def check_for_update(
    current_version: str = __version__,
    *,
    opener: Callable[..., object] | None = None,
) -> UpdateCheck:
    """Fetch the latest GitHub release and report whether it is newer."""
    open_fn = _open_https if opener is None else opener
    try:
        with open_fn(RELEASES_LATEST_URL, timeout=_API_TIMEOUT) as response:
            status = getattr(response, "status", 200)
            if status != 200:
                raise UpdateError(f"release server returned HTTP {status}")
            raw = _read_limited(response, _MAX_JSON_BYTES, "release metadata")
    except UpdateError:
        raise
    except (
        urlerror.URLError,
        http.client.HTTPException,
        OSError,
        TimeoutError,
    ) as exc:
        raise UpdateError(f"could not check for updates: {exc}") from exc
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError(f"invalid release metadata: {exc}") from exc
    return _parse_release(payload, current_version)


def parse_checksum_file(
    text: str, version: str
) -> tuple[str, str]:
    """Parse SHA256SUMS-windows-exe for the versioned and stable archives."""
    versioned = f"moonanchor-{version}-win64.zip"
    stable = "moonanchor-win64.zip"
    expected = {versioned, stable}
    found: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = re.fullmatch(r"([0-9a-f]{64}) [ *]([^/\\]+)", line)
        if match is None:
            raise UpdateError("checksum file has an invalid line")
        digest, name = match.group(1), match.group(2)
        if name not in expected or name in found:
            raise UpdateError("checksum file has unexpected or duplicate entries")
        found[name] = digest
    if set(found) != expected:
        raise UpdateError("checksum file is missing expected archive entries")
    if found[versioned] != found[stable]:
        raise UpdateError("checksum file entries disagree for the two archives")
    digest = found[versioned]
    if not _SHA256_RE.fullmatch(digest):
        raise UpdateError("checksum digest is invalid")
    return digest, versioned


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _safe_extract_archive(
    archive_path: Path, staging_dir: Path, version: str
) -> Path:
    root_name = f"moonanchor-{version}-win64"
    extracted_root = staging_dir / root_name
    try:
        with zipfile.ZipFile(archive_path, "r") as archive:
            members = archive.infolist()
            if len(members) > _MAX_EXTRACTED_FILES:
                raise UpdateError("update archive has too many files")
            total = 0
            seen: set[str] = set()
            prepared: list[tuple[zipfile.ZipInfo, PurePosixPath]] = []
            for info in members:
                if info.flag_bits & 0x1:
                    raise UpdateError("update archive contains encrypted entries")
                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise UpdateError("update archive contains symbolic links")
                name = info.filename
                if not name or "\\" in name or name.startswith("/"):
                    raise UpdateError("update archive contains an unsafe path")
                pure = PurePosixPath(name)
                if pure.is_absolute() or ".." in pure.parts or "." in pure.parts:
                    raise UpdateError("update archive contains an unsafe path")
                if not pure.parts or pure.parts[0] != root_name:
                    raise UpdateError("update archive has an unexpected top folder")
                key = name.casefold()
                if key in seen:
                    raise UpdateError("update archive has duplicate entries")
                seen.add(key)
                if info.is_dir():
                    continue
                if info.file_size < 0 or total + info.file_size > _MAX_EXTRACTED_BYTES:
                    raise UpdateError("update archive expands beyond safe limits")
                total += info.file_size
                prepared.append((info, pure))
            extracted_root.mkdir(parents=True, exist_ok=False)
            for info, pure in prepared:
                target = extracted_root.joinpath(*pure.parts[1:])
                if not pure.parts[1:]:
                    raise UpdateError("update archive contains an invalid file")
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    raise UpdateError("update archive contains duplicate paths")
                written = 0
                with archive.open(info, "r") as source, target.open("xb") as sink:
                    while True:
                        chunk = source.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > info.file_size:
                            raise UpdateError("update archive entry grew while reading")
                        sink.write(chunk)
                if written != info.file_size:
                    raise UpdateError("update archive entry size mismatch")
    except UpdateError:
        raise
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        raise UpdateError(f"cannot extract update archive: {exc}") from exc
    required = (extracted_root / "moonanchor.exe", extracted_root / "QUICKSTART.txt")
    for path in required:
        if path.is_symlink() or not path.is_file():
            raise UpdateError("update archive is missing required files")
    for path in extracted_root.rglob("*"):
        if path.is_symlink():
            raise UpdateError("update archive contains symbolic links")
    return extracted_root


def stage_update(
    check: UpdateCheck,
    staging_parent: str | os.PathLike[str],
    *,
    opener: Callable[..., object] | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> StagedUpdate:
    """Download, checksum-verify, and safely extract an available update."""
    if not check.update_available:
        raise UpdateError("no newer update is available")
    if not check.asset_name or not check.asset_url or not check.checksum_url:
        raise UpdateError("update metadata is incomplete")
    if check.asset_size is None or not 0 < check.asset_size <= _MAX_ARCHIVE_BYTES:
        raise UpdateError("update archive size is invalid or too large")
    open_fn = _open_https if opener is None else opener
    parent = Path(staging_parent)
    try:
        parent.mkdir(parents=True, exist_ok=True)
        if parent.is_symlink() or not parent.is_dir():
            raise UpdateError("update staging folder is not a safe directory")
        staging_dir = parent / (
            f"moonanchor-update-{check.latest_version}-{secrets.token_hex(4)}"
        )
        staging_dir.mkdir(mode=0o700, exist_ok=False)
    except UpdateError:
        raise
    except OSError as exc:
        raise UpdateError(f"cannot create update staging folder: {exc}") from exc
    try:
        try:
            with open_fn(check.checksum_url, timeout=_DOWNLOAD_TIMEOUT) as response:
                raw_checks = _read_limited(
                    response, _MAX_CHECKSUM_BYTES, "checksum file"
                )
            expected_digest, archive_name = parse_checksum_file(
                raw_checks.decode("ascii"), check.latest_version
            )
        except UpdateError:
            raise
        except (
            urlerror.URLError,
            http.client.HTTPException,
            OSError,
            TimeoutError,
            UnicodeDecodeError,
        ) as exc:
            raise UpdateError(f"cannot download update checksum: {exc}") from exc
        if archive_name != check.asset_name:
            raise UpdateError("update archive name does not match checksum file")
        archive_path = staging_dir / archive_name
        digest = hashlib.sha256()
        received = 0
        max_bytes = min(check.asset_size, _MAX_ARCHIVE_BYTES)
        try:
            with open_fn(check.asset_url, timeout=_DOWNLOAD_TIMEOUT) as response:
                with archive_path.open("xb") as sink:
                    while True:
                        chunk = response.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        received += len(chunk)
                        if received > max_bytes:
                            raise UpdateError(
                                "update archive is larger than its published size"
                            )
                        digest.update(chunk)
                        sink.write(chunk)
                        if progress is not None:
                            progress(received, check.asset_size)
        except UpdateError:
            raise
        except (
            urlerror.URLError,
            http.client.HTTPException,
            OSError,
            TimeoutError,
        ) as exc:
            raise UpdateError(f"cannot download update archive: {exc}") from exc
        if received != check.asset_size:
            raise UpdateError(
                f"update archive size mismatch: expected {check.asset_size}, got {received}"
            )
        actual_digest = digest.hexdigest()
        if actual_digest != expected_digest:
            raise UpdateError(
                "update archive SHA-256 mismatch; refusing to extract"
            )
        source_dir = _safe_extract_archive(
            archive_path, staging_dir, check.latest_version
        )
        return StagedUpdate(
            version=check.latest_version,
            staging_dir=staging_dir,
            source_dir=source_dir,
            archive_path=archive_path,
            archive_sha256=actual_digest,
            archive_size=received,
        )
    except BaseException:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise


def self_update_install_dir() -> Path:
    if not getattr(sys, "frozen", False) or sys.platform != "win32":
        raise UpdateError(
            "automatic self-update is only available in the standalone Windows executable"
        )
    executable = Path(sys.executable)
    if not executable.is_file():
        raise UpdateError("cannot locate the running MOON ANCHOR executable")
    return executable.resolve().parent


def _process_creation_flags() -> int:
    if sys.platform != "win32":
        return 0
    return (
        getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    )


def launch_update_helper(
    staged: StagedUpdate,
    *,
    target_dir: str | os.PathLike[str],
    old_pid: int,
    relaunch: bool = True,
    popen: Callable[..., object] = subprocess.Popen,
):
    """Start the extracted new version to wait for exit and replace the app."""
    helper_exe = staged.source_dir / "moonanchor.exe"
    if not helper_exe.is_file() or helper_exe.is_symlink():
        raise UpdateError("staged update is missing moonanchor.exe")
    target = Path(target_dir).resolve()
    if not (target / "moonanchor.exe").is_file():
        raise UpdateError(f"target does not look like a MOON ANCHOR folder: {target}")
    if target == staged.source_dir.resolve():
        raise UpdateError("staged update cannot replace its own running folder")
    args = [
        str(helper_exe),
        "__apply-update",
        "--source",
        str(staged.source_dir.resolve()),
        "--target",
        str(target),
        "--old-pid",
        str(int(old_pid)),
    ]
    if relaunch:
        args.append("--relaunch")
    try:
        return popen(
            args,
            cwd=str(staged.staging_dir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=_process_creation_flags(),
        )
    except (OSError, ValueError) as exc:
        raise UpdateError(f"cannot start update helper: {exc}") from exc


def wait_for_process_exit(pid: int, timeout: float = 60.0) -> None:
    if pid <= 0 or pid == os.getpid():
        return
    deadline = time.monotonic() + timeout
    if sys.platform == "win32":
        import ctypes

        synchronize = 0x00100000
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        handle = kernel32.OpenProcess(synchronize, 0, pid)
        if not handle:
            return
        try:
            remaining = max(0, int((deadline - time.monotonic()) * 1000))
            result = kernel32.WaitForSingleObject(handle, remaining)
            if result == 0x00000102:
                raise UpdateError("the running MOON ANCHOR process did not exit in time")
        finally:
            kernel32.CloseHandle(handle)
        return
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        except PermissionError:
            pass
        if time.monotonic() >= deadline:
            raise UpdateError("the running MOON ANCHOR process did not exit in time")
        time.sleep(0.2)


def _update_error_log_path() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData/Local"))
        return base / "MOON ANCHOR" / "update-error.log"
    return Path.home() / ".moonanchor-update-error.log"


def apply_staged_update(
    source_dir: str | os.PathLike[str],
    target_dir: str | os.PathLike[str],
    *,
    relaunch: bool = False,
    popen: Callable[..., object] = subprocess.Popen,
) -> Path:
    """Replace a MOON ANCHOR folder with a staged copy, with rollback."""
    source = Path(source_dir).resolve()
    target = Path(target_dir).resolve()
    if not source.is_dir() or not (source / "moonanchor.exe").is_file():
        raise UpdateError("staged update folder is incomplete")
    if not target.is_dir() or not (target / "moonanchor.exe").is_file():
        raise UpdateError("target folder is not a MOON ANCHOR installation")
    if source == target or source in target.parents or target in source.parents:
        raise UpdateError("staged update and target folders must be separate")
    for path in source.rglob("*"):
        if path.is_symlink():
            raise UpdateError("staged update contains symbolic links")
    token = secrets.token_hex(4)
    new_dir = target.parent / f".{target.name}.update-new-{token}"
    backup_dir = target.parent / f".{target.name}.update-old-{token}"
    try:
        shutil.copytree(source, new_dir)
    except OSError as exc:
        shutil.rmtree(new_dir, ignore_errors=True)
        raise UpdateError(f"cannot prepare updated files: {exc}") from exc
    swapped = False
    backup_deletable = True
    try:
        try:
            os.rename(target, backup_dir)
        except OSError as exc:
            raise UpdateError(
                f"cannot replace the running installation folder: {exc}"
            ) from exc
        try:
            os.rename(new_dir, target)
            swapped = True
        except OSError as exc:
            try:
                os.rename(backup_dir, target)
            except OSError:
                pass
            raise UpdateError(
                f"cannot move updated files into place: {exc}"
            ) from exc
        if relaunch:
            try:
                popen(
                    [str(target / "moonanchor.exe")],
                    cwd=str(target),
                    close_fds=True,
                    creationflags=_process_creation_flags()
                    & ~getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except (OSError, ValueError) as exc:
                backup_deletable = False
                failed_dir = target.parent / f".{target.name}.update-failed-{token}"
                rollback_ok = False
                try:
                    os.rename(target, failed_dir)
                    swapped = False
                    try:
                        os.rename(backup_dir, target)
                        rollback_ok = True
                    except OSError:
                        try:
                            os.rename(failed_dir, target)
                            swapped = True
                        except OSError:
                            pass
                except OSError:
                    pass
                if rollback_ok:
                    shutil.rmtree(failed_dir, ignore_errors=True)
                raise UpdateError(
                    f"updated app could not restart: {exc}"
                ) from exc
    finally:
        if swapped and backup_deletable:
            shutil.rmtree(backup_dir, ignore_errors=True)
        elif not swapped:
            shutil.rmtree(new_dir, ignore_errors=True)
    return target


def run_update_helper(argv: list[str]) -> int:
    """Internal hidden command used by the detached update helper."""
    import argparse

    parser = argparse.ArgumentParser(prog="moonanchor __apply-update")
    parser.add_argument("--source", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--old-pid", type=int, required=True)
    parser.add_argument("--relaunch", action="store_true")
    args = parser.parse_args(argv)
    try:
        wait_for_process_exit(args.old_pid)
        apply_staged_update(
            args.source, args.target, relaunch=args.relaunch
        )
    except (UpdateError, OSError) as exc:
        try:
            log_path = _update_error_log_path()
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(f"{exc}\n", encoding="utf-8")
        except OSError:
            pass
        if args.relaunch:
            try:
                target_exe = Path(args.target) / "moonanchor.exe"
                if target_exe.is_file():
                    subprocess.Popen(
                        [str(target_exe)],
                        cwd=args.target,
                        close_fds=True,
                        creationflags=_process_creation_flags()
                        & ~getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
            except OSError:
                pass
        return 1
    return 0


def default_settings_path(env: Mapping[str, str] | None = None) -> Path:
    values = os.environ if env is None else env
    override = values.get("MOONANCHOR_SETTINGS")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = values.get("LOCALAPPDATA")
        root = Path(base) if base else Path.home() / "AppData/Local"
        return root / "MOON ANCHOR" / "settings.json"
    xdg = values.get("XDG_CONFIG_HOME")
    root = Path(xdg) if xdg else Path.home() / ".config"
    return root / "moon-anchor" / "settings.json"


def load_settings(path: str | os.PathLike[str]) -> AppSettings:
    file_path = Path(path)
    try:
        if not file_path.exists():
            return AppSettings()
        if file_path.is_symlink() or not file_path.is_file():
            raise UpdateError("settings path is not a regular file")
        with file_path.open("rb") as handle:
            raw = handle.read(_MAX_SETTINGS_BYTES + 1)
    except UpdateError:
        raise
    except OSError as exc:
        raise UpdateError(f"cannot read settings: {exc}") from exc
    if len(raw) > _MAX_SETTINGS_BYTES:
        raise UpdateError("settings file is too large")
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError(f"invalid settings JSON: {exc}") from exc
    if not isinstance(document, dict) or set(document) - {
        "auto_check_updates",
        "mod_catalog_url",
    }:
        raise UpdateError("settings file has unexpected fields")
    auto = document.get("auto_check_updates", True)
    if not isinstance(auto, bool):
        raise UpdateError("auto_check_updates must be true or false")
    url = document.get("mod_catalog_url")
    if url is not None:
        url = _validate_https_url(url, "mod catalog URL")
    return AppSettings(auto_check_updates=auto, mod_catalog_url=url)


def save_settings(
    path: str | os.PathLike[str], settings: AppSettings
) -> None:
    if not isinstance(settings.auto_check_updates, bool):
        raise UpdateError("auto_check_updates must be true or false")
    url = settings.mod_catalog_url
    if url is not None:
        url = _validate_https_url(url, "mod catalog URL")
    file_path = Path(path)
    if file_path.is_symlink():
        raise UpdateError("settings path must not be a symlink")
    document = {
        "auto_check_updates": settings.auto_check_updates,
        "mod_catalog_url": url,
    }
    encoded = (
        json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    try:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = file_path.parent / f".{file_path.name}.{secrets.token_hex(4)}.tmp"
        try:
            with temp_path.open("xb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, file_path)
        finally:
            temp_path.unlink(missing_ok=True)
    except OSError as exc:
        raise UpdateError(f"cannot save settings: {exc}") from exc


__all__ = [
    "AppSettings",
    "RELEASES_LATEST_URL",
    "StagedUpdate",
    "UpdateCheck",
    "UpdateError",
    "apply_staged_update",
    "check_for_update",
    "default_settings_path",
    "is_newer_version",
    "launch_update_helper",
    "load_settings",
    "parse_checksum_file",
    "parse_version",
    "run_update_helper",
    "save_settings",
    "self_update_install_dir",
    "stage_update",
    "wait_for_process_exit",
]
