import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import updater as updater_module


class FakeResponse:
    def __init__(self, data: bytes, status: int = 200):
        self._stream = io.BytesIO(data)
        self.status = status

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, url, *, timeout):
        self.calls.append((url, timeout))
        value = self.responses[url]
        if isinstance(value, Exception):
            raise value
        if isinstance(value, FakeResponse):
            return value
        return FakeResponse(value)


def make_release(
    version: str,
    *,
    asset_data: bytes = b"archive",
    size: int | None = None,
    asset_name: str | None = None,
    checksum_name: str | None = None,
    checksum_data: bytes | None = None,
    **overrides,
):
    versioned = asset_name or f"moonanchor-{version}-win64.zip"
    checksum = checksum_name or "SHA256SUMS-windows-exe"
    if checksum_data is None:
        digest = hashlib.sha256(asset_data).hexdigest()
        checksum_data = (
            f"{digest}  {versioned}\n"
            f"{digest}  moonanchor-win64.zip\n"
        ).encode("ascii")
    payload = {
        "tag_name": f"v{version}",
        "html_url": f"https://github.com/Benthic-Systems/MOON-ANCHOR/releases/tag/v{version}",
        "body": f"MOON ANCHOR {version} notes",
        "draft": False,
        "prerelease": False,
        "assets": [
            {
                "name": versioned,
                "size": len(asset_data) if size is None else size,
                "browser_download_url": (
                    "https://github.com/Benthic-Systems/MOON-ANCHOR/releases/"
                    f"download/v{version}/{versioned}"
                ),
            },
            {
                "name": checksum,
                "size": len(checksum_data),
                "browser_download_url": (
                    "https://github.com/Benthic-Systems/MOON-ANCHOR/releases/"
                    f"download/v{version}/{checksum}"
                ),
            },
        ],
    }
    payload.update(overrides)
    return payload, checksum_data


def make_update_zip(version: str, files: dict[str, bytes]) -> bytes:
    root = f"moonanchor-{version}-win64"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for name, data in files.items():
            archive.writestr(f"{root}/{name}", data)
    return buffer.getvalue()


class VersionAndMetadataTests(unittest.TestCase):
    def test_version_parsing_and_comparison(self):
        self.assertEqual(updater_module.parse_version("v1.12.0"), (1, 12, 0))
        self.assertEqual(updater_module.parse_version("2.0.1"), (2, 0, 1))
        self.assertTrue(updater_module.is_newer_version("1.12.0", "1.11.0"))
        self.assertFalse(updater_module.is_newer_version("1.12.0", "1.12.0"))
        for bad in ("1.12", "v1.12.0-beta", "1.2.3.4", "", "x.y.z"):
            with self.subTest(bad=bad):
                with self.assertRaises(updater_module.UpdateError):
                    updater_module.parse_version(bad)

    def test_check_for_update_reports_available_assets(self):
        asset = b"archive bytes"
        release, checksums = make_release("1.12.0", asset_data=asset)
        opener = FakeOpener({updater_module.RELEASES_LATEST_URL: json.dumps(release).encode()})
        check = updater_module.check_for_update(
            "1.11.0", opener=opener
        )
        self.assertTrue(check.update_available)
        self.assertEqual(check.latest_version, "1.12.0")
        self.assertEqual(check.asset_name, "moonanchor-1.12.0-win64.zip")
        self.assertEqual(check.asset_size, len(asset))
        self.assertIn("1.12.0 notes", check.notes)
        self.assertEqual(opener.calls[0][0], updater_module.RELEASES_LATEST_URL)
        self.assertEqual(opener.calls[0][1], updater_module._API_TIMEOUT)

    def test_check_for_update_up_to_date_needs_no_asset(self):
        release, _ = make_release("1.11.0")
        release["assets"] = []
        opener = FakeOpener({updater_module.RELEASES_LATEST_URL: json.dumps(release).encode()})
        check = updater_module.check_for_update("1.11.0", opener=opener)
        self.assertFalse(check.update_available)
        self.assertEqual(check.latest_version, "1.11.0")
        self.assertIsNone(check.asset_name)

    def test_check_for_update_rejects_bad_metadata_and_network(self):
        cases = []
        release, _ = make_release("1.12.0")
        release["draft"] = True
        cases.append((json.dumps(release).encode(), "draft"))
        release, _ = make_release("1.12.0")
        release["assets"] = [release["assets"][0]]
        cases.append((json.dumps(release).encode(), "missing the Windows archive"))
        release, _ = make_release("1.12.0")
        release["assets"][0]["size"] = updater_module._MAX_ARCHIVE_BYTES + 1
        cases.append((json.dumps(release).encode(), "too large"))
        release, _ = make_release("1.12.0")
        release["assets"][0]["browser_download_url"] = "http://example.test/x.zip"
        cases.append((json.dumps(release).encode(), "https"))
        cases.append((b"not json", "invalid release metadata"))
        for response, expected in cases:
            with self.subTest(expected=expected):
                opener = FakeOpener({updater_module.RELEASES_LATEST_URL: response})
                with self.assertRaisesRegex(updater_module.UpdateError, expected):
                    updater_module.check_for_update("1.11.0", opener=opener)
        opener = FakeOpener(
            {updater_module.RELEASES_LATEST_URL: OSError("offline")}
        )
        with self.assertRaisesRegex(updater_module.UpdateError, "could not check"):
            updater_module.check_for_update("1.11.0", opener=opener)
        opener = FakeOpener(
            {updater_module.RELEASES_LATEST_URL: FakeResponse(b"{}", 500)}
        )
        with self.assertRaisesRegex(updater_module.UpdateError, "HTTP 500"):
            updater_module.check_for_update("1.11.0", opener=opener)

    def test_parse_checksum_file(self):
        digest = "a" * 64
        text = (
            f"{digest}  moonanchor-1.12.0-win64.zip\n"
            f"{digest} *moonanchor-win64.zip\n"
        )
        self.assertEqual(
            updater_module.parse_checksum_file(text, "1.12.0"),
            (digest, "moonanchor-1.12.0-win64.zip"),
        )
        bad_cases = (
            f"{digest}  moonanchor-1.12.0-win64.zip\n",
            f"{digest}  moonanchor-win64.zip\n" + f"{'b'*64}  moonanchor-1.12.0-win64.zip\n",
            f"{digest}  other.zip\n",
            f"not-a-line\n",
            f"{digest}  ../moonanchor-win64.zip\n",
        )
        for bad in bad_cases:
            with self.subTest(bad=bad):
                with self.assertRaises(updater_module.UpdateError):
                    updater_module.parse_checksum_file(bad, "1.12.0")

    def test_self_update_install_dir_requires_frozen_windows(self):
        with mock.patch.object(updater_module.sys, "frozen", False, create=True):
            with self.assertRaisesRegex(
                updater_module.UpdateError, "standalone Windows executable"
            ):
                updater_module.self_update_install_dir()
        with mock.patch.object(updater_module.sys, "platform", "linux"):
            with mock.patch.object(updater_module.sys, "frozen", True, create=True):
                with self.assertRaisesRegex(
                    updater_module.UpdateError, "standalone Windows executable"
                ):
                    updater_module.self_update_install_dir()


class StageAndApplyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)

    def make_check_and_opener(self, *, files=None):
        version = "1.12.0"
        archive_files = files or {
            "moonanchor.exe": b"new exe",
            "QUICKSTART.txt": b"quickstart",
            "_internal/data.bin": b"data",
        }
        archive = make_update_zip(version, archive_files)
        release, checksums = make_release(version, asset_data=archive)
        asset_url = release["assets"][0]["browser_download_url"]
        checksum_url = release["assets"][1]["browser_download_url"]
        opener = FakeOpener(
            {
                updater_module.RELEASES_LATEST_URL: json.dumps(release).encode(),
                checksum_url: checksums,
                asset_url: archive,
            }
        )
        check = updater_module.check_for_update("1.11.0", opener=opener)
        return check, opener

    def test_stage_update_downloads_verifies_and_extracts(self):
        check, opener = self.make_check_and_opener()
        progress = []
        staged = updater_module.stage_update(
            check,
            self.base,
            opener=opener,
            progress=lambda done, total: progress.append((done, total)),
        )
        self.assertEqual(staged.version, "1.12.0")
        self.assertEqual(staged.source_dir.name, "moonanchor-1.12.0-win64")
        self.assertEqual(staged.source_dir.parent, staged.staging_dir)
        self.assertEqual(
            (staged.source_dir / "moonanchor.exe").read_bytes(), b"new exe"
        )
        self.assertEqual(
            (staged.source_dir / "_internal" / "data.bin").read_bytes(), b"data"
        )
        self.assertEqual(staged.archive_sha256, hashlib.sha256(staged.archive_path.read_bytes()).hexdigest())
        self.assertTrue(progress)
        self.assertEqual(progress[-1], (staged.archive_size, check.asset_size))

    def test_stage_update_rejects_bad_checksum_and_cleans_staging(self):
        check, opener = self.make_check_and_opener()
        release, _ = make_release("1.12.0", asset_data=b"real archive")
        wrong_digest = "0" * 64
        bad_checks = (
            f"{wrong_digest}  moonanchor-1.12.0-win64.zip\n"
            f"{wrong_digest}  moonanchor-win64.zip\n"
        ).encode()
        bad_opener = FakeOpener(
            {
                check.checksum_url: bad_checks,
                check.asset_url: b"x" * check.asset_size,
            }
        )
        with self.assertRaisesRegex(updater_module.UpdateError, "SHA-256 mismatch"):
            updater_module.stage_update(check, self.base, opener=bad_opener)
        self.assertEqual(list(self.base.iterdir()), [])

    def test_stage_update_rejects_unsafe_archives(self):
        cases = (
            (
                {
                    "moonanchor.exe": b"exe",
                    "QUICKSTART.txt": b"q",
                    "../escape.txt": b"bad",
                },
                "unexpected top folder|unsafe path",
            ),
            (
                {"moonanchor.exe": b"exe", "QUICKSTART.txt": b"q"},
                None,
            ),
        )
        for files, expected in cases:
            if expected is None:
                continue
            check, _ = self.make_check_and_opener(files=files)
            archive = make_update_zip("1.12.0", files)
            release, checksums = make_release("1.12.0", asset_data=archive)
            opener = FakeOpener(
                {
                    check.checksum_url: checksums,
                    check.asset_url: archive,
                }
            )
            with self.subTest(files=files):
                with self.assertRaisesRegex(updater_module.UpdateError, expected):
                    updater_module.stage_update(check, self.base, opener=opener)

    def test_stage_update_rejects_archive_without_required_files(self):
        check, _ = self.make_check_and_opener(
            files={"QUICKSTART.txt": b"q"}
        )
        release, checksums = make_release(
            "1.12.0",
            asset_data=make_update_zip("1.12.0", {"QUICKSTART.txt": b"q"}),
        )
        opener = FakeOpener(
            {
                check.checksum_url: checksums,
                check.asset_url: release["assets"][0]["browser_download_url"] and make_update_zip("1.12.0", {"QUICKSTART.txt": b"q"}),
            }
        )
        with self.assertRaisesRegex(updater_module.UpdateError, "missing required files"):
            updater_module.stage_update(check, self.base, opener=opener)

    def test_apply_staged_update_replaces_folder_and_relaunches(self):
        source = self.base / "source"
        source.mkdir()
        (source / "moonanchor.exe").write_bytes(b"new exe")
        (source / "QUICKSTART.txt").write_bytes(b"new quickstart")
        (source / "_internal").mkdir()
        (source / "_internal" / "x.bin").write_bytes(b"new data")
        target = self.base / "target"
        target.mkdir()
        (target / "moonanchor.exe").write_bytes(b"old exe")
        (target / "old.txt").write_bytes(b"old file")
        calls = []

        def fake_popen(args, **kwargs):
            calls.append((args, kwargs))

        updated = updater_module.apply_staged_update(
            source, target, relaunch=True, popen=fake_popen
        )
        self.assertEqual(updated, target.resolve())
        self.assertEqual((target / "moonanchor.exe").read_bytes(), b"new exe")
        self.assertEqual(
            (target / "_internal" / "x.bin").read_bytes(), b"new data"
        )
        self.assertFalse((target / "old.txt").exists())
        self.assertEqual(calls[0][0], [str(target.resolve() / "moonanchor.exe")])
        leftovers = [
            path.name for path in self.base.iterdir() if ".update-" in path.name
        ]
        self.assertEqual(leftovers, [])

    def test_apply_staged_update_rolls_back_when_relaunch_fails(self):
        source = self.base / "source"
        source.mkdir()
        (source / "moonanchor.exe").write_bytes(b"new exe")
        (source / "QUICKSTART.txt").write_bytes(b"new")
        target = self.base / "target"
        target.mkdir()
        (target / "moonanchor.exe").write_bytes(b"old exe")

        def failing_popen(args, **kwargs):
            raise OSError("cannot launch")

        with self.assertRaisesRegex(updater_module.UpdateError, "could not restart"):
            updater_module.apply_staged_update(
                source, target, relaunch=True, popen=failing_popen
            )
        self.assertEqual((target / "moonanchor.exe").read_bytes(), b"old exe")

    def test_apply_staged_update_preserves_backup_when_rollback_fails(self):
        source = self.base / "source"
        source.mkdir()
        (source / "moonanchor.exe").write_bytes(b"new exe")
        (source / "QUICKSTART.txt").write_bytes(b"new")
        target = self.base / "target"
        target.mkdir()
        (target / "moonanchor.exe").write_bytes(b"old exe")
        real_rename = updater_module.os.rename

        def flaky_rename(src, dst):
            if ".update-failed-" in Path(dst).name:
                raise OSError("cannot move new target aside")
            return real_rename(src, dst)

        def failing_popen(args, **kwargs):
            raise OSError("cannot launch")

        with mock.patch.object(
            updater_module.os, "rename", flaky_rename
        ):
            with self.assertRaisesRegex(
                updater_module.UpdateError, "could not restart"
            ):
                updater_module.apply_staged_update(
                    source, target, relaunch=True, popen=failing_popen
                )
        self.assertEqual((target / "moonanchor.exe").read_bytes(), b"new exe")
        backups = [
            path
            for path in self.base.iterdir()
            if ".update-old-" in path.name
        ]
        self.assertEqual(len(backups), 1)
        self.assertEqual(
            (backups[0] / "moonanchor.exe").read_bytes(), b"old exe"
        )

    def test_launch_update_helper_builds_detached_command(self):
        source = self.base / "moonanchor-1.12.0-win64"
        source.mkdir()
        (source / "moonanchor.exe").write_bytes(b"new exe")
        target = self.base / "installed"
        target.mkdir()
        (target / "moonanchor.exe").write_bytes(b"old exe")
        staged = updater_module.StagedUpdate(
            version="1.12.0",
            staging_dir=self.base,
            source_dir=source,
            archive_path=self.base / "archive.zip",
            archive_sha256="a" * 64,
            archive_size=10,
        )
        captured = {}

        def fake_popen(args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            return object()

        updater_module.launch_update_helper(
            staged,
            target_dir=target,
            old_pid=12345,
            relaunch=True,
            popen=fake_popen,
        )
        args = captured["args"]
        self.assertEqual(args[0], str(source / "moonanchor.exe"))
        self.assertEqual(args[1], "__apply-update")
        self.assertIn("--relaunch", args)
        self.assertIn("--old-pid", args)
        self.assertEqual(args[args.index("--old-pid") + 1], "12345")
        self.assertEqual(args[args.index("--target") + 1], str(target.resolve()))
        bad_target = self.base / "not-an-install"
        bad_target.mkdir()
        with self.assertRaisesRegex(updater_module.UpdateError, "does not look"):
            updater_module.launch_update_helper(
                staged, target_dir=bad_target, old_pid=1, popen=fake_popen
            )

    def test_wait_for_process_exit_returns_for_finished_process(self):
        with mock.patch.object(updater_module.sys, "platform", "linux"):
            with mock.patch.object(
                updater_module.os, "kill", side_effect=ProcessLookupError
            ):
                updater_module.wait_for_process_exit(12345, timeout=0.1)
        updater_module.wait_for_process_exit(0)
        updater_module.wait_for_process_exit(updater_module.os.getpid())


class SettingsTests(unittest.TestCase):
    def test_settings_roundtrip_and_default_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            path = base / "settings.json"
            self.assertEqual(
                updater_module.load_settings(path),
                updater_module.AppSettings(),
            )
            updater_module.save_settings(
                path,
                updater_module.AppSettings(
                    auto_check_updates=False,
                    mod_catalog_url="https://example.test/catalog.json",
                ),
            )
            loaded = updater_module.load_settings(path)
            self.assertFalse(loaded.auto_check_updates)
            self.assertEqual(
                loaded.mod_catalog_url, "https://example.test/catalog.json"
            )
            default = updater_module.default_settings_path(
                {"LOCALAPPDATA": str(base)}
                if sys.platform == "win32"
                else {"XDG_CONFIG_HOME": str(base)}
            )
            self.assertEqual(
                default.name, "settings.json"
            )
            override = updater_module.default_settings_path(
                {"MOONANCHOR_SETTINGS": str(base / "custom.json")}
            )
            self.assertEqual(override, base / "custom.json")

    def test_settings_reject_invalid_content_and_urls(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            for content in (
                b"not json",
                b'{"auto_check_updates": "yes"}',
                b'{"mod_catalog_url": "http://example.test/catalog.json"}',
                b'{"unknown": true}',
            ):
                path = base / "bad.json"
                path.write_bytes(content)
                with self.subTest(content=content):
                    with self.assertRaises(updater_module.UpdateError):
                        updater_module.load_settings(path)
            with self.assertRaises(updater_module.UpdateError):
                updater_module.save_settings(
                    base / "x.json",
                    updater_module.AppSettings(
                        mod_catalog_url="http://example.test/catalog.json"
                    ),
                )


if __name__ == "__main__":
    unittest.main()
