"""Detect running processes whose executable or mappings use a game root."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
import errno
import os
from pathlib import Path
import re
import sys

from .contracts import strip_extended_path_prefix
from .paths import iter_inspection_files


class ProcessCheckError(ValueError):
    """Raised when the game appears to be running during an apply step."""


@dataclass(frozen=True)
class RunningProcess:
    """One running process matched below the game root."""

    pid: int
    executable: str


_WINE_PATH_RE = re.compile(r"[Zz]:[\\/](.*)\Z")


def _normalize_path(path: str | os.PathLike[str]) -> str:
    try:
        resolved = Path(path).resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        resolved = Path(path)
    return os.path.normcase(str(strip_extended_path_prefix(resolved)))


def _is_within(candidate: str, root: str) -> bool:
    try:
        return os.path.commonpath([candidate, root]) == root
    except ValueError:
        return False


def _wine_path_to_host(value: str) -> str | None:
    match = _WINE_PATH_RE.fullmatch(value)
    if match is None:
        return None
    return "/" + match.group(1).replace("\\", "/")


def _extract_cmdline_paths(data: bytes) -> tuple[str, ...]:
    paths: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        value = value.strip().strip("\"'")
        if not value:
            return
        if value.startswith("/"):
            path = value
        else:
            translated = _wine_path_to_host(value)
            if translated is None:
                return
            path = translated
        if path not in seen:
            seen.add(path)
            paths.append(path)

    for raw in data.split(b"\x00"):
        if not raw:
            continue
        text = raw.decode("utf-8", errors="replace")
        add(text)
        if "=" in text:
            add(text.split("=", 1)[1])
    return tuple(paths)


_MAX_MAPS_PATHS = 4096


def _extract_maps_paths(data: bytes) -> tuple[tuple[str, ...], bool]:
    """Return unique mapping paths plus whether extraction was truncated.

    A bounded limit protects against hostile proc files, but exceeding it
    never silently drops paths: the caller marks the scan incomplete.
    """
    paths: list[str] = []
    seen: set[str] = set()
    truncated = False
    for line in data.decode("utf-8", errors="replace").splitlines():
        parts = line.split(maxsplit=5)
        if len(parts) != 6:
            continue
        path = parts[5].strip()
        if not path.startswith("/"):
            continue
        if path.endswith(" (deleted)"):
            path = path[: -len(" (deleted)")]
        if path in seen:
            continue
        if len(paths) >= _MAX_MAPS_PATHS:
            # Never retain more than the documented maximum; still report
            # truncation so the caller marks the scan incomplete.
            truncated = True
            break
        seen.add(path)
        paths.append(path)
    return tuple(paths), truncated


def _is_wine_or_proton_process(
    exe_target: str | None, cmdline: bytes | None
) -> bool:
    names: list[str] = []
    if exe_target:
        names.append(exe_target)
    if cmdline:
        argv0 = cmdline.split(b"\x00", 1)[0]
        names.append(argv0.decode("utf-8", errors="replace"))
    for name in names:
        basename = re.split(r"[\\/]", name.strip().strip("\"'"))[-1]
        basename = basename.casefold()
        if basename.startswith("wine") or basename.startswith("proton"):
            return True
    return False


# Windows system error codes from WinError.h (0-499), verified against
# Microsoft Learn documentation for OpenProcess / QueryFullProcessImageNameW /
# CreateToolhelp32Snapshot / Process32NextW / GetExitCodeProcess:
#    5  ERROR_ACCESS_DENIED          process exists but access is denied
#    6  ERROR_INVALID_HANDLE         invalid handle; NOT proof of process exit
#   18  ERROR_NO_MORE_FILES          normal Process32Next completion
#   60  ERROR_BAD_REM_ADAP           remote adapter error; NOT proof of exit
#   65  ERROR_NETWORK_ACCESS_DENIED  network access denied; NOT proof of exit
#   87  ERROR_INVALID_PARAMETER      invalid PID (including System Idle Process 0)
#                                    or process object no longer exists
#  122  ERROR_INSUFFICIENT_BUFFER    image name buffer too small
#  127  ERROR_PROC_NOT_FOUND         specified procedure could not be found
#  259  STILL_ACTIVE                 GetExitCodeProcess result for a live process
#
# ERROR_PROC_NOT_FOUND is 127, not 60; 60 is ERROR_BAD_REM_ADAP. A PID that
# vanished between Toolhelp32 snapshot and OpenProcess yields
# ERROR_INVALID_PARAMETER (87) on Windows. ERROR_ACCESS_DENIED (5) means the
# process exists and is inaccessible. Because error codes are overloaded, an
# exit is accepted only with independently sufficient native evidence
# (see _windows_corroborate_exit); every other outcome leaves the scan
# incomplete, never proof of termination.
_WINDOWS_ERROR_ACCESS_DENIED = 5
_WINDOWS_ERROR_INVALID_HANDLE = 6
_WINDOWS_ERROR_NO_MORE_FILES = 18
_WINDOWS_ERROR_BAD_REM_ADAP = 60
_WINDOWS_ERROR_NETWORK_ACCESS_DENIED = 65
_WINDOWS_ERROR_INVALID_PARAMETER = 87
_WINDOWS_ERROR_INSUFFICIENT_BUFFER = 122
_WINDOWS_ERROR_PROC_NOT_FOUND = 127
_WINDOWS_STILL_ACTIVE = 259
_WINDOWS_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_WINDOWS_SYNCHRONIZE = 0x00100000
# Only ERROR_INVALID_PARAMETER from OpenProcess on a specific PID has
# documented "process no longer exists" semantics. ERROR_PROC_NOT_FOUND is
# a DLL-procedure code and is never accepted as process-exit proof.
_WINDOWS_POSSIBLE_EXIT_ERRORS = frozenset((_WINDOWS_ERROR_INVALID_PARAMETER,))
# Tri-state corroboration outcomes.
_WINDOWS_EXIT_CONFIRMED = "confirmed"
_WINDOWS_EXIT_UNCERTAIN = "uncertain"
_WINDOWS_EXIT_INCOMPLETE = "incomplete"
# Assertions against authoritative WinError.h numeric values.
assert (_WINDOWS_ERROR_ACCESS_DENIED, _WINDOWS_ERROR_INVALID_HANDLE,
        _WINDOWS_ERROR_NO_MORE_FILES, _WINDOWS_ERROR_BAD_REM_ADAP,
        _WINDOWS_ERROR_NETWORK_ACCESS_DENIED, _WINDOWS_ERROR_INVALID_PARAMETER,
        _WINDOWS_ERROR_INSUFFICIENT_BUFFER, _WINDOWS_ERROR_PROC_NOT_FOUND,
        _WINDOWS_STILL_ACTIVE) == (5, 6, 18, 60, 65, 87, 122, 127, 259)
# macOS errno values distinguishing natural termination from denial/failure.
_MACOS_ESRCH = 3
_MACOS_EPERM = 1
_MACOS_EACCES = 13


def _windows_entry_class(ctypes, wintypes):
    """Return one shared PROCESSENTRY32W structure for Win32 calls."""
    cached = getattr(ctypes, "_MOONANCHOR_PROCESSENTRY32W", None)
    if cached is not None:
        return cached

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    try:
        setattr(ctypes, "_MOONANCHOR_PROCESSENTRY32W", PROCESSENTRY32W)
    except (AttributeError, TypeError):
        pass
    return PROCESSENTRY32W


def _windows_process_in_snapshot(
    kernel32, snapshot_handle, target_pid: int
) -> bool | None:
    """Check a fresh Toolhelp32 snapshot for a PID.

    Returns True/False on complete enumeration, or None when the snapshot
    could not be enumerated completely (never proof of absence).
    """
    import ctypes
    from ctypes import wintypes

    PROCESSENTRY32W = _windows_entry_class(ctypes, wintypes)

    found = False
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    if not kernel32.Process32FirstW(snapshot_handle, ctypes.byref(entry)):
        return None
    while True:
        if int(entry.th32ProcessID) == target_pid:
            found = True
            break
        if not kernel32.Process32NextW(snapshot_handle, ctypes.byref(entry)):
            if ctypes.get_last_error() != _WINDOWS_ERROR_NO_MORE_FILES:
                return None
            break
    return found


def _windows_corroborate_exit(kernel32, pid: int, error: int) -> str:
    """Classify an OpenProcess failure using independently sufficient evidence.

    Natural termination is confirmed only when (a) the error is
    ERROR_INVALID_PARAMETER (87) on a specific PID, (b) a repeated OpenProcess
    yields the same error, and (c) a *complete* fresh Toolhelp32 snapshot no
    longer lists the PID. A failed or partially enumerated corroborating
    snapshot returns _WINDOWS_EXIT_INCOMPLETE so the caller marks the scan
    incomplete; inability to enumerate is never proof of exit.
    """
    import ctypes

    if pid <= 0 or error not in _WINDOWS_POSSIBLE_EXIT_ERRORS:
        return _WINDOWS_EXIT_UNCERTAIN
    retry = kernel32.OpenProcess(
        _WINDOWS_PROCESS_QUERY_LIMITED_INFORMATION, 0, pid
    )
    retry_error = ctypes.get_last_error() if not retry else 0
    if retry:
        kernel32.CloseHandle(retry)
        return _WINDOWS_EXIT_UNCERTAIN
    if retry_error not in _WINDOWS_POSSIBLE_EXIT_ERRORS:
        return _WINDOWS_EXIT_UNCERTAIN
    fresh = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if not fresh or fresh == ctypes.c_void_p(-1).value:
        return _WINDOWS_EXIT_INCOMPLETE
    try:
        present = _windows_process_in_snapshot(kernel32, fresh, pid)
    except (AttributeError, OSError, ValueError):
        return _WINDOWS_EXIT_INCOMPLETE
    finally:
        try:
            kernel32.CloseHandle(fresh)
        except (AttributeError, OSError, ValueError):
            pass
    if present is None:
        return _WINDOWS_EXIT_INCOMPLETE
    return _WINDOWS_EXIT_CONFIRMED if not present else _WINDOWS_EXIT_UNCERTAIN


def _windows_handle_confirms_exit(kernel32, handle) -> bool:
    """Use GetExitCodeProcess on an already-opened handle to confirm exit."""
    import ctypes
    from ctypes import wintypes

    code = wintypes.DWORD(0)
    try:
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
    except (AttributeError, OSError, ValueError):
        return False
    return int(code.value) != _WINDOWS_STILL_ACTIVE


def _windows_root_names(root: Path) -> set[str] | None:
    """Inventory names under the selected root for snapshot-name exclusions.

    An incomplete inventory cannot establish that an inaccessible image is
    unrelated. Never follow reparse points while collecting this evidence.
    """
    try:
        return {path.name.casefold() for path, _ in
                iter_inspection_files(root, reject_links=True)}
    except (OSError, UnicodeError, ValueError):
        return None


def _iter_windows_processes(
    game_root: Path | None = None,
) -> Iterator[tuple[int, tuple[str, ...]]]:
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    th32cs_snapprocess = 0x00000002

    PROCESSENTRY32W = _windows_entry_class(ctypes, wintypes)

    kernel32.CreateToolhelp32Snapshot.argtypes = [
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(PROCESSENTRY32W),
    ]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(PROCESSENTRY32W),
    ]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.GetExitCodeProcess.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    snapshot = kernel32.CreateToolhelp32Snapshot(th32cs_snapprocess, 0)
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        raise ProcessCheckError(
            "cannot enumerate running processes on Windows; "
            "close the game before applying changes"
        )
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            raise ProcessCheckError(
                "cannot enumerate running processes on Windows; "
                "close the game before applying changes"
            )
        inaccessible = 0
        unexpected: list[str] = []
        truncated = False
        corroboration_incomplete = False
        root_names: set[str] | None = None
        inventory_attempted = False

        def unrelated_snapshot_name() -> bool:
            nonlocal root_names, inventory_attempted
            name = entry.szExeFile
            if (game_root is None or not isinstance(name, str) or not name
                    or len(name) >= 259 or any(c in name for c in "\\/:\0")):
                return False
            # Windows documents System and CSRSS as access-denied cases.
            # Names alone are insufficient because another image can share
            # the same basename.
            if name.casefold() not in {"system", "csrss.exe"}:
                return False
            if not inventory_attempted:
                inventory_attempted = True
                root_names = _windows_root_names(game_root)
            return root_names is not None and name.casefold() not in root_names

        while True:
            pid = int(entry.th32ProcessID)
            if pid:
                handle = kernel32.OpenProcess(
                    _WINDOWS_PROCESS_QUERY_LIMITED_INFORMATION, 0, pid
                )
                if handle:
                    try:
                        size = wintypes.DWORD(32768)
                        buffer = ctypes.create_unicode_buffer(size.value)
                        if kernel32.QueryFullProcessImageNameW(
                            handle,
                            0,
                            buffer,
                            ctypes.byref(size),
                        ):
                            image = buffer.value
                            if image and os.path.isabs(image):
                                yield pid, (image,)
                            else:
                                inaccessible += 1
                        else:
                            error = ctypes.get_last_error()
                            # A query failure on a held handle is only a
                            # natural exit if GetExitCodeProcess corroborates
                            # termination; otherwise the image is uncertain.
                            if not _windows_handle_confirms_exit(kernel32, handle):
                                if error == _WINDOWS_ERROR_ACCESS_DENIED:
                                    if not unrelated_snapshot_name():
                                        inaccessible += 1
                                else:
                                    unexpected.append(
                                        f"pid {pid}: image query failed (error {error})"
                                    )
                    finally:
                        kernel32.CloseHandle(handle)
                else:
                    error = ctypes.get_last_error()
                    if error == _WINDOWS_ERROR_ACCESS_DENIED:
                        # Snapshot names can exclude an unrelated image only
                        # when a complete root inventory rules out its name.
                        if not unrelated_snapshot_name():
                            inaccessible += 1
                    else:
                        outcome = _windows_corroborate_exit(kernel32, pid, error)
                        if outcome == _WINDOWS_EXIT_INCOMPLETE:
                            corroboration_incomplete = True
                        elif outcome == _WINDOWS_EXIT_UNCERTAIN:
                            unexpected.append(
                                f"pid {pid}: OpenProcess failed (error {error})"
                            )
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                if ctypes.get_last_error() != _WINDOWS_ERROR_NO_MORE_FILES:
                    truncated = True
                break
        reasons = []
        if truncated:
            reasons.append(
                "the process list ended before every entry was read"
            )
        if corroboration_incomplete:
            reasons.append(
                "a corroborating process snapshot could not be enumerated"
            )
        if inaccessible:
            reasons.append(
                f"{inaccessible} process image(s) could not be inspected"
            )
        if inventory_attempted and root_names is None:
            reasons.append("game root inventory was incomplete or exceeded inspection limits")
        if unexpected:
            reasons.append(
                "unexpected Windows process inspection failure: "
                + "; ".join(unexpected[:5])
            )
        if reasons:
            raise ProcessScanIncomplete("; ".join(reasons))
    finally:
        kernel32.CloseHandle(snapshot)


_MACOS_PIDPATH_MAX = 4096
_MACOS_PID_BUFFER_SLACK = 64
_MACOS_PID_RETRIES = 4


def _load_macos_libproc():
    """Load macOS libproc and configure ctypes signatures for process lookup."""
    import ctypes
    import ctypes.util

    candidates: list[str] = []
    try:
        found = ctypes.util.find_library("proc")
    except OSError:
        found = None
    if found:
        candidates.append(found)
    if "/usr/lib/libproc.dylib" not in candidates:
        candidates.append("/usr/lib/libproc.dylib")
    last_error: OSError | None = None
    library = None
    for candidate in candidates:
        try:
            library = ctypes.CDLL(candidate, use_errno=True)
            break
        except TypeError:
            try:
                library = ctypes.CDLL(candidate)
                break
            except OSError as exc:
                last_error = exc
        except OSError as exc:
            last_error = exc
    if library is None:
        detail = f": {last_error}" if last_error is not None else ""
        raise ProcessCheckError(
            "running-game check cannot load macOS libproc; "
            "close the game before applying changes" + detail
        )
    try:
        library.proc_listallpids.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        library.proc_listallpids.restype = ctypes.c_int
        library.proc_pidpath.argtypes = [
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        library.proc_pidpath.restype = ctypes.c_int
    except AttributeError as exc:
        raise ProcessCheckError(
            "macOS libproc is missing process lookup symbols; "
            "close the game before applying changes"
        ) from exc
    return library


def _iter_macos_processes(libproc=None) -> Iterator[tuple[int, tuple[str, ...]]]:
    """Yield visible macOS processes and executable paths via libproc."""
    import ctypes

    if libproc is None:
        libproc = _load_macos_libproc()
    initial = -1
    ctypes.set_errno(0)
    try:
        initial = int(libproc.proc_listallpids(None, 0))
        initial_errno = ctypes.get_errno()
    except (OSError, ValueError, TypeError) as exc:
        raise ProcessCheckError(
            f"cannot enumerate running processes on macOS: {exc}"
        ) from exc
    if initial <= 0 or initial_errno not in (0, errno.ESRCH):
        raise ProcessCheckError(
            "cannot enumerate running processes on macOS; "
            "close the game before applying changes"
        )
    capacity = initial + _MACOS_PID_BUFFER_SLACK
    pids: list[int] = []
    for _ in range(_MACOS_PID_RETRIES):
        pids_buffer = (ctypes.c_int * capacity)()
        written = -1
        ctypes.set_errno(0)
        try:
            written = int(
                libproc.proc_listallpids(
                    pids_buffer, ctypes.sizeof(pids_buffer)
                )
            )
            written_errno = ctypes.get_errno()
        except (OSError, ValueError, TypeError) as exc:
            raise ProcessCheckError(
                f"cannot enumerate running processes on macOS: {exc}"
            ) from exc
        if written <= 0 or written_errno not in (0, errno.ESRCH):
            raise ProcessCheckError(
                "cannot enumerate running processes on macOS; "
                "close the game before applying changes"
            )
        stored = min(written, capacity)
        pids = [
            int(pids_buffer[index])
            for index in range(stored)
            if int(pids_buffer[index]) > 0
        ]
        if written < capacity:
            break
        capacity *= 2
    else:
        raise ProcessCheckError(
            "cannot enumerate running processes on macOS; "
            "close the game before applying changes"
        )

    current_pid = os.getpid()
    path_buffer = ctypes.create_string_buffer(_MACOS_PIDPATH_MAX)
    seen_pids: set[int] = set()
    inaccessible = 0
    exited = 0
    unexpected: list[str] = []
    for pid in pids:
        if pid in seen_pids or pid == current_pid:
            continue
        seen_pids.add(pid)
        error = 0
        length = -1
        path_buffer.value = b""
        ctypes.set_errno(0)
        try:
            length = int(
                libproc.proc_pidpath(
                    pid, path_buffer, ctypes.sizeof(path_buffer)
                )
            )
            error = ctypes.get_errno()
        except OSError as exc:
            error = exc.errno or ctypes.get_errno()
        except (ValueError, TypeError) as exc:
            unexpected.append(f"pid {pid}: {type(exc).__name__}")
            continue
        if error != 0 or length <= 0:
            if error == _MACOS_ESRCH:
                exited += 1
            elif error in (_MACOS_EPERM, _MACOS_EACCES):
                inaccessible += 1
            elif error != 0:
                unexpected.append(f"pid {pid}: errno {error}")
            else:
                # proc_pidpath returned 0 or a negative value without an
                # errno; the image could not be established reliably.
                inaccessible += 1
            continue
        raw = path_buffer.raw[: min(length, _MACOS_PIDPATH_MAX)]
        raw = raw.split(b"\x00", 1)[0]
        if not raw or b"\x00" in raw:
            inaccessible += 1
            continue
        try:
            executable = os.fsdecode(raw)
        except (UnicodeError, ValueError):
            inaccessible += 1
            continue
        if not executable or not os.path.isabs(executable):
            inaccessible += 1
            continue
        yield pid, (executable,)
    reasons = []
    if inaccessible:
        reasons.append(
            f"{inaccessible} process image(s) could not be inspected"
        )
    # Natural process termination is not an inspection failure and must
    # not mark enumeration incomplete on any platform.
    if unexpected:
        reasons.append(
            "unexpected macOS process inspection failure: "
            + "; ".join(unexpected[:5])
        )
    if reasons:
        raise ProcessScanIncomplete("; ".join(reasons))


def _proc_entry_exists(entry: Path) -> bool:
    """Distinguish a disappeared process from an inaccessible proc file."""
    try:
        with (entry / "stat").open("rb") as handle:
            return bool(handle.read(64))
    except (FileNotFoundError, ProcessLookupError):
        return False
    except OSError:
        # Disappearance is not established when stat itself cannot be read.
        return True


_LINUX_PF_KTHREAD = 0x00200000


def _confirmed_kernel_thread(entry: Path) -> bool:
    """Accept only a matching proc stat PID with the kernel-thread flag.

    Missing executable links or empty command lines alone prove nothing.
    """
    try:
        raw = _read_proc_file(entry / "stat", 4096, entry=entry)
        if raw is None:
            return False
        opening = raw.find(b" (")
        closing = raw.rfind(b")")
        if opening < 1 or closing <= opening or raw[:opening] != entry.name.encode("ascii"):
            return False
        fields = raw[closing + 1:].split()
        if len(fields) < 7 or fields[0] not in (
            b"R", b"S", b"D", b"Z", b"T", b"t", b"X", b"x", b"K", b"W", b"P", b"I"
        ):
            return False
        for field in fields[1:6]:
            int(field)
        flags = int(fields[6])
        return 0 <= flags <= 0xFFFFFFFF and bool(flags & _LINUX_PF_KTHREAD)
    except (ProcessScanIncomplete, OSError, ValueError, UnicodeError):
        return False


def _read_proc_file(
    path: Path, max_bytes: int, *, entry: Path | None = None
) -> bytes | None:
    """Read a proc file to EOF within max_bytes, never silently truncating.

    Returns None only when the process independently confirmed disappeared.
    Exceeding max_bytes raises ProcessScanIncomplete so a partial mapping
    list is never mistaken for a complete one.
    """
    chunks: list[bytes] = []
    try:
        with path.open("rb") as handle:
            total = 0
            while True:
                chunk = handle.read(min(65536, max_bytes + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ProcessScanIncomplete(
                        f"cannot read {path}: exceeded the inspection limit "
                        f"of {max_bytes} bytes"
                    )
                chunks.append(chunk)
            return b"".join(chunks)
    except (FileNotFoundError, ProcessLookupError) as exc:
        if entry is not None and _proc_entry_exists(entry):
            raise ProcessScanIncomplete(
                f"cannot read {path}: proc file missing while the process "
                "still exists"
            ) from exc
        return None
    except OSError as exc:
        raise ProcessScanIncomplete(
            f"cannot read {path}: {exc}"
        ) from exc


def _read_proc_maps_partial(
    path: Path, max_bytes: int, *, entry: Path | None = None
) -> tuple[bytes | None, str | None]:
    """Read maps up to max_bytes, preserving partial evidence on overflow.

    Returns (data, None) on a complete read, (partial_data, reason) when the
    inspection limit is exceeded, and (None, reason) on other failures.
    A missing proc file returns (None, None) only when the process itself has
    independently disappeared.
    """
    chunks: list[bytes] = []
    try:
        with path.open("rb") as handle:
            total = 0
            while True:
                chunk = handle.read(min(65536, max_bytes + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    return (
                        b"".join(chunks),
                        f"cannot read {path}: exceeded the inspection limit "
                        f"of {max_bytes} bytes",
                    )
                chunks.append(chunk)
            return b"".join(chunks), None
    except (FileNotFoundError, ProcessLookupError) as exc:
        partial = b"".join(chunks)
        if entry is not None and _proc_entry_exists(entry):
            return partial, (
                f"cannot read {path}: proc file missing while the process "
                "still exists"
            )
        if partial:
            # The process disappeared after identifiable mapping bytes were
            # already read; keep that evidence but mark the scan incomplete.
            return partial, (
                f"cannot read {path}: process disappeared after partial "
                "mapping inspection"
            )
        # Confirmed natural disappearance before any mapping could be read.
        return None, None
    except OSError as exc:
        return b"".join(chunks), f"cannot read {path}: {exc}"


def _iter_proc_processes(
    proc_root: Path = Path("/proc"),
) -> Iterator[tuple[int, tuple[str, ...]]]:
    try:
        entries = list(proc_root.iterdir())
    except OSError as exc:
        raise ProcessCheckError(
            f"cannot inspect {proc_root} for running processes: {exc}"
        ) from exc
    incomplete_reasons: list[str] = []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == os.getpid():
            continue
        candidates: list[str] = []
        seen: set[str] = set()

        def add(value: str) -> None:
            if value and value not in seen:
                seen.add(value)
                candidates.append(value)

        exe_target: str | None = None
        incomplete_reason: str | None = None
        try:
            exe_target = os.readlink(entry / "exe")
        except (FileNotFoundError, ProcessLookupError) as exc:
            if _confirmed_kernel_thread(entry):
                continue
            if _proc_entry_exists(entry):
                incomplete_reason = (
                    f"cannot inspect process {pid}: exe link missing while "
                    "the process still exists"
                )
            else:
                continue
        except OSError as exc:
            if _confirmed_kernel_thread(entry):
                continue
            incomplete_reason = f"cannot inspect process {pid}: {exc}"
        if exe_target is not None:
            suffix = " (deleted)"
            if exe_target.endswith(suffix):
                exe_target = exe_target[: -len(suffix)]
            add(exe_target)
        cmdline: bytes | None = None
        try:
            cmdline = _read_proc_file(
                entry / "cmdline", 64 * 1024, entry=entry
            )
        except ProcessScanIncomplete as exc:
            incomplete_reason = incomplete_reason or str(exc)
        if cmdline is not None and _is_wine_or_proton_process(exe_target, cmdline):
            if cmdline:
                for candidate in _extract_cmdline_paths(cmdline):
                    add(candidate)
            maps, maps_error = _read_proc_maps_partial(
                entry / "maps", 8 * 1024 * 1024, entry=entry
            )
            if maps:
                map_paths, maps_truncated = _extract_maps_paths(maps)
                for candidate in map_paths:
                    add(candidate)
                if maps_truncated and maps_error is None:
                    maps_error = (
                        f"process {pid} mapping list exceeded the inspection "
                        "limit"
                    )
            if maps_error is not None and incomplete_reason is None:
                incomplete_reason = maps_error
        # Preserve candidates identified before the failure, then continue
        # enumerating subsequent PIDs so one incomplete process never hides
        # matches or failures elsewhere in /proc.
        if candidates:
            yield pid, tuple(candidates)
        if incomplete_reason is not None:
            incomplete_reasons.append(f"process {pid}: {incomplete_reason}")
    if incomplete_reasons:
        raise ProcessScanIncomplete("; ".join(incomplete_reasons))


def iter_running_processes(
    proc_root: Path | None = None, *, game_root: Path | None = None,
) -> Iterator[tuple[int, tuple[str, ...]]]:
    """Yield ``(pid, candidate_paths)`` entries visible to this process."""
    if sys.platform == "win32":
        yield from _iter_windows_processes(game_root)
    elif sys.platform.startswith("linux"):
        yield from _iter_proc_processes(
            Path("/proc") if proc_root is None else proc_root
        )
    elif sys.platform == "darwin":
        yield from _iter_macos_processes()
    else:
        raise ProcessCheckError(
            "running-game check is unavailable on platform "
            f"{sys.platform!r}; close the game before applying changes"
        )


def _iter_candidates(value: object) -> tuple[object, ...]:
    if isinstance(value, (str, os.PathLike)):
        return (value,)
    if isinstance(value, (tuple, list)):
        return tuple(value)
    return ()


@dataclass(frozen=True)
class ProcessScan:
    """Result of one running-game process scan.

    complete is False when the platform provider could not inspect every
    process (for example an inaccessible process image on Windows). Matches
    found before the provider stopped are preserved, but an incomplete scan
    is never proof that the game is not running.
    """

    matches: tuple[RunningProcess, ...]
    complete: bool = True
    reason: str | None = None


class ProcessScanIncomplete(ProcessCheckError):
    """Raised by a process provider after partial results, marking the scan incomplete."""


def scan_running_game_processes(
    game_root: str | os.PathLike[str],
    *,
    processes: Callable[[], Iterable[tuple[int, object]]] | None = None,
) -> ProcessScan:
    """Return matches plus whether the provider could enumerate completely."""
    root_key = _normalize_path(game_root)
    # Production guards always call the actual configured platform provider;
    # tests inject an explicit provider via the ``processes`` argument.
    if processes is None and sys.platform == "win32":
        provider = lambda: iter_running_processes(game_root=Path(root_key))
    else:
        provider = iter_running_processes if processes is None else processes
    matches: list[RunningProcess] = []
    seen_pids: set[int] = set()
    incomplete: str | None = None
    try:
        entries = provider()
        for entry in entries:
            if not isinstance(entry, tuple) or len(entry) != 2:
                continue
            pid, executable = entry
            if (
                isinstance(pid, bool)
                or not isinstance(pid, int)
                or pid <= 0
                or pid in seen_pids
            ):
                continue
            for candidate in _iter_candidates(executable):
                if not isinstance(candidate, (str, os.PathLike)):
                    continue
                text = os.fspath(candidate)
                if (
                    not isinstance(text, str)
                    or not text
                    or "\x00" in text
                ):
                    continue
                if not _is_within(_normalize_path(text), root_key):
                    continue
                seen_pids.add(pid)
                matches.append(RunningProcess(pid=pid, executable=text))
                break
    except ProcessScanIncomplete as exc:
        incomplete = str(exc) or "process enumeration was incomplete"
    except ProcessCheckError:
        raise
    except OSError as exc:
        raise ProcessCheckError(
            f"cannot check running processes: {exc}; "
            "close the game before applying changes"
        ) from exc
    matches.sort(key=lambda item: (item.pid, os.path.normcase(item.executable)))
    return ProcessScan(
        matches=tuple(matches),
        complete=incomplete is None,
        reason=incomplete,
    )


def find_running_game_processes(
    game_root: str | os.PathLike[str],
    *,
    processes: Callable[[], Iterable[tuple[int, object]]] | None = None,
) -> tuple[RunningProcess, ...]:
    """Return visible processes whose executable/mappings use the game root.

    This stays best-effort for compatibility with existing callers: a provider
    may stop early after yielding partial results. Use
    scan_running_game_processes when completeness must be reported.
    """
    return scan_running_game_processes(
        game_root, processes=processes
    ).matches


def ensure_game_not_running(
    game_root: str | os.PathLike[str],
    *,
    processes: Callable[[], Iterable[tuple[int, object]]] | None = None,
) -> None:
    """Raise ``ProcessCheckError`` when the game may be running."""
    scan = scan_running_game_processes(game_root, processes=processes)
    if not scan.complete:
        reason = scan.reason or "process enumeration was incomplete"
        if scan.matches:
            pids = ", ".join(str(item.pid) for item in scan.matches)
            identified = f" (identified process(es): {pids})"
        else:
            identified = " (no matching process was identified)"
        error = ProcessCheckError(
            "cannot confirm the game is not running: "
            f"{reason}{identified}; close the game before applying changes"
        )
        error.matches = scan.matches
        error.complete = False
        error.reason = scan.reason
        raise error
    matches = scan.matches
    if not matches:
        return
    first = matches[0]
    extra = (
        f" and {len(matches) - 1} more process(es)"
        if len(matches) > 1
        else ""
    )
    raise ProcessCheckError(
        "game appears to be running "
        f"(pid {first.pid}: {first.executable}{extra}); "
        "close the game before applying changes"
    )


__all__ = [
    "ProcessCheckError",
    "ProcessScan",
    "ProcessScanIncomplete",
    "RunningProcess",
    "ensure_game_not_running",
    "find_running_game_processes",
    "iter_running_processes",
    "scan_running_game_processes",
]
