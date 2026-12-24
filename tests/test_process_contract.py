"""Cross-platform process-state contract regressions.

All three platform providers are driven through deterministic fake native
APIs so every failure path is covered on every host. Native verification on
Windows is noted separately where applicable.
"""
from __future__ import annotations

import ctypes
import errno
import os
from pathlib import Path
import posixpath
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import processes
from moonanchor.processes import (
    ProcessCheckError,
    ProcessScanIncomplete,
    ensure_game_not_running,
    scan_running_game_processes,
)


class _Fn:
    """Callable with settable ctypes-style argtypes/restype attributes."""

    def __init__(self, func):
        self.func = func
        self.argtypes = None
        self.restype = None

    def __call__(self, *args, **kwargs):
        return self.func(*args, **kwargs)


class _FakeWinKernel:
    """Deterministic stand-in for the Win32 toolhelp/process APIs."""

    def __init__(self, entries, *, first_fails=False, next_error=None,
                 open_errors=None, query_errors=None, snapshot_fails=False):
        self.entries = list(entries)
        self.first_fails = first_fails
        self.next_error = next_error
        self.open_errors = dict(open_errors or {})
        self.query_errors = dict(query_errors or {})
        self.snapshot_fails = snapshot_fails
        self._last_error = 0
        self._index = -1
        self.closed_handles = []
        self.snapshot_closed = False
        self.query_calls = []
        for name in (
            "CreateToolhelp32Snapshot", "Process32FirstW", "Process32NextW",
            "OpenProcess", "QueryFullProcessImageNameW", "CloseHandle",
        ):
            setattr(self, name, _Fn(getattr(self, "_" + name)))

    def _set_error(self, code):
        self._last_error = code

    def get_last_error(self):
        return self._last_error

    def _CreateToolhelp32Snapshot(self, flags, pid):
        if self.snapshot_fails:
            self._set_error(processes._WINDOWS_ERROR_ACCESS_DENIED)
            return 0
        self._set_error(0)
        return 12345

    def _Process32FirstW(self, snapshot, entry):
        if self.first_fails:
            self._set_error(processes._WINDOWS_ERROR_ACCESS_DENIED)
            return 0
        self._index = 0
        return self._fill(entry)

    def _Process32NextW(self, snapshot, entry):
        self._index += 1
        if self._index >= len(self.entries):
            self._set_error(
                self.next_error
                if self.next_error is not None
                else processes._WINDOWS_ERROR_NO_MORE_FILES
            )
            return 0
        return self._fill(entry)

    def _fill(self, entry):
        pid = self.entries[self._index]
        target = entry._obj if hasattr(entry, "_obj") else entry
        target.th32ProcessID = pid
        self._set_error(0)
        return 1

    def _OpenProcess(self, access, inherit, pid):
        if pid in self.open_errors:
            self._set_error(self.open_errors[pid])
            return 0
        self._set_error(0)
        return 100000 + pid

    def _QueryFullProcessImageNameW(self, handle, flags, buffer, size):
        pid = handle - 100000
        self.query_calls.append(pid)
        if pid in self.query_errors:
            self._set_error(self.query_errors[pid])
            return 0
        buffer.value = r"C:gamespid-%d.exe" % pid
        self._set_error(0)
        return 1

    def _CloseHandle(self, handle):
        if handle == 12345:
            self.snapshot_closed = True
        else:
            self.closed_handles.append(handle)
        return 1


class WindowsProviderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "game"
        self.root.mkdir()
        self.fake_win32 = mock.patch.object(processes.sys, "platform", "win32")

    def _scan(self, kernel):
        with (
            self.fake_win32,
            mock.patch("ctypes.WinDLL", return_value=kernel),
            mock.patch.object(ctypes, "get_last_error", kernel.get_last_error),
        ):
            return scan_running_game_processes(
                self.root,
                processes=processes._iter_windows_processes,
            )

    def _guard(self, kernel):
        with (
            self.fake_win32,
            mock.patch("ctypes.WinDLL", return_value=kernel),
            mock.patch.object(ctypes, "get_last_error", kernel.get_last_error),
        ):
            ensure_game_not_running(
                self.root,
                processes=processes._iter_windows_processes,
            )

    def test_successful_inspection_is_complete(self):
        kernel = _FakeWinKernel([101, 102])
        scan = self._scan(kernel)
        self.assertTrue(scan.complete)
        self.assertIsNone(scan.reason)
        self.assertEqual(scan.matches, ())
        self._guard(kernel)
        self.assertTrue(kernel.snapshot_closed)
        self.assertGreaterEqual(len(kernel.closed_handles), 2)

    def test_complete_enumeration_with_matching_process(self):
        kernel = _FakeWinKernel([101])
        original = kernel._QueryFullProcessImageNameW
        def matching(handle, flags, buffer, size):
            result = original(handle, flags, buffer, size)
            buffer.value = str(self.root / "Game.exe")
            return result
        kernel.QueryFullProcessImageNameW.func = matching
        scan = self._scan(kernel)
        self.assertTrue(scan.complete)
        self.assertEqual([item.pid for item in scan.matches], [101])
        with self.assertRaises(ProcessCheckError):
            self._guard(kernel)

    def test_open_process_access_denied_is_inaccessible_and_incomplete(self):
        kernel = _FakeWinKernel([101, 102], open_errors={102: 5})
        scan = self._scan(kernel)
        self.assertFalse(scan.complete)
        self.assertIn("1 process image(s) could not be inspected", scan.reason)
        self.assertEqual(scan.matches, ())
        with self.assertRaises(ProcessCheckError) as ctx:
            self._guard(kernel)
        self.assertFalse(ctx.exception.complete)
        self.assertIn("could not be inspected", str(ctx.exception))

    def test_query_image_access_denied_is_inaccessible_and_incomplete(self):
        kernel = _FakeWinKernel([101, 102], query_errors={102: 5})
        scan = self._scan(kernel)
        self.assertFalse(scan.complete)
        self.assertIn("1 process image(s) could not be inspected", scan.reason)
        self.assertEqual(len(kernel.closed_handles), 2)
        with self.assertRaises(ProcessCheckError):
            self._guard(kernel)

    def test_process_exits_before_open_process_is_natural(self):
        for code in (processes._WINDOWS_ERROR_PROC_NOT_FOUND,
                     processes._WINDOWS_ERROR_INVALID_HANDLE):
            with self.subTest(code=code):
                kernel = _FakeWinKernel([101, 102], open_errors={102: code})
                scan = self._scan(kernel)
                self.assertTrue(scan.complete)
                self.assertIsNone(scan.reason)
                self._guard(kernel)

    def test_process_exits_during_image_query_is_natural(self):
        for code in (processes._WINDOWS_ERROR_PROC_NOT_FOUND,
                     processes._WINDOWS_ERROR_INVALID_HANDLE):
            with self.subTest(code=code):
                kernel = _FakeWinKernel([101, 102], query_errors={102: code})
                scan = self._scan(kernel)
                self.assertTrue(scan.complete)
                self.assertIsNone(scan.reason)
                self._guard(kernel)

    def test_unexpected_open_process_error_is_incomplete(self):
        kernel = _FakeWinKernel([101, 102], open_errors={102: 87})
        scan = self._scan(kernel)
        self.assertFalse(scan.complete)
        self.assertIn("OpenProcess failed (error 87)", scan.reason)
        with self.assertRaises(ProcessCheckError) as ctx:
            self._guard(kernel)
        self.assertFalse(ctx.exception.complete)

    def test_unexpected_image_query_error_is_incomplete(self):
        kernel = _FakeWinKernel([101, 102], query_errors={102: 87})
        scan = self._scan(kernel)
        self.assertFalse(scan.complete)
        self.assertIn("image query failed (error 87)", scan.reason)
        with self.assertRaises(ProcessCheckError):
            self._guard(kernel)

    def test_process_next_failure_is_incomplete(self):
        kernel = _FakeWinKernel([101, 102], next_error=87)
        scan = self._scan(kernel)
        self.assertFalse(scan.complete)
        self.assertIn("process list ended before every entry was read", scan.reason)
        self.assertTrue(kernel.snapshot_closed)
        with self.assertRaises(ProcessCheckError):
            self._guard(kernel)

    def test_partial_enumeration_preserves_matches_before_failure(self):
        kernel = _FakeWinKernel([101, 102], query_errors={101: 5}, next_error=87)
        scan = self._scan(kernel)
        self.assertFalse(scan.complete)
        self.assertIn("could not be inspected", scan.reason)
        self.assertIn("process list ended", scan.reason)
        with self.assertRaises(ProcessCheckError) as ctx:
            self._guard(kernel)
        self.assertFalse(ctx.exception.complete)

    def test_initial_snapshot_and_first_failure_are_unavailable(self):
        for kind in ("snapshot", "first"):
            with self.subTest(kind=kind):
                kernel = _FakeWinKernel(
                    [101],
                    first_fails=(kind == "first"),
                    snapshot_fails=(kind == "snapshot"),
                )
                with self.assertRaises(ProcessCheckError):
                    self._guard(kernel)


class _FakeMacLibproc:
    def __init__(self, pids, paths, *, errors=None, exceptions=None):
        self.pids = list(pids)
        self.paths = dict(paths)
        self.errors = dict(errors or {})
        self.exceptions = dict(exceptions or {})
        self.list_calls = 0

    def proc_listallpids(self, buffer, size):
        self.list_calls += 1
        if buffer is None:
            return len(self.pids)
        capacity = size // ctypes.sizeof(ctypes.c_int)
        count = min(len(self.pids), capacity)
        for index in range(count):
            buffer[index] = self.pids[index]
        return count

    def proc_pidpath(self, pid, buffer, size):
        if pid in self.exceptions:
            exc = self.exceptions[pid]
            if isinstance(exc, OSError):
                exc.errno = self.errors.get(pid, 0)
            raise exc
        if pid in self.errors:
            ctypes.set_errno(self.errors[pid])
            return 0
        value = self.paths.get(pid, "")
        raw = value.encode("utf-8")
        if not raw or len(raw) >= size:
            return 0
        ctypes.memmove(buffer, raw, len(raw))
        return len(raw)


class MacProviderContractTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "game"
        self.root.mkdir()
        # Simulate macOS path semantics on any host, accepting both POSIX
        # paths and host-absolute fixture paths built by tempfile.
        import ntpath
        self.posix_abs = mock.patch.object(
            os.path, "isabs",
            lambda value: posixpath.isabs(value) or (len(value) >= 3 and value[1] == ":"),
        )
        self.posix_abs.start()
        self.addCleanup(self.posix_abs.stop)

    def _scan(self, libproc):
        return scan_running_game_processes(
            self.root,
            processes=lambda: processes._iter_macos_processes(libproc),
        )

    def _guard(self, libproc):
        ensure_game_not_running(
            self.root,
            processes=lambda: processes._iter_macos_processes(libproc),
        )

    def test_complete_enumeration_without_matches(self):
        libproc = _FakeMacLibproc([101, 102], {101: "/usr/bin/python", 102: "/bin/sh"})
        scan = self._scan(libproc)
        self.assertTrue(scan.complete)
        self.assertIsNone(scan.reason)
        self.assertEqual(scan.matches, ())
        self._guard(libproc)

    def test_exited_process_errno_esrch_is_natural(self):
        libproc = _FakeMacLibproc(
            [101, 102], {101: "/usr/bin/python"},
            errors={102: processes._MACOS_ESRCH},
        )
        scan = self._scan(libproc)
        self.assertTrue(scan.complete)
        self.assertIsNone(scan.reason)
        self._guard(libproc)

    def test_access_denied_errno_is_inaccessible_and_incomplete(self):
        for code in (processes._MACOS_EPERM, processes._MACOS_EACCES):
            with self.subTest(code=code):
                libproc = _FakeMacLibproc(
                    [101, 102], {101: "/usr/bin/python"},
                    errors={102: code},
                )
                scan = self._scan(libproc)
                self.assertFalse(scan.complete)
                self.assertIn("1 process image(s) could not be inspected", scan.reason)
                with self.assertRaises(ProcessCheckError) as ctx:
                    self._guard(libproc)
                self.assertFalse(ctx.exception.complete)

    def test_oserror_exception_errno_is_classified(self):
        libproc = _FakeMacLibproc(
            [101, 102, 103],
            {101: "/usr/bin/python", 102: "/usr/bin/sh"},
            errors={102: processes._MACOS_ESRCH, 103: processes._MACOS_EPERM},
            exceptions={
                102: OSError(processes._MACOS_ESRCH, "no such process"),
                103: OSError(processes._MACOS_EPERM, "denied"),
            },
        )
        scan = self._scan(libproc)
        self.assertFalse(scan.complete)
        self.assertIn("1 process image(s) could not be inspected", scan.reason)
        with self.assertRaises(ProcessCheckError):
            self._guard(libproc)

    def test_unexpected_errno_and_type_error_are_incomplete(self):
        libproc = _FakeMacLibproc(
            [101, 102, 103],
            {101: "/usr/bin/python"},
            errors={102: 5},
            exceptions={103: TypeError("bad ctypes call")},
        )
        scan = self._scan(libproc)
        self.assertFalse(scan.complete)
        self.assertIn("unexpected macOS process inspection failure", scan.reason)
        self.assertIn("errno 5", scan.reason)
        self.assertIn("TypeError", scan.reason)
        with self.assertRaises(ProcessCheckError):
            self._guard(libproc)

    def test_zero_length_without_errno_is_not_silently_skipped(self):
        libproc = _FakeMacLibproc([101], {})
        scan = self._scan(libproc)
        self.assertFalse(scan.complete)
        self.assertIn("1 process image(s) could not be inspected", scan.reason)
        with self.assertRaises(ProcessCheckError):
            self._guard(libproc)

    def test_partial_matching_process_survives_incomplete_lookup(self):
        exe = str(self.root / "Game")
        libproc = _FakeMacLibproc(
            [101, 102], {101: exe}, errors={102: processes._MACOS_EACCES},
        )
        scan = self._scan(libproc)
        self.assertFalse(scan.complete)
        self.assertEqual([item.pid for item in scan.matches], [101])
        with self.assertRaises(ProcessCheckError) as ctx:
            self._guard(libproc)
        self.assertIn("identified process(es): 101", str(ctx.exception))
        self.assertEqual([item.pid for item in ctx.exception.matches], [101])

    def test_enumeration_failure_is_unavailable(self):
        class BrokenLibproc(_FakeMacLibproc):
            def proc_listallpids(self, buffer, size):
                raise OSError(errno.EPERM, "denied")

        with self.assertRaises(ProcessCheckError):
            self._guard(BrokenLibproc([101], {}))


class LinuxProviderContractTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "game"
        self.root.mkdir()

    def _fake_proc(self, exe_links):
        """Build a simulated proc tree even on hosts without symlink privileges."""
        proc = self.base / "proc"
        for pid in exe_links:
            (proc / str(pid)).mkdir(parents=True, exist_ok=True)
        real_is_symlink = Path.is_symlink
        real_readlink = os.readlink
        links = {str(proc / str(pid) / "exe"): target
                 for pid, target in exe_links.items()}

        def is_symlink(path):
            return str(path) in links or real_is_symlink(path)

        def readlink(path, *args, **kwargs):
            key = str(path)
            if key in links:
                return links[key]
            return real_readlink(path, *args, **kwargs)

        return proc, (
            mock.patch.object(Path, "is_symlink", is_symlink),
            mock.patch.object(os, "readlink", readlink),
        )

    def test_read_permission_error_is_incomplete_with_partial_matches(self):
        exe = self.root / "Game.exe"
        proc, patchers = self._fake_proc({"201": str(exe), "202": str(exe)})
        real_readlink = patchers[1].new
        def deny(path, *args, **kwargs):
            if path.name == "exe" and path.parent.name == "202":
                raise PermissionError(errno.EACCES, "denied")
            return real_readlink(path, *args, **kwargs)
        with patchers[0], mock.patch.object(os, "readlink", deny):
            scan = scan_running_game_processes(
                self.root,
                processes=lambda: processes._iter_proc_processes(proc),
            )
            self.assertFalse(scan.complete)
            self.assertEqual([item.pid for item in scan.matches], [201])
            with self.assertRaises(ProcessCheckError) as ctx:
                ensure_game_not_running(
                    self.root,
                    processes=lambda: processes._iter_proc_processes(proc),
                )
        self.assertFalse(ctx.exception.complete)
        self.assertEqual([item.pid for item in ctx.exception.matches], [201])

    def test_missing_cmdline_and_maps_are_incomplete(self):
        exe = self.root / "Game.exe"
        proc, patchers = self._fake_proc({"301": str(exe)})
        real_open = Path.open
        def deny(path, *args, **kwargs):
            if path.name in ("cmdline", "maps"):
                raise PermissionError(errno.EACCES, "denied")
            return real_open(path, *args, **kwargs)
        with patchers[0], patchers[1], mock.patch.object(Path, "open", deny):
            scan = scan_running_game_processes(
                self.root,
                processes=lambda: processes._iter_proc_processes(proc),
            )
        self.assertFalse(scan.complete)
        self.assertIn("cannot read", scan.reason)
        self.assertEqual([item.pid for item in scan.matches], [301])

    def test_proc_iterdir_failure_is_unavailable(self):
        with self.assertRaises(ProcessCheckError):
            ensure_game_not_running(
                self.root,
                processes=lambda: processes._iter_proc_processes(
                    self.base / "missing-proc"
                ),
            )


if __name__ == "__main__":
    unittest.main()
