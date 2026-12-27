"""Synthetic regression fixtures for Doctor and installation guards."""
import ctypes
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from moonanchor import AssetBundle
from moonanchor import cli, doctor, processes
from moonanchor.cache import AssetCache
from tests.test_doctor import DoctorTestCase
from tests.test_process_contract import _FakeWinKernel


class SyntheticRegressions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)

    def test_windows_denial_requires_complete_root_evidence(self):
        root = self.base / "game"
        root.mkdir()
        def scan(name, inventory):
            kernel = _FakeWinKernel([100], open_errors={100: 5})
            original = kernel._fill
            def fill(entry):
                result = original(entry)
                entry._obj.szExeFile = name
                return result
            kernel._fill = fill
            with (
                mock.patch.object(processes.sys, "platform", "win32"),
                mock.patch("ctypes.WinDLL", return_value=kernel, create=True),
                mock.patch.object(ctypes, "get_last_error", kernel.get_last_error, create=True),
                mock.patch.object(processes, "_windows_root_names", return_value=inventory),
            ):
                return processes.scan_running_game_processes(
                    root, processes=lambda: processes._iter_windows_processes(root)
                )
        self.assertTrue(scan("csrss.exe", {"game.exe"}).complete)
        self.assertTrue(scan("System", {"game.exe"}).complete)
        self.assertFalse(scan("csrss.exe", {"csrss.exe"}).complete)
        self.assertFalse(scan("csrss.exe", None).complete)
        self.assertFalse(scan("other.exe", {"game.exe"}).complete)
        self.assertFalse(scan("", {"game.exe"}).complete)

    def test_linux_denied_exe_does_not_hide_later_evidence(self):
        proc = self.base / "proc"
        root = self.base / "game"
        root.mkdir()
        for pid in (101, 102):
            entry = proc / str(pid)
            entry.mkdir(parents=True)
            (entry / "cmdline").write_bytes(b"other\0")
        real_readlink = os.readlink
        def readlink(path, *args, **kwargs):
            if Path(path) == proc / "101" / "exe":
                raise PermissionError("denied")
            if Path(path) == proc / "102" / "exe":
                return str(root / "Game.exe")
            return real_readlink(path, *args, **kwargs)
        with mock.patch.object(os, "readlink", readlink):
            result = processes.scan_running_game_processes(
                root, processes=lambda: processes._iter_proc_processes(proc)
            )
        self.assertFalse(result.complete)
        self.assertEqual([item.pid for item in result.matches], [102])

    def test_cache_streams_and_checks_independent_bundles(self):
        cache = AssetCache(self.base / "cache")
        cache.write_asset("Record/A.uasset", AssetBundle({"A.uasset": b"a" * 2000000}))
        cache.write_asset("Record/B.uasset", AssetBundle({"B.uasset": b"broken"}))
        index = cache._load_index()
        index["assets"]["Record/A.uasset"]["digest"] = "0" * 64
        cache._write_index(index)
        bad_digest = index["assets"]["Record/B.uasset"]["files"]["B.uasset"]["sha256"]
        cache._blob_path(bad_digest).write_bytes(b"bad")
        original = Path.open
        sizes = []
        class BoundedReader:
            def __init__(self, handle): self.handle = handle
            def __enter__(self): return self
            def __exit__(self, *args): self.handle.close()
            def read(self, size):
                sizes.append(size)
                return self.handle.read(size)
        def opened(path, *args, **kwargs):
            handle = original(path, *args, **kwargs)
            return BoundedReader(handle) if "blobs" in path.parts else handle
        with mock.patch.object(Path, "open", opened):
            result = cache.verify()
        self.assertFalse(result.complete)
        self.assertEqual(result.bundle_digest_mismatches, 1)
        self.assertTrue(sizes)
        self.assertLessEqual(max(sizes), 65536)

    def test_shared_small_blob_read_once(self):
        cache = AssetCache(self.base / "cache")
        for n in range(4):
            cache.write_asset(f"Record/{n}.uasset", AssetBundle({"A.uasset": b"shared"}))
        original = Path.open
        reads = []
        def opened(path, *args, **kwargs):
            if "blobs" in path.parts: reads.append(path)
            return original(path, *args, **kwargs)
        with mock.patch.object(Path, "open", opened):
            self.assertTrue(cache.verify().complete)
        self.assertEqual(len(reads), 1)

    def test_backup_measurement_prunes_junctions(self):
        root = self.base / "state"
        (root / "junction").mkdir(parents=True)
        (root / "junction" / "outside").write_bytes(b"excluded")
        (root / "inside").write_bytes(b"yes")
        original = Path.is_junction
        with mock.patch.object(Path, "is_junction",
                               lambda p: p.name == "junction" or original(p)):
            self.assertEqual(doctor._measure_directory(root, None), (3, True, None))
            self.assertFalse(doctor._measure_directory(root / "junction", None)[1])

    def test_cli_running_game_is_not_ready(self):
        fixture = DoctorTestCase()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.state.mkdir()
        fixture.write_cached_asset()
        env = dict(fixture.env, MOONANCHOR_RECORD_CACHE=str(fixture.cache))
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(doctor, "_tool_version", return_value=("0.2.3", None)),
            mock.patch.object(processes, "iter_running_processes") as provider,
            mock.patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            args = ["doctor", "--game-root", str(fixture.root), "--state-dir",
                    str(fixture.state), "--repak", str(fixture.repak)]
            provider.return_value = ()
            self.assertEqual(cli.main(args), 0)
            output.seek(0)
            output.truncate()
            provider.return_value = ((123, str(fixture.root / "Game.exe")),)
            status = cli.main(args)
        self.assertEqual(status, 1)
        self.assertIn("running process(es): 123", output.getvalue())
        self.assertIn("Not ready", output.getvalue())


if __name__ == "__main__":
    unittest.main()
