"""POSIX process-group containment verification tests.

On Linux/macOS the RealPosixContainmentTests class exercises native
start_new_session, killpg and group-membership inspection. On Windows those
tests are skipped with an explicit reason and equivalent deterministic
simulations (SimulatedPosixContainmentTests) verify the exact lifecycle logic
against a fake /proc tree and fake killpg. Simulations are never presented as
native platform verification.
"""
from __future__ import annotations

from contextlib import ExitStack
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import moonanchor.doctor as doctor_module


_NATIVE_POSIX = not sys.platform.startswith("win32")


@unittest.skipUnless(_NATIVE_POSIX, "native POSIX containment requires Linux or macOS")
class RealPosixContainmentTests(unittest.TestCase):
    """Native POSIX verification (skipped on Windows)."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.marker = self.base / "marker.txt"
        self.tag = f"moonanchor-posix-{os.getpid()}-{os.getpid()}"

    def _script(self, mode):
        code = (
            "import os, signal, sys, time\n"
            f"marker = {str(self.marker)!r}\n"
            f"mode = {mode!r}\n"
            "def spawn(grandchild=False):\n"
            "    pid = os.fork()\n"
            "    if pid == 0:\n"
            "        if grandchild:\n"
            "            gp = os.fork()\n"
            "            if gp == 0:\n"
            "                with open(marker, 'a') as h: h.write(f'grandchild {os.getpid()}\\n')\n"
            "                time.sleep(60)\n"
            "                os._exit(0)\n"
            "        with open(marker, 'a') as h: h.write(f'child {os.getpid()}\\n')\n"
            "        time.sleep(60)\n"
            "        os._exit(0)\n"
            "    return pid\n"
            "if mode == 'normal':\n"
            "    sys.stdout.write('repak 0.2.3\\n'); sys.stdout.flush()\n"
            "    os._exit(0)\n"
            "if mode == 'one':\n"
            "    spawn()\n"
            "    os._exit(0)\n"
            "if mode == 'three':\n"
            "    spawn(True)\n"
            "    os._exit(0)\n"
            "if mode == 'timeout':\n"
            "    spawn(True)\n"
            "    time.sleep(60)\n"
            "if mode == 'overflow':\n"
            "    spawn()\n"
            "    sys.stdout.write('X' * 20000); sys.stdout.flush()\n"
            "    time.sleep(60)\n"
            "if mode == 'root_exits':\n"
            "    spawn()\n"
            "    os._exit(0)\n"
        )
        script = self.base / "probe.py"
        script.write_text(f"#!{sys.executable}\n" + code, encoding="utf-8")
        script.chmod(0o700)
        return script

    def _run(self, mode):
        script = self._script(mode)
        env = dict(os.environ)
        env["PATH"] = env.get("PATH", "")
        before = set(threading.enumerate())
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(doctor_module, "_TOOL_TIMEOUT_SECONDS", 1.5),
        ):
            result = doctor_module._tool_version(str(script), env=env)
        leaked = [
            t.name for t in threading.enumerate()
            if t not in before and t.is_alive()
            and "bounded_stream_read" in getattr(t, "_target", lambda: None).__name__
        ]
        pids = []
        if self.marker.exists():
            for line in self.marker.read_text(encoding="utf-8").splitlines():
                try:
                    pids.append(int(line.split()[1]))
                except (IndexError, ValueError):
                    pass
        outcomes = {}
        for pid in pids:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                outcomes[pid] = "terminated"
            except OSError:
                outcomes[pid] = "inspection-unavailable"
            else:
                outcomes[pid] = "alive"
        return result, outcomes, leaked

    def test_01_normal_child_completion(self):
        result, outcomes, leaked = self._run("normal")
        self.assertEqual(result, ("0.2.3", None))
        self.assertEqual(outcomes, {})
        self.assertEqual(leaked, [])

    def test_02_child_with_one_descendant(self):
        result, outcomes, leaked = self._run("one")
        self.assertIsNone(result[0])
        self.assertTrue(outcomes)
        self.assertNotIn("alive", outcomes.values())
        self.assertNotIn("inspection-unavailable", outcomes.values())
        self.assertEqual(leaked, [])

    def test_03_parent_child_grandchild(self):
        result, outcomes, leaked = self._run("three")
        self.assertIsNone(result[0])
        self.assertGreaterEqual(len(outcomes), 2)
        self.assertTrue(all(v == "terminated" for v in outcomes.values()))
        self.assertEqual(leaked, [])

    def test_04_timeout_with_descendants(self):
        result, outcomes, leaked = self._run("timeout")
        self.assertIn("timed out", result[1] or "")
        self.assertTrue(all(v == "terminated" for v in outcomes.values()))
        self.assertEqual(leaked, [])

    def test_05_output_overflow_with_descendants(self):
        result, outcomes, leaked = self._run("overflow")
        self.assertIn("size limit", result[1] or "")
        self.assertTrue(all(v == "terminated" for v in outcomes.values()))
        self.assertEqual(leaked, [])

    def test_06_root_exits_while_descendant_remains(self):
        result, outcomes, leaked = self._run("root_exits")
        self.assertIsNone(result[0])
        self.assertTrue(outcomes)
        self.assertTrue(all(v == "terminated" for v in outcomes.values()))
        self.assertEqual(leaked, [])


class _FakePosixProcess:
    def __init__(self, pid=4242, stdout=b"repak 0.2.3\n", stderr=b""):
        import io
        self.pid = pid
        self.stdout = io.BytesIO(stdout)
        self.stderr = io.BytesIO(stderr)
        self.returncode = 0
        self.wait_calls = 0

    def wait(self, timeout=None):
        self.wait_calls += 1
        return 0

    def poll(self):
        return 0


class SimulatedPosixContainmentTests(unittest.TestCase):
    """Deterministic simulation of POSIX containment (not native verification)."""

    def _context(self, *, members=(), killpg_error=None, group_mismatch=False,
                 stat_error=None, wait_error=None, pipe_close_error=None):
        process = _FakePosixProcess()
        leader = process.pid
        stack = ExitStack()
        stack.enter_context(mock.patch.object(doctor_module.sys, "platform", "linux"))
        stack.enter_context(
            mock.patch.object(
                doctor_module.os, "getpgid",
                return_value=leader + 1 if group_mismatch else leader,
                create=True,
            )
        )
        calls = []

        def killpg(pgid, sig):
            calls.append((pgid, sig))
            if killpg_error is not None:
                raise killpg_error
            return None

        def kill(pid, sig):
            raise ProcessLookupError("gone")

        stack.enter_context(
            mock.patch.object(doctor_module.os, "killpg", killpg, create=True)
        )
        stack.enter_context(
            mock.patch.object(doctor_module.os, "kill", kill, create=True)
        )
        if wait_error is not None:
            stack.enter_context(
                mock.patch.object(process, "wait", side_effect=wait_error)
            )

        def group_members(gid):
            if stat_error is not None:
                return False, ()
            return True, tuple(members)

        stack.enter_context(
            mock.patch.object(doctor_module, "_posix_group_members", group_members)
        )
        stack.enter_context(
            mock.patch("subprocess.Popen", return_value=process)
        )
        if pipe_close_error is not None:
            orig_close = process.stdout.close
            def bad_close():
                raise OSError("pipe close failed")
            process.stdout.close = bad_close
            self.addCleanup(setattr, process.stdout, "close", orig_close)
        return stack, process, calls, leader

    def test_07_failed_process_group_termination_fails_closed(self):
        stack, process, calls, leader = self._context(
            killpg_error=PermissionError(1, "EPERM")
        )
        with stack:
            _, containment = doctor_module._contained_popen("repak", {"PATH": "/bin"})
            self.assertEqual(containment.leader, leader)
            self.assertFalse(doctor_module._cleanup_contained(process, containment))
        self.assertEqual([c[0] for c in calls], [leader])
        self.assertGreaterEqual(process.wait_calls, 1)

    def test_08_failed_group_membership_inspection_fails_closed(self):
        stack, process, calls, leader = self._context(stat_error=True)
        with stack:
            _, containment = doctor_module._contained_popen("repak", {"PATH": "/bin"})
            self.assertFalse(doctor_module._cleanup_contained(process, containment))
        self.assertEqual(calls[0][0], leader)

    def test_09_surviving_group_member_never_proves_termination(self):
        stack, process, calls, leader = self._context(members=(4249,))
        with stack:
            _, containment = doctor_module._contained_popen("repak", {"PATH": "/bin"})
            self.assertFalse(doctor_module._cleanup_contained(process, containment))
        self.assertEqual(calls[0][0], leader)

    def test_10_successful_cleanup_with_confirmed_group_termination(self):
        stack, process, calls, leader = self._context()
        with stack:
            version, note = doctor_module._tool_version("repak", env={"PATH": "/bin"})
        self.assertEqual(version, "0.2.3")
        self.assertIsNone(note)
        # Exactly one killpg on this leader's PGID, never another group.
        self.assertEqual([c[0] for c in calls], [leader])
        self.assertGreaterEqual(process.wait_calls, 1)

    def test_11_reader_failure_never_allows_version(self):
        class BrokenPipe:
            def read(self, size):
                raise OSError("pipe read failed")
        stack, process, calls, leader = self._context()
        process.stdout = BrokenPipe()
        with stack:
            version, note = doctor_module._tool_version("repak", env={"PATH": "/bin"})
        self.assertIsNone(version)
        self.assertIn("could not be read safely", note)

    def test_12_non_leader_child_cleanup_fails_closed(self):
        stack, process, calls, leader = self._context(group_mismatch=True)
        with stack:
            with self.assertRaises(doctor_module._ContainmentError):
                doctor_module._contained_popen("repak", {"PATH": "/bin"})
        # No killpg was sent to a foreign process group.
        self.assertEqual(calls, [])
        self.assertEqual(process.wait_calls, 1)

    @unittest.skipUnless(
        sys.platform.startswith("linux"),
        "Linux /proc stat group inspection is native on Linux only",
    )
    def test_13_linux_group_membership_inspection(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            leader = 9001
            for pid, pgrp in ((9001, 9001), (9002, 9001), (9003, 9999)):
                entry = proc / str(pid)
                entry.mkdir()
                (entry / "stat").write_text(
                    f"{pid} (my (wine) proc) S 1 {pgrp} 0 0 -1\n", encoding="utf-8"
                )
            confirmed, members = doctor_module._posix_group_members(
                leader, proc_root=proc
            )
            self.assertTrue(confirmed)
            self.assertEqual(members, (9001, 9002))
            # Unreadable stat must fail closed rather than look empty.
            real_open = Path.open
            def deny_stat(path, *args, **kwargs):
                if path.name == "stat":
                    raise PermissionError(13, "denied")
                return real_open(path, *args, **kwargs)
            with mock.patch.object(Path, "open", deny_stat):
                confirmed, members = doctor_module._posix_group_members(
                    leader, proc_root=proc
                )
            self.assertFalse(confirmed)
            self.assertEqual(members, ())
            # A PID that vanished during enumeration is not an inspection failure.
            (proc / "9002" / "stat").unlink()
            confirmed, members = doctor_module._posix_group_members(
                leader, proc_root=proc
            )
            self.assertTrue(confirmed)
            self.assertEqual(members, (9001,))

    def test_14_simulated_linux_group_membership_parser(self):
        """Simulated /proc/stat parser check (not native Linux proof)."""
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            leader = 9001
            for pid, pgrp in ((9001, 9001), (9002, 9001), (9003, 9999)):
                entry = proc / str(pid)
                entry.mkdir()
                (entry / "stat").write_text(
                    f"{pid} (my (wine) proc) S 1 {pgrp} 0 0 -1\n", encoding="utf-8"
                )
            with mock.patch.object(doctor_module.sys, "platform", "linux"):
                confirmed, members = doctor_module._posix_group_members(
                    leader, proc_root=proc
                )
                self.assertTrue(confirmed)
                self.assertEqual(members, (9001, 9002))
                real_open = Path.open
                def deny_stat(path, *args, **kwargs):
                    if path.name == "stat":
                        raise PermissionError(13, "denied")
                    return real_open(path, *args, **kwargs)
                with mock.patch.object(Path, "open", deny_stat):
                    confirmed, members = doctor_module._posix_group_members(
                        leader, proc_root=proc
                    )
                self.assertFalse(confirmed)
                self.assertEqual(members, ())
                (proc / "9002" / "stat").unlink()
                confirmed, members = doctor_module._posix_group_members(
                    leader, proc_root=proc
                )
                self.assertTrue(confirmed)
                self.assertEqual(members, (9001,))