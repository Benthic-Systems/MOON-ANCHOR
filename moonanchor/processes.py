"""Detect running processes whose executable lives under a game root."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
import os
from pathlib import Path
import sys

from .contracts import strip_extended_path_prefix


class ProcessCheckError(ValueError):
    """Raised when the game appears to be running during an apply step."""


@dataclass(frozen=True)
class RunningProcess:
    """One running process matched below the game root."""

    pid: int
    executable: str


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


def _iter_windows_processes() -> Iterator[tuple[int, str]]:
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    th32cs_snapprocess = 0x00000002
    process_query_limited_information = 0x1000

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
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    snapshot = kernel32.CreateToolhelp32Snapshot(th32cs_snapprocess, 0)
    if snapshot in (None, 0, ctypes.c_void_p(-1).value):
        return
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return
        while True:
            pid = int(entry.th32ProcessID)
            if pid:
                handle = kernel32.OpenProcess(
                    process_query_limited_information, 0, pid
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
                            yield pid, buffer.value
                    finally:
                        kernel32.CloseHandle(handle)
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snapshot)


def _iter_proc_processes() -> Iterator[tuple[int, str]]:
    try:
        entries = list(Path("/proc").iterdir())
    except OSError:
        return
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            target = os.readlink(entry / "exe")
        except OSError:
            continue
        suffix = " (deleted)"
        if target.endswith(suffix):
            target = target[: -len(suffix)]
        yield int(entry.name), target


def iter_running_processes() -> Iterator[tuple[int, str]]:
    """Yield ``(pid, executable_path)`` pairs visible to this process."""
    if sys.platform == "win32":
        yield from _iter_windows_processes()
    elif sys.platform.startswith("linux"):
        yield from _iter_proc_processes()


def find_running_game_processes(
    game_root: str | os.PathLike[str],
    *,
    processes: Callable[[], Iterable[tuple[int, str]]] | None = None,
) -> tuple[RunningProcess, ...]:
    """Return visible processes whose executable is below ``game_root``."""
    root_key = _normalize_path(game_root)
    provider = iter_running_processes if processes is None else processes
    try:
        entries = provider()
    except OSError:
        return ()
    matches: list[RunningProcess] = []
    seen: set[tuple[int, str]] = set()
    for entry in entries:
        if not isinstance(entry, tuple) or len(entry) != 2:
            continue
        pid, executable = entry
        if (
            isinstance(pid, bool)
            or not isinstance(pid, int)
            or pid <= 0
            or not isinstance(executable, (str, os.PathLike))
        ):
            continue
        text = os.fspath(executable)
        if (
            not isinstance(text, str)
            or not text
            or "\x00" in text
        ):
            continue
        if not _is_within(_normalize_path(text), root_key):
            continue
        key = (pid, os.path.normcase(text))
        if key in seen:
            continue
        seen.add(key)
        matches.append(RunningProcess(pid=pid, executable=text))
    matches.sort(key=lambda item: (item.pid, os.path.normcase(item.executable)))
    return tuple(matches)


def ensure_game_not_running(
    game_root: str | os.PathLike[str],
    *,
    processes: Callable[[], Iterable[tuple[int, str]]] | None = None,
) -> None:
    """Raise ``ProcessCheckError`` when a match runs below ``game_root``."""
    matches = find_running_game_processes(game_root, processes=processes)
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
    "RunningProcess",
    "ensure_game_not_running",
    "find_running_game_processes",
    "iter_running_processes",
]
