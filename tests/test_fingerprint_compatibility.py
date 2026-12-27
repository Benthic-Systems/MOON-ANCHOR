"""Historical installation-fingerprint compatibility with optional Script.uep."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import AssetBundle, MemoryAssetSource
from moonanchor.adapters.record import (
    MAX_SCRIPT_ARCHIVE_BYTES,
    AssetCatalog,
    ProfileError,
    RecordProfile,
    ScriptArchiveAssetSource,
    ScriptArchiveError,
)


def historical_fingerprint(profile: RecordProfile, script: Path | None) -> str:
    """Exact pre-M1-A serialization: exe, pak, script in that order."""
    files = [
        ("exe", profile.executable_path),
        ("pak", profile.pak_path),
    ]
    if script is not None:
        files.append(("script", script))
    payload = {
        "root": str(profile.root),
        "files": [
            {
                "kind": kind,
                "size": path.stat().st_size,
                "mtime_ns": path.stat().st_mtime_ns,
            }
            for kind, path in files
        ],
    }
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class FingerprintCompatibilityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "game"
        for relative, data in (
            ("Record/Binaries/Win64/Record-Win64-Shipping.exe", b"exe"),
            ("Record/Content/Paks/Record-WindowsNoEditor.pak", b"pak"),
            ("Record/Content/Script.uep", b"uep"),
        ):
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.cache = self.base / "cache"
        self.profile = RecordProfile(self.root, cache_root=self.cache)
        self.script = self.root / "Record/Content/Script.uep"

    def test_normal_archive_fingerprint_matches_historical_serialization(self):
        self.assertEqual(self.script.stat().st_size, 3)
        self.assertTrue(self.profile.has_script_archive)
        self.assertEqual(
            self.profile.installation_fingerprint(),
            historical_fingerprint(self.profile, self.script),
        )

    def test_oversized_regular_archive_fingerprint_matches_historical(self):
        oversized = MAX_SCRIPT_ARCHIVE_BYTES + 1
        with self.script.open("wb") as handle:
            handle.truncate(oversized)
        self.assertEqual(self.script.stat().st_size, oversized)
        # Fingerprint inclusion is independent of reader availability.
        self.assertEqual(
            self.profile.installation_fingerprint(),
            historical_fingerprint(self.profile, self.script),
        )
        self.assertFalse(self.profile.has_script_archive)
        self.assertIsNone(self.profile.script_archive_path)
        self.assertGreater(MAX_SCRIPT_ARCHIVE_BYTES, 256 * 1024 * 1024 - 1)
        self.assertEqual(MAX_SCRIPT_ARCHIVE_BYTES, 256 * 1024 * 1024)

    def test_oversized_archive_is_rejected_for_script_access(self):
        with self.script.open("wb") as handle:
            handle.truncate(MAX_SCRIPT_ARCHIVE_BYTES + 1)
        with self.assertRaises(ProfileError) as ctx:
            self.profile.asset_source(include_script_archive=True)
        self.assertIn("Script.uep", str(ctx.exception))
        direct = ScriptArchiveAssetSource(
            MemoryAssetSource(
                {"Record/A.uasset": AssetBundle({"A.uasset": b"x"})}
            ),
            self.script,
        )
        with self.assertRaises(ScriptArchiveError):
            direct.list_assets()
        # Ordinary catalog asset workflows remain functional.
        catalog = AssetCatalog.from_listing("Record/A.uasset\n")
        with_catalog = RecordProfile(
            self.root, cache_root=self.cache, catalog=catalog
        )
        ordinary = with_catalog.asset_source()
        self.assertEqual(ordinary.catalog.paths, ("Record/A.uasset",))

    def test_archive_removal_and_restore_change_and_restore_fingerprint(self):
        with self.script.open("wb") as handle:
            handle.truncate(MAX_SCRIPT_ARCHIVE_BYTES + 1)
        oversized_fp = self.profile.installation_fingerprint()
        self.assertEqual(
            oversized_fp, historical_fingerprint(self.profile, self.script)
        )
        size = self.script.stat().st_size
        mtime_ns = self.script.stat().st_mtime_ns
        self.script.unlink()
        removed_fp = self.profile.installation_fingerprint()
        self.assertNotEqual(oversized_fp, removed_fp)
        self.assertEqual(
            removed_fp, historical_fingerprint(self.profile, None)
        )
        with self.script.open("wb") as handle:
            handle.truncate(size)
        os.utime(self.script, ns=(mtime_ns, mtime_ns))
        self.assertEqual(
            self.profile.installation_fingerprint(), oversized_fp
        )
        self.assertEqual(
            self.profile.installation_fingerprint(),
            historical_fingerprint(self.profile, self.script),
        )

    def test_reader_size_limit_is_unchanged_for_boundary_archive(self):
        with self.script.open("wb") as handle:
            handle.truncate(MAX_SCRIPT_ARCHIVE_BYTES)
        self.assertTrue(self.profile.has_script_archive)
        self.assertEqual(
            self.profile.installation_fingerprint(),
            historical_fingerprint(self.profile, self.script),
        )
        with self.script.open("wb") as handle:
            handle.truncate(MAX_SCRIPT_ARCHIVE_BYTES + 1)
        self.assertFalse(self.profile.has_script_archive)
        self.assertEqual(
            self.profile.installation_fingerprint(),
            historical_fingerprint(self.profile, self.script),
        )


class HistoricalM1AFingerprintComparisonTests(unittest.TestCase):
    """Direct comparison with the M1-A implementation (05ec7715)."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "game"
        for relative, data in (
            ("Record/Binaries/Win64/Record-Win64-Shipping.exe", b"exe"),
            ("Record/Content/Paks/Record-WindowsNoEditor.pak", b"pak"),
            ("Record/Content/Script.uep", b"uep"),
        ):
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.cache = self.base / "cache"
        self.profile = RecordProfile(self.root, cache_root=self.cache)
        self.script = self.root / "Record/Content/Script.uep"

    def historical_m1a_fingerprint(self, profile, *, link_rejected=False,
                                   size_limit_rejected=False):
        """Exact M1-A serialization, including its link and size semantics."""
        script = None if link_rejected or size_limit_rejected else self.script
        return historical_fingerprint(profile, script)

    def test_regular_archive_matches_historical(self):
        self.assertEqual(
            self.profile.installation_fingerprint(),
            self.historical_m1a_fingerprint(self.profile),
        )

    def test_missing_archive_matches_historical(self):
        self.script.unlink()
        self.assertEqual(
            self.profile.installation_fingerprint(),
            self.historical_m1a_fingerprint(self.profile, link_rejected=True),
        )
        self.assertFalse(self.profile.has_script_archive)

    @unittest.skipUnless(hasattr(Path, "symlink_to"), "symlinks unsupported")
    def test_symlinked_archive_matches_historical_and_is_rejected_by_reader(self):
        target = self.base / "external.uep"
        target.write_bytes(b"uep")
        try:
            self.script.unlink()
            self.script.symlink_to(target)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"cannot create symlink: {exc}")
        self.assertEqual(
            self.profile.installation_fingerprint(),
            self.historical_m1a_fingerprint(self.profile, link_rejected=True),
        )
        self.assertFalse(self.profile.has_script_archive)
        self.assertIsNone(self.profile.script_archive_path)
        with self.assertRaises(ProfileError):
            self.profile.asset_source(include_script_archive=True)

    @unittest.skipUnless(hasattr(Path, "symlink_to"), "symlinks unsupported")
    def test_linked_ancestor_matches_historical_and_is_rejected_by_reader(self):
        real_content = self.base / "real-content"
        real_content.mkdir()
        (real_content / "Script.uep").write_bytes(b"uep")
        (real_content / "Paks").mkdir()
        (real_content / "Paks" / "Record-WindowsNoEditor.pak").write_bytes(b"pak")
        content_dir = self.root / "Record" / "Content"
        import shutil
        shutil.rmtree(content_dir)
        try:
            content_dir.symlink_to(real_content, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"cannot create directory symlink: {exc}")
        self.assertEqual(
            self.profile.installation_fingerprint(),
            self.historical_m1a_fingerprint(self.profile, link_rejected=True),
        )
        self.assertFalse(self.profile.has_script_archive)
        with self.assertRaises(ProfileError):
            self.profile.asset_source(include_script_archive=True)

    def test_oversized_regular_archive_matches_historical(self):
        with self.script.open("wb") as handle:
            handle.truncate(MAX_SCRIPT_ARCHIVE_BYTES + 1)
        self.assertEqual(
            self.profile.installation_fingerprint(),
            self.historical_m1a_fingerprint(self.profile),
        )
        self.assertFalse(self.profile.has_script_archive)
        self.assertEqual(MAX_SCRIPT_ARCHIVE_BYTES, 256 * 1024 * 1024)

    def test_link_rejection_is_deterministic_even_without_symlink_privilege(self):
        import moonanchor.adapters.record.profile as profile_module
        with mock.patch.object(
            profile_module, "_assert_no_link_components",
            side_effect=ScriptArchiveError("link detected"),
        ):
            self.assertEqual(
                self.profile.installation_fingerprint(),
                self.historical_m1a_fingerprint(self.profile, link_rejected=True),
            )
            self.assertFalse(self.profile.has_script_archive)
            self.assertIsNone(self.profile.script_archive_path)


if __name__ == "__main__":
    unittest.main()
