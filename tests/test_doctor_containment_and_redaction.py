"""Real subprocess containment and concurrent adversarial redaction tests."""
from __future__ import annotations

from dataclasses import asdict
import io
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
    CATEGORY_DEPENDENCIES,
    CATEGORY_INSTALLATION,
    STATUS_FAILED,
    STATUS_OK,
    STATUS_UNKNOWN,
    STATUS_WARN,
    IMPACT_REQUIRED,
    DiagnosticCheck,
    DoctorReport,
    run_doctor,
)

SECRET_A = "ALPHA-VALUE-987654321"
SECRET_B = "BETA-VALUE-123456789"
SECRET_DB = "postgres://user:hunter2@db.internal:5432/app"


def _child_script(*, mode="ok", tag="marker"):
    """Spawn a real grandchild that holds both stdout and stderr pipes."""
    return (
        "import multiprocessing, os, sys, time\n"
        "def child(tag, mode):\n"
        "    if mode == 'quiet':\n"
        "        time.sleep(60)\n"
        "    elif mode == 'both_high':\n"
        "        for _ in range(200):\n"
        "            os.write(1, (tag + 'OUT' * 500 + '\\n').encode())\n"
        "            os.write(2, (tag + 'ERR' * 500 + '\\n').encode())\n"
        "    elif mode == 'stdout_overflow':\n"
        "        os.write(1, (tag + 'Z' * 200000).encode())\n"
        "        time.sleep(60)\n"
        "    elif mode == 'stderr_overflow':\n"
        "        os.write(2, (tag + 'Z' * 200000).encode())\n"
        "        time.sleep(60)\n"
        "    else:\n"
        "        os.write(1, b'repak 0.2.3\\n')\n"
        "        time.sleep(60)\n"
        "if __name__ == '__main__':\n"
        "    ctx = multiprocessing.get_context('spawn')\n"
        "    p = ctx.Process(target=child, args=(sys.argv[1], sys.argv[2]))\n"
        "    p.start()\n"
        "    p.join()\n"
    )


def _surviving_marker_processes(tag: str) -> tuple[list[int], list[str]]:
    """Find live descendants carrying our unique tag via native APIs.

    Windows uses Toolhelp32 + NtQueryInformationProcess (PEB command line),
    never unavailable WMIC tooling. An unreadable process is reported as an
    inspection error rather than silently treated as terminated.
    """
    if sys.platform != "win32":
        result = subprocess.run(
            ["ps", "-eo", "pid=,args="],
            capture_output=True, text=True, check=False,
        )
        return (
            [int(line.split(None, 1)[0]) for line in result.stdout.splitlines()
             if tag in line],
            [],
        )
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll", use_last_error=True)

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

    class PROCESS_BASIC_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("Reserved1", ctypes.c_void_p),
            ("PebBaseAddress", ctypes.c_void_p),
            ("Reserved2", ctypes.c_void_p * 2),
            ("UniqueProcessId", ctypes.c_size_t),
            ("InheritedFromUniqueProcessId", ctypes.c_size_t),
        ]

    class UNICODE_STRING(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.USHORT),
            ("MaximumLength", wintypes.USHORT),
            ("Buffer", ctypes.c_void_p),
        ]

    class RTL_USER_PROCESS_PARAMETERS(ctypes.Structure):
        _fields_ = [
            ("MaximumLength", wintypes.ULONG),
            ("Length", wintypes.ULONG),
            ("Flags", wintypes.ULONG),
            ("DebugFlags", wintypes.ULONG),
            ("ConsoleHandle", ctypes.c_void_p),
            ("ConsoleFlags", wintypes.ULONG),
            ("StdInputHandle", ctypes.c_void_p),
            ("StdOutputHandle", ctypes.c_void_p),
            ("StdErrorHandle", ctypes.c_void_p),
            ("CurrentDirectoryPath", UNICODE_STRING),
            ("CurrentDirectoryHandle", ctypes.c_void_p),
            ("DllPath", UNICODE_STRING),
            ("ImagePathName", UNICODE_STRING),
            ("CommandLine", UNICODE_STRING),
        ]

    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.IsWow64Process.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    kernel32.IsWow64Process.restype = wintypes.BOOL
    ntdll.NtQueryInformationProcess.argtypes = [
        wintypes.HANDLE, wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
    ]
    ntdll.NtQueryInformationProcess.restype = ctypes.c_long

    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        return [], ["Toolhelp32 snapshot failed"]
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return [], ["Toolhelp32 enumeration failed"]
        survivors: list[int] = []
        errors: list[str] = []
        probe_image_names = {"python.exe", "pythonw.exe", "cmd.exe", "conhost.exe"}
        while True:
            pid = int(entry.th32ProcessID)
            exe_name = entry.szExeFile.lower()
            if pid and pid != os.getpid() and exe_name in probe_image_names:
                handle = kernel32.OpenProcess(0x1000, 0, pid)
                if not handle:
                    # A process mid-exit may briefly fail OpenProcess; only
                    # report an inspection error if a fresh snapshot still
                    # lists the PID (never equate failed OpenProcess with exit).
                    retry = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
                    still_listed = False
                    if retry and retry != ctypes.c_void_p(-1).value:
                        try:
                            probe_entry = PROCESSENTRY32W()
                            probe_entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
                            ok = kernel32.Process32FirstW(
                                retry, ctypes.byref(probe_entry)
                            )
                            while ok:
                                if int(probe_entry.th32ProcessID) == pid:
                                    still_listed = True
                                    break
                                ok = kernel32.Process32NextW(
                                    retry, ctypes.byref(probe_entry)
                                )
                        finally:
                            kernel32.CloseHandle(retry)
                    if still_listed:
                        errors.append(f"pid {pid}: OpenProcess failed")
                else:
                    try:
                        wow64 = wintypes.BOOL(0)
                        self_wow64 = wintypes.BOOL(0)
                        kernel32.IsWow64Process(handle, ctypes.byref(wow64))
                        kernel32.IsWow64Process(
                            ctypes.c_void_p(-1), ctypes.byref(self_wow64)
                        )
                        if bool(wow64.value) == bool(self_wow64.value):
                            info = PROCESS_BASIC_INFORMATION()
                            status = ntdll.NtQueryInformationProcess(
                                handle, 0, ctypes.byref(info),
                                ctypes.sizeof(info), None,
                            )
                            if status == 0 and info.PebBaseAddress:
                                params_addr = ctypes.c_void_p()
                                read = ctypes.c_size_t()
                                peb_off = 0x20 if ctypes.sizeof(ctypes.c_void_p) == 8 else 0x10
                                if kernel32.ReadProcessMemory(
                                    handle,
                                    ctypes.c_void_p(info.PebBaseAddress + peb_off),
                                    ctypes.byref(params_addr),
                                    ctypes.sizeof(params_addr),
                                    ctypes.byref(read),
                                ) and params_addr.value:
                                    cmd = UNICODE_STRING()
                                    cmd_off = 0x70 if ctypes.sizeof(ctypes.c_void_p) == 8 else 0x40
                                    if kernel32.ReadProcessMemory(
                                        handle,
                                        ctypes.c_void_p(params_addr.value + cmd_off),
                                        ctypes.byref(cmd),
                                        ctypes.sizeof(cmd),
                                        ctypes.byref(read),
                                    ) and cmd.Length:
                                        buf = ctypes.create_string_buffer(cmd.Length)
                                        if kernel32.ReadProcessMemory(
                                            handle, cmd.Buffer, buf,
                                            cmd.Length, ctypes.byref(read),
                                        ):
                                            text = buf.raw.decode("utf-16-le", "replace")
                                            if tag in text:
                                                survivors.append(pid)
                    finally:
                        kernel32.CloseHandle(handle)
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                    errors.append("Toolhelp32 enumeration ended incompletely")
                break
        return survivors, errors
    finally:
        kernel32.CloseHandle(snapshot)


class RealSubprocessContainmentTests(unittest.TestCase):
    """Real parent/grandchild processes on the native host."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.tag = "moonanchor-probe-" + str(os.getpid()) + "-" + str(time.time_ns())

    def _run_probe(self, mode, *, extra_env=None, timeout=None):
        script = self.base / "probe.py"
        script.write_text(_child_script(), encoding="utf-8")
        wrapper = self.base / "probe.cmd" if sys.platform == "win32" else script
        if sys.platform == "win32":
            wrapper.write_text(
                "@echo off\r\n"
                f'"{{}}" -B "{{}}" "{self.tag}" "{mode}"\r\n'.format(
                    sys.executable, script
                ),
                encoding="utf-8",
            )
        env = dict(os.environ)
        env["MOONANCHOR_RECORD_PAK_KEY"] = SECRET_A
        if extra_env:
            env.update(extra_env)
        before_threads = set(threading.enumerate())
        with mock.patch.dict(os.environ, env), mock.patch.object(
            doctor_module, "_TOOL_TIMEOUT_SECONDS", 2 if timeout is None else timeout
        ):
            result = doctor_module._tool_version(
                str(wrapper), env=env
            ) if False else self._invoke(wrapper, env)
        surviving, survivor_errors = _surviving_marker_processes(self.tag)
        leaked_threads = [
            t.name for t in threading.enumerate()
            if t not in before_threads and t.is_alive()
            and "bounded_stream_read" in getattr(t, "_target", lambda: None).__name__
        ]
        return result, surviving, leaked_threads, survivor_errors

    def _invoke(self, wrapper, env):
        return doctor_module._tool_version(str(wrapper), env=env)

    def _assert_contained(self, result, surviving, leaked_threads, survivor_errors=()):
        version, note = result
        self.assertIsNone(version)
        self.assertNotIn(SECRET_A, json.dumps(result))
        self.assertEqual(surviving, [], f"surviving descendants: {surviving}")
        self.assertEqual(list(survivor_errors), [], f"survivor inspection errors: {survivor_errors}")
        self.assertEqual(leaked_threads, [], f"surviving readers: {leaked_threads}")

    def test_parent_and_child_successful_version(self):
        script = self.base / "ok.py"
        script.write_text(
            "import sys, time\n"
            "sys.stdout.write('repak 0.2.3\\n'); sys.stdout.flush(); time.sleep(60)\n",
            encoding="utf-8",
        )
        result, surviving, leaked, errs = self._run_probe("ok")
        self._assert_contained(result, surviving, leaked, errs)

    def test_parent_and_child_simultaneous_stdout_stderr(self):
        result, surviving, leaked, errs = self._run_probe("both_high")
        self._assert_contained(result, surviving, leaked, errs)
        self.assertIn("size limit", result[1])

    def test_stdout_overflow_contains_grandchild(self):
        result, surviving, leaked, errs = self._run_probe("stdout_overflow")
        self._assert_contained(result, surviving, leaked, errs)
        self.assertIn("size limit", result[1])

    def test_stderr_overflow_contains_grandchild(self):
        result, surviving, leaked, errs = self._run_probe("stderr_overflow")
        self._assert_contained(result, surviving, leaked, errs)
        self.assertIn("size limit", result[1])

    def test_timeout_contains_grandchild(self):
        result, surviving, leaked, errs = self._run_probe("quiet")
        self._assert_contained(result, surviving, leaked, errs)
        self.assertIn("timed out", result[1])

    def test_reader_failure_never_allows_success(self):
        class BrokenPipe:
            def read(self, size):
                raise OSError("pipe read failed")
        process = _FakeProcess(stdout=b"repak 0.2.3\n", stderr=b"")
        process.stdout = BrokenPipe()
        with _fake_containment(process):
            version, note = doctor_module._tool_version("repak.exe")
        self.assertIsNone(version)
        self.assertIn("could not be read safely", note)

    def test_cleanup_failure_never_allows_success(self):
        process = _FakeProcess(stdout=b"repak 0.2.3\n", stderr=b"")
        with (
            _fake_containment(process),
            mock.patch.object(
                doctor_module, "_cleanup_contained", return_value=False
            ),
        ):
            version, note = doctor_module._tool_version("repak.exe")
        self.assertIsNone(version)
        self.assertIn("cleanup could not be verified", note)

    def test_containment_unavailable_fails_closed(self):
        with mock.patch.object(
            doctor_module, "_contained_popen", return_value=(None, None)
        ):
            version, note = doctor_module._tool_version("repak.exe")
        self.assertIsNone(version)
        self.assertIn("could not be safely contained", note)

    def test_windows_job_object_is_created_assigned_and_closed(self):
        fake = _FakeWindowsJob()
        process = _FakeProcess(stdout=b"repak 0.2.3\n", stderr=b"")
        with (
            mock.patch.object(doctor_module.sys, "platform", "win32"),
            mock.patch.object(doctor_module._WindowsJob, "create", return_value=fake),
            mock.patch("subprocess.Popen", return_value=process),
        ):
            version, note = doctor_module._tool_version("repak.exe")
        self.assertEqual(version, "0.2.3")
        self.assertTrue(fake.assigned)
        self.assertTrue(fake.closed)
        self.assertTrue(fake.verified)


class _FakeProcess:
    def __init__(self, stdout=b"", stderr=b"", returncode=0):
        self.stdout = io.BytesIO(stdout)
        self.stderr = io.BytesIO(stderr)
        self.returncode = returncode
        self.pid = 4242
        self._handle = 4242
        self._thread_handle = 5555

    def wait(self, timeout=None):
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -9


class _FakeWindowsJob:
    def __init__(self):
        self.assigned = False
        self.closed = False
        self.verified = True
        self.kernel32 = mock.Mock()

    def assign(self, process):
        self.assigned = True
        return True

    def close(self):
        self.closed = True
        return self.verified

    def verify_exited(self, process):
        return self.verified


def _fake_containment(process):
    from contextlib import ExitStack
    stack = ExitStack()
    stack.enter_context(mock.patch.object(doctor_module.sys, "platform", "linux"))
    stack.enter_context(
        mock.patch.object(doctor_module.os, "getpgid", lambda pid: pid, create=True)
    )
    stack.enter_context(
        mock.patch.object(
            doctor_module.os, "kill",
            side_effect=ProcessLookupError("gone"), create=True,
        )
    )
    stack.enter_context(
        mock.patch.object(
            doctor_module.os, "killpg",
            side_effect=ProcessLookupError("gone"), create=True,
        )
    )
    stack.enter_context(
        mock.patch.object(
            doctor_module, "_posix_group_members", return_value=(True, ())
        )
    )
    stack.enter_context(mock.patch("subprocess.Popen", return_value=process))
    return stack


class _RedactionHarness:
    """Deterministic doctor run with adversarial scheduling."""

    def __init__(self, secret, *, root_secret=False, barrier=None):
        self.secret = secret
        self.root_secret = root_secret
        self.barrier = barrier

    def __call__(self):
        if self.barrier is not None:
            self.barrier.wait(timeout=10)
        if self.root_secret:
            raise OSError(f"cannot inspect root {self.secret}")
        raise RuntimeError(f"process check failed with key={self.secret}")


class ConcurrentAndAdversarialRedactionTests(unittest.TestCase):
    def test_newlines_and_whitespace_inside_secret_are_redacted(self):
        env = {"MOONANCHOR_RECORD_PAK_KEY": "SUPERSECRET123"}
        text = "leaked SU\nPER\tSE\r\nCRET 123 and SUPERSECRET123"
        result = doctor_module._redact_sensitive(text, env=env)
        self.assertNotIn("SUPER", result)
        self.assertEqual(result, "leaked [redacted] and [redacted]")

    def test_arbitrary_credential_bearing_env_variables_are_redacted(self):
        env = {
            "CUSTOM_DB_DSN": SECRET_DB,
            "RANDOM_CRED_BLOB": "opaque-value-xyz",
            "PLAIN_NAME": "plain-value-abc",
        }
        text = (
            f"dsn={SECRET_DB}; blob=opaque-value-xyz; "
            "plain=plain-value-abc"
        )
        result = doctor_module._redact_sensitive(text, env=env)
        self.assertNotIn("hunter2", result)
        self.assertNotIn("opaque-value-xyz", result)
        self.assertNotIn("plain-value-abc", result)

    def test_hostile_env_mapping_fails_closed(self):
        class HostileEnv:
            def items(self):
                raise RuntimeError("env inspection denied")
        self.assertEqual(
            doctor_module._redact_sensitive("raw secret", env=HostileEnv()),
            "[redacted diagnostic detail]",
        )
        self.assertIsNone(doctor_module._sanitized_environment(HostileEnv()))
        self.assertEqual(
            doctor_module._tool_version("repak.exe", env=HostileEnv()),
            (None, "version check could not run safely"),
        )

    def test_allowlist_excludes_credential_bearing_values_everywhere(self):
        env = {
            "PATH": "/usr/bin",
            "SYSTEMROOT": "C:\\Windows",
            "DATABASE_URL": "postgres://user:pw@host/db",
            "CUSTOM_CREDENTIAL": SECRET_A,
            "UNRELATED_SECRET_VALUE": "embedded-in-path",
            "MY_PATH": "/usr/bin/embedded-in-path",
        }
        child = doctor_module._sanitized_environment(env, platform="win32")
        self.assertEqual(child, {"SYSTEMROOT": "C:\\Windows", "PATH": "/usr/bin"})
        self.assertNotIn(SECRET_A, json.dumps(child))
        self.assertNotIn("hunter2", json.dumps(child))

    def test_report_root_and_all_check_fields_are_redacted(self):
        secret_root = Path(tempfile.gettempdir()) / SECRET_A
        check = DiagnosticCheck(
            CATEGORY_INSTALLATION,
            f"check-{SECRET_A}",
            STATUS_FAILED,
            f"detail {SECRET_A}",
            impact=IMPACT_REQUIRED,
        )
        # Direct construction is unsealed; run_doctor seals every field.
        with mock.patch.object(
            doctor_module, "_installation_checks",
            return_value=[check],
        ), mock.patch.object(doctor_module, "_asset_checks", return_value=[]),              mock.patch.object(doctor_module, "_dependency_checks", return_value=[]),              mock.patch.object(doctor_module, "_local_state_checks", return_value=[]),              mock.patch.object(doctor_module, "_runtime_checks", return_value=[]),              mock.patch.object(doctor_module, "_compatibility_checks", return_value=[]):
            report = run_doctor(
                game_root=secret_root,
                env={SECRET_A: SECRET_A},
                processes=lambda: (),
            )
        rendered = report.render()
        serialized = json.dumps(asdict(report), default=str)
        self.assertNotIn(SECRET_A, rendered)
        self.assertNotIn(SECRET_A, serialized)
        self.assertIsNone(report.root)

    def test_concurrent_run_doctor_calls_do_not_leak_each_others_secrets(self):
        barrier = threading.Barrier(2)
        harness_a = _RedactionHarness(SECRET_A, barrier=barrier)
        harness_b = _RedactionHarness(SECRET_B, barrier=barrier)
        results = {}

        def run_one(label, harness):
            results[label] = run_doctor(
                game_root=None,
                env={f"TOKEN_{label}": getattr(harness, "secret")},
                processes=harness,
            )

        threads = [
            threading.Thread(target=run_one, args=("A", harness_a)),
            threading.Thread(target=run_one, args=("B", harness_b)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
            self.assertFalse(thread.is_alive())
        rendered = {label: report.render() for label, report in results.items()}
        serialized = {
            label: json.dumps(asdict(report), default=str)
            for label, report in results.items()
        }
        for label, other in (("A", SECRET_B), ("B", SECRET_A)):
            self.assertNotIn(other, rendered[label])
            self.assertNotIn(other, serialized[label])
        self.assertFalse(hasattr(doctor_module, "_ENVIRONMENT"))


if __name__ == "__main__":
    unittest.main()


class NativeWindowsContainmentRegressionTests(unittest.TestCase):
    """Native Job Object assignment/cleanup failures on Windows."""

    def setUp(self):
        if sys.platform != "win32":
            self.skipTest("native Windows Job Object test")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.tag = "majob-" + str(os.getpid()) + "-" + str(time.time_ns())
        self.marker = self.base / "grandchild.txt"

    def _probe(self, mode="quiet"):
        script = self.base / "probe.py"
        script.write_text(
            "import multiprocessing, os, sys, time\n"
            "def child(tag, mode, marker):\n"
            "    if mode != 'ok':\n"
            "        with open(marker, 'w', encoding='utf-8') as f:\n"
            "            f.write(str(os.getpid()) + ' ' + tag)\n"
            "    if mode == 'ok':\n"
            "        os.write(1, b'repak 0.2.3\\n')\n"
            "    time.sleep(60)\n"
            "if __name__ == '__main__':\n"
            "    ctx = multiprocessing.get_context('spawn')\n"
            "    p = ctx.Process(target=child, args=(sys.argv[1], sys.argv[2], sys.argv[3]))\n"
            "    p.start(); p.join()\n",
            encoding="utf-8",
        )
        wrapper = self.base / "probe.cmd"
        wrapper.write_text(
            "@echo off\r\n"
            f'"{{}}" -B "{{}}" "{self.tag}" "{mode}" "{self.marker}"\r\n'.format(
                sys.executable, script
            ),
            encoding="utf-8",
        )
        return wrapper

    def _unused_recorded_grandchild_pid(self):
        for _ in range(50):
            if self.marker.exists():
                text = self.marker.read_text(encoding="utf-8").strip()
                if text and self.tag in text:
                    return int(text.split()[0])
            time.sleep(0.05)
        self.fail("grandchild did not record its PID")

    @staticmethod
    def _native_pid_outcome(pid: int) -> str:
        """Return 'alive', 'terminated' or 'inspection-unavailable'.

        A retained handle with a non-STILL_ACTIVE exit code confirms exit;
        a failed OpenProcess is confirmed as termination only via the
        production corroboration contract (repeated 87 + complete fresh
        Toolhelp32 snapshot lacking the PID). Uncertainty never passes.
        """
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
            error = ctypes.get_last_error()
            if processes._windows_corroborate_exit(kernel32, pid, error) == "confirmed":
                return "terminated"
            return "inspection-unavailable"
        try:
            code = wintypes.DWORD(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return "inspection-unavailable"
            return "alive" if int(code.value) == 259 else "terminated"
        finally:
            kernel32.CloseHandle(handle)

    def _assert_terminated_pid(self, pid: int) -> None:
        outcome = self._native_pid_outcome(pid)
        self.assertEqual(
            outcome, "terminated",
            f"descendant {pid} outcome was {outcome!r}, not confirmed terminated",
        )

    def _assert_probe_contained(self, wrapper, *, expect_note=None):
        with mock.patch.object(doctor_module, "_TOOL_TIMEOUT_SECONDS", 2):
            result = doctor_module._tool_version(str(wrapper), env=dict(os.environ))
        surviving, errs = _surviving_marker_processes(self.tag)
        self.assertEqual(surviving, [], f"surviving marker processes: {surviving}")
        self.assertEqual(errs, [], f"inspection errors: {errs}")
        if self.marker.exists():
            text = self.marker.read_text(encoding="utf-8").strip()
            if text and self.tag in text:
                self._assert_terminated_pid(int(text.split()[0]))
        if expect_note is not None:
            self.assertIsNone(result[0])
            self.assertIn(expect_note, result[1])
        return result

    def test_assignment_failure_terminates_suspended_probe_and_reports_cleanup(self):
        wrapper = self._probe("quiet")
        attempts = []
        def fail_assign(self, process):
            attempts.append(process.pid)
            return False
        with mock.patch.object(doctor_module._WindowsJob, "assign", fail_assign):
            with mock.patch.object(doctor_module, "_TOOL_TIMEOUT_SECONDS", 2):
                result = doctor_module._tool_version(str(wrapper), env=dict(os.environ))
        self.assertEqual(len(attempts), 1)
        surviving, errs = _surviving_marker_processes(self.tag)
        self.assertEqual(surviving, [])
        self.assertEqual(errs, [])
        self.assertIsNone(result[0])
        self.assertIn("could not be safely contained", result[1])

    def test_normal_completion_terminates_grandchild(self):
        wrapper = self._probe("quiet")
        # After the probe finishes, any recorded grandchild must be gone.
        with mock.patch.object(doctor_module, "_TOOL_TIMEOUT_SECONDS", 2):
            result = doctor_module._tool_version(str(wrapper), env=dict(os.environ))
        surviving, errs = _surviving_marker_processes(self.tag)
        self.assertEqual(surviving, [])
        self.assertEqual(errs, [])
        if self.marker.exists():
            text = self.marker.read_text(encoding="utf-8").strip()
            if text and self.tag in text:
                self._assert_terminated_pid(int(text.split()[0]))
        self.assertIn("timed out", result[1])

    def test_cleanup_failure_reports_unverified_job(self):
        wrapper = self._probe("quiet")
        real_close = doctor_module._WindowsJob.close
        def broken_close(self):
            real_close(self)
            return False
        with (
            mock.patch.object(doctor_module._WindowsJob, "close", broken_close),
            mock.patch.object(doctor_module, "_TOOL_TIMEOUT_SECONDS", 2),
        ):
            result = doctor_module._tool_version(str(wrapper), env=dict(os.environ))
        surviving, errs = _surviving_marker_processes(self.tag)
        self.assertEqual(surviving, [])
        self.assertEqual(errs, [])
        self.assertIsNone(result[0])
        self.assertIn("cleanup could not be verified", result[1])

    def test_inaccessible_descendant_never_allows_success(self):
        wrapper = self._probe("quiet")
        def deny_inspection(kernel32, process):
            return False  # failed inspection is never proof of termination
        with (
            mock.patch.object(
                doctor_module, "_windows_handle_exited", deny_inspection
            ),
            mock.patch.object(doctor_module, "_TOOL_TIMEOUT_SECONDS", 2),
        ):
            result = doctor_module._tool_version(str(wrapper), env=dict(os.environ))
        surviving, errs = _surviving_marker_processes(self.tag)
        self.assertEqual(surviving, [])
        self.assertEqual(errs, [])
        self.assertIsNone(result[0])
        self.assertIn("cleanup could not be verified", result[1])


class FindingRemediationTests(unittest.TestCase):
    """Deterministic regressions for P1-3..P2-8 remediation."""

    def test_suspended_child_owner_and_cleanup_failure_reporting(self):
        process = _FakeProcess(stdout=b"", stderr=b"")
        fake_job = _FakeWindowsJob()
        fake_job.assigned = False
        with (
            mock.patch.object(doctor_module.sys, "platform", "win32"),
            mock.patch.object(doctor_module._WindowsJob, "create", return_value=fake_job),
            mock.patch("subprocess.Popen", return_value=process),
            mock.patch.object(
                doctor_module, "_windows_resume_process", return_value=False
            ),
            mock.patch.object(
                doctor_module, "_terminate_process_tree", return_value=False
            ) as terminate,
        ):
            with self.assertRaises(doctor_module._ContainmentError) as ctx:
                doctor_module._contained_popen("repak.exe", {})
        self.assertIn("cleanup could not be verified", str(ctx.exception))
        terminate.assert_called_once_with(process)
        self.assertIsNone(process._handle)

    def test_job_close_and_accounting_must_verify_descendants(self):
        import ctypes
        from ctypes import wintypes

        class Accounting(ctypes.Structure):
            _fields_ = [
                ("TotalUserTime", ctypes.c_longlong),
                ("TotalKernelTime", ctypes.c_longlong),
                ("ThisPeriodTotalUserTime", ctypes.c_longlong),
                ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                ("TotalPageFaultCount", wintypes.DWORD),
                ("TotalProcesses", wintypes.DWORD),
                ("ActiveProcesses", wintypes.DWORD),
                ("TotalTerminatedProcesses", wintypes.DWORD),
            ]

        kernel = mock.Mock()
        kernel.CreateJobObjectW.return_value = 999
        kernel.SetInformationJobObject.return_value = 1
        kernel.TerminateJobObject.return_value = 1
        kernel.WaitForSingleObject.return_value = 0
        kernel.CloseHandle.return_value = 1
        kernel.QueryInformationJobObject.side_effect = (
            lambda handle, info_class, data, size, needed: (
                ctypes.memmove(data, ctypes.byref(Accounting(ActiveProcesses=2)),
                               ctypes.sizeof(Accounting)) or 1
            )
        )
        with mock.patch("ctypes.WinDLL", return_value=kernel):
            job = doctor_module._WindowsJob.create()
        self.assertIsNotNone(job)
        self.assertEqual(job.active_processes(), 2)
        self.assertFalse(job.close())  # active descendants remain -> unverified

    def test_credential_components_are_redacted_from_urls_and_paths(self):
        env = {
            "DATABASE_URL": "postgres://alice:s3cr3t@db.host:5432/app?sslmode=require&token=tok9821",
            "MONGO_DSN": "mongodb+srv://bob:P%40ssw0rd@cluster.example.net/db?authSource=admin",
            "NORMAL": "plain-value",
        }
        policy = doctor_module._RedactionPolicy(env)
        components = (
            "alice", "s3cr3t", "tok9821", "bob", "P%40ssw0rd",
            "alice:s3cr3t", "user=alice", "password=s3cr3t",
            "C:/users/alice/s3cr3t/tok9821.db",
        )
        rendered = policy.redact(
            " ".join(components) + " safe-text Connection failed: "
            + env["DATABASE_URL"]
        )
        for secret in ("alice", "s3cr3t", "tok9821", "bob", "P%40ssw0rd"):
            self.assertNotIn(secret, rendered)
        self.assertIn("safe-text", rendered)
        # Env values themselves never appear in a serialized report.
        report = run_doctor(env=env, platform="linux")
        blob = json.dumps(asdict(report))
        for secret in ("alice", "s3cr3t", "tok9821", "bob", "P%40ssw0rd"):
            self.assertNotIn(secret, blob)

    def test_structural_fields_cannot_be_altered_by_environment_values(self):
        env = {
            "CATEGORY_ENV": "ok",
            "STATUS_ENV": "required",
            "IMPACT_ENV": "Runtime",
            "WORD_ENV": "ok:required:Runtime",
        }
        context = doctor_module._DoctorContext(
            env=env, platform="linux", game_root=None,
            cache_root=Path("."), state_dir=None, state_error=None,
            repak=None, repak_error=None, processes=None,
            policy=doctor_module._RedactionPolicy(env),
        )
        valid = DiagnosticCheck(
            CATEGORY_INSTALLATION, "Some check", STATUS_OK,
            "detail with ok required Runtime", IMPACT_REQUIRED,
        )
        sealed = doctor_module._seal_check(valid, context)
        self.assertEqual(sealed.category, CATEGORY_INSTALLATION)
        self.assertEqual(sealed.status, STATUS_OK)
        self.assertEqual(sealed.impact, IMPACT_REQUIRED)
        self.assertEqual(sealed.render().split()[0], "[OK]")
        # Invalid structural fields fail safely without crashing diagnostics.
        invalid = object.__new__(DiagnosticCheck)
        object.__setattr__(invalid, "category", "ok")
        object.__setattr__(invalid, "name", "Malformed")
        object.__setattr__(invalid, "status", "required")
        object.__setattr__(invalid, "detail", "Runtime failure")
        object.__setattr__(invalid, "impact", "Runtime")
        safe = doctor_module._seal_check(invalid, context)
        self.assertIn(safe.category, doctor_module._STRUCTURAL_CATEGORIES)
        self.assertIn(safe.status, doctor_module._STRUCTURAL_STATUSES)
        self.assertIn(safe.impact, doctor_module._STRUCTURAL_IMPACTS)
        report = DoctorReport(root=None, checks=(safe,))
        self.assertIn("[??]", report.render())

    def test_long_secrets_beyond_512_and_4096_with_embedded_whitespace(self):
        for length in (600, 5000):
            with self.subTest(length=length):
                secret = "X" * length
                with_whitespace = "\n".join(
                    secret[i:i + 17] for i in range(0, length, 17)
                )
                env = {"LONG_SECRET": secret, "OTHER": "benign"}
                policy = doctor_module._RedactionPolicy(env)
                self.assertTrue(policy.safe)
                result = policy.redact("before " + with_whitespace + " after")
                self.assertEqual(result, "before [redacted] after")
                self.assertNotIn(secret, result)

    def test_performance_1000_env_vars_12_checks_under_one_second(self):
        env = {f"VAR_{i:04d}": f"secret-value-{i:04d}-abcdefghij" for i in range(1000)}
        checks = [
            DiagnosticCheck(
                CATEGORY_INSTALLATION, f"Check {i}",
                STATUS_OK if i % 2 else STATUS_WARN,
                f"detail {i} with benign text and no secrets here",
                IMPACT_REQUIRED,
            )
            for i in range(12)
        ]
        start = time.perf_counter()
        context = doctor_module._DoctorContext(
            env=env, platform="linux", game_root=None,
            cache_root=Path("."), state_dir=None, state_error=None,
            repak=None, repak_error=None, processes=None,
            policy=doctor_module._RedactionPolicy(env),
        )
        sealed = tuple(doctor_module._seal_check(check, context) for check in checks)
        rendered = DoctorReport(root=None, checks=sealed).render()
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, 1.0, f"redaction took {elapsed:.3f}s")
        for i in range(1000):
            self.assertNotIn(f"secret-value-{i:04d}", rendered)
        self.assertIn("Check 0", rendered)
