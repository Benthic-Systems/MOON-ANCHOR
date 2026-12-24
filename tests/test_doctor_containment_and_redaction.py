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
from moonanchor.doctor import (
    CATEGORY_DEPENDENCIES,
    CATEGORY_INSTALLATION,
    STATUS_FAILED,
    STATUS_UNKNOWN,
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


def _surviving_marker_processes(tag: str) -> list[int]:
    """Find live descendants whose command line contains our unique tag."""
    if sys.platform != "win32":
        result = subprocess.run(
            ["ps", "-eo", "pid=,args="],
            capture_output=True, text=True, check=False,
        )
        return [
            int(line.split(None, 1)[0])
            for line in result.stdout.splitlines()
            if tag in line
        ]
    script = (
        "import subprocess\n"
        "r = subprocess.run(['wmic','process','get','ProcessId,CommandLine','/FORMAT:CSV'],"
        " capture_output=True, text=True)\n"
        "print(r.stdout)\n"
    )
    result = subprocess.run(
        [sys.executable, "-B", "-c", script],
        capture_output=True, text=True, check=False,
    )
    pids = []
    for line in result.stdout.splitlines():
        if tag not in line:
            continue
        token = line.rsplit(",", 1)[-1].strip()
        if token.isdigit():
            pids.append(int(token))
    return pids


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
        surviving = _surviving_marker_processes(self.tag)
        leaked_threads = [
            t.name for t in threading.enumerate()
            if t not in before_threads and t.is_alive()
            and "bounded_stream_read" in getattr(t, "_target", lambda: None).__name__
        ]
        return result, surviving, leaked_threads

    def _invoke(self, wrapper, env):
        return doctor_module._tool_version(str(wrapper), env=env)

    def _assert_contained(self, result, surviving, leaked_threads):
        version, note = result
        self.assertIsNone(version)
        self.assertNotIn(SECRET_A, json.dumps(result))
        self.assertEqual(surviving, [], f"surviving descendants: {surviving}")
        self.assertEqual(leaked_threads, [], f"surviving readers: {leaked_threads}")

    def test_parent_and_child_successful_version(self):
        script = self.base / "ok.py"
        script.write_text(
            "import sys, time\n"
            "sys.stdout.write('repak 0.2.3\\n'); sys.stdout.flush(); time.sleep(60)\n",
            encoding="utf-8",
        )
        result, surviving, leaked = self._run_probe("ok")
        self._assert_contained(result, surviving, leaked)

    def test_parent_and_child_simultaneous_stdout_stderr(self):
        result, surviving, leaked = self._run_probe("both_high")
        self._assert_contained(result, surviving, leaked)
        self.assertIn("size limit", result[1])

    def test_stdout_overflow_contains_grandchild(self):
        result, surviving, leaked = self._run_probe("stdout_overflow")
        self._assert_contained(result, surviving, leaked)
        self.assertIn("size limit", result[1])

    def test_stderr_overflow_contains_grandchild(self):
        result, surviving, leaked = self._run_probe("stderr_overflow")
        self._assert_contained(result, surviving, leaked)
        self.assertIn("size limit", result[1])

    def test_timeout_contains_grandchild(self):
        result, surviving, leaked = self._run_probe("quiet")
        self._assert_contained(result, surviving, leaked)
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

    def verify_exited(self, pid):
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
