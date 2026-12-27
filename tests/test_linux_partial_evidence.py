"""Linux partial mapping evidence and mixed-process enumeration regressions.

These tests use deterministic simulated /proc trees so they run natively on
Linux and identically on other hosts (simulated provider). No actual game
installation or process is touched.
"""
from __future__ import annotations

from contextlib import ExitStack
import errno
import os
import posixpath
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import moonanchor.processes as processes
from moonanchor.processes import ProcessCheckError, scan_running_game_processes


class LinuxPartialEvidenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = "/game"
        self.game = "/game/Game.exe"
        self.wine = "/usr/bin/wine"

    def _make_proc(self, pids):
        proc = self.base / "proc"
        for pid in pids:
            (proc / str(pid)).mkdir(parents=True, exist_ok=True)
            (proc / str(pid) / "stat").write_bytes(
                f"{pid} (wine) S 1 1 1 0 -1\n".encode()
            )
        real_readlink = os.readlink
        real_is_symlink = Path.is_symlink
        links = {str(proc / str(pid) / "exe"): self.wine for pid in pids}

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

    def _maps(self, *paths):
        return "".join(
            f"7f000000-7f001000 r--p 00000000 08:01 1 {path}\n"
            for path in paths
        ).encode("utf-8")

    def _run(self, proc, patchers, *, open_patch=None):
        stack = ExitStack()
        for p in patchers:
            stack.enter_context(p)
        if open_patch is not None:
            stack.enter_context(mock.patch.object(Path, "open", open_patch))
        # Simulate Linux path semantics on non-Linux hosts.
        stack.enter_context(
            mock.patch.object(processes, "_normalize_path", posixpath.normpath)
        )
        stack.enter_context(
            mock.patch.object(
                processes,
                "_is_within",
                lambda c, r: posixpath.commonpath([c, r]) == r,
            )
        )
        with stack:
            return scan_running_game_processes(
                self.root,
                processes=lambda: processes._iter_proc_processes(proc),
            )

    def _failing_open(self, target_pid, exc_factory):
        real_open = Path.open

        def opener(path, *args, **kwargs):
            if path.name == "maps" and path.parent.name == target_pid:
                raise exc_factory()
            return real_open(path, *args, **kwargs)

        return opener

    def test_01_game_mapping_followed_by_file_not_found(self):
        proc, patchers = self._make_proc([101])
        (proc / "101" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        real_open = Path.open

        def failing(path, *args, **kwargs):
            if path.name == "maps" and path.parent.name == "101":
                game = self._maps(self.game)
                class PartialMaps:
                    def __enter__(self): return self
                    def __exit__(self, *a): return False
                    def read(self, size):
                        if not getattr(self, "done", False):
                            self.done = True
                            return game
                        raise FileNotFoundError(errno.ENOENT, "process vanished")
                return PartialMaps()
            return real_open(path, *args, **kwargs)

        scan = self._run(proc, patchers, open_patch=failing)
        self.assertEqual([item.pid for item in scan.matches], [101])
        self.assertFalse(scan.complete)
        self.assertIn("proc file missing while the process still exists", scan.reason)

    def test_02_game_mapping_followed_by_permission_error(self):
        proc, patchers = self._make_proc([102])
        (proc / "102" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        real_open = Path.open
        game = self._maps(self.game)

        def failing(path, *args, **kwargs):
            if path.name == "maps" and path.parent.name == "102":
                class PartialMaps:
                    def __enter__(self): return self
                    def __exit__(self, *a): return False
                    def read(self, size):
                        if not getattr(self, "done", False):
                            self.done = True
                            return game
                        raise PermissionError(errno.EACCES, "denied mid-read")
                return PartialMaps()
            return real_open(path, *args, **kwargs)

        scan = self._run(proc, patchers, open_patch=failing)
        self.assertEqual([item.pid for item in scan.matches], [102])
        self.assertFalse(scan.complete)
        self.assertIn("denied mid-read", scan.reason)

    def test_03_game_mapping_followed_by_unexpected_os_error(self):
        proc, patchers = self._make_proc([103])
        (proc / "103" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        real_open = Path.open
        game = self._maps(self.game)

        def failing(path, *args, **kwargs):
            if path.name == "maps" and path.parent.name == "103":
                class PartialMaps:
                    def __enter__(self): return self
                    def __exit__(self, *a): return False
                    def read(self, size):
                        if not getattr(self, "done", False):
                            self.done = True
                            return game
                        raise OSError(errno.EIO, "I/O error mid-read")
                return PartialMaps()
            return real_open(path, *args, **kwargs)

        scan = self._run(proc, patchers, open_patch=failing)
        self.assertEqual([item.pid for item in scan.matches], [103])
        self.assertFalse(scan.complete)
        self.assertIn("I/O error mid-read", scan.reason)

    def test_04_first_process_incomplete_second_has_game_mapping(self):
        proc, patchers = self._make_proc([201, 202])
        (proc / "201" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        (proc / "202" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        (proc / "202" / "maps").write_bytes(self._maps("/usr/lib/a.so", self.game))
        opener = self._failing_open("201", lambda: PermissionError(errno.EACCES, "denied"))
        scan = self._run(proc, patchers, open_patch=opener)
        self.assertEqual([item.pid for item in scan.matches], [202])
        self.assertFalse(scan.complete)
        self.assertIn("201", scan.reason)
        self.assertIn("denied", scan.reason)
        with (
            ExitStack() as stack,
            self.assertRaises(ProcessCheckError) as ctx,
        ):
            for patcher in patchers:
                stack.enter_context(patcher)
            stack.enter_context(
                mock.patch.object(processes, "_normalize_path", posixpath.normpath)
            )
            stack.enter_context(
                mock.patch.object(
                    processes, "_is_within",
                    lambda c, r: posixpath.commonpath([c, r]) == r,
                )
            )
            stack.enter_context(mock.patch.object(Path, "open", opener))
            processes.ensure_game_not_running(
                self.root, processes=lambda: processes._iter_proc_processes(proc)
            )
        self.assertFalse(ctx.exception.complete)
        self.assertEqual([item.pid for item in ctx.exception.matches], [202])

    def test_05_first_process_game_mapping_second_incomplete(self):
        proc, patchers = self._make_proc([301, 302])
        (proc / "301" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        (proc / "301" / "maps").write_bytes(self._maps(self.game))
        (proc / "302" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        (proc / "302" / "maps").write_bytes(self._maps("/usr/lib/a.so"))
        opener = self._failing_open("302", lambda: OSError(errno.EIO, "EIO 302"))
        scan = self._run(proc, patchers, open_patch=opener)
        self.assertEqual([item.pid for item in scan.matches], [301])
        self.assertFalse(scan.complete)
        self.assertIn("302", scan.reason)
        self.assertIn("EIO 302", scan.reason)

    def test_06_multiple_incomplete_processes_with_separate_reasons(self):
        proc, patchers = self._make_proc([401, 402, 403])
        for pid in ("401", "402", "403"):
            (proc / pid / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        (proc / "403" / "maps").write_bytes(self._maps(self.game))
        real_open = Path.open

        def opener(path, *args, **kwargs):
            if path.name == "maps" and path.parent.name == "401":
                raise PermissionError(errno.EACCES, "denied 401")
            if path.name == "maps" and path.parent.name == "402":
                raise OSError(errno.EIO, "EIO 402")
            return real_open(path, *args, **kwargs)

        scan = self._run(proc, patchers, open_patch=opener)
        self.assertEqual([item.pid for item in scan.matches], [403])
        self.assertFalse(scan.complete)
        self.assertIn("denied 401", scan.reason)
        self.assertIn("EIO 402", scan.reason)

    def test_07_process_disappears_before_any_mapping_is_read(self):
        proc, patchers = self._make_proc([501])
        (proc / "501" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        real_open = Path.open

        def vanish(path, *args, **kwargs):
            if path.name == "maps" and path.parent.name == "501":
                import shutil
                shutil.rmtree(proc / "501")
                raise FileNotFoundError(errno.ENOENT, "gone")
            return real_open(path, *args, **kwargs)

        scan = self._run(proc, patchers, open_patch=vanish)
        self.assertTrue(scan.complete)
        self.assertIsNone(scan.reason)
        self.assertEqual(scan.matches, ())

    def test_08_all_processes_inspectable(self):
        proc, patchers = self._make_proc([601, 602])
        (proc / "601" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        (proc / "602" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        (proc / "601" / "maps").write_bytes(self._maps("/usr/lib/a.so"))
        (proc / "602" / "maps").write_bytes(self._maps(self.game))
        scan = self._run(proc, patchers)
        self.assertTrue(scan.complete)
        self.assertIsNone(scan.reason)
        self.assertEqual([item.pid for item in scan.matches], [602])

    def test_09_mapping_path_limit_remains_enforced(self):
        proc, patchers = self._make_proc([701, 702])
        for pid in ("701", "702"):
            (proc / pid / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        (proc / "701" / "maps").write_bytes(
            self._maps(*[f"/usr/lib/block-{i}.so" for i in range(4097)])
        )
        (proc / "702" / "maps").write_bytes(self._maps(self.game))
        scan = self._run(proc, patchers)
        self.assertEqual([item.pid for item in scan.matches], [702])
        self.assertFalse(scan.complete)
        self.assertIn("mapping list exceeded", scan.reason)

    def test_10_8_mib_limit_remains_enforced_and_continues_enumeration(self):
        proc, patchers = self._make_proc([801, 802])
        for pid in ("801", "802"):
            (proc / pid / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        line = b"7f000000-7f001000 r--p 00000000 08:01 1 /usr/lib/block.so\n"
        with (proc / "801" / "maps").open("wb") as handle:
            handle.write(line * ((8 * 1024 * 1024 // len(line)) + 10))
        (proc / "802" / "maps").write_bytes(self._maps(self.game))
        scan = self._run(proc, patchers)
        self.assertEqual([item.pid for item in scan.matches], [802])
        self.assertFalse(scan.complete)
        self.assertIn("exceeded the inspection limit", scan.reason)

    def test_11_confirmed_disappearance_after_game_mapping_preserves_match(self):
        """Process exits mid-read: evidence survives and scan stays incomplete."""
        proc, patchers = self._make_proc([1101])
        (proc / "1101" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        real_open = Path.open
        game = self._maps(self.game)

        class VanishingMaps:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, size):
                if not getattr(self, "done", False):
                    self.done = True
                    return game
                import shutil
                shutil.rmtree(proc / "1101")
                raise FileNotFoundError(errno.ENOENT, "gone")

        def opener(path, *args, **kwargs):
            if path.name == "maps" and path.parent.name == "1101":
                return VanishingMaps()
            return real_open(path, *args, **kwargs)

        scan = self._run(proc, patchers, open_patch=opener)
        self.assertEqual([item.pid for item in scan.matches], [1101])
        self.assertFalse(scan.complete)
        self.assertIn("disappeared after partial mapping inspection", scan.reason)
