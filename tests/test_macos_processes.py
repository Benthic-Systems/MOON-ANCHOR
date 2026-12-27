import ctypes
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import processes
from moonanchor.processes import (
    ProcessCheckError,
    find_running_game_processes,
    iter_running_processes,
)


class FakeMacLibproc:
    def __init__(self, pids, paths, *, initial=None, write_zero=False):
        self.pids = list(pids)
        self.paths = dict(paths)
        self.initial = len(self.pids) if initial is None else initial
        self.write_zero = write_zero
        self.list_calls = 0

    def proc_listallpids(self, buffer, size):
        self.list_calls += 1
        if buffer is None:
            return self.initial
        if self.write_zero:
            return 0
        capacity = size // ctypes.sizeof(ctypes.c_int)
        count = min(len(self.pids), capacity)
        for index in range(count):
            buffer[index] = self.pids[index]
        return len(self.pids) if len(self.pids) <= capacity else capacity

    def proc_pidpath(self, pid, buffer, size):
        if pid not in self.paths:
            return 0
        value = self.paths[pid]
        if isinstance(value, int):
            return value
        raw = value.encode("utf-8")
        if len(raw) >= size:
            return 0
        ctypes.memmove(buffer, raw, len(raw))
        return len(raw)


def absolute_test_path(name: str) -> str:
    return str(Path.cwd() / "test-fixtures" / name)


class MacProcessGuardTests(unittest.TestCase):
    def test_macos_provider_yields_absolute_process_paths(self):
        current = os.getpid()
        other = current + 1000
        expected = absolute_test_path("Record.app/Contents/MacOS/Record")
        fake = FakeMacLibproc(
            [0, -1, current, other, other + 1],
            {
                current: absolute_test_path("Other.app/Contents/MacOS/Other"),
                other: expected,
                other + 1: "relative/path",
            },
        )
        scan = processes.scan_running_game_processes(
            Path.cwd(),
            processes=lambda: processes._iter_macos_processes(fake),
        )
        self.assertFalse(scan.complete)
        self.assertEqual([item.pid for item in scan.matches], [other])
        self.assertEqual(fake.list_calls, 2)
        # A provider yielding an absolute path is complete and keeps it.
        clean = FakeMacLibproc([other], {other: expected})
        entries = list(processes._iter_macos_processes(clean))
        self.assertEqual(entries, [(other, (expected,))])

    def test_macos_provider_retries_growing_pid_buffer(self):
        class GrowLibproc(FakeMacLibproc):
            def __init__(self):
                super().__init__(
                    [101, 102],
                    {101: absolute_test_path("a"), 102: absolute_test_path("b")},
                    initial=1,
                )
                self.calls = 0

            def proc_listallpids(self, buffer, size):
                if buffer is None:
                    return 1
                capacity = size // ctypes.sizeof(ctypes.c_int)
                if capacity < 2:
                    return capacity
                buffer[0] = 101
                buffer[1] = 102
                return 2

        entries = list(processes._iter_macos_processes(GrowLibproc()))
        self.assertEqual([pid for pid, _ in entries], [101, 102])

    def test_macos_provider_fails_closed_on_enumeration_errors(self):
        initial_zero = FakeMacLibproc([], {}, initial=0)
        with self.assertRaises(ProcessCheckError):
            list(processes._iter_macos_processes(initial_zero))
        write_zero = FakeMacLibproc([1], {}, write_zero=True)
        with self.assertRaises(ProcessCheckError):
            list(processes._iter_macos_processes(write_zero))

    def test_macos_provider_matches_game_root_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "game"
            exe = root / "Record" / "Record.app" / "Contents" / "MacOS" / "Record"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"exe")
            fake = FakeMacLibproc([4242], {4242: str(exe)})
            matches = find_running_game_processes(
                root,
                processes=lambda: processes._iter_macos_processes(fake),
            )
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0].pid, 4242)
            self.assertEqual(matches[0].executable, str(exe))

    def test_macos_libproc_load_failure_is_fail_closed(self):
        with (
            mock.patch("ctypes.util.find_library", return_value=None),
            mock.patch("ctypes.CDLL", side_effect=OSError("missing")),
        ):
            with self.assertRaisesRegex(ProcessCheckError, "libproc"):
                processes._load_macos_libproc()
        with (
            mock.patch("ctypes.util.find_library", return_value="libproc"),
            mock.patch("ctypes.CDLL", return_value=object()),
        ):
            with self.assertRaisesRegex(ProcessCheckError, "libproc"):
                processes._load_macos_libproc()

    def test_iter_running_processes_dispatches_to_macos_provider(self):
        fake_sys = mock.Mock(platform="darwin")
        with (
            mock.patch.object(processes, "sys", fake_sys),
            mock.patch.object(
                processes,
                "_iter_macos_processes",
                return_value=iter([(77, ("/Applications/Record",))]),
            ) as provider,
        ):
            entries = list(iter_running_processes())
        self.assertEqual(entries, [(77, ("/Applications/Record",))])
        provider.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
