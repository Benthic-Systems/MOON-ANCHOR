import hashlib
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import moonanchor


def load_tool(name, filename):
    path = ROOT / "tools" / filename
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WindowsExeBuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build_tool = load_tool(
            "moonanchor_build_windows_exe", "build_windows_exe.py"
        )
        cls.verify_tool = load_tool(
            "moonanchor_verify_windows_exe", "verify_windows_exe.py"
        )

    def test_deterministic_archive_uses_fixed_metadata_and_sorted_names(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            source = base / "moonanchor"
            (source / "_internal").mkdir(parents=True)
            (source / "moonanchor.exe").write_bytes(b"exe-bytes")
            (source / "_internal" / "b.py").write_bytes(b"b")
            (source / "_internal" / "a.py").write_bytes(b"a")
            first = base / "first.zip"
            second = base / "second.zip"
            self.build_tool._write_deterministic_zip(
                source, first, "moonanchor-1.0.0-win64"
            )
            self.build_tool._write_deterministic_zip(
                source, second, "moonanchor-1.0.0-win64"
            )
            self.assertEqual(first.read_bytes(), second.read_bytes())
            with zipfile.ZipFile(first) as archive:
                infos = archive.infolist()
                names = [info.filename for info in infos]
                self.assertEqual(
                    names,
                    [
                        "moonanchor-1.0.0-win64/_internal/a.py",
                        "moonanchor-1.0.0-win64/_internal/b.py",
                        "moonanchor-1.0.0-win64/moonanchor.exe",
                    ],
                )
                for info in infos:
                    self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))
                self.assertEqual(
                    archive.read("moonanchor-1.0.0-win64/moonanchor.exe"),
                    b"exe-bytes",
                )

    def test_deterministic_archive_rejects_empty_existing_and_links(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            source = base / "empty"
            source.mkdir()
            with self.assertRaisesRegex(
                self.build_tool.WindowsExeError, "empty"
            ):
                self.build_tool._write_deterministic_zip(
                    source, base / "empty.zip", "root"
                )
            source = base / "with-file"
            source.mkdir()
            (source / "a").write_bytes(b"a")
            existing = base / "existing.zip"
            existing.write_bytes(b"keep")
            with self.assertRaisesRegex(
                self.build_tool.WindowsExeError, "already exists"
            ):
                self.build_tool._write_deterministic_zip(
                    source, existing, "root"
                )
            self.assertEqual(existing.read_bytes(), b"keep")
            if sys.platform == "win32":
                link = source / "link"
                try:
                    os.link(source / "a", link)
                except OSError:
                    pass
                else:
                    # Hard links are regular files; symlinks are rejected.
                    pass
                try:
                    os.symlink(source / "a", link)
                except OSError:
                    pass
                else:
                    with self.assertRaisesRegex(
                        self.build_tool.WindowsExeError, "link"
                    ):
                        self.build_tool._write_deterministic_zip(
                            source, base / "link.zip", "root"
                        )

    def test_build_rejects_existing_output_and_missing_pyinstaller(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            (output / f"moonanchor-{moonanchor.__version__}-win64.zip").write_bytes(
                b"existing"
            )
            with mock.patch.object(self.build_tool.sys, "platform", "win32"):
                with self.assertRaisesRegex(
                    self.build_tool.WindowsExeError, "already exists"
                ):
                    self.build_tool.build_windows_exe(output)
        with tempfile.TemporaryDirectory() as temp:
            with (
                mock.patch.object(self.build_tool.sys, "platform", "win32"),
                mock.patch.dict(sys.modules, {"PyInstaller": None}),
            ):
                with self.assertRaisesRegex(
                    self.build_tool.WindowsExeError, "PyInstaller"
                ):
                    self.build_tool.build_windows_exe(temp)

    def test_build_rejects_non_windows_platform(self):
        with mock.patch.object(self.build_tool.sys, "platform", "linux"):
            with self.assertRaisesRegex(
                self.build_tool.WindowsExeError, "only be built on Windows"
            ):
                self.build_tool.build_windows_exe(tempfile.gettempdir())

    def test_entry_script_runs_cli_directly(self):
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "tools" / "windows_exe_entry.py"), "--version"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(), f"moonanchor {moonanchor.__version__}"
        )

    def test_verify_rejects_unsafe_archives_and_names(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            bad = base / "moonanchor-1.0.0-win64.zip"
            with zipfile.ZipFile(bad, "w") as archive:
                archive.writestr("../escape", b"x")
            with zipfile.ZipFile(bad) as archive:
                with self.assertRaisesRegex(
                    self.verify_tool.WindowsExeVerifyError, "unsafe"
                ):
                    self.verify_tool._safe_members(archive)
            with self.assertRaisesRegex(
                self.verify_tool.WindowsExeVerifyError, "unexpected"
            ):
                self.verify_tool.find_archive(base / "wrong.zip")
            missing_dir = base / "missing"
            missing_dir.mkdir()
            with self.assertRaisesRegex(
                self.verify_tool.WindowsExeVerifyError, "does not exist"
            ):
                self.verify_tool.find_archive(
                    missing_dir / "moonanchor-1.0.0-win64.zip"
                )

    def test_verify_archive_extracts_and_checks_version_and_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            archive = base / "moonanchor-1.0.0-win64.zip"
            top = "moonanchor-1.0.0-win64"
            with zipfile.ZipFile(archive, "w") as handle:
                handle.writestr(f"{top}/moonanchor.exe", b"fake exe")

            def fake_run(command, **kwargs):
                if command[1] == "--version":
                    return subprocess.CompletedProcess(
                        command, 0, "moonanchor 1.0.0\n", ""
                    )
                if command[1] == "validate":
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        "Valid format 1.0.0; checked 1 content file(s)\n",
                        "",
                    )
                raise AssertionError(command)

            with (
                mock.patch.object(self.verify_tool.sys, "platform", "win32"),
                mock.patch.object(
                    self.verify_tool.subprocess,
                    "run",
                    side_effect=fake_run,
                ) as run,
            ):
                message = self.verify_tool.verify_windows_exe(archive)
            self.assertIn("Verified Windows executable archive", message)
            self.assertEqual(run.call_count, 2)
            self.assertEqual(
                Path(run.call_args_list[0].args[0][0]).name, "moonanchor.exe"
            )
            self.assertIn(top, str(run.call_args_list[0].args[0][0]))
            for call in run.call_args_list:
                env = call.kwargs["env"]
                self.assertNotIn("PYTHONPATH", env)
                self.assertNotIn("PYTHONHOME", env)

    def test_clean_environment_removes_python_override_variables(self):
        with mock.patch.dict(
            os.environ,
            {
                "PYTHONPATH": "secret",
                "PYTHONHOME": "secret",
                "PYTHONSTARTUP": "secret",
                "SystemRoot": r"C:\Windows",
            },
        ):
            env = self.verify_tool._clean_environment()
        for key in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"):
            self.assertNotIn(key, env)
        windows = r"C:\Windows"
        self.assertEqual(
            env["PATH"],
            os.pathsep.join([os.path.join(windows, "System32"), windows]),
        )


if __name__ == "__main__":
    unittest.main()
