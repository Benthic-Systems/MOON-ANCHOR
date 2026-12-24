import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import AssetBundle, CacheError, ContractError
from moonanchor.cache import AssetCache


class AssetCacheTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "cache"
        self.cache = AssetCache(self.root)
        self.bundle = AssetBundle({
            "DT_Test.uasset": b"synthetic uasset bytes",
            "DT_Test.uexp": b"synthetic uexp bytes",
        })

    def test_write_read_list_and_remove(self):
        info = self.cache.write_asset("Record/Data/DT_Test.uasset", self.bundle)
        self.assertEqual(info.path, "Record/Data/DT_Test.uasset")
        self.assertEqual(info.size, len(b"synthetic uasset bytes") + len(b"synthetic uexp bytes"))
        self.assertTrue(self.cache.contains("Record/Data/DT_Test.uasset"))
        loaded = self.cache.read_asset("Record/Data/DT_Test.uasset")
        self.assertEqual(loaded.digest, self.bundle.digest)
        self.assertEqual(loaded.files, self.bundle.files)
        listed = self.cache.list_assets()
        self.assertEqual([item.path for item in listed], ["Record/Data/DT_Test.uasset"])
        self.assertTrue(self.cache.remove_asset("Record/Data/DT_Test.uasset"))
        self.assertFalse(self.cache.remove_asset("Record/Data/DT_Test.uasset"))
        self.assertFalse(self.cache.contains("Record/Data/DT_Test.uasset"))

    def test_overwrite_updates_index_and_reads_new_bundle(self):
        path = "Record/Data/DT_Test.uasset"
        self.cache.write_asset(path, self.bundle)
        updated = AssetBundle({"DT_Test.uasset": b"new bytes"})
        self.cache.write_asset(path, updated)
        self.assertEqual(self.cache.read_asset(path).digest, updated.digest)
        self.assertEqual(len(self.cache.list_assets()), 1)

    def test_fingerprint_tracks_source_revision(self):
        path = "Record/Data/DT_Test.uasset"
        self.assertFalse(self.cache.matches_fingerprint(path, "revision-a"))
        self.cache.write_asset(path, self.bundle, fingerprint="revision-a")
        self.assertTrue(self.cache.matches_fingerprint(path, "revision-a"))
        self.assertFalse(self.cache.matches_fingerprint(path, "revision-b"))
        updated = AssetBundle({"DT_Test.uasset": b"updated"})
        self.cache.write_asset(path, updated, fingerprint="revision-b")
        self.assertFalse(self.cache.matches_fingerprint(path, "revision-a"))
        self.assertTrue(self.cache.matches_fingerprint(path, "revision-b"))
        self.assertEqual(self.cache.read_asset(path).files["DT_Test.uasset"], b"updated")
        with self.assertRaises(ContractError):
            self.cache.write_asset(path, self.bundle, fingerprint="")
        with self.assertRaises(ContractError):
            self.cache.matches_fingerprint(path, None)

    def test_read_asset_matching_checks_and_reads_one_snapshot(self):
        path = "Record/Data/DT_Test.uasset"
        old = AssetBundle({"DT_Test.uasset": b"old install bytes"})
        new = AssetBundle({"DT_Test.uasset": b"new install bytes"})
        self.cache.write_asset(path, old, fingerprint="revision-a")
        old_index = self.cache._load_index()
        self.cache.write_asset(path, new, fingerprint="revision-b")

        class SnapshotCache(AssetCache):
            def __init__(self, root, snapshot):
                super().__init__(root)
                self._snapshot = snapshot
                self.loads = 0

            def _load_index(self):
                self.loads += 1
                if self.loads == 1:
                    return self._snapshot
                return super()._load_index()

        racing = SnapshotCache(self.root, old_index)
        loaded = racing.read_asset_matching(path, "revision-a")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.files, old.files)
        self.assertEqual(racing.loads, 1)

        mismatched = SnapshotCache(self.root, old_index)
        self.assertIsNone(mismatched.read_asset_matching(path, "revision-b"))
        self.assertEqual(mismatched.loads, 1)
        self.assertIsNone(self.cache.read_asset_matching(path, "revision-a"))
        self.assertIsNone(self.cache.read_asset_matching("Record/Data/Missing.uasset", "revision-a"))

    def test_concurrent_writes_preserve_all_index_entries(self):
        root = Path(self.root.parent) / "concurrent-cache"
        barrier = threading.Barrier(2)

        class BarrierCache(AssetCache):
            def _store_blob(self, data):
                barrier.wait(timeout=5)
                return super()._store_blob(data)

        caches = (BarrierCache(root), BarrierCache(root))
        errors = []

        def write(index, path, payload):
            try:
                bundle = AssetBundle({path.rsplit("/", 1)[-1]: payload})
                caches[index].write_asset(path, bundle, fingerprint=f"rev-{index}")
            except BaseException as exc:
                errors.append(exc)

        threads = [
            threading.Thread(
                target=write,
                args=(0, "Record/Data/A.uasset", b"a bytes"),
            ),
            threading.Thread(
                target=write,
                args=(1, "Record/Data/B.uasset", b"b bytes"),
            ),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        cache = AssetCache(root)
        self.assertEqual(
            [item.path for item in cache.list_assets()],
            ["Record/Data/A.uasset", "Record/Data/B.uasset"],
        )
        self.assertEqual(cache.read_asset("Record/Data/A.uasset").files["A.uasset"], b"a bytes")
        self.assertEqual(cache.read_asset("Record/Data/B.uasset").files["B.uasset"], b"b bytes")

    def test_missing_and_invalid_paths(self):
        with self.assertRaises(ContractError):
            self.cache.read_asset("Record/Data/Missing.uasset")
        for bad in ("../escape", "/absolute", "a//b", "Record\\Data"):
            with self.subTest(path=bad):
                with self.assertRaises(ContractError):
                    self.cache.write_asset(bad, self.bundle)

    def test_corrupt_bundle_digest_fails_verification(self):
        path = "Record/Data/DT_Test.uasset"
        self.cache.write_asset(path, self.bundle)
        index = self.cache._load_index()
        index["assets"][path]["digest"] = "0" * 64
        self.cache._write_index(index)
        verification = self.cache.verify()
        self.assertFalse(verification.complete)
        self.assertEqual(verification.bundle_digest_mismatches, 1)
        self.assertIn("bundle digest mismatch", verification.detail)
        with self.assertRaises(CacheError):
            self.cache.read_asset(path)

    def test_corrupt_blob_fails_integrity_check(self):
        path = "Record/Data/DT_Test.uasset"
        self.cache.write_asset(path, self.bundle)
        blobs = list((self.root / "blobs").rglob("*"))
        blob = next(item for item in blobs if item.is_file())
        blob.write_bytes(b"corrupted")
        with self.assertRaises(CacheError):
            self.cache.read_asset(path)

    def test_corrupt_index_is_rejected(self):
        self.cache.index_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache.index_path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(CacheError):
            self.cache.list_assets()
        self.cache.index_path.write_text(json.dumps({
            "version": 1,
            "assets": {"a": {"digest": "../../../outside", "size": 1, "files": {}}},
        }), encoding="utf-8")
        with self.assertRaises(CacheError):
            self.cache.list_assets()

    def test_read_only_listing_does_not_create_cache_root(self):
        absent = AssetCache(self.root / "missing")
        self.assertEqual(absent.list_assets(), ())
        self.assertFalse((self.root / "missing").exists())

    def test_root_must_not_be_a_file(self):
        file_root = Path(self.root.parent) / "not-a-directory"
        file_root.write_text("x", encoding="utf-8")
        with self.assertRaises(CacheError):
            AssetCache(file_root)


if __name__ == "__main__":
    unittest.main()
