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
                 open_errors=None, query_errors=None, snapshot_fails=False,
                 exited_pids=(), fresh_snapshot_pids=None, exit_codes=None,
                 fresh_snapshot_fails=False, fresh_first_fails=False,
                 fresh_next_error=None):
        self.entries = list(entries)
        self.first_fails = first_fails
        self.next_error = next_error
        self.open_errors = dict(open_errors or {})
        self.query_errors = dict(query_errors or {})
        self.snapshot_fails = snapshot_fails
        self.exited_pids = set(exited_pids)
        self.fresh_snapshot_pids = (
            list(entries) if fresh_snapshot_pids is None
            else list(fresh_snapshot_pids)
        )
        self.exit_codes = dict(exit_codes or {})
        self.fresh_snapshot_fails = fresh_snapshot_fails
        self.fresh_first_fails = fresh_first_fails
        self.fresh_next_error = fresh_next_error
        self._last_error = 0
        self._index = -1
        self._expect_fresh_snapshot = False
        self.closed_handles = []
        self.snapshot_closed = False
        self.query_calls = []
        for name in (
            "CreateToolhelp32Snapshot", "Process32FirstW", "Process32NextW",
            "OpenProcess", "QueryFullProcessImageNameW", "GetExitCodeProcess",
            "CloseHandle",
        ):
            setattr(self, name, _Fn(getattr(self, "_" + name)))

    def _set_error(self, code):
        self._last_error = code

    def get_last_error(self):
        return self._last_error

    def _CreateToolhelp32Snapshot(self, flags, pid):
        fresh = self._expect_fresh_snapshot
        self._expect_fresh_snapshot = False
        if fresh:
            if self.fresh_snapshot_fails:
                self._set_error(processes._WINDOWS_ERROR_ACCESS_DENIED)
                return 0
            self._set_error(0)
            return 54321
        if self.snapshot_fails:
            self._set_error(processes._WINDOWS_ERROR_ACCESS_DENIED)
            return 0
        self._set_error(0)
        return 12345

    def _Process32FirstW(self, snapshot, entry):
        if snapshot == 54321:
            if self.fresh_first_fails:
                self._set_error(processes._WINDOWS_ERROR_ACCESS_DENIED)
                return 0
        elif self.first_fails:
            self._set_error(processes._WINDOWS_ERROR_ACCESS_DENIED)
            return 0
        self._index = 0
        self._is_fresh_snapshot = snapshot == 54321
        return self._fill(entry)

    def _Process32NextW(self, snapshot, entry):
        self._index += 1
        fresh = snapshot == 54321
        source = self.fresh_snapshot_pids if fresh else self.entries
        error = self.fresh_next_error if fresh else self.next_error
        if self._index >= len(source):
            self._set_error(
                error if error is not None
                else processes._WINDOWS_ERROR_NO_MORE_FILES
            )
            return 0
        return self._fill(entry)

    def _fill(self, entry):
        source = (
            self.fresh_snapshot_pids if self._is_fresh_snapshot
            else self.entries
        )
        pid = source[self._index]
        target = entry._obj if hasattr(entry, "_obj") else entry
        target.th32ProcessID = pid
        self._set_error(0)
        return 1

    def _OpenProcess(self, access, inherit, pid):
        if pid in self.open_errors:
            self._set_error(self.open_errors[pid])
            if self.open_errors[pid] in processes._WINDOWS_POSSIBLE_EXIT_ERRORS:
                self._expect_fresh_snapshot = True
            return 0
        self._set_error(0)
        return 100000 + pid

    def _QueryFullProcessImageNameW(self, handle, flags, buffer, size):
        pid = handle - 100000
        self.query_calls.append(pid)
        if pid in self.query_errors:
            self._set_error(self.query_errors[pid])
            return 0
        buffer.value = os.path.abspath(f"unrelated-pid-{pid}.exe")
        self._set_error(0)
        return 1

    def _GetExitCodeProcess(self, handle, code_ptr):
        pid = handle - 100000
        value = self.exit_codes.get(pid, 0 if pid in self.exited_pids
                                    else processes._WINDOWS_STILL_ACTIVE)
        obj = code_ptr._obj if hasattr(code_ptr, "_obj") else code_ptr
        obj.value = value
        self._set_error(0)
        return 1

    def _CloseHandle(self, handle):
        if handle in (12345, 54321):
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
            mock.patch("ctypes.WinDLL", return_value=kernel, create=True),
            mock.patch.object(ctypes, "get_last_error", kernel.get_last_error, create=True),
        ):
            return scan_running_game_processes(
                self.root,
                processes=processes._iter_windows_processes,
            )

    def _guard(self, kernel):
        with (
            self.fake_win32,
            mock.patch("ctypes.WinDLL", return_value=kernel, create=True),
            mock.patch.object(ctypes, "get_last_error", kernel.get_last_error, create=True),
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

    def test_windows_error_constants_match_winerror_h(self):
        self.assertEqual(processes._WINDOWS_ERROR_ACCESS_DENIED, 5)
        self.assertEqual(processes._WINDOWS_ERROR_INVALID_HANDLE, 6)
        self.assertEqual(processes._WINDOWS_ERROR_NO_MORE_FILES, 18)
        self.assertEqual(processes._WINDOWS_ERROR_BAD_REM_ADAP, 60)
        self.assertEqual(processes._WINDOWS_ERROR_NETWORK_ACCESS_DENIED, 65)
        self.assertEqual(processes._WINDOWS_ERROR_INVALID_PARAMETER, 87)
        self.assertEqual(processes._WINDOWS_ERROR_INSUFFICIENT_BUFFER, 122)
        self.assertEqual(processes._WINDOWS_ERROR_PROC_NOT_FOUND, 127)
        self.assertEqual(processes._WINDOWS_STILL_ACTIVE, 259)

    def test_process_exited_before_open_process_is_natural_when_corroborated(self):
        kernel = _FakeWinKernel(
            [101, 102],
            open_errors={102: processes._WINDOWS_ERROR_INVALID_PARAMETER},
            fresh_snapshot_pids=[101],
        )
        scan = self._scan(kernel)
        self.assertTrue(scan.complete)
        self.assertIsNone(scan.reason)
        self._guard(kernel)

    def test_invalid_parameter_without_corroboration_is_incomplete(self):
        for code in (processes._WINDOWS_ERROR_INVALID_PARAMETER,
                     processes._WINDOWS_ERROR_PROC_NOT_FOUND,
                     processes._WINDOWS_ERROR_BAD_REM_ADAP):
            with self.subTest(code=code):
                kernel = _FakeWinKernel(
                    [101, 102],
                    open_errors={102: code},
                    fresh_snapshot_pids=[101, 102],
                )
                scan = self._scan(kernel)
                self.assertFalse(scan.complete)
                self.assertIn(f"OpenProcess failed (error {code})", scan.reason)
                with self.assertRaises(ProcessCheckError):
                    self._guard(kernel)

    def test_failed_corroborating_snapshot_is_incomplete(self):
        for kind in ("snapshot", "first", "next"):
            with self.subTest(kind=kind):
                kernel = _FakeWinKernel(
                    [101, 102],
                    open_errors={102: processes._WINDOWS_ERROR_INVALID_PARAMETER},
                    fresh_snapshot_pids=[101],
                    fresh_snapshot_fails=(kind == "snapshot"),
                    fresh_first_fails=(kind == "first"),
                    fresh_next_error=(
                        processes._WINDOWS_ERROR_ACCESS_DENIED
                        if kind == "next" else None
                    ),
                )
                scan = self._scan(kernel)
                self.assertFalse(scan.complete)
                self.assertIn(
                    "corroborating process snapshot could not be enumerated",
                    scan.reason,
                )
                with self.assertRaises(ProcessCheckError) as ctx:
                    self._guard(kernel)
                self.assertFalse(ctx.exception.complete)

    def test_partially_enumerated_corroborating_snapshot_is_incomplete(self):
        # Snapshot stops after PID 101 with an error before reaching 102, so
        # absence of 102 in the partial list cannot be treated as proof of exit.
        kernel = _FakeWinKernel(
            [101, 102],
            open_errors={102: processes._WINDOWS_ERROR_INVALID_PARAMETER},
            fresh_snapshot_pids=[101],
            fresh_next_error=processes._WINDOWS_ERROR_ACCESS_DENIED,
        )
        scan = self._scan(kernel)
        self.assertFalse(scan.complete)
        self.assertIn("could not be enumerated", scan.reason)
        with self.assertRaises(ProcessCheckError):
            self._guard(kernel)

    def test_exit_never_inferred_from_inability_to_enumerate(self):
        kernel = _FakeWinKernel(
            [101, 102],
            open_errors={102: processes._WINDOWS_ERROR_INVALID_PARAMETER},
            fresh_snapshot_pids=[101, 102],
            fresh_first_fails=True,
        )
        scan = self._scan(kernel)
        self.assertFalse(scan.complete)
        with self.assertRaises(ProcessCheckError):
            self._guard(kernel)

    def test_process_exited_during_image_lookup_is_natural_when_corroborated(self):
        for code in (processes._WINDOWS_ERROR_INVALID_HANDLE,
                     processes._WINDOWS_ERROR_INVALID_PARAMETER):
            with self.subTest(code=code):
                kernel = _FakeWinKernel(
                    [101, 102], query_errors={102: code}, exited_pids={102},
                )
                scan = self._scan(kernel)
                self.assertTrue(scan.complete)
                self.assertIsNone(scan.reason)
                self._guard(kernel)

    def test_invalid_handle_and_network_error_are_never_proof_of_exit(self):
        for code in (processes._WINDOWS_ERROR_INVALID_HANDLE,
                     processes._WINDOWS_ERROR_BAD_REM_ADAP,
                     processes._WINDOWS_ERROR_NETWORK_ACCESS_DENIED,
                     processes._WINDOWS_ERROR_INSUFFICIENT_BUFFER,
                     processes._WINDOWS_ERROR_PROC_NOT_FOUND,
                     8):
            with self.subTest(code=code):
                kernel = _FakeWinKernel(
                    [101, 102], open_errors={102: code},
                    fresh_snapshot_pids=[101],
                )
                scan = self._scan(kernel)
                self.assertFalse(scan.complete)
                self.assertIn(f"OpenProcess failed (error {code})", scan.reason)
                with self.assertRaises(ProcessCheckError):
                    self._guard(kernel)

    def test_query_failure_with_still_active_handle_is_incomplete(self):
        kernel = _FakeWinKernel(
            [101, 102], query_errors={102: processes._WINDOWS_ERROR_INVALID_HANDLE},
            exit_codes={102: processes._WINDOWS_STILL_ACTIVE},
        )
        scan = self._scan(kernel)
        self.assertFalse(scan.complete)
        self.assertIn("image query failed", scan.reason)
        with self.assertRaises(ProcessCheckError):
            self._guard(kernel)

    def test_unexpected_image_query_error_is_incomplete(self):
        kernel = _FakeWinKernel([101, 102], query_errors={102: 8})
        scan = self._scan(kernel)
        self.assertFalse(scan.complete)
        self.assertIn("image query failed (error 8)", scan.reason)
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
        original_isabs = os.path.isabs
        self.posix_abs = mock.patch.object(
            os.path, "isabs",
            lambda value: value.startswith("/") or original_isabs(value) or (len(value) >= 3 and value[1] == ":"),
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

    def test_loads_libproc_with_errno_support(self):
        fake = _FakeMacLibproc([1], {})
        fake.proc_listallpids = _Fn(fake.proc_listallpids)
        fake.proc_pidpath = _Fn(fake.proc_pidpath)
        with mock.patch("ctypes.CDLL", return_value=fake) as cdll:
            processes._load_macos_libproc()
        self.assertTrue(cdll.call_args.kwargs.get("use_errno"))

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

    def test_first_call_failure_does_not_use_uninitialized_values(self):
        class FirstCallFails(_FakeMacLibproc):
            def proc_pidpath(self, pid, buffer, size):
                ctypes.set_errno(processes._MACOS_EACCES)
                return 0
        libproc = FirstCallFails([101, 102], {101: "/usr/bin/python"})
        scan = self._scan(libproc)
        self.assertFalse(scan.complete)
        self.assertIn("2 process image(s) could not be inspected", scan.reason)
        with self.assertRaises(ProcessCheckError):
            self._guard(libproc)

    def test_subsequent_failure_does_not_reuse_previous_path_buffer(self):
        class LaterFails(_FakeMacLibproc):
            def proc_pidpath(self, pid, buffer, size):
                if pid == 102:
                    ctypes.set_errno(processes._MACOS_ESRCH)
                    return 0
                return super().proc_pidpath(pid, buffer, size)
        exe = str(self.root / "Game")
        libproc = LaterFails([101, 102], {101: exe})
        scan = self._scan(libproc)
        self.assertTrue(scan.complete)
        self.assertEqual([item.pid for item in scan.matches], [101])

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

    def _maps_with_paths(self, paths):
        return "".join(
            f"7f000000-7f001000 r--p 00000000 08:01 1 {path}\n"
            for path in paths
        ).encode("utf-8")

    def test_read_permission_error_is_incomplete_with_partial_matches(self):
        exe = self.root / "Game.exe"
        proc, patchers = self._fake_proc({"201": str(exe), "202": str(exe)})
        real_readlink = patchers[1].new
        def deny(path, *args, **kwargs):
            if Path(path) == proc / "202" / "exe":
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

    def test_missing_maps_while_process_exists_is_incomplete(self):
        exe = self.root / "Game.exe"
        proc, patchers = self._fake_proc({"401": str(exe)})
        (proc / "401" / "stat").write_bytes(b"401 (Game) S 1 1 1 0 -1\n")
        (proc / "401" / "cmdline").write_bytes(
            b"/usr/bin/wine\x00" + str(exe).encode() + b"\x00"
        )
        real_open = Path.open
        def missing_maps(path, *args, **kwargs):
            if path.name == "maps":
                raise FileNotFoundError(errno.ENOENT, "no maps")
            return real_open(path, *args, **kwargs)
        with patchers[0], patchers[1], mock.patch.object(Path, "open", missing_maps):
            scan = scan_running_game_processes(
                self.root,
                processes=lambda: processes._iter_proc_processes(proc),
            )
        self.assertFalse(scan.complete)
        self.assertIn("proc file missing while the process still exists", scan.reason)
        self.assertEqual([item.pid for item in scan.matches], [401])

    def test_process_disappearing_during_inspection_is_natural(self):
        exe = self.root / "Game.exe"
        proc, patchers = self._fake_proc({"501": str(exe)})
        (proc / "501" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        real_open = Path.open
        def vanished(path, *args, **kwargs):
            if path.name == "maps":
                import shutil
                shutil.rmtree(proc / "501")
                raise FileNotFoundError(errno.ENOENT, "gone")
            return real_open(path, *args, **kwargs)
        with patchers[0], patchers[1], mock.patch.object(Path, "open", vanished):
            scan = scan_running_game_processes(
                self.root,
                processes=lambda: processes._iter_proc_processes(proc),
            )
        self.assertTrue(scan.complete)
        self.assertIsNone(scan.reason)

    def test_unexpected_read_error_is_incomplete(self):
        exe = self.root / "Game.exe"
        proc, patchers = self._fake_proc({"601": str(exe)})
        real_open = Path.open
        def broken(path, *args, **kwargs):
            if path.name == "cmdline":
                raise OSError(errno.EIO, "I/O error")
            return real_open(path, *args, **kwargs)
        with patchers[0], patchers[1], mock.patch.object(Path, "open", broken):
            scan = scan_running_game_processes(
                self.root,
                processes=lambda: processes._iter_proc_processes(proc),
            )
        self.assertFalse(scan.complete)
        self.assertIn("cannot read", scan.reason)
        self.assertEqual([item.pid for item in scan.matches], [601])

    def test_4097_mappings_with_game_path_last_is_incomplete(self):
        exe = "/usr/bin/wine"
        proc, patchers = self._fake_proc({"701": exe})
        (proc / "701" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        (proc / "701" / "maps").write_bytes(
            self._maps_with_paths(
                [f"/usr/lib/lib-{index}.so" for index in range(4097)]
            )
        )
        with patchers[0], patchers[1]:
            scan = scan_running_game_processes(
                self.root,
                processes=lambda: processes._iter_proc_processes(proc),
            )
        self.assertFalse(scan.complete)
        self.assertIn("mapping list exceeded the inspection limit", scan.reason)

    def test_partial_match_followed_by_truncation_is_incomplete(self):
        exe = self.root / "Game.exe"
        proc, patchers = self._fake_proc({"801": str(exe), "802": "/usr/bin/wine"})
        (proc / "801" / "stat").write_bytes(b"801 (Game) S 1 1 1 0 -1\n")
        (proc / "802" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        (proc / "802" / "maps").write_bytes(
            self._maps_with_paths(
                [f"/usr/lib/lib-{index}.so" for index in range(4097)]
            )
        )
        real_open = Path.open
        def only_802_maps(path, *args, **kwargs):
            if path.name == "maps" and path.parent.name == "801":
                raise FileNotFoundError(errno.ENOENT, "gone")
            return real_open(path, *args, **kwargs)
        with patchers[0], patchers[1], mock.patch.object(Path, "open", only_802_maps):
            scan = scan_running_game_processes(
                self.root,
                processes=lambda: processes._iter_proc_processes(proc),
            )
            self.assertFalse(scan.complete)
            self.assertEqual([item.pid for item in scan.matches], [801])
            with self.assertRaises(ProcessCheckError) as ctx:
                ensure_game_not_running(
                    self.root,
                    processes=lambda: processes._iter_proc_processes(proc),
                )
            self.assertFalse(ctx.exception.complete)
            self.assertEqual([item.pid for item in ctx.exception.matches], [801])

    def _write_large_maps(self, path: Path, *, padding_bytes: int,
                          game_path: str | None = None) -> None:
        line = f"7f000000-7f001000 r--p 00000000 08:01 1 /usr/lib/block.so\n"
        repeats = padding_bytes // len(line.encode("utf-8"))
        with path.open("wb") as handle:
            for _ in range(repeats):
                handle.write(line.encode("utf-8"))
            if game_path is not None:
                handle.write(
                    f"7f100000-7f101000 r--p 00000000 08:01 2 {game_path}\n".encode()
                )

    def test_mapping_larger_than_8_mib_with_game_mapping_at_end_is_incomplete(self):
        exe = "/usr/bin/wine"
        game = str(self.root / "Game.exe")
        proc, patchers = self._fake_proc({"901": exe})
        (proc / "901" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        self._write_large_maps(
            proc / "901" / "maps", padding_bytes=8 * 1024 * 1024 + 4096,
            game_path=game,
        )
        with patchers[0], patchers[1]:
            scan = scan_running_game_processes(
                self.root,
                processes=lambda: processes._iter_proc_processes(proc),
            )
        self.assertFalse(scan.complete)
        self.assertIn("exceeded the inspection limit", scan.reason)
        self.assertEqual(scan.matches, ())

    def test_exact_maps_boundary_is_complete(self):
        exe = str(self.root / "Game.exe")
        game = str(self.root / "Game.exe")
        proc, patchers = self._fake_proc({"902": exe})
        (proc / "902" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        line = b"7f000000-7f001000 r--p 00000000 08:01 1 /usr/lib/block.so\n"
        limit = 8 * 1024 * 1024
        game_line = (
            f"7f100000-7f101000 r--p 00000000 08:01 2 {game}\n".encode()
        )
        repeats = (limit - len(game_line)) // len(line)
        with (proc / "902" / "maps").open("wb") as handle:
            handle.write(line * repeats)
            handle.write(game_line)
        self.assertLessEqual(len(game_line) + repeats * len(line), limit)
        with patchers[0], patchers[1]:
            scan = scan_running_game_processes(
                self.root,
                processes=lambda: processes._iter_proc_processes(proc),
            )
        self.assertTrue(scan.complete)
        self.assertEqual([item.pid for item in scan.matches], [902])

    def test_missing_maps_does_not_imply_process_exit_when_stat_disappears(self):
        exe = str(self.root / "Game.exe")
        proc, patchers = self._fake_proc({"903": exe})
        real_open = Path.open
        def vanished(path, *args, **kwargs):
            if path.name == "maps":
                import shutil
                shutil.rmtree(proc / "903")
                raise FileNotFoundError(errno.ENOENT, "gone")
            return real_open(path, *args, **kwargs)
        with patchers[0], patchers[1], mock.patch.object(Path, "open", vanished):
            scan = scan_running_game_processes(
                self.root,
                processes=lambda: processes._iter_proc_processes(proc),
            )
        self.assertTrue(scan.complete)
        self.assertIsNone(scan.reason)

    def test_maps_permission_failure_is_incomplete_with_partial_match(self):
        exe = str(self.root / "Game.exe")
        proc, patchers = self._fake_proc({"904": "/usr/bin/wine", "905": exe})
        (proc / "904" / "cmdline").write_bytes(
            b"/usr/bin/wine\x00" + str(exe).encode() + b"\x00"
        )
        (proc / "905" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        (proc / "904" / "maps").write_bytes(self._maps_with_paths(["/usr/lib/a.so"]))
        real_open = Path.open
        def deny_maps(path, *args, **kwargs):
            if path.name == "maps" and path.parent.name == "905":
                raise PermissionError(errno.EACCES, "denied")
            return real_open(path, *args, **kwargs)
        with patchers[0], patchers[1], mock.patch.object(Path, "open", deny_maps):
            scan = scan_running_game_processes(
                self.root,
                processes=lambda: processes._iter_proc_processes(proc),
            )
        self.assertFalse(scan.complete)
        self.assertEqual([item.pid for item in scan.matches], [905] if os.name == "nt" else [904, 905])

    def test_maps_unexpected_read_error_is_incomplete_with_partial_match(self):
        exe = str(self.root / "Game.exe")
        proc, patchers = self._fake_proc({"906": exe})
        (proc / "906" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        real_open = Path.open
        def broken_maps(path, *args, **kwargs):
            if path.name == "cmdline":
                return real_open(path, *args, **kwargs)
            if path.name == "maps":
                raise OSError(errno.EIO, "I/O error")
            return real_open(path, *args, **kwargs)
        with patchers[0], patchers[1], mock.patch.object(Path, "open", broken_maps):
            scan = scan_running_game_processes(
                self.root,
                processes=lambda: processes._iter_proc_processes(proc),
            )
        self.assertFalse(scan.complete)
        self.assertEqual([item.pid for item in scan.matches], [906])

    def test_proc_iterdir_failure_is_unavailable(self):
        with self.assertRaises(ProcessCheckError):
            ensure_game_not_running(
                self.root,
                processes=lambda: processes._iter_proc_processes(
                    self.base / "missing-proc"
                ),
            )


class ProductionProviderOverrideTests(unittest.TestCase):
    def test_former_test_override_cannot_bypass_a_failing_real_provider(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        with (
            mock.patch.dict(
                os.environ, {"MOONANCHOR_TEST_PROCESS_PROVIDER": "empty-complete"}
            ),
            mock.patch.object(
                processes, "iter_running_processes",
                side_effect=ProcessCheckError("cannot enumerate"),
            ),
        ):
            with self.assertRaises(ProcessCheckError) as ctx:
                ensure_game_not_running(root)
            self.assertIn("cannot enumerate", str(ctx.exception))
            # Unavailable real provider fails closed despite the env var.
            with self.assertRaises(ProcessCheckError) as scan_err:
                scan_running_game_processes(root)
            self.assertIn("cannot enumerate", str(scan_err.exception))

    def test_former_test_override_cannot_make_a_real_match_disappear(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        with (
            mock.patch.dict(
                os.environ, {"MOONANCHOR_TEST_PROCESS_PROVIDER": "empty-complete"}
            ),
            mock.patch.object(
                processes, "iter_running_processes",
                return_value=((999, str(root / "Game.exe")),),
            ),
        ):
            scan = scan_running_game_processes(root)
            self.assertTrue(scan.complete)
            self.assertEqual([item.pid for item in scan.matches], [999])
            with self.assertRaises(ProcessCheckError):
                ensure_game_not_running(root)


if __name__ == "__main__":
    unittest.main()
