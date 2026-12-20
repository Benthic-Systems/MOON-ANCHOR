"""Dry-run-first transactional installer for staged MOON ANCHOR builds.

The installer writes only explicitly patched files below the chosen game root
and keeps install records, original backups, and metadata in a separate state
directory outside that root. It accepts both staged builds and prebuilt
``InstallPayload`` files (for example verified Record patch paks). Installs are
verified before replacement, can be rolled back on failure, and uninstall
refuses to overwrite files changed since installation. No mod content is
executed.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
import time
from typing import Any, TypeVar

from .build import StagedBuild, StagedFile
from .contracts import (
    ContractError,
    strip_extended_path_prefix,
    validate_asset_path,
    validate_mod_id,
)


class InstallError(ValueError):
    """Raised when an install or uninstall cannot proceed safely."""


_T = TypeVar("_T")


_RECORD_VERSION = 1
_RECORD_DIR = "installs"
_BLOB_DIR = "blobs"
_STATE_LOCK_FILE = ".lock"
_STATE_LOCK_TIMEOUT = 60.0
_MAX_RECORD_BYTES = 4 * 1024 * 1024
_MAX_RECORD_FILES = 100_000
_LEGACY_MOD_ID_RE = re.compile(r"[a-z][a-z0-9-]{0,63}\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_STATE_THREAD_LOCKS: dict[str, threading.Lock] = {}
_STATE_THREAD_LOCKS_GUARD = threading.Lock()


def _state_thread_lock(key: str) -> threading.Lock:
    with _STATE_THREAD_LOCKS_GUARD:
        lock = _STATE_THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _STATE_THREAD_LOCKS[key] = lock
        return lock


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    class _Overlapped(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    _LOCKFILE_FAIL_IMMEDIATELY = 0x00000001
    _LOCKFILE_EXCLUSIVE_LOCK = 0x00000002
    _ERROR_LOCK_VIOLATION = 33
    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _LOCK_FILE_EX = _KERNEL32.LockFileEx
    _LOCK_FILE_EX.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_Overlapped),
    ]
    _LOCK_FILE_EX.restype = wintypes.BOOL
    _UNLOCK_FILE_EX = _KERNEL32.UnlockFileEx
    _UNLOCK_FILE_EX.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_Overlapped),
    ]
    _UNLOCK_FILE_EX.restype = wintypes.BOOL

    def _windows_try_lock(descriptor: int, *, read_only: bool) -> bool:
        import msvcrt

        overlapped = _Overlapped()
        flags = _LOCKFILE_FAIL_IMMEDIATELY
        if not read_only:
            flags |= _LOCKFILE_EXCLUSIVE_LOCK
        handle = msvcrt.get_osfhandle(descriptor)
        if _LOCK_FILE_EX(handle, flags, 0, 1, 0, ctypes.byref(overlapped)):
            return True
        error = ctypes.get_last_error()
        if error == _ERROR_LOCK_VIOLATION:
            return False
        raise OSError(error, ctypes.FormatError(error))

    def _windows_unlock(descriptor: int) -> None:
        import msvcrt

        handle = msvcrt.get_osfhandle(descriptor)
        overlapped = _Overlapped()
        if not _UNLOCK_FILE_EX(
            handle, 0, 1, 0, ctypes.byref(overlapped)
        ):
            error = ctypes.get_last_error()
            raise OSError(error, ctypes.FormatError(error))


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _is_within(candidate: Path, root: Path) -> bool:
    try:
        strip_extended_path_prefix(candidate).relative_to(
            strip_extended_path_prefix(root)
        )
    except ValueError:
        return False
    return True


def _validate_mod_id(value: object) -> str:
    try:
        return validate_mod_id(value)
    except ContractError as exc:
        raise InstallError(str(exc)) from exc


def _path_key(relative: str) -> str:
    """Case-folded path identity so Windows-style collisions are rejected everywhere."""
    return relative.casefold()


def _check_path_links(path: Path, label: str) -> None:
    try:
        if path.is_symlink() or path.is_junction():
            raise InstallError(f"{label} must not be a link: {path}")
    except OSError as exc:
        raise InstallError(f"cannot inspect {label} {path}: {exc}") from exc


def _safe_below(
    root: Path,
    relative: str,
    label: str,
    *,
    allow_reserved: bool = False,
) -> Path:
    try:
        validate_asset_path(relative, allow_reserved=allow_reserved)
    except ContractError as exc:
        raise InstallError(f"unsafe {label} path {relative!r}: {exc}") from exc
    _check_path_links(root, label)
    current = root
    for part in relative.split("/"):
        current = current / part
        _check_path_links(current, label)
    try:
        resolved = strip_extended_path_prefix(current.resolve(strict=False))
        resolved_root = strip_extended_path_prefix(root.resolve(strict=False))
    except (OSError, RuntimeError) as exc:
        raise InstallError(f"cannot resolve {label} path {current}: {exc}") from exc
    if not _is_within(resolved, resolved_root):
        raise InstallError(f"{label} path escapes its root: {relative!r}")
    return current


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".moonanchor-", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    except BaseException:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _read_regular_file(
    path: Path,
    *,
    missing_message: str,
    read_label: str,
    max_bytes: int | None = None,
    too_large_message: str | None = None,
) -> bytes:
    try:
        before = os.stat(path, follow_symlinks=False)
    except FileNotFoundError as exc:
        raise InstallError(missing_message) from exc
    except OSError as exc:
        raise InstallError(f"cannot inspect {read_label}: {exc}") from exc
    if not stat.S_ISREG(before.st_mode):
        raise InstallError(missing_message)
    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError as exc:
        raise InstallError(missing_message) from exc
    except OSError as exc:
        raise InstallError(f"cannot read {read_label}: {exc}") from exc
    try:
        try:
            opened = os.fstat(descriptor)
            after = os.stat(path, follow_symlinks=False)
        except OSError as exc:
            raise InstallError(f"cannot inspect {read_label}: {exc}") from exc
        if not stat.S_ISREG(opened.st_mode) or not stat.S_ISREG(after.st_mode):
            raise InstallError(missing_message)
        identity = (opened.st_dev, opened.st_ino)
        if identity != (after.st_dev, after.st_ino) or identity != (
            before.st_dev,
            before.st_ino,
        ):
            raise InstallError(f"{read_label} changed while opening")
        if max_bytes is not None and opened.st_size > max_bytes:
            raise InstallError(
                too_large_message or f"{read_label} is too large"
            )
        chunks: list[bytes] = []
        remaining = None if max_bytes is None else max_bytes + 1
        while True:
            if remaining is None:
                chunk_size = 1024 * 1024
            else:
                if remaining <= 0:
                    break
                chunk_size = min(1024 * 1024, remaining)
            try:
                chunk = os.read(descriptor, chunk_size)
            except OSError as exc:
                raise InstallError(f"cannot read {read_label}: {exc}") from exc
            if not chunk:
                break
            chunks.append(chunk)
            if remaining is not None:
                remaining -= len(chunk)
        data = b"".join(chunks)
        if max_bytes is not None and len(data) > max_bytes:
            raise InstallError(
                too_large_message or f"{read_label} is too large"
            )
        return data
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


def _write_exclusive_new(path: Path, data: bytes) -> None:
    """Publish complete bytes with exclusive creation, not crash atomicity."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_write_new(
    path: Path,
    data: bytes,
    *,
    conflict_message: str | None = None,
) -> None:
    """Atomically create ``path`` without replacing a concurrently created file.

    Windows uses an atomic no-overwrite rename. POSIX uses hard-link
    publication to a complete temporary file, falling back to an exclusive
    create/write on filesystems that do not support hard links. The fallback
    prevents overwriting existing paths but publishes an initially empty file
    before writing complete contents, so it is not crash-atomic.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".moonanchor-", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name == "nt":
            # Windows os.rename fails with FileExistsError instead of replacing.
            os.rename(temporary_path, path)
        else:
            try:
                os.link(temporary_path, path)
            except FileExistsError:
                raise
            except OSError as exc:
                if exc.errno not in (
                    errno.EPERM,
                    errno.EOPNOTSUPP,
                    getattr(errno, "ENOTSUP", errno.EOPNOTSUPP),
                    errno.ENOSYS,
                ):
                    raise
                _write_exclusive_new(path, data)
    except FileExistsError as exc:
        message = conflict_message or f"destination appeared during install: {path}"
        raise InstallError(message) from exc
    except OSError as exc:
        raise InstallError(f"cannot create destination {path}: {exc}") from exc
    finally:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            pass


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise InstallError(f"duplicate key in install record: {key!r}")
        result[key] = value
    return result


@dataclass(frozen=True)
class InstallPlannedFile:
    """One file entry in an install plan."""
    path: str
    action: str
    current_sha256: str | None
    new_sha256: str
    size: int


@dataclass(frozen=True)
class InstallPlan:
    """Dry-run or apply plan for installing a staged build."""
    mod_id: str
    root: Path
    files: tuple[InstallPlannedFile, ...]


@dataclass(frozen=True)
class UninstallPlannedFile:
    """One file entry in an uninstall plan."""
    path: str
    action: str
    installed_sha256: str
    original_sha256: str | None


@dataclass(frozen=True)
class InstallPayloadFile:
    """One prebuilt file to install at a game-relative destination path."""

    path: str
    data: bytes = field(repr=False)
    sha256: str
    size: int


@dataclass(frozen=True)
class InstallPayload:
    """Prebuilt installable files, such as a verified adapter package."""

    mod_id: str
    files: tuple[InstallPayloadFile, ...]
    allow_replace: bool = True


@dataclass(frozen=True)
class UninstallPlan:
    """Dry-run or apply plan for uninstalling a mod."""
    mod_id: str
    root: Path
    files: tuple[UninstallPlannedFile, ...]


@dataclass(frozen=True)
class UpdatePlannedFile:
    """One file change in an in-place mod update plan."""

    path: str
    action: str
    current_sha256: str | None
    new_sha256: str | None
    size: int | None


@dataclass(frozen=True)
class UpdatePlan:
    """Dry-run or apply plan for replacing an installed mod with a newer bundle."""

    mod_id: str
    root: Path
    files: tuple[UpdatePlannedFile, ...]


@dataclass(frozen=True)
class InstallRecordFile:
    """One file recorded in an install record."""
    path: str
    sha256: str
    size: int
    existed_before: bool
    original_sha256: str | None
    original_size: int | None


@dataclass(frozen=True)
class InstallRecord:
    """Persisted record of an applied install."""
    root: str
    mod_id: str
    files: tuple[InstallRecordFile, ...]
    created_dirs: tuple[str, ...]


class Installer:
    """Plan, apply, verify, and undo installs below a game root."""

    def __init__(
        self,
        root: str | os.PathLike[str],
        state_dir: str | os.PathLike[str],
    ) -> None:
        if not isinstance(root, (str, os.PathLike)) or not str(root):
            raise InstallError("game root must be a non-empty path")
        if not isinstance(state_dir, (str, os.PathLike)) or not str(state_dir):
            raise InstallError("state directory must be a non-empty path")
        raw_root = Path(root)
        if raw_root.is_symlink() or not raw_root.is_dir():
            raise InstallError(f"game root must be an existing directory: {raw_root}")
        try:
            resolved_root = raw_root.resolve()
        except (OSError, RuntimeError) as exc:
            raise InstallError(f"cannot resolve game root {raw_root}: {exc}") from exc
        self.root = strip_extended_path_prefix(resolved_root)
        self._root_key = str(self.root)
        raw_state = Path(state_dir)
        _check_path_links(raw_state, "state directory")
        if raw_state.exists() and not raw_state.is_dir():
            raise InstallError(f"state path is not a directory: {raw_state}")
        try:
            resolved_state = raw_state.resolve(strict=False)
        except (OSError, RuntimeError) as exc:
            raise InstallError(
                f"cannot resolve state directory {raw_state}: {exc}"
            ) from exc
        self.state_root = strip_extended_path_prefix(resolved_state)
        if _is_within(self.state_root, self.root) or _is_within(
            self.root, self.state_root
        ):
            raise InstallError("state directory and game root must not overlap")

    def __repr__(self) -> str:
        return f"Installer(root={str(self.root)!r}, state_dir={str(self.state_root)!r})"

    def _record_path(
        self, mod_id: str, *, allow_legacy_reserved: bool = False
    ) -> Path:
        if allow_legacy_reserved:
            if not isinstance(mod_id, str) or not _LEGACY_MOD_ID_RE.fullmatch(mod_id):
                raise InstallError(f"invalid mod id: {mod_id!r}")
        else:
            mod_id = _validate_mod_id(mod_id)
        return _safe_below(
            self.state_root / _RECORD_DIR,
            f"{mod_id}.json",
            "install record",
            allow_reserved=allow_legacy_reserved,
        )

    def _blob_path(self, digest: str) -> Path:
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise InstallError(f"invalid backup digest: {digest!r}")
        return _safe_below(self.state_root / _BLOB_DIR, digest, "backup blob")

    def _ensure_state_root(self) -> None:
        _check_path_links(self.state_root, "state directory")
        try:
            self.state_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise InstallError(f"cannot create state directory: {exc}") from exc
        if self.state_root.is_symlink() or not self.state_root.is_dir():
            raise InstallError("state directory is not a real directory")

    @contextmanager
    def _state_lock(self, *, read_only: bool = False) -> Iterator[None]:
        """Serialize mutating state operations across threads and processes."""
        if read_only:
            _check_path_links(self.state_root, "state directory")
            if not self.state_root.is_dir():
                raise InstallError(
                    f"state directory is not a real directory: {self.state_root}"
                )
        else:
            self._ensure_state_root()
        lock_path = _safe_below(self.state_root, _STATE_LOCK_FILE, "state lock")
        key = os.path.normcase(str(self.state_root))
        try:
            existing = os.stat(lock_path, follow_symlinks=False)
        except FileNotFoundError:
            existing = None
        except OSError as exc:
            raise InstallError(
                f"cannot inspect state lock {lock_path}: {exc}"
            ) from exc
        if existing is not None and not stat.S_ISREG(existing.st_mode):
            raise InstallError(
                f"state lock is not a regular file: {lock_path}"
            )
        nonblock = getattr(os, "O_NONBLOCK", 0)
        if read_only:
            flags = (
                os.O_RDONLY
                | getattr(os, "O_NOFOLLOW", 0)
                | nonblock
            )
        else:
            flags = (
                os.O_RDWR
                | os.O_CREAT
                | getattr(os, "O_NOFOLLOW", 0)
                | nonblock
            )
        deadline = time.monotonic() + _STATE_LOCK_TIMEOUT
        thread_lock = _state_thread_lock(key)
        remaining = deadline - time.monotonic()
        acquired = remaining > 0 and thread_lock.acquire(timeout=remaining)
        if not acquired:
            raise InstallError(f"timed out waiting for state lock: {lock_path}")
        descriptor: int | None = None
        locked = False
        try:
            open_mode = 0 if read_only else 0o600
            try:
                descriptor = os.open(lock_path, flags, open_mode)
            except OSError as exc:
                raise InstallError(f"cannot open state lock {lock_path}: {exc}") from exc
            try:
                opened = os.fstat(descriptor)
                path_stat = os.stat(lock_path, follow_symlinks=False)
            except OSError as exc:
                raise InstallError(
                    f"cannot inspect state lock {lock_path}: {exc}"
                ) from exc
            if not stat.S_ISREG(opened.st_mode) or not stat.S_ISREG(
                path_stat.st_mode
            ):
                raise InstallError(
                    f"state lock is not a regular file: {lock_path}"
                )
            if (opened.st_dev, opened.st_ino) != (
                path_stat.st_dev,
                path_stat.st_ino,
            ) or (
                existing is not None
                and (opened.st_dev, opened.st_ino)
                != (existing.st_dev, existing.st_ino)
            ):
                raise InstallError(
                    f"state lock changed while opening: {lock_path}"
                )
            if os.name != "nt":
                import fcntl

            while True:
                if os.name == "nt":
                    try:
                        acquired = _windows_try_lock(
                            descriptor, read_only=read_only
                        )
                    except OSError as exc:
                        raise InstallError(
                            f"cannot acquire state lock {lock_path}: {exc}"
                        ) from exc
                    if acquired:
                        locked = True
                        break
                    if time.monotonic() >= deadline:
                        raise InstallError(
                            f"timed out waiting for state lock: {lock_path}"
                        )
                    time.sleep(0.02)
                    continue
                try:
                    mode = fcntl.LOCK_SH if read_only else fcntl.LOCK_EX
                    fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
                    locked = True
                    break
                except OSError as exc:
                    if getattr(exc, "errno", None) not in (
                        errno.EACCES,
                        errno.EAGAIN,
                        errno.EDEADLK,
                    ):
                        raise InstallError(
                            f"cannot acquire state lock {lock_path}: {exc}"
                        ) from exc
                    if time.monotonic() >= deadline:
                        raise InstallError(
                            f"timed out waiting for state lock: {lock_path}"
                        )
                    time.sleep(0.02)
            try:
                held_stat = os.stat(lock_path, follow_symlinks=False)
            except OSError as exc:
                raise InstallError(
                    f"cannot inspect held state lock {lock_path}: {exc}"
                ) from exc
            if (
                not stat.S_ISREG(held_stat.st_mode)
                or (held_stat.st_dev, held_stat.st_ino)
                != (opened.st_dev, opened.st_ino)
            ):
                raise InstallError(
                    f"state lock changed while acquiring: {lock_path}"
                )
            yield
        finally:
            if locked and descriptor is not None:
                try:
                    if os.name == "nt":
                        _windows_unlock(descriptor)
                    else:
                        fcntl.flock(descriptor, fcntl.LOCK_UN)
                except OSError:
                    pass
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
            thread_lock.release()

    def _store_blob(self, data: bytes) -> str:
        digest = _sha256(data)
        path = self._blob_path(digest)
        if path.exists() or path.is_symlink():
            existing = _read_regular_file(
                path,
                missing_message="backup blob path is not a regular file",
                read_label=f"backup blob {digest}",
                max_bytes=len(data),
                too_large_message=(
                    f"backup blob failed integrity check: {digest}"
                ),
            )
            if _sha256(existing) != digest:
                raise InstallError(
                    f"backup blob failed integrity check: {digest}"
                )
            return digest
        _atomic_write(path, data)
        return digest

    def _load_blob(self, digest: str, size: int) -> bytes:
        path = self._blob_path(digest)
        data = _read_regular_file(
            path,
            missing_message=f"missing backup blob: {digest}",
            read_label=f"backup blob {digest}",
            max_bytes=size,
            too_large_message=f"backup blob failed integrity check: {digest}",
        )
        if len(data) != size or _sha256(data) != digest:
            raise InstallError(f"backup blob failed integrity check: {digest}")
        return data

    def _load_record(self, mod_id: str) -> InstallRecord:
        path = self._record_path(mod_id, allow_legacy_reserved=True)
        raw = _read_regular_file(
            path,
            missing_message=f"mod is not installed: {mod_id!r}",
            read_label=f"install record for {mod_id!r}",
            max_bytes=_MAX_RECORD_BYTES,
            too_large_message=f"install record for {mod_id!r} is too large",
        )
        try:
            document = json.loads(
                raw.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys
            )
        except InstallError:
            raise
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InstallError(f"invalid install record JSON: {exc}") from exc
        if not isinstance(document, dict) or set(document) != {
            "version",
            "root",
            "mod_id",
            "files",
            "created_dirs",
        }:
            raise InstallError("install record has unexpected fields")
        if (
            not _is_int(document["version"])
            or document["version"] != _RECORD_VERSION
            or document["mod_id"] != mod_id
        ):
            raise InstallError("install record version or mod id is invalid")
        root_value = document["root"]
        if not isinstance(root_value, str) or not root_value:
            raise InstallError("install record game root is invalid")
        try:
            normalized_root = strip_extended_path_prefix(Path(root_value))
        except (OSError, ValueError, TypeError) as exc:
            raise InstallError("install record game root is invalid") from exc
        if os.path.normcase(str(normalized_root)) != os.path.normcase(
            self._root_key
        ):
            raise InstallError(
                f"install record for {mod_id!r} belongs to another game root"
            )
        raw_files = document["files"]
        if not isinstance(raw_files, list) or not 1 <= len(raw_files) <= _MAX_RECORD_FILES:
            raise InstallError("install record file list is invalid")
        files: list[InstallRecordFile] = []
        seen: set[str] = set()
        for index, item in enumerate(raw_files, start=1):
            if not isinstance(item, dict) or set(item) != {
                "path",
                "sha256",
                "size",
                "existed_before",
                "original_sha256",
                "original_size",
            }:
                raise InstallError(f"install record file {index} is malformed")
            try:
                relative = validate_asset_path(item["path"])
            except ContractError as exc:
                raise InstallError(f"install record file {index}: {exc}") from exc
            key = _path_key(relative)
            if key in seen:
                raise InstallError(f"duplicate path in install record: {relative!r}")
            seen.add(key)
            digest = item["sha256"]
            size = item["size"]
            existed = item["existed_before"]
            original_digest = item["original_sha256"]
            original_size = item["original_size"]
            if (
                not isinstance(digest, str)
                or not _SHA256_RE.fullmatch(digest)
                or not _is_int(size)
                or size < 0
                or not isinstance(existed, bool)
            ):
                raise InstallError(f"install record file {index} is invalid")
            if existed:
                if (
                    not isinstance(original_digest, str)
                    or not _SHA256_RE.fullmatch(original_digest)
                    or not _is_int(original_size)
                    or original_size < 0
                ):
                    raise InstallError(
                        f"install record file {index} has invalid backup metadata"
                    )
            elif original_digest is not None or original_size is not None:
                raise InstallError(
                    f"install record file {index} has unexpected backup metadata"
                )
            files.append(
                InstallRecordFile(
                    path=relative,
                    sha256=digest,
                    size=size,
                    existed_before=existed,
                    original_sha256=original_digest,
                    original_size=original_size,
                )
            )
        raw_dirs = document["created_dirs"]
        if not isinstance(raw_dirs, list):
            raise InstallError("install record created_dirs is invalid")
        created_dirs: list[str] = []
        seen_dirs: set[str] = set()
        for value in raw_dirs:
            try:
                relative_dir = validate_asset_path(value)
            except ContractError as exc:
                raise InstallError(f"install record created_dirs: {exc}") from exc
            key = _path_key(relative_dir)
            if key in seen_dirs:
                raise InstallError(
                    f"duplicate directory in install record: {relative_dir!r}"
                )
            seen_dirs.add(key)
            created_dirs.append(relative_dir)
        return InstallRecord(
            root=root_value,
            mod_id=mod_id,
            files=tuple(files),
            created_dirs=tuple(created_dirs),
        )

    def _encode_record(self, record: InstallRecord) -> bytes:
        document = {
            "version": _RECORD_VERSION,
            "root": record.root,
            "mod_id": record.mod_id,
            "files": [
                {
                    "path": item.path,
                    "sha256": item.sha256,
                    "size": item.size,
                    "existed_before": item.existed_before,
                    "original_sha256": item.original_sha256,
                    "original_size": item.original_size,
                }
                for item in record.files
            ],
            "created_dirs": list(record.created_dirs),
        }
        encoded = (
            json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        ).encode("utf-8")
        if len(encoded) > _MAX_RECORD_BYTES:
            raise InstallError(f"install record for {record.mod_id!r} is too large")
        return encoded

    def _write_record(self, record: InstallRecord) -> None:
        """Atomically create an install record, never replacing an existing one."""
        if os.path.normcase(record.root) != os.path.normcase(self._root_key):
            raise InstallError("refusing to write a record for another game root")
        if not 1 <= len(record.files) <= _MAX_RECORD_FILES:
            raise InstallError("install record file list is invalid")
        seen_dirs: set[str] = set()
        for relative in record.created_dirs:
            key = _path_key(relative)
            if key in seen_dirs:
                raise InstallError(
                    f"duplicate directory in install record: {relative!r}"
                )
            seen_dirs.add(key)
        path = self._record_path(record.mod_id)
        encoded = self._encode_record(record)
        _atomic_write_new(
            path,
            encoded,
            conflict_message=f"mod is already installed: {record.mod_id!r}",
        )

    def _all_records(self) -> tuple[InstallRecord, ...]:
        directory = self.state_root / _RECORD_DIR
        if not directory.exists():
            return ()
        _check_path_links(directory, "install records directory")
        if not directory.is_dir():
            raise InstallError("install records path is not a directory")
        records: list[InstallRecord] = []
        try:
            entries = sorted(directory.iterdir(), key=lambda item: item.name)
        except OSError as exc:
            raise InstallError(f"cannot list install records: {exc}") from exc
        for entry in entries:
            _check_path_links(entry, "install record")
            if not entry.is_file() or not entry.name.endswith(".json"):
                continue
            mod_id = entry.name[: -len(".json")]
            try:
                record = self._load_record(mod_id)
            except InstallError:
                if not entry.exists() and not entry.is_symlink():
                    continue
                raise
            records.append(record)
        return tuple(records)

    def _check_install_file(
        self,
        item: StagedFile | InstallPayloadFile,
        expected_type: type[StagedFile] | type[InstallPayloadFile],
    ) -> None:
        if not isinstance(item, expected_type):
            raise InstallError("install source contains an invalid file record")
        try:
            validate_asset_path(item.path)
        except ContractError as exc:
            raise InstallError(f"install file path is unsafe: {exc}") from exc
        if (
            not isinstance(item.sha256, str)
            or not _SHA256_RE.fullmatch(item.sha256)
            or not _is_int(item.size)
            or item.size < 0
            or not isinstance(item.data, bytes)
            or len(item.data) != item.size
            or _sha256(item.data) != item.sha256
        ):
            raise InstallError(f"install file failed integrity check: {item.path!r}")

    def _install_source(
        self, staged: StagedBuild | InstallPayload
    ) -> tuple[
        str,
        bool,
        tuple[StagedFile | InstallPayloadFile, ...],
        type[StagedFile] | type[InstallPayloadFile],
    ]:
        if isinstance(staged, StagedBuild):
            mod_id = staged.mod_id
            allow_replace = True
            file_type: type[StagedFile] | type[InstallPayloadFile] = StagedFile
        elif isinstance(staged, InstallPayload):
            mod_id = staged.mod_id
            allow_replace = staged.allow_replace
            file_type = InstallPayloadFile
        else:
            raise InstallError("staged must be a StagedBuild or InstallPayload")
        if not isinstance(allow_replace, bool):
            raise InstallError("install payload allow_replace must be a boolean")
        _validate_mod_id(mod_id)
        if not isinstance(staged.files, tuple) or not staged.files:
            raise InstallError("staged build has no files")
        return mod_id, allow_replace, staged.files, file_type

    def _ensure_destination_absent_or_file(self, relative: str) -> Path:
        destination = _safe_below(self.root, relative, "destination")
        current = self.root
        for part in relative.split("/")[:-1]:
            current = current / part
            try:
                exists = current.exists()
            except OSError as exc:
                raise InstallError(
                    f"cannot inspect destination parent {relative!r}: {exc}"
                ) from exc
            if not exists:
                break
            if not current.is_dir():
                raise InstallError(
                    f"destination parent is not a directory: {current}"
                )
        if destination.exists() and not destination.is_file():
            raise InstallError(
                f"destination is not a regular file: {relative!r}"
            )
        return destination

    def _state_lock_exists(self) -> bool:
        _check_path_links(self.state_root, "state directory")
        if not self.state_root.exists():
            return False
        if not self.state_root.is_dir():
            raise InstallError(
                f"state directory is not a real directory: {self.state_root}"
            )
        lock_path = self.state_root / _STATE_LOCK_FILE
        try:
            return bool(
                lock_path.exists()
                or lock_path.is_symlink()
                or lock_path.is_junction()
            )
        except OSError as exc:
            raise InstallError(f"cannot inspect state lock: {exc}") from exc

    def _read_operation(self, operation: Callable[[], _T]) -> _T:
        """Run a read-only check, retrying under the lock if one appears."""
        while True:
            if self._state_lock_exists():
                with self._state_lock(read_only=True):
                    return operation()
            try:
                result = operation()
            except Exception:
                if not self._state_lock_exists():
                    raise
                continue
            if not self._state_lock_exists():
                return result

    def plan_install(self, staged: StagedBuild | InstallPayload) -> InstallPlan:
        """Validate preconditions and describe an install without writing."""
        return self._read_operation(
            lambda: self._plan_install_unlocked(staged)
        )

    def _list_destination_entries(
        self,
        parent: Path,
        listings: dict[Path, dict[str, list[str]]],
    ) -> dict[str, list[str]]:
        entries = listings.get(parent)
        if entries is not None:
            return entries
        _check_path_links(parent, "destination parent")
        entries = {}
        try:
            for entry in parent.iterdir():
                entries.setdefault(entry.name.casefold(), []).append(entry.name)
        except OSError as exc:
            raise InstallError(
                f"cannot inspect destination parent {parent}: {exc}"
            ) from exc
        listings[parent] = entries
        return entries

    def _check_case_collision(
        self,
        display: str,
        listings: dict[Path, dict[str, list[str]]],
        *,
        label: str,
    ) -> None:
        parts = display.split("/")
        parent = self.root.joinpath(*parts[:-1])
        if not parent.is_dir():
            return
        name = parts[-1]
        entries = self._list_destination_entries(parent, listings)
        for existing in entries.get(name.casefold(), ()):
            if existing != name:
                existing_display = "/".join([*parts[:-1], existing])
                raise InstallError(
                    f"install {label} {display!r} case-collides with "
                    f"existing path {existing_display!r}"
                )

    def _check_directory_case_collisions(
        self,
        new_dir_prefixes: dict[str, str],
        listings: dict[Path, dict[str, list[str]]],
    ) -> None:
        for display in new_dir_prefixes.values():
            self._check_case_collision(display, listings, label="directory")

    def _canonical_path_key(self, relative: str) -> str:
        path = self.root.joinpath(*relative.split("/"))
        try:
            resolved = strip_extended_path_prefix(path.resolve(strict=False))
            root = strip_extended_path_prefix(self.root.resolve(strict=False))
            canonical = resolved.relative_to(root)
        except (OSError, RuntimeError, ValueError):
            return _path_key(relative)
        return canonical.as_posix().casefold()

    def _plan_install_unlocked(
        self, staged: StagedBuild | InstallPayload
    ) -> InstallPlan:
        mod_id, allow_replace, files, expected_type = self._install_source(staged)
        if len(files) > _MAX_RECORD_FILES:
            raise InstallError(
                f"install has too many files: {len(files)} > {_MAX_RECORD_FILES}"
            )
        if self._record_path(mod_id).exists():
            raise InstallError(f"mod is already installed: {mod_id!r}")
        existing = self._all_records()
        managed_dirs = {
            _path_key(directory)
            for record in existing
            for directory in record.created_dirs
        }
        owned: dict[str, tuple[str, str]] = {}
        for record in existing:
            if record.mod_id == mod_id:
                raise InstallError(f"mod is already installed: {mod_id!r}")
            for owned_item in record.files:
                owned[self._canonical_path_key(owned_item.path)] = (
                    owned_item.path,
                    record.mod_id,
                )
        owned_prefixes: dict[str, tuple[str, str]] = {}
        owned_dir_prefixes: dict[str, tuple[str, str]] = {}
        for owner_key, (installed_path, owner) in owned.items():
            parts = owner_key.split("/")
            display_parts = installed_path.split("/")
            for index in range(1, len(parts)):
                prefix = "/".join(parts[:index])
                owned_prefixes.setdefault(prefix, (installed_path, owner))
                owned_dir_prefixes.setdefault(
                    prefix,
                    ("/".join(display_parts[:index]), owner),
                )
        new_keys: dict[str, str] = {}
        new_prefixes: dict[str, str] = {}
        new_dir_prefixes: dict[str, str] = {}
        for file_item in files:
            self._check_install_file(file_item, expected_type)
            key = self._canonical_path_key(file_item.path)
            if key in new_keys:
                raise InstallError(
                    f"duplicate staged output path: {file_item.path!r}"
                )
            new_keys[key] = file_item.path
            parts = key.split("/")
            display_parts = file_item.path.split("/")
            for index in range(1, len(parts)):
                prefix = "/".join(parts[:index])
                new_prefixes.setdefault(prefix, file_item.path)
                display = "/".join(display_parts[:index])
                previous_display = new_dir_prefixes.get(prefix)
                if previous_display is not None and previous_display != display:
                    raise InstallError(
                        f"install directories collide after case folding: "
                        f"{display!r} conflicts with {previous_display!r}"
                    )
                new_dir_prefixes[prefix] = display
        for key, path in new_keys.items():
            if key in new_prefixes:
                raise InstallError(
                    f"install path {path!r} collides with a directory path "
                    f"used by {new_prefixes[key]!r}"
                )
        planned: list[InstallPlannedFile] = []
        record_files: list[InstallRecordFile] = []
        seen_paths: set[str] = set()
        listings: dict[Path, dict[str, list[str]]] = {}
        for planned_item in sorted(files, key=lambda value: value.path):
            path = planned_item.path
            key = self._canonical_path_key(path)
            if key in seen_paths:
                raise InstallError(f"duplicate staged output path: {path!r}")
            seen_paths.add(key)
            if key in owned:
                installed_path, owner = owned[key]
                raise InstallError(
                    f"path {path!r} is already managed by installed mod "
                    f"{owner!r} (as {installed_path!r})"
                )
            if key in owned_prefixes:
                installed_path, owner = owned_prefixes[key]
                raise InstallError(
                    f"path {path!r} collides with installed file "
                    f"{installed_path!r} managed by mod {owner!r}"
                )
            parts = key.split("/")
            display_parts = path.split("/")
            for index in range(1, len(parts)):
                prefix = "/".join(parts[:index])
                if prefix in owned:
                    installed_path, owner = owned[prefix]
                    raise InstallError(
                        f"path {path!r} is beneath installed file "
                        f"{installed_path!r} managed by mod {owner!r}"
                    )
            path_dir_prefixes: dict[str, str] = {}
            for index in range(1, len(parts)):
                prefix = "/".join(parts[:index])
                display = "/".join(display_parts[:index])
                path_dir_prefixes[prefix] = display
                owned_dir = owned_dir_prefixes.get(prefix)
                if owned_dir is not None and owned_dir[0] != display:
                    raise InstallError(
                        f"install directory {display!r} conflicts with "
                        f"installed directory {owned_dir[0]!r} managed by "
                        f"mod {owned_dir[1]!r}"
                    )
            self._check_directory_case_collisions(path_dir_prefixes, listings)
            self._check_case_collision(path, listings, label="path")
            if key != _path_key(path):
                raise InstallError(
                    f"install path must use its canonical name: {path!r}"
                )
            destination = self._ensure_destination_absent_or_file(path)
            if destination.exists():
                if not allow_replace:
                    raise InstallError(
                        f"install payload must not replace an existing file: "
                        f"{path!r}"
                    )
                try:
                    current_sha, current_size = _sha256_file(destination)
                except OSError as exc:
                    raise InstallError(
                        f"cannot read existing destination {path!r}: {exc}"
                    ) from exc
                try:
                    current_stat_size = destination.stat().st_size
                except OSError as exc:
                    raise InstallError(
                        f"cannot inspect existing destination {path!r}: {exc}"
                    ) from exc
                if current_size != current_stat_size:
                    raise InstallError(
                        f"destination changed while reading: {path!r}"
                    )
                planned.append(
                    InstallPlannedFile(
                        path=path,
                        action="replace",
                        current_sha256=current_sha,
                        new_sha256=planned_item.sha256,
                        size=planned_item.size,
                    )
                )
                record_files.append(
                    InstallRecordFile(
                        path=path,
                        sha256=planned_item.sha256,
                        size=planned_item.size,
                        existed_before=True,
                        original_sha256=current_sha,
                        original_size=current_size,
                    )
                )
            else:
                planned.append(
                    InstallPlannedFile(
                        path=path,
                        action="create",
                        current_sha256=None,
                        new_sha256=planned_item.sha256,
                        size=planned_item.size,
                    )
                )
                record_files.append(
                    InstallRecordFile(
                        path=path,
                        sha256=planned_item.sha256,
                        size=planned_item.size,
                        existed_before=False,
                        original_sha256=None,
                        original_size=None,
                    )
                )
        self._encode_record(
            InstallRecord(
                root=self._root_key,
                mod_id=mod_id,
                files=tuple(record_files),
                created_dirs=self._planned_created_dirs(
                    planned, managed_dirs
                ),
            )
        )
        return InstallPlan(
            mod_id=mod_id,
            root=self.root,
            files=tuple(planned),
        )

    def _planned_created_dirs(
        self,
        planned: list[InstallPlannedFile],
        managed_dirs: set[str],
    ) -> tuple[str, ...]:
        """Predict created_dirs for plan-time record sizing.

        The prediction matches steady-state apply, but concurrent external
        directory changes can alter the actual list. Apply re-encodes the
        authoritative record before publishing and rolls back on failure.
        """
        created: list[str] = []
        seen: set[str] = set()
        newly_created: set[str] = set()
        for item in planned:
            parts = item.path.split("/")[:-1]
            for index in range(1, len(parts) + 1):
                relative_parts = parts[:index]
                relative = "/".join(relative_parts)
                key = relative.casefold()
                current = self.root.joinpath(*relative_parts)
                if current.is_dir() or key in newly_created:
                    if key in managed_dirs and key not in seen:
                        created.append(relative)
                        seen.add(key)
                    continue
                created.append(relative)
                seen.add(key)
                newly_created.add(key)
        return tuple(created)

    def _mkdirs_below(
        self,
        parent: Path,
        created: list[str],
        managed_dirs: set[str] | frozenset[str] = frozenset(),
    ) -> None:
        relative_parts = parent.relative_to(self.root).parts
        current = self.root
        seen = {created_item.casefold() for created_item in created}
        for part in relative_parts:
            current = current / part
            relative = str(current.relative_to(self.root)).replace(os.sep, "/")
            key = relative.casefold()
            _check_path_links(current, "destination directory")
            if current.exists():
                if not current.is_dir():
                    raise InstallError(
                        f"destination parent is not a directory: {current}"
                    )
                if key in managed_dirs and key not in seen:
                    created.append(relative)
                    seen.add(key)
                continue
            if key in seen:
                raise InstallError(
                    f"case-colliding destination directories: {relative!r}"
                )
            try:
                current.mkdir()
            except FileExistsError:
                _check_path_links(current, "destination directory")
                if not current.is_dir():
                    raise InstallError(
                        f"destination parent is not a directory: {current}"
                    )
                if key in managed_dirs and key not in seen:
                    created.append(relative)
                    seen.add(key)
                continue
            except OSError as exc:
                raise InstallError(f"cannot create directory {current}: {exc}") from exc
            created.append(relative)
            seen.add(key)

    def _rollback_applied(
        self, applied: list[tuple[InstallPlannedFile, bytes | None]]
    ) -> bool:
        all_restored = True
        for planned, original in reversed(applied):
            try:
                destination = _safe_below(self.root, planned.path, "destination")
                if original is None:
                    destination.unlink(missing_ok=True)
                else:
                    _atomic_write(destination, original)
            except (OSError, InstallError):
                all_restored = False
        return all_restored

    def _remove_created_dirs(self, created_dirs: tuple[str, ...]) -> None:
        for relative in sorted(
            created_dirs, key=lambda value: len(value.split("/")), reverse=True
        ):
            try:
                directory = _safe_below(self.root, relative, "created directory")
                if directory.is_dir():
                    directory.rmdir()
            except (OSError, InstallError):
                pass

    def apply_install(self, staged: StagedBuild | InstallPayload) -> InstallRecord:
        """Apply a planned install transactionally and write an install record."""
        self._install_source(staged)
        lock_path = _safe_below(self.state_root, _STATE_LOCK_FILE, "state lock")
        if not lock_path.exists() and not lock_path.is_symlink():
            self.plan_install(staged)
        with self._state_lock():
            return self._apply_install_locked(staged)

    def _apply_install_locked(
        self, staged: StagedBuild | InstallPayload
    ) -> InstallRecord:
        _mod_id, _allow_replace, files, expected_type = self._install_source(
            staged
        )
        plan = self._plan_install_unlocked(staged)
        staged_by_path = {item.path: item for item in files}
        managed_dirs = {
            _path_key(directory)
            for record in self._all_records()
            for directory in record.created_dirs
        }
        originals: dict[str, bytes] = {}
        stored_blobs: set[str] = set()
        applied: list[tuple[InstallPlannedFile, bytes | None]] = []
        created_dirs: list[str] = []
        try:
            for planned in plan.files:
                if planned.action == "replace":
                    destination = _safe_below(
                        self.root, planned.path, "destination"
                    )
                    try:
                        data = destination.read_bytes()
                    except OSError as exc:
                        raise InstallError(
                            f"cannot back up existing destination "
                            f"{planned.path!r}: {exc}"
                        ) from exc
                    if _sha256(data) != planned.current_sha256:
                        raise InstallError(
                            f"destination changed before install: "
                            f"{planned.path!r}"
                        )
                    digest = self._store_blob(data)
                    stored_blobs.add(digest)
                    if digest != planned.current_sha256:
                        raise InstallError("backup digest mismatch")
                    originals[planned.path] = data

            for planned in plan.files:
                item = staged_by_path[planned.path]
                self._check_install_file(item, expected_type)
                destination = _safe_below(self.root, planned.path, "destination")
                if planned.action == "replace":
                    if not destination.is_file():
                        raise InstallError(
                            f"destination disappeared before install: {planned.path!r}"
                        )
                    current_digest, _ = _sha256_file(destination)
                    if current_digest != planned.current_sha256:
                        raise InstallError(
                            f"destination changed during install: {planned.path!r}"
                        )
                elif destination.exists() or destination.is_symlink():
                    raise InstallError(
                        f"destination appeared during install: {planned.path!r}"
                    )
                self._mkdirs_below(destination.parent, created_dirs, managed_dirs)
                if planned.action == "replace":
                    _atomic_write(destination, item.data)
                else:
                    _atomic_write_new(destination, item.data)
                applied.append((planned, originals.get(planned.path)))
            record = InstallRecord(
                root=self._root_key,
                mod_id=plan.mod_id,
                files=tuple(
                    InstallRecordFile(
                        path=planned.path,
                        sha256=planned.new_sha256,
                        size=planned.size,
                        existed_before=planned.action == "replace",
                        original_sha256=planned.current_sha256,
                        original_size=(
                            len(originals[planned.path])
                            if planned.path in originals
                            else None
                        ),
                    )
                    for planned in plan.files
                ),
                created_dirs=tuple(created_dirs),
            )
            self._write_record(record)
        except BaseException as exc:
            rollback_ok = self._rollback_applied(applied)
            self._remove_created_dirs(tuple(created_dirs))
            if rollback_ok:
                self._prune_blob_digests(stored_blobs)
            if isinstance(exc, InstallError):
                raise
            if isinstance(exc, OSError):
                raise InstallError(f"install failed: {exc}") from exc
            raise
        return record

    def verify_install(self, mod_id: str) -> InstallRecord:
        """Verify installed files and backup blobs match the install record."""
        return self._read_operation(lambda: self._verify_install_locked(mod_id))

    def list_installs(self) -> tuple[InstallRecord, ...]:
        """Return validated install records for this game root, sorted by id."""
        records = self._read_operation(self._all_records)
        return tuple(sorted(records, key=lambda record: record.mod_id))


    def plan_update(
        self, mod_id: str, staged: StagedBuild | InstallPayload
    ) -> UpdatePlan:
        """Validate preconditions and describe updating an installed mod."""
        return self._read_operation(
            lambda: self._plan_update_details(mod_id, staged)[0]
        )

    def apply_update(
        self, mod_id: str, staged: StagedBuild | InstallPayload
    ) -> InstallRecord:
        """Replace an installed mod in place while preserving original backups."""
        self._install_source(staged)
        lock_path = _safe_below(self.state_root, _STATE_LOCK_FILE, "state lock")
        if not lock_path.exists() and not lock_path.is_symlink():
            self.plan_update(mod_id, staged)
        with self._state_lock():
            return self._apply_update_locked(mod_id, staged)

    def _plan_update_details(
        self, mod_id: str, staged: StagedBuild | InstallPayload
    ) -> tuple[
        UpdatePlan,
        InstallRecord,
        dict[str, StagedFile | InstallPayloadFile],
        str,
        tuple[InstallRecordFile, ...],
    ]:
        payload_id, allow_replace, files, expected_type = self._install_source(
            staged
        )
        if payload_id != mod_id:
            raise InstallError(
                f"update bundle is for mod {payload_id!r}, not installed mod "
                f"{mod_id!r}"
            )
        old_record = self._verify_install_locked(mod_id)
        if len(files) > _MAX_RECORD_FILES:
            raise InstallError(
                f"update has too many files: {len(files)} > {_MAX_RECORD_FILES}"
            )
        old_by_key = {
            self._canonical_path_key(item.path): item
            for item in old_record.files
        }
        other_records = [
            record
            for record in self._all_records()
            if record.mod_id != mod_id
        ]
        managed_dirs = {
            _path_key(directory)
            for record in other_records
            for directory in record.created_dirs
        }
        owned: dict[str, tuple[str, str]] = {}
        for record in other_records:
            for owned_item in record.files:
                owned[self._canonical_path_key(owned_item.path)] = (
                    owned_item.path,
                    record.mod_id,
                )
        owned_prefixes: dict[str, tuple[str, str]] = {}
        owned_dir_prefixes: dict[str, tuple[str, str]] = {}
        for owner_key, (installed_path, owner) in owned.items():
            parts = owner_key.split("/")
            display_parts = installed_path.split("/")
            for index in range(1, len(parts)):
                prefix = "/".join(parts[:index])
                owned_prefixes.setdefault(prefix, (installed_path, owner))
                owned_dir_prefixes.setdefault(
                    prefix, ("/".join(display_parts[:index]), owner)
                )
        new_keys: dict[str, str] = {}
        new_prefixes: dict[str, str] = {}
        new_dir_prefixes: dict[str, str] = {}
        for file_item in files:
            self._check_install_file(file_item, expected_type)
            key = self._canonical_path_key(file_item.path)
            if key in new_keys:
                raise InstallError(
                    f"duplicate staged output path: {file_item.path!r}"
                )
            new_keys[key] = file_item.path
            parts = key.split("/")
            display_parts = file_item.path.split("/")
            for index in range(1, len(parts)):
                prefix = "/".join(parts[:index])
                new_prefixes.setdefault(prefix, file_item.path)
                display = "/".join(display_parts[:index])
                previous_display = new_dir_prefixes.get(prefix)
                if previous_display is not None and previous_display != display:
                    raise InstallError(
                        "update directories collide after case folding: "
                        f"{display!r} conflicts with {previous_display!r}"
                    )
                new_dir_prefixes[prefix] = display
        for key, path in new_keys.items():
            if key in new_prefixes:
                raise InstallError(
                    f"update path {path!r} collides with a directory path "
                    f"used by {new_prefixes[key]!r}"
                )
        planned: list[UpdatePlannedFile] = []
        record_files: list[InstallRecordFile] = []
        install_planned: list[InstallPlannedFile] = []
        seen_paths: set[str] = set()
        listings: dict[Path, dict[str, list[str]]] = {}
        for planned_item in sorted(files, key=lambda value: value.path):
            path = planned_item.path
            key = self._canonical_path_key(path)
            if key in seen_paths:
                raise InstallError(f"duplicate staged output path: {path!r}")
            seen_paths.add(key)
            if key in owned:
                installed_path, owner = owned[key]
                raise InstallError(
                    f"path {path!r} is already managed by installed mod "
                    f"{owner!r} (as {installed_path!r})"
                )
            if key in owned_prefixes:
                installed_path, owner = owned_prefixes[key]
                raise InstallError(
                    f"path {path!r} collides with installed file "
                    f"{installed_path!r} managed by mod {owner!r}"
                )
            parts = key.split("/")
            display_parts = path.split("/")
            for index in range(1, len(parts)):
                prefix = "/".join(parts[:index])
                if prefix in owned:
                    installed_path, owner = owned[prefix]
                    raise InstallError(
                        f"path {path!r} is beneath installed file "
                        f"{installed_path!r} managed by mod {owner!r}"
                    )
            path_dir_prefixes: dict[str, str] = {}
            for index in range(1, len(parts)):
                prefix = "/".join(parts[:index])
                display = "/".join(display_parts[:index])
                path_dir_prefixes[prefix] = display
                owned_dir = owned_dir_prefixes.get(prefix)
                if owned_dir is not None and owned_dir[0] != display:
                    raise InstallError(
                        f"update directory {display!r} conflicts with "
                        f"installed directory {owned_dir[0]!r} managed by "
                        f"mod {owned_dir[1]!r}"
                    )
            self._check_directory_case_collisions(path_dir_prefixes, listings)
            self._check_case_collision(path, listings, label="path")
            if key != _path_key(path):
                raise InstallError(
                    f"update path must use its canonical name: {path!r}"
                )
            destination = self._ensure_destination_absent_or_file(path)
            old_item = old_by_key.get(key)
            if old_item is not None:
                if old_item.path != path:
                    raise InstallError(
                        "update cannot rename installed path: "
                        f"{old_item.path!r} -> {path!r}"
                    )
                if destination.is_symlink() or not destination.is_file():
                    raise InstallError(
                        f"installed file is missing or not regular: {path!r}"
                    )
                try:
                    current_sha, current_size = _sha256_file(destination)
                except OSError as exc:
                    raise InstallError(
                        f"cannot read installed file {path!r}: {exc}"
                    ) from exc
                if (
                    current_sha != old_item.sha256
                    or current_size != old_item.size
                ):
                    raise InstallError(
                        f"installed file was modified since install: {path!r}"
                    )
                action = "replace"
                current_sha = old_item.sha256
                record_file = InstallRecordFile(
                    path=path,
                    sha256=planned_item.sha256,
                    size=planned_item.size,
                    existed_before=old_item.existed_before,
                    original_sha256=old_item.original_sha256,
                    original_size=old_item.original_size,
                )
            elif destination.exists():
                if not allow_replace:
                    raise InstallError(
                        "update payload must not replace an existing file: "
                        f"{path!r}"
                    )
                try:
                    current_sha, current_size = _sha256_file(destination)
                except OSError as exc:
                    raise InstallError(
                        f"cannot read existing destination {path!r}: {exc}"
                    ) from exc
                try:
                    current_stat_size = destination.stat().st_size
                except OSError as exc:
                    raise InstallError(
                        f"cannot inspect existing destination {path!r}: {exc}"
                    ) from exc
                if current_size != current_stat_size:
                    raise InstallError(
                        f"destination changed while reading: {path!r}"
                    )
                action = "replace"
                record_file = InstallRecordFile(
                    path=path,
                    sha256=planned_item.sha256,
                    size=planned_item.size,
                    existed_before=True,
                    original_sha256=current_sha,
                    original_size=current_size,
                )
            else:
                action = "create"
                current_sha = None
                record_file = InstallRecordFile(
                    path=path,
                    sha256=planned_item.sha256,
                    size=planned_item.size,
                    existed_before=False,
                    original_sha256=None,
                    original_size=None,
                )
            planned.append(
                UpdatePlannedFile(
                    path=path,
                    action=action,
                    current_sha256=current_sha,
                    new_sha256=planned_item.sha256,
                    size=planned_item.size,
                )
            )
            record_files.append(record_file)
            install_planned.append(
                InstallPlannedFile(
                    path=path,
                    action=action,
                    current_sha256=current_sha,
                    new_sha256=planned_item.sha256,
                    size=planned_item.size,
                )
            )
        payload_keys = {
            self._canonical_path_key(item.path) for item in files
        }
        for old_item in sorted(old_record.files, key=lambda value: value.path):
            key = self._canonical_path_key(old_item.path)
            if key in payload_keys:
                continue
            if old_item.existed_before:
                if (
                    old_item.original_sha256 is None
                    or old_item.original_size is None
                ):
                    raise InstallError("install record is missing backup metadata")
                self._load_blob(
                    old_item.original_sha256, old_item.original_size
                )
                planned.append(
                    UpdatePlannedFile(
                        path=old_item.path,
                        action="restore",
                        current_sha256=old_item.sha256,
                        new_sha256=old_item.original_sha256,
                        size=old_item.original_size,
                    )
                )
            else:
                planned.append(
                    UpdatePlannedFile(
                        path=old_item.path,
                        action="remove",
                        current_sha256=old_item.sha256,
                        new_sha256=None,
                        size=None,
                    )
                )
        changes = [
            item
            for item in planned
            if not (
                item.action == "replace"
                and item.current_sha256 == item.new_sha256
            )
        ]
        if not changes:
            raise InstallError(f"mod {mod_id!r} is already up to date")
        changes.sort(key=lambda item: item.path)
        record_files.sort(key=lambda item: item.path)
        old_created_keys = {
            _path_key(directory) for directory in old_record.created_dirs
        }
        predicted_record = InstallRecord(
            root=self._root_key,
            mod_id=mod_id,
            files=tuple(record_files),
            created_dirs=self._planned_created_dirs(
                install_planned, managed_dirs | old_created_keys
            ),
        )
        self._encode_record(predicted_record)
        payload_by_path = {item.path: item for item in files}
        return (
            UpdatePlan(
                mod_id=mod_id, root=self.root, files=tuple(changes)
            ),
            old_record,
            payload_by_path,
            expected_type,
            tuple(record_files),
        )

    def _apply_update_locked(
        self, mod_id: str, staged: StagedBuild | InstallPayload
    ) -> InstallRecord:
        (
            plan,
            old_record,
            payload_by_path,
            expected_type,
            record_files,
        ) = self._plan_update_details(mod_id, staged)
        old_by_path = {item.path: item for item in old_record.files}
        current_bytes: dict[str, bytes] = {}
        for item in old_record.files:
            destination = _safe_below(self.root, item.path, "installed file")
            if destination.is_symlink() or not destination.is_file():
                raise InstallError(
                    f"installed file is missing or not regular: {item.path!r}"
                )
            try:
                data = destination.read_bytes()
            except OSError as exc:
                raise InstallError(
                    f"cannot read installed file {item.path!r}: {exc}"
                ) from exc
            if len(data) != item.size or _sha256(data) != item.sha256:
                raise InstallError(
                    f"installed file was modified since install: {item.path!r}"
                )
            current_bytes[item.path] = data
        old_backup_bytes: dict[str, bytes] = {}
        for item in old_record.files:
            if item.existed_before:
                if (
                    item.original_sha256 is None
                    or item.original_size is None
                ):
                    raise InstallError("install record is missing backup metadata")
                old_backup_bytes[item.path] = self._load_blob(
                    item.original_sha256, item.original_size
                )
        record_path = self._record_path(mod_id, allow_legacy_reserved=True)
        applied: list[tuple[str, bytes | None]] = []
        created_dirs: list[str] = [
            directory
            for directory in old_record.created_dirs
            if any(
                item.path.startswith(directory + "/")
                for item in record_files
            )
        ]
        managed_dirs = {
            _path_key(directory)
            for record in self._all_records()
            if record.mod_id != mod_id
            for directory in record.created_dirs
        } | {_path_key(directory) for directory in old_record.created_dirs}
        stored_blobs: set[str] = set()
        try:
            old_record_raw = record_path.read_bytes()
            stock_backups: dict[str, bytes] = {}
            for entry in plan.files:
                if entry.action != "replace" or entry.path in old_by_path:
                    continue
                destination = _safe_below(self.root, entry.path, "destination")
                if destination.is_symlink() or not destination.is_file():
                    raise InstallError(
                        f"existing destination is not a regular file: "
                        f"{entry.path!r}"
                    )
                try:
                    data = destination.read_bytes()
                except OSError as exc:
                    raise InstallError(
                        f"cannot back up existing destination "
                        f"{entry.path!r}: {exc}"
                    ) from exc
                if _sha256(data) != entry.current_sha256:
                    raise InstallError(
                        f"destination changed before update: {entry.path!r}"
                    )
                digest = self._store_blob(data)
                stored_blobs.add(digest)
                if digest != entry.current_sha256:
                    raise InstallError("backup digest mismatch")
                stock_backups[entry.path] = data
            for entry in plan.files:
                if entry.action not in ("restore", "remove"):
                    continue
                destination = _safe_below(self.root, entry.path, "destination")
                if destination.is_symlink() or not destination.is_file():
                    raise InstallError(
                        f"installed file is missing or not regular: "
                        f"{entry.path!r}"
                    )
                if entry.action == "restore":
                    _atomic_write(destination, old_backup_bytes[entry.path])
                else:
                    destination.unlink()
                applied.append((entry.path, current_bytes[entry.path]))
            for entry in plan.files:
                if entry.action not in ("create", "replace"):
                    continue
                item = payload_by_path[entry.path]
                self._check_install_file(item, expected_type)
                destination = _safe_below(self.root, entry.path, "destination")
                if entry.action == "replace":
                    if destination.is_symlink() or not destination.is_file():
                        raise InstallError(
                            f"destination disappeared before update: "
                            f"{entry.path!r}"
                        )
                    try:
                        digest, _size = _sha256_file(destination)
                    except OSError as exc:
                        raise InstallError(
                            f"cannot read destination before update: "
                            f"{entry.path!r}: {exc}"
                        ) from exc
                    if digest != entry.current_sha256:
                        raise InstallError(
                            f"destination changed during update: {entry.path!r}"
                        )
                    self._mkdirs_below(
                        destination.parent, created_dirs, managed_dirs
                    )
                    _atomic_write(destination, item.data)
                    previous = current_bytes.get(
                        entry.path, stock_backups.get(entry.path)
                    )
                    applied.append((entry.path, previous))
                else:
                    if destination.exists() or destination.is_symlink():
                        raise InstallError(
                            f"destination appeared during update: "
                            f"{entry.path!r}"
                        )
                    self._mkdirs_below(
                        destination.parent, created_dirs, managed_dirs
                    )
                    _atomic_write_new(destination, item.data)
                    applied.append((entry.path, None))
            new_record = InstallRecord(
                root=self._root_key,
                mod_id=mod_id,
                files=record_files,
                created_dirs=tuple(created_dirs),
            )
            _atomic_write(record_path, self._encode_record(new_record))
        except BaseException as exc:
            rollback_ok = True
            for path, previous in reversed(applied):
                try:
                    destination = _safe_below(self.root, path, "destination")
                    if previous is None:
                        destination.unlink(missing_ok=True)
                    else:
                        _atomic_write(destination, previous)
                except (OSError, InstallError):
                    rollback_ok = False
            self._remove_created_dirs(tuple(created_dirs))
            if rollback_ok:
                self._prune_blob_digests(stored_blobs)
            try:
                if record_path.read_bytes() != old_record_raw:
                    _atomic_write(record_path, old_record_raw)
            except (OSError, InstallError, UnboundLocalError):
                pass
            if isinstance(exc, InstallError):
                raise
            if isinstance(exc, OSError):
                raise InstallError(f"update failed: {exc}") from exc
            raise
        new_dir_keys = {_path_key(directory) for directory in created_dirs}
        stale_dirs = tuple(
            directory
            for directory in old_record.created_dirs
            if _path_key(directory) not in new_dir_keys
        )
        self._remove_created_dirs(stale_dirs)
        self._prune_blob_digests(
            {
                item.original_sha256
                for item in old_record.files
                if item.original_sha256 is not None
            }
        )
        return new_record

    def _verify_install_locked(self, mod_id: str) -> InstallRecord:
        record = self._load_record(mod_id)
        for item in record.files:
            destination = _safe_below(self.root, item.path, "installed file")
            if destination.is_symlink() or not destination.is_file():
                raise InstallError(f"installed file is missing or linked: {item.path!r}")
            try:
                digest, size = _sha256_file(destination)
            except OSError as exc:
                raise InstallError(f"cannot read installed file {item.path!r}: {exc}") from exc
            if size != item.size or digest != item.sha256:
                raise InstallError(f"installed file hash mismatch: {item.path!r}")
            if item.existed_before:
                if item.original_sha256 is None or item.original_size is None:
                    raise InstallError("install record is missing backup metadata")
                self._load_blob(item.original_sha256, item.original_size)
        return record

    def plan_uninstall(self, mod_id: str) -> UninstallPlan:
        """Validate and describe restoring an installed mod without writing."""
        return self._read_operation(
            lambda: self._plan_uninstall_unlocked(mod_id)
        )

    def _plan_uninstall_unlocked(self, mod_id: str) -> UninstallPlan:
        record = self._load_record(mod_id)
        planned: list[UninstallPlannedFile] = []
        for item in record.files:
            destination = self._safe_installed_file(item)
            if destination is None:
                raise InstallError(
                    f"installed file is missing or not regular: {item.path!r}"
                )
            try:
                digest, size = _sha256_file(destination)
            except OSError as exc:
                raise InstallError(
                    f"cannot read installed file {item.path!r}: {exc}"
                ) from exc
            if digest != item.sha256 or size != item.size:
                raise InstallError(
                    f"installed file was modified since install: {item.path!r}"
                )
            if item.existed_before:
                if item.original_sha256 is None or item.original_size is None:
                    raise InstallError("install record is missing backup metadata")
                self._load_blob(item.original_sha256, item.original_size)
                planned.append(
                    UninstallPlannedFile(
                        path=item.path,
                        action="restore",
                        installed_sha256=item.sha256,
                        original_sha256=item.original_sha256,
                    )
                )
            else:
                planned.append(
                    UninstallPlannedFile(
                        path=item.path,
                        action="remove",
                        installed_sha256=item.sha256,
                        original_sha256=None,
                    )
                )
        return UninstallPlan(
            mod_id=mod_id,
            root=self.root,
            files=tuple(planned),
        )

    def _safe_installed_file(self, item: InstallRecordFile) -> Path | None:
        destination = _safe_below(self.root, item.path, "installed file")
        if destination.is_symlink() or not destination.is_file():
            return None
        return destination

    def apply_uninstall(self, mod_id: str) -> InstallRecord:
        """Restore original files and remove the install record."""
        self.plan_uninstall(mod_id)
        with self._state_lock():
            return self._apply_uninstall_locked(mod_id)

    def _recheck_installed_file(
        self,
        planned: UninstallPlannedFile,
        record_item: InstallRecordFile,
    ) -> Path:
        destination = _safe_below(self.root, planned.path, "installed file")
        if destination.is_symlink() or not destination.is_file():
            raise InstallError(
                f"installed file is missing or not regular: {planned.path!r}"
            )
        try:
            digest, size = _sha256_file(destination)
        except OSError as exc:
            raise InstallError(
                f"cannot read installed file {planned.path!r}: {exc}"
            ) from exc
        if digest != planned.installed_sha256 or size != record_item.size:
            raise InstallError(
                f"installed file was modified since install: {planned.path!r}"
            )
        return destination

    def _apply_uninstall_locked(self, mod_id: str) -> InstallRecord:
        plan = self._plan_uninstall_unlocked(mod_id)
        record = self._load_record(mod_id)
        record_by_path = {item.path: item for item in record.files}
        before: dict[str, bytes] = {}
        for planned in plan.files:
            destination = _safe_below(self.root, planned.path, "installed file")
            if destination.is_symlink() or not destination.is_file():
                raise InstallError(
                    f"installed file is missing or not regular: {planned.path!r}"
                )
            try:
                data = destination.read_bytes()
            except OSError as exc:
                raise InstallError(
                    f"cannot read installed file {planned.path!r}: {exc}"
                ) from exc
            record_item = record_by_path[planned.path]
            if (
                len(data) != record_item.size
                or _sha256(data) != planned.installed_sha256
            ):
                raise InstallError(
                    f"installed file was modified since install: {planned.path!r}"
                )
            before[planned.path] = data
        restored: list[UninstallPlannedFile] = []
        try:
            for planned in plan.files:
                record_item = record_by_path[planned.path]
                if planned.action == "restore":
                    if record_item.original_sha256 is None or record_item.original_size is None:
                        raise InstallError("install record is missing backup metadata")
                    data = self._load_blob(
                        record_item.original_sha256, record_item.original_size
                    )
                    destination = self._recheck_installed_file(
                        planned, record_item
                    )
                    self._mkdirs_below(destination.parent, [])
                    _atomic_write(destination, data)
                else:
                    destination = self._recheck_installed_file(
                        planned, record_item
                    )
                    destination.unlink()
                restored.append(planned)
            self._record_path(
                mod_id, allow_legacy_reserved=True
            ).unlink()
        except BaseException as exc:
            for planned in reversed(restored):
                try:
                    destination = _safe_below(
                        self.root, planned.path, "destination"
                    )
                    _atomic_write(destination, before[planned.path])
                except (OSError, InstallError):
                    pass
            if isinstance(exc, InstallError):
                raise
            if isinstance(exc, OSError):
                raise InstallError(f"uninstall failed: {exc}") from exc
            raise
        self._remove_created_dirs(record.created_dirs)
        self._prune_orphan_blobs(record)
        return record

    def _prune_blob_digests(self, digests: set[str]) -> None:
        referenced = set(digests)
        if not referenced:
            return
        try:
            for record in self._all_records():
                referenced.difference_update(
                    item.original_sha256
                    for item in record.files
                    if item.original_sha256 is not None
                )
            for digest in referenced:
                path = self._blob_path(digest)
                if path.exists() and not path.is_symlink() and path.is_file():
                    path.unlink()
        except (OSError, InstallError):
            pass

    def _prune_orphan_blobs(self, removed: InstallRecord) -> None:
        self._prune_blob_digests({
            item.original_sha256
            for item in removed.files
            if item.original_sha256 is not None
        })


__all__ = [
    "InstallError",
    "InstallPayload",
    "InstallPayloadFile",
    "InstallPlan",
    "InstallPlannedFile",
    "InstallRecord",
    "InstallRecordFile",
    "Installer",
    "UninstallPlan",
    "UninstallPlannedFile",
    "UpdatePlan",
    "UpdatePlannedFile",
]
