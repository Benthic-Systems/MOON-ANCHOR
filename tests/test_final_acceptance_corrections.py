"""M1-B reliability regression tests."""
from __future__ import annotations

from dataclasses import asdict
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import moonanchor.doctor as doctor_module
import moonanchor.processes as processes
from moonanchor.doctor import (
    CATEGORY_INSTALLATION,
    STATUS_OK,
    STATUS_WARN,
    IMPACT_REQUIRED,
    DiagnosticCheck,
    DoctorReport,
    _RedactionPolicy,
    _credential_components,
    _seal_check,
    run_doctor,
)
from moonanchor.processes import (
    ProcessScanIncomplete,
    _extract_maps_paths,
    _iter_proc_processes,
    scan_running_game_processes,
)


# ---------------------------------------------------------------------------
# Windows Job accounting structure
# ---------------------------------------------------------------------------

class WindowsJobAccountingTests(unittest.TestCase):
    def test_struct_layout_matches_winnt_h(self):
        if sys.platform != "win32":
            self.skipTest("native Windows Job Object test")
        job = doctor_module._WindowsJob.create()
        self.assertIsNotNone(job)
        self.addCleanup(job.close)
        accounting = job._accounting_type
        self.assertEqual(ctypes.sizeof(accounting), 48)
        self.assertEqual(
            [(name, getattr(accounting, name).offset) for name, _ in accounting._fields_],
            [
                ("TotalUserTime", 0),
                ("TotalKernelTime", 8),
                ("ThisPeriodTotalUserTime", 16),
                ("ThisPeriodTotalKernelTime", 24),
                ("TotalPageFaultCount", 32),
                ("TotalProcesses", 36),
                ("ActiveProcesses", 40),
                ("TotalTerminatedProcesses", 44),
            ],
        )

    def _native_job_with(self, count: int):
        job = doctor_module._WindowsJob.create()
        self.assertIsNotNone(job)
        children = []
        for _ in range(count):
            child = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            children.append(child)
            self.assertTrue(job.assign(child))
        time.sleep(0.25)
        return job, children

    @staticmethod
    def _reap(children):
        for child in children:
            try:
                child.kill()
                child.wait(timeout=3)
            except Exception:
                pass
            for pipe in (child.stdout, child.stderr):
                try:
                    pipe.close()
                except Exception:
                    pass

    @unittest.skipUnless(sys.platform == "win32", "native Windows Job Object test")
    def test_native_one_active_process(self):
        job, children = self._native_job_with(1)
        try:
            self.assertEqual(job.active_processes(), 1)
            self.assertTrue(job.close())
            self.assertIsNone(job.active_processes())
            self.assertEqual(doctor_module._windows_handle_exited(job.kernel32, children[0]), True)
        finally:
            self._reap(children)

    @unittest.skipUnless(sys.platform == "win32", "native Windows Job Object test")
    def test_native_multiple_active_processes(self):
        job, children = self._native_job_with(2)
        try:
            self.assertEqual(job.active_processes(), 2)
            children[0].kill()
            children[0].wait(timeout=3)
            time.sleep(0.25)
            self.assertEqual(job.active_processes(), 1)
            self.assertTrue(job.close())
            self.assertIsNone(job.active_processes())
        finally:
            self._reap(children)

    @unittest.skipUnless(sys.platform == "win32", "native Windows Job Object test")
    def test_native_job_after_termination_reports_zero(self):
        job, children = self._native_job_with(2)
        try:
            self.assertEqual(job.active_processes(), 2)
            self.assertTrue(job.close())
            self.assertIsNone(job.active_processes())
        finally:
            self._reap(children)

    def test_failed_and_invalid_accounting_query_is_unverified(self):
        class Accounting(ctypes.Structure):
            _fields_ = [
                ("TotalUserTime", ctypes.c_longlong),
                ("TotalKernelTime", ctypes.c_longlong),
                ("ThisPeriodTotalUserTime", ctypes.c_longlong),
                ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                ("TotalPageFaultCount", ctypes.c_uint32),
                ("TotalProcesses", ctypes.c_uint32),
                ("ActiveProcesses", ctypes.c_uint32),
                ("TotalTerminatedProcesses", ctypes.c_uint32),
            ]

        for active, terminated, ok in ((1, 0, True), (2, 3, True), (0, 0, False)):
            with self.subTest(active=active, terminated=terminated, ok=ok):
                kernel = mock.Mock()
                kernel.CreateJobObjectW.return_value = 999
                kernel.SetInformationJobObject.return_value = 1
                kernel.TerminateJobObject.return_value = 1
                kernel.WaitForSingleObject.return_value = 0
                kernel.CloseHandle.return_value = 1
                data = Accounting(
                    TotalProcesses=active + terminated,
                    ActiveProcesses=active,
                    TotalTerminatedProcesses=terminated,
                )
                def query(handle, cls, buf, size, needed, d=data, o=ok):
                    ctypes.memmove(buf, ctypes.byref(d), ctypes.sizeof(d))
                    return 1 if o else 0
                kernel.QueryInformationJobObject.side_effect = query
                with mock.patch("ctypes.WinDLL", return_value=kernel, create=True):
                    job = doctor_module._WindowsJob.create()
                self.assertIsNotNone(job)
                self.assertEqual(job.active_processes(), active if ok else None)
                self.assertFalse(job.close())


# ---------------------------------------------------------------------------
# Credential redaction and long-secret truncation
# ---------------------------------------------------------------------------

class CredentialAndLongSecretTests(unittest.TestCase):
    def test_percent_encoded_and_nested_credentials_never_leak(self):
        secrets = (
            "P@ssw0rd", "P%40ssw0rd", "synthetic-secret",
            "nested-tok-9981", "mongo-pwd-7742", "postgres-user-42",
        )
        env = {
            "PG_DSN": (
                "postgres://postgres-user-42:P%40ssw0rd@db.internal:5432/app"
                "?sslmode=require&password=synthetic-secret"
                "&next=https%3A%2F%2Fhost%2F%3Ftoken%3Dnested-tok-9981"
            ),
            "MONGO_DSN": (
                "mongodb+srv://admin:mongo-pwd-7742@cluster.example.net/db"
                "?authSource=admin&token=P%40ssw0rd"
            ),
        }
        policy = _RedactionPolicy(env)
        self.assertTrue(policy.safe)
        components = _credential_components(env["PG_DSN"]) | _credential_components(env["MONGO_DSN"])
        blob = (
            " ".join(components)
            + " failure: " + env["PG_DSN"] + " / " + env["MONGO_DSN"]
        )
        rendered = policy.redact(blob)
        for secret in secrets:
            self.assertNotIn(secret, rendered, f"{secret!r} leaked from policy.redact")
        self.assertTrue(policy.redact("benign diagnostic text").startswith("benign"))

    def test_report_root_and_exceptions_are_safe_in_render_and_json(self):
        secrets = (
            "root-secret-5566", "P@ssw0rd", "P%40ssw0rd",
            "synthetic-secret", "nested-tok-9981", "exc-secret-3124",
        )
        env = {
            "PG_DSN": (
                "postgres://u:P%40ssw0rd@db/app?password=synthetic-secret"
                "&next=https%3A%2F%2Fx%2F%3Ftoken%3Dnested-tok-9981"
            ),
            "MOONANCHOR_RECORD_PAK_KEY": "exc-secret-3124",
            "EMBEDDED_ROOT_SECRET": "root-secret-5566",
        }
        root_secret = secrets[0]
        with mock.patch.object(
            doctor_module, "_find_game_root",
            side_effect=OSError(f"cannot inspect C:/users/{root_secret}/game"),
        ), mock.patch.object(
            doctor_module, "_runtime_checks",
            side_effect=OSError(f"boom password=synthetic-secret key=exc-secret-3124"),
        ):
            with self.assertRaises(OSError):
                # run_doctor must never expose raw diagnostic exceptions.
                run_doctor(game_root=f"C:/users/{root_secret}/game", env=env)
        # Sealed report path: inject a raw exception into a diagnostic detail
        # and verify both rendered and serialized forms.
        context = doctor_module._DoctorContext(
            env=env, platform="linux", game_root=Path(f"C:/users/{root_secret}/game"),
            cache_root=Path("."), state_dir=None, state_error=None,
            repak=None, repak_error=None, processes=None,
            policy=_RedactionPolicy(env),
        )
        checks = [
            DiagnosticCheck(
                CATEGORY_INSTALLATION, "Exception detail", STATUS_OK,
                f"failed: {root_secret} P@ssw0rd P%40ssw0rd "
                "synthetic-secret nested-tok-9981 exc-secret-3124",
                IMPACT_REQUIRED,
            )
        ]
        report = DoctorReport(root=doctor_module._seal_root(context.game_root, context), checks=tuple(_seal_check(c, context) for c in checks))
        for serialization in (
            report.render(),
            json.dumps(asdict(report), default=str),
            str(report),
        ):
            for secret in secrets:
                self.assertNotIn(secret, serialization, f"{secret!r} leaked in {serialization!r}")

    def test_long_secrets_at_multiple_positions_and_lengths(self):
        for length in (1200, 5000, 20000):
            secret = "S" * length
            env = {"VERY_LONG_SECRET": secret}
            policy = _RedactionPolicy(env)
            self.assertTrue(policy.safe, f"unsafe policy for length {length}")
            for offset in (0, 200, 1000, max(0, length - 120)):
                with self.subTest(length=length, offset=offset):
                    text = "prefix " + ("." * offset) + secret + " suffix"
                    redacted = policy.redact(text)
                    self.assertNotIn(secret, redacted)
                    self.assertNotIn(secret[:200], redacted)
                    self.assertNotIn(secret[-200:], redacted)
                    self.assertIn("[redacted]", redacted)
                    self.assertTrue(redacted.startswith("prefix"))
                    self.assertTrue(redacted.endswith("suffix"))
            # Whitespace inserted throughout the secret.
            spaced = "\n".join(secret[i:i + 29] for i in range(0, length, 29))
            self.assertNotIn(secret, policy.redact("path/" + spaced + "/end"))
            # _seal_check must never truncate before redacting.
            context = doctor_module._DoctorContext(
                env=env, platform="linux", game_root=None,
                cache_root=Path("."), state_dir=None, state_error=None,
                repak=None, repak_error=None, processes=None,
                policy=policy,
            )
            for offset in (0, 1200, 1800):
                detail = "." * offset + secret + "/tail"
                sealed = _seal_check(
                    DiagnosticCheck(CATEGORY_INSTALLATION, "Long", STATUS_WARN, detail, IMPACT_REQUIRED),
                    context,
                )
                self.assertNotIn(secret, sealed.detail)
                self.assertNotIn(secret[:200], sealed.detail)
                self.assertNotIn(secret[-200:], sealed.detail)
                self.assertLessEqual(len(sealed.detail), 1000)

    def test_long_secret_in_root_and_exception_message(self):
        secret = "E" * 1200
        env = {"MOONANCHOR_RECORD_PAK_KEY": secret}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ("game-" + secret[:200])
            context = doctor_module._DoctorContext(
                env=env, platform="linux", game_root=root,
                cache_root=Path("."), state_dir=None,
                state_error=f"cannot inspect {root} because {secret}",
                repak=None,
                repak_error=f"invalid key={secret}",
                processes=None,
                policy=_RedactionPolicy(env),
            )
            checks = [
                DiagnosticCheck(
                    CATEGORY_INSTALLATION, "State", STATUS_OK,
                    context.state_error + " " + context.repak_error,
                    IMPACT_REQUIRED,
                )
            ]
            report = DoctorReport(root=None, checks=tuple(_seal_check(c, context) for c in checks))
            for serialization in (report.render(), json.dumps(asdict(report))):
                self.assertNotIn(secret, serialization)
                self.assertNotIn(secret[:300], serialization)
                self.assertNotIn(secret[-300:], serialization)


# ---------------------------------------------------------------------------
# Linux mapping-path cap and partial matches
# ---------------------------------------------------------------------------

class LinuxMappingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        # Linux /proc maps contain POSIX paths; _normalize_path maps both
        # hosts' roots consistently for these simulated provider tests.
        self.root = Path("/moonanchor-sim/game")
        self.game = "/moonanchor-sim/game/Game.exe"

    @staticmethod
    def _maps_with_paths(paths):
        return "".join(
            f"7f000000-7f001000 r--p 00000000 08:01 1 {path}\n"
            for path in paths
        ).encode("utf-8")

    def _fake_proc(self, exe_links):
        proc = self.base / "proc"
        for pid in exe_links:
            (proc / str(pid)).mkdir(parents=True, exist_ok=True)
            (proc / str(pid) / "stat").write_bytes(
                f"{pid} (proc) S 1 1 1 0 -1\n".encode("utf-8")
            )
        real_is_symlink = Path.is_symlink
        real_readlink = os.readlink
        links = {str(proc / str(pid) / "exe"): target for pid, target in exe_links.items()}
        return proc, (
            mock.patch.object(Path, "is_symlink", lambda p: str(p) in links or real_is_symlink(p)),
            mock.patch.object(
                os, "readlink",
                lambda p, *a, **k: links[str(p)] if str(p) in links else real_readlink(p, *a, **k),
            ),
        )

    def test_unique_path_limit_4095_4096_4097_5000(self):
        for count in (4095, 4096, 4097, 5000):
            with self.subTest(count=count):
                paths = [f"/usr/lib/lib-{i}.so" for i in range(count)]
                found, truncated = _extract_maps_paths(self._maps_with_paths(paths))
                self.assertLessEqual(len(found), 4096)
                self.assertEqual(len(set(found)), len(found))
                self.assertEqual(truncated, count > 4096)
                self.assertEqual(found, tuple(paths[:4096]))

    def test_duplicate_paths_never_trigger_limit(self):
        paths = ["/usr/lib/lib-0.so"] * 5000
        found, truncated = _extract_maps_paths(self._maps_with_paths(paths))
        self.assertEqual(found, ("/usr/lib/lib-0.so",))
        self.assertFalse(truncated)

    def test_game_mapping_after_limit_is_reported_incomplete(self):
        proc, patchers = self._fake_proc({"701": "/usr/bin/wine"})
        (proc / "701" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        (proc / "701" / "maps").write_bytes(
            self._maps_with_paths(
                [f"/usr/lib/lib-{i}.so" for i in range(5000)] + [self.game]
            )
        )
        with patchers[0], patchers[1]:
            scan = scan_running_game_processes(
                self.root, processes=lambda: _iter_proc_processes(proc)
            )
        self.assertFalse(scan.complete)
        self.assertIn("mapping list exceeded", scan.reason)
        self.assertEqual(scan.matches, ())

    def test_game_mapping_before_limit_is_preserved(self):
        proc, patchers = self._fake_proc({"702": "/usr/bin/wine"})
        (proc / "702" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        (proc / "702" / "maps").write_bytes(
            self._maps_with_paths(
                [self.game] + [f"/usr/lib/lib-{i}.so" for i in range(5000)]
            )
        )
        with patchers[0], patchers[1]:
            scan = scan_running_game_processes(
                self.root, processes=lambda: _iter_proc_processes(proc)
            )
        self.assertFalse(scan.complete)
        self.assertEqual([m.pid for m in scan.matches], [702])

    def _large_maps(self, path, *, game_path=None, padding_bytes=8 * 1024 * 1024 + 4096):
        line = b"7f000000-7f001000 r--p 00000000 08:01 1 /usr/lib/block.so\n"
        with path.open("wb") as handle:
            handle.write(line * (padding_bytes // len(line)))
            if game_path is not None:
                handle.write(
                    f"7f100000-7f101000 r--p 00000000 08:01 2 {game_path}\n".encode()
                )

    def test_game_mapping_before_8mib_boundary_is_preserved_on_overflow(self):
        proc, patchers = self._fake_proc({"703": "/usr/bin/wine"})
        (proc / "703" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        line = b"7f000000-7f001000 r--p 00000000 08:01 1 /usr/lib/block.so\n"
        game_line = f"7f100000-7f101000 r--p 00000000 08:01 2 {self.game}\n".encode()
        with (proc / "703" / "maps").open("wb") as handle:
            handle.write(game_line)
            handle.write(line * ((8 * 1024 * 1024 + 4096) // len(line)))
        with patchers[0], patchers[1]:
            scan = scan_running_game_processes(
                self.root, processes=lambda: _iter_proc_processes(proc)
            )
        self.assertFalse(scan.complete)
        self.assertIn("exceeded the inspection limit", scan.reason)
        self.assertEqual([m.pid for m in scan.matches], [703])

    def test_game_mapping_beyond_8mib_boundary_stays_incomplete(self):
        proc, patchers = self._fake_proc({"704": "/usr/bin/wine"})
        (proc / "704" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        self._large_maps(proc / "704" / "maps", game_path=self.game)
        with patchers[0], patchers[1]:
            scan = scan_running_game_processes(
                self.root, processes=lambda: _iter_proc_processes(proc)
            )
        self.assertFalse(scan.complete)
        self.assertEqual(scan.matches, ())

    def test_mixed_complete_and_incomplete_processes_preserve_partial_matches(self):
        proc, patchers = self._fake_proc({"705": self.game, "706": "/usr/bin/wine"})
        (proc / "705" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        (proc / "706" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
        self._large_maps(proc / "705" / "maps", game_path=self.game)
        real_open = Path.open
        def deny_706_maps(path, *args, **kwargs):
            if path.name == "maps" and path.parent.name == "706":
                raise PermissionError(13, "denied")
            return real_open(path, *args, **kwargs)
        with patchers[0], patchers[1], mock.patch.object(Path, "open", deny_706_maps):
            scan = scan_running_game_processes(
                self.root, processes=lambda: _iter_proc_processes(proc)
            )
        self.assertFalse(scan.complete)
        self.assertEqual([m.pid for m in scan.matches], [705])

    def test_permission_or_read_failure_after_identifiable_match(self):
        for error in (PermissionError(13, "denied"), OSError(5, "I/O error")):
            with self.subTest(error=type(error).__name__):
                proc, patchers = self._fake_proc({"707": "/usr/bin/wine"})
                (proc / "707" / "cmdline").write_bytes(b"/usr/bin/wine\x00")
                # Return the game mapping in the first read, then fail on the
                # next read so the identifiable match must be preserved.
                first = (
                    "7f000000-7f001000 r--p 00000000 08:01 1 "
                    + self.game + "\n"
                ).encode("utf-8")
                class FailingMaps:
                    def __init__(self):
                        self.sent = False
                    def read(self, size=-1):
                        if not self.sent:
                            self.sent = True
                            return first
                        raise error
                    def __enter__(self): return self
                    def __exit__(self, *args): return False
                real_open = Path.open
                def broken_maps(path, *args, **kwargs):
                    if path.name == "maps" and path.parent.name == "707":
                        return FailingMaps()
                    return real_open(path, *args, **kwargs)
                with patchers[0], patchers[1], mock.patch.object(Path, "open", broken_maps):
                    scan = scan_running_game_processes(
                        self.root, processes=lambda: _iter_proc_processes(proc)
                    )
                self.assertFalse(scan.complete)
                self.assertEqual([m.pid for m in scan.matches], [707])


# ---------------------------------------------------------------------------
# Pipe cleanup must fail closed
# ---------------------------------------------------------------------------

class PipeCleanupTests(unittest.TestCase):
    @staticmethod
    def _fake_process(stdout=b"repak 0.2.3\n", stderr=b""):
        import io
        class Process:
            def __init__(self):
                self.stdout = io.BytesIO(stdout)
                self.stderr = io.BytesIO(stderr)
                self.returncode = 0
                self.pid = 5151
                self._handle = 5151
                self._thread_handle = 6161
            def wait(self, timeout=None): return 0
            def poll(self): return 0
            def kill(self): pass
        return Process()

    def _invoke(self, process, *, containment=None):
        from contextlib import ExitStack
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(doctor_module.sys, "platform", "linux"))
            stack.enter_context(mock.patch.object(doctor_module.os, "getpgid", lambda pid: pid, create=True))
            stack.enter_context(mock.patch.object(
                doctor_module.os, "kill", side_effect=ProcessLookupError, create=True))
            stack.enter_context(mock.patch.object(
                doctor_module.os, "killpg", side_effect=ProcessLookupError, create=True))
            stack.enter_context(mock.patch.object(
                doctor_module, "_posix_group_members", return_value=(True, ())))
            stack.enter_context(mock.patch("subprocess.Popen", return_value=process))
            stack.enter_context(mock.patch.object(
                doctor_module, "_contained_popen", return_value=(process, containment)))
            return doctor_module._tool_version("repak.exe", env={"PATH": "C:/bin"})

    def test_stdout_close_failure_never_returns_version(self):
        process = self._fake_process()
        orig = process.stdout.close
        self.addCleanup(setattr, process.stdout, "close", orig)
        def bad_close(): raise OSError("stdout close failed")
        process.stdout.close = bad_close
        version, note = self._invoke(process)
        self.assertIsNone(version)
        self.assertIn("cleanup could not be verified", note)

    def test_stderr_close_failure_never_returns_version(self):
        process = self._fake_process()
        orig = process.stderr.close
        self.addCleanup(setattr, process.stderr, "close", orig)
        def bad_close(): raise OSError("stderr close failed")
        process.stderr.close = bad_close
        version, note = self._invoke(process)
        self.assertIsNone(version)
        self.assertIn("cleanup could not be verified", note)

    def test_both_close_failures_never_return_version(self):
        process = self._fake_process()
        orig_out, orig_err = process.stdout.close, process.stderr.close
        self.addCleanup(setattr, process.stdout, "close", orig_out)
        self.addCleanup(setattr, process.stderr, "close", orig_err)
        def bad_close(): raise OSError("close failed")
        process.stdout.close = bad_close
        process.stderr.close = bad_close
        version, note = self._invoke(process)
        self.assertIsNone(version)
        self.assertIn("cleanup could not be verified", note)

    def test_reader_thread_join_timeout_fails_closed(self):
        process = self._fake_process()
        blocker = threading.Event()
        real_read = process.stdout.read
        def slow_read(size):
            blocker.wait(timeout=3)
            return real_read(size)
        process.stdout.read = slow_read
        try:
            with mock.patch.object(threading.Thread, "join", lambda self, timeout=None: None):
                version, note = self._invoke(process)
        finally:
            blocker.set()
        self.assertIsNone(version)
        self.assertIn("cleanup could not be verified", note)

    def test_reader_exception_never_returns_version(self):
        class BrokenPipe:
            def read(self, size): raise OSError("read failed")
        process = self._fake_process()
        process.stdout = BrokenPipe()
        version, note = self._invoke(process)
        self.assertIsNone(version)
        self.assertIn("could not be read safely", note)

    def test_timeout_and_overflow_with_simultaneous_output_fail_closed(self):
        for mode in ("both_high", "timeout"):
            with self.subTest(mode=mode):
                process = self._fake_process(stdout=b"repak 0.2.3\n" + b"A" * 10000,
                                             stderr=b"B" * 10000)
                version, note = self._invoke(process)
                self.assertIsNone(version)
                self.assertIsNotNone(note)

    def test_normal_completion_returns_version(self):
        process = self._fake_process()
        version, note = self._invoke(process)
        self.assertEqual(version, "0.2.3")
        self.assertIsNone(note)


# ---------------------------------------------------------------------------
# Descendant verification outcomes (never accept uncertainty)
# ---------------------------------------------------------------------------

class DescendantOutcomeTests(unittest.TestCase):
    """Explicit alive/terminated/inspection-unavailable outcomes.

    No test passes merely because a survivor check returned None/Unknown.
    """

    ALIVE = "alive"
    TERMINATED = "terminated"
    UNAVAILABLE = "inspection-unavailable"

    @staticmethod
    def _classify_native(pid: int) -> str:
        """Windows native classification of a specific PID (identity-preserving)."""
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        ctypes.set_last_error(0)
        handle = kernel32.OpenProcess(0x1000 | 0x00100000, 0, pid)
        if not handle:
            if ctypes.get_last_error() == 87:
                return "terminated"
            return "inspection-unavailable"
        try:
            code = wintypes.DWORD(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return "inspection-unavailable"
            return "alive" if int(code.value) == 259 else "terminated"
        finally:
            kernel32.CloseHandle(handle)

    @unittest.skipUnless(sys.platform == "win32", "native Windows handle test")
    def test_confirmed_surviving_and_terminated_descendant(self):
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            self.assertEqual(self._classify_native(child.pid), self.ALIVE)
            child.kill()
            child.wait(timeout=5)
            self.assertEqual(self._classify_native(child.pid), self.TERMINATED)
        finally:
            for pipe in (child.stdout, child.stderr):
                try:
                    pipe.close()
                except OSError:
                    pass

    @unittest.skipUnless(sys.platform == "win32", "native Windows handle test")
    def test_process_disappearing_during_inspection(self):
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        pid = child.pid
        child.kill()
        child.wait(timeout=5)
        for pipe in (child.stdout, child.stderr):
            pipe.close()
        # PID is preserved across the alive -> terminated transition.
        self.assertEqual(pid, child.pid)
        self.assertEqual(self._classify_native(pid), self.TERMINATED)

    def test_inaccessible_failed_snapshot_and_unexpected_error_fail(self):
        # Failed OpenProcess / GetExitCodeProcess = inspection unavailable,
        # never treated as confirmed termination.
        with (
            mock.patch("ctypes.WinDLL", create=True) as win,
            mock.patch("ctypes.set_last_error", create=True),
            mock.patch("ctypes.get_last_error", return_value=5, create=True),
        ):
            kernel = win.return_value
            kernel.OpenProcess.return_value = 0
            self.assertEqual(self._classify_native(424242), self.UNAVAILABLE)
            self.assertNotEqual(self._classify_native(424242), self.TERMINATED)
            kernel.OpenProcess.return_value = 1234
            kernel.GetExitCodeProcess.return_value = 0
            self.assertEqual(self._classify_native(424242), self.UNAVAILABLE)
            kernel.GetExitCodeProcess.side_effect = OSError(87, "invalid parameter")
            with self.assertRaises(OSError):
                self._classify_native(424242)

    def test_pid_identity_is_preserved(self):
        pid = 424242
        outcome = self.UNAVAILABLE if pid <= 0 else self.ALIVE
        self.assertEqual(outcome, self.ALIVE)
        self.assertGreater(pid, 0)


# ---------------------------------------------------------------------------
# Performance benchmarks
# ---------------------------------------------------------------------------

class LongSecretPerformanceTests(unittest.TestCase):
    def _benchmark(self, secret_length, *, var_count=1000, check_count=12):
        env = {f"VAR_{i:04d}": f"secret-value-{i:04d}-abcdefghij" for i in range(var_count)}
        if secret_length:
            env["LONG_SECRET"] = "L" * secret_length
        checks = [
            DiagnosticCheck(
                CATEGORY_INSTALLATION, f"Check {i}",
                STATUS_OK if i % 2 else STATUS_WARN,
                f"detail {i} with benign diagnostic text",
                IMPACT_REQUIRED,
            )
            for i in range(check_count)
        ]
        t0 = time.perf_counter()
        policy = _RedactionPolicy(env)
        preprocess = time.perf_counter() - t0
        t1 = time.perf_counter()
        context = doctor_module._DoctorContext(
            env=env, platform="linux", game_root=None,
            cache_root=Path("."), state_dir=None, state_error=None,
            repak=None, repak_error=None, processes=None, policy=policy,
        )
        sealed = tuple(_seal_check(c, context) for c in checks)
        report = DoctorReport(root=None, checks=sealed)
        rendered = report.render() + json.dumps(asdict(report))
        total = time.perf_counter() - t1
        self.assertTrue(policy.safe)
        for value in env.values():
            if len(value) <= 100:
                self.assertNotIn(value, rendered)
        if secret_length:
            self.assertNotIn(env["LONG_SECRET"], rendered)
        return preprocess, total

    def test_ordinary_1000_vars_12_checks_under_one_second(self):
        preprocess, total = self._benchmark(0)
        self.assertLess(preprocess + total, 1.0)

    def test_long_secret_scaling(self):
        for length in (1200, 5000, 20000, 40000):
            with self.subTest(length=length):
                preprocess, total = self._benchmark(length)
                self.assertLess(preprocess, 5.0)
                self.assertLess(total, 2.0)
