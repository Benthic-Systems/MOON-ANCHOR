"""Tests for the read-only moonanchor doctor diagnostics."""
from contextlib import redirect_stdout
import hashlib
import io
import json
import threading
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import moonanchor.doctor as doctor_module
from moonanchor import AssetBundle, ProcessCheckError
from moonanchor.adapters.record import AssetCatalog, RecordProfile
from moonanchor.cache import (
    BLOB_CORRUPT,
    BLOB_INACCESSIBLE,
    BLOB_MISSING,
    AssetCache,
)
from moonanchor.doctor import (
    CATEGORY_ASSET_ACCESS,
    CATEGORY_COMPATIBILITY,
    CATEGORY_DEPENDENCIES,
    CATEGORY_INSTALLATION,
    CATEGORY_LOCAL_STATE,
    CATEGORY_RUNTIME,
    IMPACT_INFO,
    IMPACT_OPTIONAL,
    IMPACT_REQUIRED,
    READINESS_DEGRADED,
    READINESS_NOT_READY,
    READINESS_READY,
    READINESS_UNDETERMINED,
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
from moonanchor.install import InstallPayload, InstallPayloadFile, Installer
from moonanchor.processes import ProcessScanIncomplete

EXE = "Record/Binaries/Win64/Record-Win64-Shipping.exe"
PAK = "Record/Content/Paks/Record-WindowsNoEditor.pak"
SCRIPT = "Record/Content/Script.uep"
SECRET = "super-secret-key-value"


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


def write_catalog(path, listing="Record/Data/DT_Test.uasset\nRecord/Data/DT_Test.uexp\n"):
    path.write_text(
        AssetCatalog.from_listing(listing).to_json(), encoding="utf-8"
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


def cache_blobs(cache_root):
    return sorted(
        path
        for path in (cache_root / "blobs").rglob("*")
        if path.is_file()
    )


def make_check(status, impact, name="Check"):
    return DiagnosticCheck(CATEGORY_INSTALLATION, name, status, impact=impact)


class ReadinessModelTests(unittest.TestCase):
    def readiness(self, *checks):
        return DoctorReport(root=None, checks=checks).readiness

    def test_ready_needs_required_and_optional_ok(self):
        self.assertEqual(
            self.readiness(
                make_check(STATUS_OK, IMPACT_REQUIRED),
                make_check(STATUS_OK, IMPACT_OPTIONAL),
                make_check(STATUS_UNKNOWN, IMPACT_INFO),
            ),
            READINESS_READY,
        )

    def test_optional_warning_degrades(self):
        self.assertEqual(
            self.readiness(
                make_check(STATUS_OK, IMPACT_REQUIRED),
                make_check(STATUS_WARN, IMPACT_OPTIONAL),
            ),
            READINESS_DEGRADED,
        )

    def test_required_warning_degrades(self):
        self.assertEqual(
            self.readiness(make_check(STATUS_WARN, IMPACT_REQUIRED)),
            READINESS_DEGRADED,
        )

    def test_required_failure_or_unavailable_is_not_ready(self):
        for status in (STATUS_FAILED, STATUS_UNAVAILABLE):
            with self.subTest(status=status):
                self.assertEqual(
                    self.readiness(make_check(status, IMPACT_REQUIRED)),
                    READINESS_NOT_READY,
                )

    def test_required_unknown_or_skipped_is_undetermined(self):
        for status in (STATUS_UNKNOWN, STATUS_SKIPPED):
            with self.subTest(status=status):
                self.assertEqual(
                    self.readiness(make_check(status, IMPACT_REQUIRED)),
                    READINESS_UNDETERMINED,
                )

    def test_optional_failure_degrades(self):
        self.assertEqual(
            self.readiness(
                make_check(STATUS_OK, IMPACT_REQUIRED),
                make_check(STATUS_FAILED, IMPACT_OPTIONAL),
            ),
            READINESS_DEGRADED,
        )

    def test_no_required_checks_is_undetermined(self):
        self.assertEqual(
            self.readiness(make_check(STATUS_OK, IMPACT_INFO)),
            READINESS_UNDETERMINED,
        )

    def test_info_statuses_never_change_readiness(self):
        for status in (
            STATUS_FAILED,
            STATUS_WARN,
            STATUS_UNAVAILABLE,
            STATUS_UNKNOWN,
            STATUS_SKIPPED,
        ):
            with self.subTest(status=status):
                self.assertEqual(
                    self.readiness(
                        make_check(STATUS_OK, IMPACT_REQUIRED),
                        make_check(status, IMPACT_INFO),
                    ),
                    READINESS_READY,
                )

    def test_readiness_text_never_claims_full_compatibility(self):
        report = DoctorReport(
            root=None,
            checks=(make_check(STATUS_OK, IMPACT_REQUIRED),),
        )
        self.assertEqual(report.readiness, READINESS_READY)
        self.assertIn("not verified", report.readiness_text())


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
            "MOONANCHOR_RECORD_PAK_KEY": SECRET,
        }

    def write_cached_asset(self, path="Record/Data/DT_Test.uasset", data=b"data", root=None):
        from moonanchor.adapters.record.profile import RecordProfile
        catalog = AssetCatalog.load(self.catalog)
        key = self.env.get("MOONANCHOR_RECORD_PAK_KEY")
        if root is None:
            root = self.root
        profile = RecordProfile(
            root,
            cache_root=self.cache,
            pak_key=key if isinstance(key, str) and key.strip() else None,
            repak_path=None,
            catalog=catalog,
        )
        name = path.rsplit("/", 1)[-1]
        source = profile.asset_source()
        catalog = profile.load_catalog()
        entries = source._expected_entries(catalog, path)
        fingerprint = source._bundle_fingerprint(entries, profile.installation_fingerprint())
        files = {name: data}
        companion = path[: -len(".uasset")] + ".uexp" if path.endswith(".uasset") else None
        if companion in catalog:
            files[companion.rsplit("/", 1)[-1]] = data
        AssetCache(self.cache).write_asset(
            path, AssetBundle(files), fingerprint=fingerprint
        )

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

class InstallationTests(DoctorTestCase):
    def test_complete_installation_is_ready(self):
        self.state.mkdir()
        self.write_cached_asset()
        with mock.patch.object(
            doctor_module, "_tool_version", return_value=("0.2.3", None)
        ):
            report = self.diagnose()
        self.assertEqual(report.root, self.root)
        self.assertEqual(report.readiness, READINESS_READY)
        for category, name in (
            (CATEGORY_INSTALLATION, "Game root"),
            (CATEGORY_INSTALLATION, "Game executable"),
            (CATEGORY_INSTALLATION, "Main pak"),
            (CATEGORY_INSTALLATION, "Optional Script.uep"),
            (CATEGORY_ASSET_ACCESS, "Profile initialized"),
            (CATEGORY_ASSET_ACCESS, "Asset catalog"),
            (CATEGORY_ASSET_ACCESS, "Catalog contents"),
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
        self.assertIn("Ready for supported demo workflows", rendered)
        self.assertNotIn(SECRET, rendered)

    def test_unverifiable_repak_version_is_warned_not_ok(self):
        self.write_cached_asset()
        with mock.patch.object(
            doctor_module,
            "_tool_version",
            return_value=(None, "version output was not recognized"),
        ):
            report = self.diagnose()
        item = self.check(report, CATEGORY_DEPENDENCIES, "repak")
        self.assertEqual(item.status, STATUS_WARN)
        self.assertEqual(report.readiness, READINESS_DEGRADED)

    def test_missing_executable_is_not_ready(self):
        root = make_install(self.base / "no-exe", executable=False)
        with mock.patch.object(
            doctor_module, "_tool_version", return_value=("0.2.3", None)
        ):
            report = self.diagnose(game_root=root)
        item = self.check(report, CATEGORY_INSTALLATION, "Game executable")
        self.assertEqual(item.status, STATUS_FAILED)
        self.assertIn(str(root / EXE), item.detail)
        self.assertEqual(report.readiness, READINESS_NOT_READY)

    def test_missing_pak_is_not_ready(self):
        root = make_install(self.base / "no-pak", pak=False)
        with mock.patch.object(
            doctor_module, "_tool_version", return_value=("0.2.3", None)
        ):
            report = self.diagnose(game_root=root)
        item = self.check(report, CATEGORY_INSTALLATION, "Main pak")
        self.assertEqual(item.status, STATUS_FAILED)
        self.assertIn(str(root / PAK), item.detail)
        self.assertEqual(report.readiness, READINESS_NOT_READY)

    def test_missing_script_archive_is_informational(self):
        root = make_install(self.base / "no-script", script=False)
        self.write_cached_asset(root=root)
        with mock.patch.object(
            doctor_module, "_tool_version", return_value=("0.2.3", None)
        ):
            report = self.diagnose(game_root=root)
        item = self.check(report, CATEGORY_INSTALLATION, "Optional Script.uep")
        self.assertEqual(item.status, STATUS_UNAVAILABLE)
        self.assertEqual(report.readiness, READINESS_READY)


class DependencyTests(DoctorTestCase):
    def test_missing_repak_warns(self):
        self.write_cached_asset()
        report = self.diagnose(
            repak_path=None, env=dict(self.env, PATH="")
        )
        item = self.check(report, CATEGORY_DEPENDENCIES, "repak")
        self.assertEqual(item.status, STATUS_WARN)
        self.assertIn("not found", item.detail)
        self.assertEqual(report.readiness, READINESS_DEGRADED)

    def test_invalid_repak_configuration_fails(self):
        env = dict(self.env, MOONANCHOR_REPAK="   ")
        report = self.diagnose(repak_path=None, env=env)
        item = self.check(report, CATEGORY_DEPENDENCIES, "repak")
        self.assertEqual(item.status, STATUS_FAILED)
        self.assertIn("invalid", item.detail)

    def test_configured_repak_that_is_not_a_file_fails(self):
        report = self.diagnose(repak_path=self.base / "absent-repak.exe")
        item = self.check(report, CATEGORY_DEPENDENCIES, "repak")
        self.assertEqual(item.status, STATUS_FAILED)
        self.assertIn("not a file", item.detail)


class AssetAccessTests(DoctorTestCase):
    def test_missing_catalog_configuration_is_not_ready(self):
        with mock.patch.object(
            doctor_module, "_tool_version", return_value=("0.2.3", None)
        ):
            report = self.diagnose(env={"PATH": ""}, repak_path=None)
        item = self.check(report, CATEGORY_ASSET_ACCESS, "Asset catalog")
        self.assertEqual(item.status, STATUS_UNAVAILABLE)
        self.assertEqual(
            self.check(
                report, CATEGORY_ASSET_ACCESS, "Encryption key"
            ).status,
            STATUS_UNAVAILABLE,
        )
        self.assertEqual(report.readiness, READINESS_NOT_READY)

    def test_malformed_catalog_is_failed(self):
        self.catalog.write_text("{not json", encoding="utf-8")
        with mock.patch.object(
            doctor_module, "_tool_version", return_value=("0.2.3", None)
        ):
            report = self.diagnose()
        item = self.check(report, CATEGORY_ASSET_ACCESS, "Asset catalog")
        self.assertEqual(item.status, STATUS_FAILED)
        self.assertEqual(report.readiness, READINESS_NOT_READY)

    def test_empty_catalog_is_unavailable(self):
        self.catalog.write_text(
            AssetCatalog.from_listing("").to_json(), encoding="utf-8"
        )
        with mock.patch.object(
            doctor_module, "_tool_version", return_value=("0.2.3", None)
        ):
            report = self.diagnose()
        item = self.check(report, CATEGORY_ASSET_ACCESS, "Asset catalog")
        self.assertEqual(item.status, STATUS_UNAVAILABLE)
        self.assertIn("empty", item.detail)
        self.assertEqual(report.readiness, READINESS_NOT_READY)

    def test_catalog_outside_record_mount_degrades(self):
        self.catalog.write_text(
            AssetCatalog.from_listing("Other/A.uasset\n").to_json(),
            encoding="utf-8",
        )
        with mock.patch.object(
            doctor_module, "_tool_version", return_value=("0.2.3", None)
        ):
            report = self.diagnose()
        contents = self.check(report, CATEGORY_ASSET_ACCESS, "Catalog contents")
        self.assertEqual(contents.status, STATUS_WARN)
        self.assertIn("outside the Record", contents.detail)
        self.assertEqual(report.readiness, READINESS_NOT_READY)

    def test_pak_correspondence_is_unknown(self):
        self.write_cached_asset()
        with mock.patch.object(
            doctor_module, "_tool_version", return_value=("0.2.3", None)
        ):
            report = self.diagnose()
        item = self.check(report, CATEGORY_ASSET_ACCESS, "Pak correspondence")
        self.assertEqual(item.status, STATUS_UNKNOWN)
        self.assertIn("not verified", item.detail)
        self.assertEqual(report.readiness, READINESS_READY)

    def test_key_is_reported_present_without_value(self):
        with mock.patch.object(
            doctor_module, "_tool_version", return_value=("0.2.3", None)
        ):
            report = self.diagnose()
        item = self.check(report, CATEGORY_ASSET_ACCESS, "Encryption key")
        self.assertEqual(item.status, STATUS_OK)
        self.assertEqual(item.detail, "configured")
        self.assertNotIn(SECRET, report.render())


class CacheIntegrityTests(DoctorTestCase):
    def write_asset(self, path="Record/Data/DT_Test.uasset", data=b"data"):
        name = path.rsplit("/", 1)[-1]
        AssetCache(self.cache).write_asset(path, AssetBundle({name: data}))

    def test_valid_cache_is_complete(self):
        self.write_asset()
        verification = AssetCache(self.cache).verify()
        self.assertTrue(verification.complete)
        self.assertEqual(verification.asset_count, 1)
        self.assertEqual(verification.references, 1)
        self.assertEqual(verification.physical_bytes, 4)

    def test_missing_blob_is_reported(self):
        self.write_asset()
        cache_blobs(self.cache)[0].unlink()
        verification = AssetCache(self.cache).verify()
        self.assertFalse(verification.complete)
        self.assertEqual(verification.state_counts().get(BLOB_MISSING), 1)
        with mock.patch.object(
            doctor_module, "_tool_version", return_value=("0.2.3", None)
        ):
            report = self.diagnose()
        item = self.check(report, CATEGORY_LOCAL_STATE, "Cache directory")
        self.assertEqual(item.status, STATUS_WARN)
        self.assertIn(BLOB_MISSING, item.detail)

    def test_corrupt_blob_is_reported(self):
        self.write_asset(data=b"data")
        blob = cache_blobs(self.cache)[0]
        blob.write_bytes(b"DATE")
        verification = AssetCache(self.cache).verify()
        self.assertEqual(verification.state_counts().get(BLOB_CORRUPT), 1)
        self.assertFalse(verification.complete)

    def test_inaccessible_blob_is_reported(self):
        self.write_asset()
        real_read = Path.open
        cache = self.cache

        def deny(path, *args, **kwargs):
            try:
                relative = path.relative_to(cache)
            except ValueError:
                return real_read(path, *args, **kwargs)
            if relative.parts and relative.parts[0] == "blobs":
                raise PermissionError("denied")
            return real_read(path, *args, **kwargs)

        with mock.patch.object(Path, "open", deny):
            verification = AssetCache(self.cache).verify()
        self.assertEqual(
            verification.state_counts().get(BLOB_INACCESSIBLE), 1
        )

    def test_verify_is_read_only(self):
        self.write_asset()
        before = snapshot(self.cache)
        AssetCache(self.cache).verify()
        self.assertEqual(snapshot(self.cache), before)

    def test_duplicate_blob_references_count_once(self):
        cache = AssetCache(self.cache)
        cache.write_asset("Record/A.uasset", AssetBundle({"A.uasset": b"same"}))
        cache.write_asset("Record/B.uasset", AssetBundle({"B.uasset": b"same"}))
        verification = cache.verify()
        self.assertEqual(verification.asset_count, 2)
        self.assertEqual(verification.references, 2)
        self.assertEqual(len(verification.blobs), 1)
        self.assertEqual(verification.physical_bytes, 4)

    def test_unreadable_index_is_incomplete(self):
        self.cache.mkdir()
        (self.cache / "index.json").write_text("{bad", encoding="utf-8")
        verification = AssetCache(self.cache).verify()
        self.assertFalse(verification.complete)
        self.assertIn("cannot read cache index", verification.detail)

class LocalStateTests(DoctorTestCase):
    def install_one(
        self,
        mod_id="demo-mod",
        path="Record/Content/Paks/demo_P.pak",
        original=b"original pak bytes",
    ):
        destination = self.root / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(original)
        data = b"mod pak bytes"
        payload = InstallPayload(
            mod_id,
            (
                InstallPayloadFile(
                    path=path,
                    data=data,
                    sha256=hashlib.sha256(data).hexdigest(),
                    size=len(data),
                ),
            ),
        )
        Installer(self.root, self.state).apply_install(payload)
        return original

    def test_state_path_that_is_a_file_is_reported(self):
        self.state.write_bytes(b"not a directory")
        with mock.patch.object(
            doctor_module, "_tool_version", return_value=("0.2.3", None)
        ):
            report = self.diagnose()
        item = self.check(report, CATEGORY_LOCAL_STATE, "Install state")
        self.assertEqual(item.status, STATUS_FAILED)
        self.assertIn("not a directory", item.detail)

    def test_backup_accounting_uses_verified_files_and_unique_originals(self):
        self.install_one()
        with mock.patch.object(
            doctor_module, "_tool_version", return_value=("0.2.3", None)
        ):
            report = self.diagnose()
        self.assertEqual(
            self.check(
                report, CATEGORY_LOCAL_STATE, "Install integrity"
            ).status,
            STATUS_OK,
        )
        storage = self.check(report, CATEGORY_LOCAL_STATE, "Backup storage")
        self.assertEqual(storage.status, STATUS_OK)
        self.assertIn("in files under the state directory", storage.detail)
        self.assertIn("unique original file(s)", storage.detail)

    def test_duplicate_backups_count_once_in_metadata(self):
        self.install_one(
            "mod-a", "Record/Content/Paks/a_P.pak", b"shared original"
        )
        self.install_one(
            "mod-b", "Record/Content/Paks/b_P.pak", b"shared original"
        )
        with mock.patch.object(
            doctor_module, "_tool_version", return_value=("0.2.3", None)
        ):
            report = self.diagnose()
        storage = self.check(report, CATEGORY_LOCAL_STATE, "Backup storage")
        self.assertIn("across 1 unique original file(s)", storage.detail)

    def test_missing_backup_blob_is_unknown(self):
        self.install_one()
        record = Installer(self.root, self.state).list_installs()[0]
        digest = record.files[0].original_sha256
        blob = next(path for path in self.state.rglob(digest) if path.is_file())
        blob.unlink()
        with mock.patch.object(
            doctor_module, "_tool_version", return_value=("0.2.3", None)
        ):
            report = self.diagnose()
        self.assertEqual(
            self.check(
                report, CATEGORY_LOCAL_STATE, "Install integrity"
            ).status,
            STATUS_UNKNOWN,
        )
        storage = self.check(report, CATEGORY_LOCAL_STATE, "Backup storage")
        self.assertEqual(storage.status, STATUS_UNKNOWN)
        self.assertIn("incomplete", storage.detail)


class RuntimeTests(DoctorTestCase):
    def test_running_game_blocks_readiness(self):
        self.write_cached_asset()
        with mock.patch.object(
            doctor_module, "_tool_version", return_value=("0.2.3", None)
        ):
            report = self.diagnose(
                processes=lambda: ((4242, str(self.root / EXE)),)
            )
        item = self.check(report, CATEGORY_RUNTIME, "Game process")
        self.assertEqual(item.status, STATUS_FAILED)
        self.assertIn("4242", item.detail)
        self.assertEqual(report.readiness, READINESS_NOT_READY)

    def test_incomplete_scan_is_degraded_and_keeps_partial_matches(self):
        self.write_cached_asset()
        def partial():
            yield 4242, str(self.root / EXE)
            raise ProcessScanIncomplete(
                "1 process image(s) could not be inspected"
            )

        with mock.patch.object(
            doctor_module, "_tool_version", return_value=("0.2.3", None)
        ):
            report = self.diagnose(processes=partial)
        item = self.check(report, CATEGORY_RUNTIME, "Game process")
        self.assertEqual(item.status, STATUS_UNKNOWN)
        self.assertIn("4242", item.detail)
        self.assertIn("cannot be confirmed", item.detail)
        self.assertEqual(report.readiness, READINESS_UNDETERMINED)

    def test_provider_failure_is_undetermined(self):
        self.write_cached_asset()
        def broken():
            raise ProcessCheckError("cannot enumerate processes")

        with mock.patch.object(
            doctor_module, "_tool_version", return_value=("0.2.3", None)
        ):
            report = self.diagnose(processes=broken)
        item = self.check(report, CATEGORY_RUNTIME, "Game process")
        self.assertEqual(item.status, STATUS_UNKNOWN)
        self.assertEqual(report.readiness, READINESS_UNDETERMINED)


class _FakeProcess:
    def __init__(self, stdout=b"", stderr=b"", returncode=0, wait_error=None):
        self.stdout = __import__("io").BytesIO(stdout)
        self.stderr = __import__("io").BytesIO(stderr)
        self.returncode = None if wait_error is not None else returncode
        self._final_returncode = returncode
        self.pid = 4242
        self._handle = 4242
        self._thread_handle = 5555
        self._wait_error = wait_error
        self._wait_calls = 0
    def poll(self):
        return self.returncode

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False
    def wait(self, timeout=None):
        self._wait_calls += 1
        if self._wait_error is not None and self._wait_calls == 1:
            raise self._wait_error
        if self.returncode is None:
            self.returncode = self._final_returncode
        return self.returncode
    def kill(self):
        self.returncode = -9


class _ContainedFakeProcessMixin:
    """Simulate POSIX containment for deterministic fake-process tests."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(doctor_module.sys, "platform", "linux")
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher2 = mock.patch.object(doctor_module.os, "getpgid", lambda pid: pid, create=True)
        patcher2.start()
        self.addCleanup(patcher2.stop)
        patcher3 = mock.patch.object(
            doctor_module.os, "kill",
            side_effect=ProcessLookupError("fake process gone"), create=True,
        )
        patcher3.start()
        self.addCleanup(patcher3.stop)
        patcher4 = mock.patch.object(
            doctor_module.os, "killpg",
            side_effect=ProcessLookupError("fake process gone"), create=True,
        )
        patcher4.start()
        self.addCleanup(patcher4.stop)
        patcher5 = mock.patch.object(
            doctor_module, "_posix_group_members", return_value=(True, ())
        )
        patcher5.start()
        self.addCleanup(patcher5.stop)


class RepakProbeTests(_ContainedFakeProcessMixin, unittest.TestCase):
    def probe(self):
        return doctor_module._tool_version("repak.exe")

    def test_valid_version_is_parsed(self):
        process = _FakeProcess(stdout=b"repak 0.2.3\n", stderr=b"", returncode=0)
        with mock.patch("subprocess.Popen", return_value=process) as run:
            self.assertEqual(self.probe(), ("0.2.3", None))
        command = run.call_args.args[0]
        self.assertEqual(command, ["repak.exe", "--version"])
        self.assertNotIn("--aes-key", command)
        self.assertFalse(run.call_args.kwargs["shell"])
        self.assertEqual(run.call_args.kwargs["stdout"], subprocess.PIPE)
        self.assertEqual(run.call_args.kwargs["stderr"], subprocess.PIPE)

    def test_stdout_and_stderr_secrets_are_never_returned(self):
        process = _FakeProcess(
            stdout=f"repak 0.2.3 {SECRET}".encode(),
            stderr=SECRET.encode(),
            returncode=0,
        )
        with mock.patch("subprocess.Popen", return_value=process):
            result = self.probe()
        self.assertEqual(result, (None, "version output was not recognized"))
        self.assertNotIn(SECRET, json.dumps(result))

    def test_exception_message_is_never_returned(self):
        with mock.patch(
            "subprocess.Popen", side_effect=OSError(f"denied {SECRET}")
        ):
            result = self.probe()
        self.assertEqual(result, (None, "version check could not be safely contained"))
        self.assertNotIn(SECRET, json.dumps(result))

    def test_timeout_is_reported(self):
        process = _FakeProcess(
            stdout=b"", stderr=b"", returncode=0,
            wait_error=subprocess.TimeoutExpired("repak", 10),
        )
        with (
            mock.patch("subprocess.Popen", return_value=process),
            mock.patch.object(doctor_module, "_terminate_process_tree") as terminate,
        ):
            version, note = self.probe()
        self.assertIsNone(version)
        self.assertIn("timed out", note)
        terminate.assert_called_once_with(process)

    def test_nonzero_exit_is_not_healthy(self):
        process = _FakeProcess(stdout=SECRET.encode(), stderr=SECRET.encode(), returncode=3)
        with mock.patch("subprocess.Popen", return_value=process):
            version, note = self.probe()
        self.assertIsNone(version)
        self.assertIn("status 3", note)
        self.assertNotIn(SECRET, note)

    def test_malformed_version_is_bounded(self):
        process = _FakeProcess(stdout=b"repak 99999999999999999999.0.0\n", stderr=b"", returncode=0)
        with mock.patch("subprocess.Popen", return_value=process):
            self.assertEqual(
                self.probe(), (None, "version output was not recognized")
            )

    def test_sensitive_environment_is_not_inherited(self):
        process = _FakeProcess(stdout=b"repak 0.2.3\n", stderr=b"", returncode=0)
        env = {
            "MOONANCHOR_RECORD_PAK_KEY": SECRET,
            "SOME_TOKEN": SECRET,
            "SAFE_DIAGNOSTIC_VALUE": "kept",
            "PATH": "/usr/bin",
        }
        with mock.patch("subprocess.Popen", return_value=process) as run:
            doctor_module._tool_version("repak.exe", env=env)
        environment = run.call_args.kwargs["env"]
        self.assertEqual(environment, {"PATH": "/usr/bin"})
        self.assertNotIn(SECRET, json.dumps(environment))

    def test_hostile_tool_output_never_reaches_a_report(self):
        scenarios = {
            "stdout": mock.patch(
                "subprocess.Popen",
                return_value=_FakeProcess(stdout=f"repak 0.2.3 {SECRET}".encode(), stderr=b"", returncode=0),
            ),
            "stderr": mock.patch(
                "subprocess.Popen",
                return_value=_FakeProcess(stdout=b"garbage", stderr=SECRET.encode(), returncode=0),
            ),
            "exception": mock.patch(
                "subprocess.Popen", side_effect=OSError(SECRET)
            ),
            "malformed": mock.patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(
                    [],
                    0,
                    stdout=f"not-a-version {SECRET}".encode(),
                    stderr=b"",
                ),
            ),
        }
        for label, patcher in scenarios.items():
            with self.subTest(label=label), patcher:
                version, note = self.probe()
            report = DoctorReport(
                root=None,
                checks=(
                    DiagnosticCheck(
                        CATEGORY_DEPENDENCIES,
                        "repak",
                        STATUS_WARN,
                        note or "",
                    ),
                ),
            )
            self.assertIsNone(version)
            self.assertNotIn(SECRET, json.dumps([version, note]))
            self.assertNotIn(SECRET, report.render())


class BoundedSubprocessStressTests(_ContainedFakeProcessMixin, unittest.TestCase):
    """Deterministic tests for concurrent bounded stream reads and termination."""

    def _fake_process(self, stdout, stderr, *, returncode=0, wait_error=None):
        process = _FakeProcess(stdout=stdout, stderr=stderr, returncode=returncode)
        if wait_error is not None:
            original_wait = process.wait
            calls = [0]
            def wait(timeout=None):
                calls[0] += 1
                if calls[0] == 1:
                    raise wait_error
                return original_wait(timeout)
            process.wait = wait
        return process

    def test_simultaneous_high_volume_stdout_and_stderr_are_bounded(self):
        stdout = b"A" * 200000
        stderr = b"B" * 200000
        process = self._fake_process(stdout, stderr)
        with (
            mock.patch("subprocess.Popen", return_value=process),
            mock.patch.object(doctor_module, "_terminate_process_tree") as terminate,
        ):
            version, note = doctor_module._tool_version("repak.exe")
        self.assertIsNone(version)
        self.assertIn("size limit", note)
        terminate.assert_called_once_with(process)

    def test_stdout_only_overflow_kills_child(self):
        process = self._fake_process(
            b"A" * 100000, b"repak 0.2.3\n" if False else b"", returncode=0
        )
        with (
            mock.patch("subprocess.Popen", return_value=process),
            mock.patch.object(doctor_module, "_terminate_process_tree") as terminate,
        ):
            version, note = doctor_module._tool_version("repak.exe")
        self.assertIsNone(version)
        self.assertIn("size limit", note)
        terminate.assert_called_once_with(process)

    def test_stderr_only_overflow_kills_child(self):
        process = self._fake_process(b"repak 0.2.3\n", b"B" * 100000)
        with (
            mock.patch("subprocess.Popen", return_value=process),
            mock.patch.object(doctor_module, "_terminate_process_tree") as terminate,
        ):
            version, note = doctor_module._tool_version("repak.exe")
        self.assertIsNone(version)
        self.assertIn("size limit", note)
        terminate.assert_called_once_with(process)

    def test_both_streams_overflow_rejects_truncated_output(self):
        process = self._fake_process(
            b"repak 0.2.3" + b"A" * 100000, b"B" * 100000
        )
        with (
            mock.patch("subprocess.Popen", return_value=process),
            mock.patch.object(doctor_module, "_terminate_process_tree") as terminate,
        ):
            version, note = doctor_module._tool_version("repak.exe")
        self.assertIsNone(version)
        self.assertIn("size limit", note)
        terminate.assert_called_once_with(process)

    def test_timeout_during_concurrent_output_terminates_child(self):
        process = self._fake_process(
            b"A" * 100, b"B" * 100,
            wait_error=subprocess.TimeoutExpired("repak", 10),
        )
        with (
            mock.patch("subprocess.Popen", return_value=process),
            mock.patch.object(doctor_module, "_terminate_process_tree") as terminate,
        ):
            version, note = doctor_module._tool_version("repak.exe")
        self.assertIsNone(version)
        self.assertIn("timed out", note)
        terminate.assert_called_once_with(process)

    def test_reader_threads_are_joined(self):
        process = self._fake_process(b"repak 0.2.3\n", b"")
        active = []
        real_thread = threading.Thread
        def tracking_thread(*args, **kwargs):
            thread = real_thread(*args, **kwargs)
            active.append(thread)
            return thread
        with (
            mock.patch("subprocess.Popen", return_value=process),
            mock.patch.object(doctor_module.threading, "Thread", tracking_thread),
        ):
            self.assertEqual(doctor_module._tool_version("repak.exe"), ("0.2.3", None))
        self.assertEqual(len(active), 2)
        self.assertTrue(all(not thread.is_alive() for thread in active))

    def test_native_handle_termination_checks_result_and_verifies_exit(self):
        process = _FakeProcess(b"", b"")
        kernel = mock.Mock()
        kernel.TerminateProcess.return_value = 1
        with (
            mock.patch.object(doctor_module.sys, "platform", "win32"),
            mock.patch("ctypes.WinDLL", return_value=kernel, create=True),
            mock.patch.object(
                doctor_module, "_windows_handle_exited", return_value=True,
            ) as exited,
        ):
            self.assertTrue(doctor_module._terminate_process_tree(process))
        kernel.TerminateProcess.assert_called_once_with(process._handle, 1)
        exited.assert_called_once_with(kernel, process)

    def test_native_termination_failure_is_not_reported_as_verified(self):
        process = _FakeProcess(b"", b"")
        kernel = mock.Mock()
        kernel.TerminateProcess.return_value = 0
        with (
            mock.patch.object(doctor_module.sys, "platform", "win32"),
            mock.patch("ctypes.WinDLL", return_value=kernel, create=True),
            mock.patch.object(
                doctor_module, "_windows_handle_exited", return_value=True,
            ),
        ):
            self.assertFalse(doctor_module._terminate_process_tree(process))


class AdversarialRedactionTests(_ContainedFakeProcessMixin, unittest.TestCase):
    """Adversarial secret-redaction checks for diagnostics."""

    def test_key_in_exception_messages_and_process_failures(self):
        def secret_failure():
            raise RuntimeError(f"failed with key={SECRET}")

        env = {
            "MOONANCHOR_RECORD_PAK_KEY": SECRET,
            "CUSTOM_API_TOKEN": "token-value-xyz",
            "DATABASE_PASSWORD": "pw-value-xyz",
        }
        with mock.patch.object(doctor_module, "_tool_version", return_value=("0.2.3", None)):
            report = doctor_module.run_doctor(
                game_root=None, env=env, processes=secret_failure
            )
        rendered = report.render()
        serialized = json.dumps([c.detail for c in report.checks])
        for value in (SECRET, "token-value-xyz", "pw-value-xyz"):
            self.assertNotIn(value, rendered)
            self.assertNotIn(value, serialized)

    def test_whitespace_and_formatting_variations_are_redacted(self):
        env = {"MOONANCHOR_RECORD_PAK_KEY": "SECRET KEY 123"}
        text = "key='SECRET   KEY   123' and SECRET\nKEY\t123 and secret key 123"
        result = doctor_module._redact_sensitive(text, env=env)
        self.assertNotIn("SECRET", result)
        self.assertEqual(result.count("[redacted]"), 3)

    def test_direct_env_argument_is_honored(self):
        env = {"MOONANCHOR_RECORD_PAK_KEY": "DIRECT-ONLY-KEY"}
        self.assertEqual(
            doctor_module._redact_sensitive("boom DIRECT-ONLY-KEY", env=env),
            "boom [redacted]",
        )

    def test_unsafe_environment_fails_closed(self):
        self.assertEqual(
            doctor_module._redact_sensitive("raw secret", env=object()),
            "[redacted diagnostic detail]",
        )

    def test_secrets_in_subprocess_output_never_reach_report(self):
        env = {
            "MOONANCHOR_RECORD_PAK_KEY": SECRET,
            "MOONANCHOR_REPAK": "C:\\repak.exe",
        }
        child_env = doctor_module._sanitized_environment(env)
        self.assertNotIn("MOONANCHOR_RECORD_PAK_KEY", child_env)
        self.assertNotIn(SECRET, json.dumps(child_env))
        process = _FakeProcess(
            stdout=f"repak 0.2.3 {SECRET}".encode(),
            stderr=SECRET.encode(),
            returncode=3,
        )
        with mock.patch("subprocess.Popen", return_value=process):
            version, note = doctor_module._tool_version("repak.exe", env=env)
        self.assertIsNone(version)
        self.assertNotIn(SECRET, json.dumps([version, note]))
        report = DoctorReport(
            root=None,
            checks=(
                DiagnosticCheck(
                    CATEGORY_DEPENDENCIES, "repak", STATUS_WARN, note or "",
                ),
            ),
        )
        self.assertNotIn(SECRET, report.render())

    def test_diagnostic_check_detail_is_redacted_at_construction(self):
        env = {"MOONANCHOR_RECORD_PAK_KEY": SECRET}
        report = doctor_module.run_doctor(
            game_root=None, env=env, processes=lambda: ()
        )
        self.assertNotIn(SECRET, report.render())
        self.assertNotIn(SECRET, json.dumps(report.checks, default=str))
        self.assertIsNone(doctor_module._ENVIRONMENT if hasattr(doctor_module, "_ENVIRONMENT") else None)


class FinalRemediationTests(_ContainedFakeProcessMixin, DoctorTestCase):
    def test_stale_cached_asset_is_not_readable(self):
        self.write_cached_asset()
        catalog = AssetCatalog.load(self.catalog)
        profile = RecordProfile(self.root, cache_root=self.cache, pak_key=SECRET, repak_path=None, catalog=catalog)
        source = profile.asset_source()
        entries = source._expected_entries(catalog, "Record/Data/DT_Test.uasset")
        stale = source._bundle_fingerprint(entries, "stale-install-revision")
        index = AssetCache(self.cache)._load_index()
        index["assets"]["Record/Data/DT_Test.uasset"]["fingerprint"] = stale
        AssetCache(self.cache)._write_index(index)
        with mock.patch.object(doctor_module, "_tool_version", return_value=("0.2.3", None)):
            report = self.diagnose()
        item = self.check(report, CATEGORY_ASSET_ACCESS, "Asset readability")
        self.assertEqual(item.status, STATUS_FAILED)
        self.assertEqual(report.readiness, READINESS_NOT_READY)
        self.assertNotIn(SECRET, report.render())

    def test_configured_key_injected_into_process_exception_is_redacted(self):
        def secret_failure():
            raise ProcessCheckError(f"cannot enumerate: key={SECRET}")
        with mock.patch.object(doctor_module, "_tool_version", return_value=("0.2.3", None)):
            report = self.diagnose(processes=secret_failure)
        item = self.check(report, CATEGORY_RUNTIME, "Game process")
        self.assertEqual(item.status, STATUS_UNKNOWN)
        self.assertNotIn(SECRET, item.detail)
        self.assertNotIn(SECRET, report.render())
        self.assertNotIn(SECRET, json.dumps([item.detail]))

    def test_oversized_stdout_and_stderr_cannot_be_accepted_or_leak(self):
        stdout = b"repak 0.2.3\n" + b"A" * (doctor_module._MAX_TOOL_OUTPUT * 4)
        stderr = SECRET.encode() * (doctor_module._MAX_TOOL_OUTPUT * 4)
        process = _FakeProcess(stdout=stdout, stderr=stderr, returncode=0)
        with (
            mock.patch("subprocess.Popen", return_value=process),
            mock.patch.object(doctor_module, "_terminate_process_tree") as terminate,
        ):
            version, note = doctor_module._tool_version("repak.exe")
        self.assertIsNone(version)
        self.assertIn("size limit", note)
        terminate.assert_called_once_with(process)
        self.assertNotIn(SECRET, json.dumps([version, note]))

    def test_measure_directory_detects_vanished_file(self):
        self.state.mkdir()
        (self.state / "a.bin").write_bytes(b"1234")
        disappearing = self.state / "gone.bin"
        disappearing.write_bytes(b"56789")
        from contextlib import nullcontext
        real_lstat = Path.lstat
        real_scandir = os.scandir
        def stat_with_vanish(path, *args, **kwargs):
            if path == disappearing:
                raise FileNotFoundError("file vanished")
            return real_lstat(path, *args, **kwargs)
        for reverse in (False, True):
            def ordered_scandir(path):
                with real_scandir(path) as entries:
                    ordered = sorted(entries, key=lambda entry: entry.name, reverse=reverse)
                return nullcontext(iter(ordered))
            with (
                self.subTest(reverse=reverse),
                mock.patch.object(Path, "lstat", stat_with_vanish),
                mock.patch.object(os, "scandir", ordered_scandir),
            ):
                known, complete, reason = doctor_module._measure_directory(self.state, {})
            self.assertEqual(known, 4)
            self.assertFalse(complete)
            self.assertIn("disappeared", reason)

    def test_measure_directory_detects_permission_failure_and_vanished_dir(self):
        self.state.mkdir()
        (self.state / "a.bin").write_bytes(b"1234")
        with mock.patch.object(doctor_module.os, "scandir",
                               side_effect=PermissionError("scan denied")):
            known, complete, reason = doctor_module._measure_directory(self.state, {})
        self.assertFalse(complete)
        self.assertIn("scan denied", reason)

    def test_measure_directory_excludes_symlinks_without_incomplete(self):
        self.state.mkdir()
        (self.state / "a.bin").write_bytes(b"1234")
        target = self.base / "external.bin"
        target.write_bytes(b"99999999")
        linked = self.state / "linked.bin"
        linked.write_bytes(b"excluded")
        real_lstat = Path.lstat
        def fake_lstat(path, *args, **kwargs):
            info = real_lstat(path, *args, **kwargs)
            if path == linked:
                import stat
                fields = list(info)
                fields[0] = stat.S_IFLNK | 0o777
                return os.stat_result(fields)
            return info
        with mock.patch.object(Path, "lstat", fake_lstat):
            known, complete, reason = doctor_module._measure_directory(self.state, {})
        self.assertEqual(known, 4)
        self.assertTrue(complete)
        self.assertIsNone(reason)


class CliTests(unittest.TestCase):
    def test_cli_exit_codes_follow_readiness(self):
        from moonanchor import cli

        cases = (
            ("ready", (make_check(STATUS_OK, IMPACT_REQUIRED),), 0),
            (
                "degraded",
                (
                    make_check(STATUS_OK, IMPACT_REQUIRED),
                    make_check(STATUS_WARN, IMPACT_OPTIONAL),
                ),
                0,
            ),
            ("not-ready", (make_check(STATUS_FAILED, IMPACT_REQUIRED),), 1),
            ("undetermined", (make_check(STATUS_UNKNOWN, IMPACT_REQUIRED),), 1),
        )
        for label, checks, expected in cases:
            with self.subTest(label=label):
                report = DoctorReport(root=None, checks=checks)
                output = io.StringIO()
                with mock.patch(
                    "moonanchor.doctor.run_doctor", return_value=report
                ), redirect_stdout(output):
                    self.assertEqual(cli.main(["doctor"]), expected)
                self.assertIn("MOON ANCHOR DOCTOR", output.getvalue())
