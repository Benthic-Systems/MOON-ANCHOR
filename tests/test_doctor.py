"""Tests for the read-only moonanchor doctor diagnostics."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import AssetBundle, ProcessCheckError
from moonanchor.adapters.record import AssetCatalog, RecordProfile
from moonanchor.cache import AssetCache
from moonanchor.doctor import (
    CATEGORY_ASSET_ACCESS,
    CATEGORY_COMPATIBILITY,
    CATEGORY_DEPENDENCIES,
    CATEGORY_INSTALLATION,
    CATEGORY_LOCAL_STATE,
    CATEGORY_RUNTIME,
    STATUS_FAILED,
    STATUS_OK,
    STATUS_SKIPPED,
    STATUS_UNAVAILABLE,
    STATUS_UNKNOWN,
    STATUS_WARN,
    DiagnosticCheck,
    DoctorReport,
    run_doctor,
)

EXE = "Record/Binaries/Win64/Record-Win64-Shipping.exe"
PAK = "Record/Content/Paks/Record-WindowsNoEditor.pak"
SCRIPT = "Record/Content/Script.uep"


def make_install(root, *, executable=True, pak=True, script=True):
    root.mkdir(parents=True, exist_ok=True)
    files = {}
    if executable:
        files[EXE] = b"exe"
    if pak:
        files[PAK] = b"pak"
    if script:
        files[SCRIPT] = b"uep"
    for relative, data in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def write_catalog(path):
    path.write_text(
        AssetCatalog.from_listing(
            "Record/Data/DT_Test.uasset\nRecord/Data/DT_Test.uexp\n"
        ).to_json(),
        encoding="utf-8",
    )
    return path


def make_repak(base):
    path = base / "repak.exe"
    path.write_bytes(b"not a real executable")
    return path


def snapshot(root):
    entries = []
    for path in sorted(root.rglob("*")):
        info = path.stat()
        entries.append(
            (
                str(path.relative_to(root)),
                path.is_dir(),
                info.st_size,
                info.st_mtime_ns,
            )
        )
    return tuple(entries)


class DoctorTestCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = make_install(self.base / "game")
        self.cache = self.base / "cache"
        self.state = self.base / "state"
        self.catalog = write_catalog(self.base / "catalog.json")
        self.repak = make_repak(self.base)
        self.env = {
            "MOONANCHOR_RECORD_CATALOG": str(self.catalog),
            "MOONANCHOR_RECORD_PAK_KEY": "secret-key-value",
        }

    def diagnose(self, **overrides):
        kwargs = {
            "game_root": self.root,
            "state_dir": self.state,
            "cache_root": self.cache,
            "repak_path": self.repak,
            "env": self.env,
            "platform": "win32",
            "steam_roots": (),
            "processes": lambda: (),
        }
        kwargs.update(overrides)
        return run_doctor(**kwargs)

    def check(self, report, category, name):
        for item in report.checks_for(category):
            if item.name == name:
                return item
        self.fail(
            f"missing check {category}/{name}: "
            f"{[(c.category, c.name) for c in report.checks]}"
        )


class DoctorReportTests(DoctorTestCase):
    def test_complete_installation_is_ready(self):
        self.state.mkdir()
        AssetCache(self.cache).write_asset(
            "Record/Data/DT_Test.uasset",
            AssetBundle({"DT_Test.uasset": b"data"}),
        )
        report = self.diagnose()
        self.assertEqual(report.root, self.root)
        self.assertEqual(report.overall_status, STATUS_OK)
        for category, name in (
            (CATEGORY_INSTALLATION, "Game root"),
            (CATEGORY_INSTALLATION, "Game executable"),
            (CATEGORY_INSTALLATION, "Main pak"),
            (CATEGORY_INSTALLATION, "Optional Script.uep"),
            (CATEGORY_ASSET_ACCESS, "Profile initialized"),
            (CATEGORY_ASSET_ACCESS, "Asset catalog"),
            (CATEGORY_ASSET_ACCESS, "Encryption key"),
            (CATEGORY_DEPENDENCIES, "Python"),
            (CATEGORY_DEPENDENCIES, "repak"),
            (CATEGORY_LOCAL_STATE, "Cache directory"),
            (CATEGORY_LOCAL_STATE, "Install state"),
            (CATEGORY_RUNTIME, "Game process"),
        ):
            with self.subTest(category=category, name=name):
                self.assertEqual(
                    self.check(report, category, name).status, STATUS_OK
                )
        self.assertEqual(
            self.check(
                report, CATEGORY_COMPATIBILITY, "Full-release validation"
            ).status,
            STATUS_UNKNOWN,
        )
        rendered = report.render()
        self.assertIn("MOON ANCHOR DOCTOR", rendered)
        self.assertIn("Ready for supported demo workflows.", rendered)
        self.assertNotIn("secret-key-value", rendered)

    def test_missing_executable_is_reported(self):
        root = make_install(self.base / "no-exe", executable=False)
        report = self.diagnose(game_root=root)
        item = self.check(report, CATEGORY_INSTALLATION, "Game executable")
        self.assertEqual(item.status, STATUS_FAILED)
        self.assertIn(str(root / EXE), item.detail)
        self.assertEqual(report.overall_status, STATUS_FAILED)

    def test_missing_pak_is_reported(self):
        root = make_install(self.base / "no-pak", pak=False)
        report = self.diagnose(game_root=root)
        item = self.check(report, CATEGORY_INSTALLATION, "Main pak")
        self.assertEqual(item.status, STATUS_FAILED)
        self.assertIn(str(root / PAK), item.detail)
        self.assertEqual(report.overall_status, STATUS_FAILED)

    def test_missing_script_archive_is_unavailable(self):
        root = make_install(self.base / "no-script", script=False)
        report = self.diagnose(game_root=root)
        item = self.check(report, CATEGORY_INSTALLATION, "Optional Script.uep")
        self.assertEqual(item.status, STATUS_UNAVAILABLE)
        self.assertEqual(report.overall_status, STATUS_OK)
    def test_missing_repak_is_a_warning(self):
        report = self.diagnose(repak_path=None, env=dict(self.env, PATH=""))
        item = self.check(report, CATEGORY_DEPENDENCIES, "repak")
        self.assertEqual(item.status, STATUS_WARN)
        self.assertIn("not found", item.detail)
        self.assertEqual(report.overall_status, STATUS_WARN)

    def test_invalid_repak_configuration_is_failed(self):
        env = dict(self.env, MOONANCHOR_REPAK="   ")
        report = self.diagnose(repak_path=None, env=env)
        item = self.check(report, CATEGORY_DEPENDENCIES, "repak")
        self.assertEqual(item.status, STATUS_FAILED)
        self.assertIn("invalid", item.detail)

    def test_missing_cache_directory_is_unavailable_without_creating_it(self):
        report = self.diagnose()
        item = self.check(report, CATEGORY_LOCAL_STATE, "Cache directory")
        self.assertEqual(item.status, STATUS_UNAVAILABLE)
        self.assertFalse(self.cache.exists())

    def test_missing_configuration_reports_catalog_failure(self):
        report = self.diagnose(env={"PATH": ""}, repak_path=None)
        self.assertEqual(
            self.check(
                report, CATEGORY_ASSET_ACCESS, "Encryption key"
            ).status,
            STATUS_UNAVAILABLE,
        )
        catalog = self.check(report, CATEGORY_ASSET_ACCESS, "Asset catalog")
        self.assertEqual(catalog.status, STATUS_FAILED)
        self.assertIn("catalog", catalog.detail.lower())
        self.assertEqual(report.overall_status, STATUS_FAILED)

    def test_running_game_is_a_warning(self):
        path = self.root / EXE
        report = self.diagnose(processes=lambda: ((4242, str(path)),))
        item = self.check(report, CATEGORY_RUNTIME, "Game process")
        self.assertEqual(item.status, STATUS_WARN)
        self.assertIn("4242", item.detail)
        self.assertEqual(report.overall_status, STATUS_WARN)

    def test_process_check_failure_is_reported(self):
        def broken():
            raise ProcessCheckError("cannot enumerate processes")

        report = self.diagnose(processes=broken)
        item = self.check(report, CATEGORY_RUNTIME, "Game process")
        self.assertEqual(item.status, STATUS_FAILED)
        self.assertIn("cannot enumerate", item.detail)

    def test_permission_errors_are_reported(self):
        self.cache.mkdir()
        with mock.patch.object(
            AssetCache,
            "list_assets",
            side_effect=PermissionError("cache denied"),
        ):
            report = self.diagnose()
        item = self.check(report, CATEGORY_LOCAL_STATE, "Cache directory")
        self.assertEqual(item.status, STATUS_FAILED)
        self.assertIn("denied", item.detail)

        with mock.patch.object(
            RecordProfile,
            "load_catalog",
            side_effect=PermissionError("catalog denied"),
        ):
            report = self.diagnose()
        item = self.check(report, CATEGORY_ASSET_ACCESS, "Asset catalog")
        self.assertEqual(item.status, STATUS_FAILED)
        self.assertIn("denied", item.detail)

    def test_read_only_behavior(self):
        self.state.mkdir()
        AssetCache(self.cache).write_asset(
            "Record/Data/DT_Test.uasset",
            AssetBundle({"DT_Test.uasset": b"data"}),
        )
        before = snapshot(self.base)
        self.diagnose()
        self.assertEqual(snapshot(self.base), before)

    def test_no_installation_found(self):
        report = self.diagnose(game_root=None, state_dir=None)
        self.assertEqual(
            self.check(report, CATEGORY_INSTALLATION, "Game root").status,
            STATUS_FAILED,
        )
        self.assertEqual(
            self.check(report, CATEGORY_INSTALLATION, "Game files").status,
            STATUS_SKIPPED,
        )
        self.assertEqual(
            self.check(
                report, CATEGORY_ASSET_ACCESS, "Profile initialized"
            ).status,
            STATUS_SKIPPED,
        )
        self.assertEqual(
            self.check(report, CATEGORY_RUNTIME, "Game process").status,
            STATUS_SKIPPED,
        )
        self.assertEqual(report.overall_status, STATUS_FAILED)

    def test_invalid_status_is_rejected(self):
        with self.assertRaises(ValueError):
            DiagnosticCheck(CATEGORY_INSTALLATION, "Game root", "bogus")


class DoctorCliTests(unittest.TestCase):
    def test_cli_prints_report_and_sets_exit_status(self):
        from moonanchor import cli

        ready = DoctorReport(
            root=None,
            checks=(
                DiagnosticCheck(
                    CATEGORY_INSTALLATION, "Game root", STATUS_OK, "ok"
                ),
            ),
        )
        output = io.StringIO()
        with mock.patch(
            "moonanchor.doctor.run_doctor", return_value=ready
        ), redirect_stdout(output):
            self.assertEqual(cli.main(["doctor"]), 0)
        self.assertIn("MOON ANCHOR DOCTOR", output.getvalue())
        self.assertIn("Ready for supported demo workflows.", output.getvalue())

        failed = DoctorReport(
            root=None,
            checks=(
                DiagnosticCheck(
                    CATEGORY_INSTALLATION,
                    "Game root",
                    STATUS_FAILED,
                    "missing",
                ),
            ),
        )
        output = io.StringIO()
        with mock.patch(
            "moonanchor.doctor.run_doctor", return_value=failed
        ), redirect_stdout(output):
            self.assertEqual(cli.main(["doctor"]), 1)
        self.assertIn("Not ready", output.getvalue())
