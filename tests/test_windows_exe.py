import hashlib
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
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
        license_patch = mock.patch.object(
            cls.build_tool, "_python_license_source", return_value=ROOT / "LICENSE"
        )
        license_patch.start()
        cls.addClassCleanup(license_patch.stop)
        notices_patch = mock.patch.object(cls.build_tool, "_stage_runtime_notices")
        notices_patch.start()
        cls.addClassCleanup(notices_patch.stop)
        runtime_patch = mock.patch.object(cls.build_tool, "_verify_external_runtime")
        runtime_patch.start()
        cls.addClassCleanup(runtime_patch.stop)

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

    def test_source_date_epoch_defaults_validation_and_git_fallback(self):
        resolve = self.build_tool._resolve_source_date_epoch
        self.assertEqual(resolve({"SOURCE_DATE_EPOCH": "0"}), "0")
        self.assertEqual(
            resolve({"SOURCE_DATE_EPOCH": "0000000001"}), "1"
        )
        self.assertEqual(
            resolve({"SOURCE_DATE_EPOCH": "4294967295"}), "4294967295"
        )
        for bad in (
            "",
            " 1",
            "1 ",
            "-1",
            "+1",
            "1.0",
            "abc",
            "4294967296",
            "11111111111",
            None,
            5,
        ):
            with self.subTest(source_date_epoch=bad):
                with self.assertRaisesRegex(
                    self.build_tool.WindowsExeError,
                    "SOURCE_DATE_EPOCH",
                ):
                    resolve({"SOURCE_DATE_EPOCH": bad})
        with mock.patch.object(
            self.build_tool.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(
                ["git"], 0, "1766188800\n", ""
            ),
        ) as run:
            self.assertEqual(resolve({}), "1766188800")
        self.assertEqual(run.call_args.args[0][0], "git")
        for failure in (
            subprocess.CompletedProcess(["git"], 1, "", "fatal"),
            subprocess.CompletedProcess(["git"], 0, "not-a-time\n", ""),
            subprocess.CompletedProcess(["git"], 0, "4294967296\n", ""),
        ):
            with self.subTest(failure=failure):
                with mock.patch.object(
                    self.build_tool.subprocess,
                    "run",
                    return_value=failure,
                ):
                    self.assertEqual(
                        resolve({}),
                        str(self.build_tool._DEFAULT_SOURCE_DATE_EPOCH),
                    )
        with mock.patch.object(
            self.build_tool.subprocess, "run", side_effect=OSError("no git")
        ):
            self.assertEqual(
                resolve({}),
                str(self.build_tool._DEFAULT_SOURCE_DATE_EPOCH),
            )
        with mock.patch.dict(
            os.environ, {"MOONANCHOR_REPRO_TEST": "1"}, clear=False
        ):
            env = self.build_tool._reproducible_build_environment(
                "1766188800"
            )
        self.assertEqual(env["MOONANCHOR_REPRO_TEST"], "1")
        self.assertEqual(env["PYTHONHASHSEED"], "0")
        self.assertEqual(env["SOURCE_DATE_EPOCH"], "1766188800")
        with mock.patch.dict(
            os.environ,
            {
                "PYTHONHASHSEED": "random",
                "SOURCE_DATE_EPOCH": "1",
                "MOONANCHOR_REPRO_TEST": "1",
            },
            clear=False,
        ):
            overridden = self.build_tool._reproducible_build_environment(
                "1766188800"
            )
            self.assertEqual(overridden["PYTHONHASHSEED"], "0")
            self.assertEqual(
                overridden["SOURCE_DATE_EPOCH"], "1766188800"
            )
            self.assertEqual(overridden["MOONANCHOR_REPRO_TEST"], "1")
            self.assertEqual(os.environ["PYTHONHASHSEED"], "random")
            self.assertEqual(os.environ["SOURCE_DATE_EPOCH"], "1")

    def test_build_runs_pyinstaller_with_reproducible_environment(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "out"
            seen = {}

            def fake_run(command, **kwargs):
                seen["command"] = command
                seen["env"] = kwargs.get("env")
                dist = (
                    Path(command[command.index("--distpath") + 1])
                    / "moonanchor"
                )
                dist.mkdir(parents=True)
                (dist / "moonanchor.exe").write_bytes(b"exe")
                return subprocess.CompletedProcess(command, 0, "", "")

            with (
                mock.patch.object(self.build_tool.sys, "platform", "win32"),
                mock.patch.dict(
                    sys.modules,
                    {"PyInstaller": types.ModuleType("PyInstaller")},
                ),
                mock.patch.object(
                    self.build_tool,
                    "_resolve_source_date_epoch",
                    return_value="1766188800",
                ),
                mock.patch.object(
                    self.build_tool.subprocess,
                    "run",
                    side_effect=fake_run,
                ),
            ):
                archive, checksum = self.build_tool.build_windows_exe(output)
            self.assertEqual(seen["env"]["PYTHONHASHSEED"], "0")
            self.assertEqual(seen["env"]["SOURCE_DATE_EPOCH"], "1766188800")
            self.assertEqual(
                Path(seen["env"]["PYINSTALLER_CONFIG_DIR"]).name, "pyinstaller-cache"
            )
            self.assertEqual(seen["command"][-1], str(self.build_tool.WINDOWS_SPEC))
            self.assertNotIn("--onefile", seen["command"])
            self.assertEqual(
                archive.name,
                f"moonanchor-{moonanchor.__version__}-win64.zip",
            )
            self.assertEqual(
                checksum.read_text(encoding="ascii"),
                f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  "
                f"{archive.name}\n",
            )

    def test_verify_reproducible_build_compares_and_cleans_up_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)

            def make_builder(payloads):
                calls = iter(payloads)

                def builder(output_dir, *, python=None):
                    out = Path(output_dir)
                    out.mkdir(parents=True, exist_ok=True)
                    archive_bytes, checksum_bytes = next(calls)
                    archive = out / "moonanchor-1.0.0-win64.zip"
                    checksum = out / "SHA256SUMS"
                    archive.write_bytes(archive_bytes)
                    checksum.write_bytes(checksum_bytes)
                    return archive, checksum

                return builder

            with mock.patch.object(
                self.build_tool,
                "build_windows_exe",
                side_effect=make_builder(
                    [(b"archive", b"sum"), (b"archive", b"sum")]
                ),
            ):
                archive, checksum = (
                    self.build_tool.verify_reproducible_windows_exe(
                        base / "ok"
                    )
                )
            self.assertTrue(archive.is_file())
            self.assertTrue(checksum.is_file())
            with mock.patch.object(
                self.build_tool,
                "build_windows_exe",
                side_effect=make_builder(
                    [(b"archive-1", b"sum"), (b"archive-2", b"sum")]
                ),
            ):
                with self.assertRaisesRegex(
                    self.build_tool.WindowsExeError, "not reproducible"
                ):
                    self.build_tool.verify_reproducible_windows_exe(
                        base / "bad"
                    )
            self.assertFalse(
                (base / "bad" / "moonanchor-1.0.0-win64.zip").exists()
            )
            self.assertFalse((base / "bad" / "SHA256SUMS").exists())

    def test_verify_reproducible_reports_the_differing_artifact(self):
        def builder_for(first, second):
            calls = iter((first, second))

            def builder(output_dir, *, python=None):
                out = Path(output_dir)
                out.mkdir(parents=True, exist_ok=True)
                archive_name, archive_bytes, checksum_bytes = next(calls)
                archive = out / archive_name
                checksum = out / "SHA256SUMS"
                archive.write_bytes(archive_bytes)
                checksum.write_bytes(checksum_bytes)
                return archive, checksum

            return builder

        cases = (
            (
                "checksum-only",
                ("moonanchor-1.0.0-win64.zip", b"archive", b"sum-1"),
                ("moonanchor-1.0.0-win64.zip", b"archive", b"sum-2"),
                "checksum file",
            ),
            (
                "archive-name",
                ("moonanchor-1.0.0-win64.zip", b"archive", b"sum"),
                ("moonanchor-1.0.0-win64-other.zip", b"archive", b"sum"),
                "archive name",
            ),
            (
                "archive-bytes",
                ("moonanchor-1.0.0-win64.zip", b"archive-1", b"sum"),
                ("moonanchor-1.0.0-win64.zip", b"archive-2", b"sum"),
                "archive SHA-256",
            ),
        )
        for label, first, second, pattern in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as temp:
                base = Path(temp)
                with mock.patch.object(
                    self.build_tool,
                    "build_windows_exe",
                    side_effect=builder_for(first, second),
                ):
                    with self.assertRaisesRegex(
                        self.build_tool.WindowsExeError, pattern
                    ) as caught:
                        self.build_tool.verify_reproducible_windows_exe(
                            base / "out"
                        )
                message = str(caught.exception)
                if label == "checksum-only":
                    self.assertNotIn("archive SHA-256", message)
                self.assertFalse((base / "out" / first[0]).exists())
                self.assertFalse((base / "out" / "SHA256SUMS").exists())

    def test_verify_reproducible_cleans_up_when_second_build_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            calls = 0

            def builder(output_dir, *, python=None):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise self.build_tool.WindowsExeError(
                        "second build failed"
                    )
                out = Path(output_dir)
                out.mkdir(parents=True, exist_ok=True)
                archive = out / "moonanchor-1.0.0-win64.zip"
                checksum = out / "SHA256SUMS"
                archive.write_bytes(b"archive")
                checksum.write_bytes(b"sum")
                return archive, checksum

            with mock.patch.object(
                self.build_tool,
                "build_windows_exe",
                side_effect=builder,
            ):
                with self.assertRaisesRegex(
                    self.build_tool.WindowsExeError, "second build failed"
                ):
                    self.build_tool.verify_reproducible_windows_exe(
                        base / "out"
                    )
            self.assertFalse(
                (base / "out" / "moonanchor-1.0.0-win64.zip").exists()
            )
            self.assertFalse((base / "out" / "SHA256SUMS").exists())

    def test_build_bundles_repak_licenses_and_quickstart(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            repak_dir = base / "repak"
            repak_dir.mkdir()
            payloads = {
                "repak.exe": b"repak-exe",
                "LICENSE-APACHE": b"apache license",
                "LICENSE-MIT": b"mit license",
                "README.md": b"repak readme",
            }
            for name, payload in payloads.items():
                (repak_dir / name).write_bytes(payload)
            output = base / "out"

            def fake_run(command, **kwargs):
                dist = (
                    Path(command[command.index("--distpath") + 1])
                    / "moonanchor"
                )
                dist.mkdir(parents=True)
                (dist / "moonanchor.exe").write_bytes(b"exe")
                return subprocess.CompletedProcess(command, 0, "", "")

            with (
                mock.patch.object(self.build_tool.sys, "platform", "win32"),
                mock.patch.dict(
                    sys.modules,
                    {"PyInstaller": types.ModuleType("PyInstaller")},
                ),
                mock.patch.object(
                    self.build_tool,
                    "_resolve_source_date_epoch",
                    return_value="1766188800",
                ),
                mock.patch.object(
                    self.build_tool.subprocess, "run", side_effect=fake_run
                ),
            ):
                archive, _ = self.build_tool.build_windows_exe(
                    output, repak_dir=repak_dir
                )
            top = f"moonanchor-{moonanchor.__version__}-win64"
            with zipfile.ZipFile(archive) as handle:
                names = handle.namelist()
                self.assertIn(f"{top}/QUICKSTART.txt", names)
                self.assertEqual(handle.read(f"{top}/LICENSE.txt"), (ROOT / "LICENSE").read_bytes())
                self.assertEqual(handle.read(f"{top}/licenses/python/LICENSE.txt"), (ROOT / "LICENSE").read_bytes())
                self.assertIn(f"{top}/repak.exe", names)
                self.assertEqual(
                    handle.read(f"{top}/repak.exe"), payloads["repak.exe"]
                )
                for name in ("LICENSE-APACHE", "LICENSE-MIT", "README.md"):
                    self.assertEqual(
                        handle.read(f"{top}/licenses/repak/{name}"),
                        payloads[name],
                    )

    def test_build_rejects_missing_ui_assets(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            output = base / "out"
            with (
                mock.patch.object(
                    self.build_tool.sys, "platform", "win32"
                ),
                mock.patch.object(
                    self.build_tool, "_ASSETS_SOURCE_DIR", base / "missing"
                ),
            ):
                with self.assertRaisesRegex(
                    self.build_tool.WindowsExeError, "missing UI asset"
                ):
                    self.build_tool.build_windows_exe(output)

    def test_build_rejects_incomplete_or_empty_repak_bundle(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            repak_dir = base / "repak"
            repak_dir.mkdir()
            (repak_dir / "repak.exe").write_bytes(b"repak")
            with mock.patch.object(self.build_tool.sys, "platform", "win32"):
                with self.assertRaisesRegex(
                    self.build_tool.WindowsExeError, "missing repak bundle"
                ):
                    self.build_tool.build_windows_exe(
                        base / "out", repak_dir=repak_dir
                    )
            for name in (
                "repak.exe",
                "LICENSE-APACHE",
                "LICENSE-MIT",
                "README.md",
            ):
                (repak_dir / name).write_bytes(
                    b"" if name == "LICENSE-MIT" else b"content"
                )
            with mock.patch.object(self.build_tool.sys, "platform", "win32"):
                with self.assertRaisesRegex(
                    self.build_tool.WindowsExeError,
                    "empty repak bundle file",
                ):
                    self.build_tool.build_windows_exe(
                        base / "out", repak_dir=repak_dir
                    )

    def test_verify_reproducible_passes_repak_dir_to_both_builds(self):
        def builder(output_dir, *, python=None, repak_dir=None):
            seen.append(repak_dir)
            out = Path(output_dir)
            out.mkdir(parents=True, exist_ok=True)
            archive = out / "moonanchor-1.0.0-win64.zip"
            checksum = out / "SHA256SUMS"
            archive.write_bytes(b"archive")
            checksum.write_bytes(b"sum")
            return archive, checksum

        seen = []
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch.object(
                self.build_tool, "build_windows_exe", side_effect=builder
            ):
                self.build_tool.verify_reproducible_windows_exe(
                    Path(temp) / "out", repak_dir="repak-dir"
                )
        self.assertEqual(seen, ["repak-dir", "repak-dir"])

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
            link = base / "moonanchor-1.0.0-win64.zip"
            with zipfile.ZipFile(link, "w") as archive:
                info = zipfile.ZipInfo("moonanchor-1.0.0-win64/link")
                info.external_attr = 0o120777 << 16
                archive.writestr(info, b"target")
            with zipfile.ZipFile(link) as archive:
                with self.assertRaisesRegex(
                    self.verify_tool.WindowsExeVerifyError, "link"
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
                if command[1:] == ["creator", "--check-studio"]:
                    return subprocess.CompletedProcess(command, 0, "Studio preview resources verified.\n", "")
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
            self.assertEqual(run.call_count, 3)
            self.assertEqual(
                Path(run.call_args_list[0].args[0][0]).name, "moonanchor.exe"
            )
            self.assertIn(top, str(run.call_args_list[0].args[0][0]))
            for call in run.call_args_list:
                env = call.kwargs["env"]
                self.assertNotIn("PYTHONPATH", env)
                self.assertNotIn("PYTHONHOME", env)

    def test_verify_can_require_bundled_repak(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            archive = base / "moonanchor-1.0.0-win64.zip"
            top = "moonanchor-1.0.0-win64"
            with zipfile.ZipFile(archive, "w") as handle:
                handle.writestr(f"{top}/moonanchor.exe", b"fake exe")
                handle.writestr(f"{top}/QUICKSTART.txt", b"quickstart")
                handle.writestr(f"{top}/repak.exe", b"fake repak")
                handle.writestr(
                    f"{top}/licenses/repak/LICENSE-APACHE", b"apache"
                )
                handle.writestr(
                    f"{top}/licenses/repak/LICENSE-MIT", b"mit"
                )
                handle.writestr(f"{top}/licenses/repak/README.md", b"readme")

            def fake_run(command, **kwargs):
                executable = Path(command[0]).name
                if executable == "repak.exe":
                    return subprocess.CompletedProcess(
                        command, 0, "repak_cli 0.2.3\n", ""
                    )
                if command[1:] == ["creator", "--check-studio"]:
                    return subprocess.CompletedProcess(command, 0, "Studio preview resources verified.\n", "")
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
                message = self.verify_tool.verify_windows_exe(
                    archive, require_repak=True
                )
            self.assertIn("Verified Windows executable archive", message)
            self.assertEqual(run.call_count, 4)
            self.assertEqual(
                Path(run.call_args_list[0].args[0][0]).name, "repak.exe"
            )

            missing_dir = base / "missing"
            missing_dir.mkdir()
            missing = missing_dir / "moonanchor-1.0.0-win64.zip"
            with zipfile.ZipFile(missing, "w") as handle:
                handle.writestr(f"{top}/moonanchor.exe", b"fake exe")
            with (
                mock.patch.object(self.verify_tool.sys, "platform", "win32"),
                mock.patch.object(
                    self.verify_tool.subprocess, "run", side_effect=fake_run
                ),
            ):
                with self.assertRaisesRegex(
                    self.verify_tool.WindowsExeVerifyError, "repak.exe"
                ):
                    self.verify_tool.verify_windows_exe(
                        missing, require_repak=True
                    )

            no_quickstart_dir = base / "no-quickstart"
            no_quickstart_dir.mkdir()
            no_quickstart = (
                no_quickstart_dir / "moonanchor-1.0.0-win64.zip"
            )
            with zipfile.ZipFile(no_quickstart, "w") as handle:
                handle.writestr(f"{top}/moonanchor.exe", b"fake exe")
                handle.writestr(f"{top}/repak.exe", b"fake repak")
                handle.writestr(
                    f"{top}/licenses/repak/LICENSE-APACHE", b"apache"
                )
                handle.writestr(
                    f"{top}/licenses/repak/LICENSE-MIT", b"mit"
                )
                handle.writestr(f"{top}/licenses/repak/README.md", b"readme")
            with (
                mock.patch.object(self.verify_tool.sys, "platform", "win32"),
                mock.patch.object(
                    self.verify_tool.subprocess, "run", side_effect=fake_run
                ),
            ):
                with self.assertRaisesRegex(
                    self.verify_tool.WindowsExeVerifyError,
                    "QUICKSTART.txt",
                ):
                    self.verify_tool.verify_windows_exe(
                        no_quickstart, require_repak=True
                    )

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
