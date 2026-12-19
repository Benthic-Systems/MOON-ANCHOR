import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import AssetBundle, ContractError
from moonanchor.adapters.record import AssetCatalog, CatalogAssetSource, CatalogEntry, CatalogError
from moonanchor.cache import AssetCache


class RecordCatalogTests(unittest.TestCase):
    def test_parse_listing(self):
        catalog = AssetCatalog.from_listing(
            "\nRecord/Data/B.uasset\r\nRecord/Data/A.uexp\n"
        )
        self.assertEqual(
            catalog.paths,
            ("Record/Data/A.uexp", "Record/Data/B.uasset"),
        )
        self.assertEqual(len(catalog.list_assets()), 2)
        self.assertEqual(catalog.get("Record/Data/B.uasset").size, 0)
        self.assertEqual([entry.path for entry in catalog.search("Record/Data/")], list(catalog.paths))

    def test_listing_rejects_bad_and_duplicate_paths(self):
        with self.assertRaises(CatalogError) as ctx:
            AssetCatalog.from_listing("Record/A.uasset\n../escape\n")
        self.assertIn("line 2", str(ctx.exception))
        with self.assertRaises(CatalogError):
            AssetCatalog.from_listing("Record/A.uasset\nRecord/A.uasset\n")

    def test_json_roundtrip_preserves_metadata(self):
        entry = CatalogEntry(
            path="Record/Data/DT_Test.uasset",
            size=100,
            stored_size=40,
            compression="Oodle",
            encrypted=True,
            offset=123,
            sha256="AB" * 32,
        )
        catalog = AssetCatalog([entry])
        self.assertEqual(entry.compression, "oodle")
        self.assertEqual(entry.sha256, "ab" * 32)
        decoded = AssetCatalog.from_json(catalog.to_json())
        self.assertEqual(decoded.entries, catalog.entries)
        info = decoded.list_assets()[0]
        self.assertEqual(info.path, entry.path)
        self.assertEqual(info.size, 100)
        self.assertEqual(info.stored_size, 40)
        self.assertEqual(info.compression, "oodle")
        self.assertTrue(info.encrypted)

    def test_json_rejects_unknown_fields_duplicates_and_bad_version(self):
        with self.assertRaises(CatalogError):
            AssetCatalog.from_json(json.dumps({
                "version": 1,
                "assets": [{"path": "Record/A.uasset", "extra": 1}],
            }))
        with self.assertRaises(CatalogError):
            AssetCatalog.from_json('{"version": 1, "version": 1, "assets": []}')
        with self.assertRaises(CatalogError):
            AssetCatalog.from_json('{"version": 2, "assets": []}')

    def test_load_detects_json_and_listing(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        listing = root / "listing.txt"
        listing.write_text("Record/A.uasset\nRecord/B.uexp\n", encoding="utf-8")
        self.assertEqual(len(AssetCatalog.load(listing)), 2)
        snapshot = root / "catalog.json"
        snapshot.write_text(
            AssetCatalog.from_listing("Record/A.uasset\n").to_json(),
            encoding="utf-8",
        )
        self.assertEqual(AssetCatalog.load(snapshot).paths, ("Record/A.uasset",))
        utf16_listing = root / "listing-utf16.txt"
        utf16_listing.write_bytes("Record/C.uasset\r\nRecord/D.uexp\r\n".encode("utf-16"))
        self.assertEqual(
            AssetCatalog.load(utf16_listing).paths,
            ("Record/C.uasset", "Record/D.uexp"),
        )

    def test_unknown_asset_and_invalid_entry(self):
        catalog = AssetCatalog.from_listing("Record/A.uasset\n")
        with self.assertRaises(ContractError):
            catalog.get("Record/B.uasset")
        with self.assertRaises(ContractError):
            CatalogEntry(path="Record/A.uasset", size=-1)
        with self.assertRaises(ContractError):
            CatalogEntry(path="Record/A.uasset", sha256="not-a-digest")
        with self.assertRaises(CatalogError):
            AssetCatalog([CatalogEntry(path="Record/A.uasset"), CatalogEntry(path="Record/A.uasset")])


class CatalogAssetSourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.catalog = AssetCatalog.from_listing("Record/Data/A.uasset\nRecord/Data/B.uexp\n")
        self.cache = AssetCache(root / "cache")
        self.requests = []

    def test_fetches_into_cache_once(self):
        expected = AssetBundle({"A.uasset": b"asset"})

        def fetcher(path):
            self.requests.append(path)
            return expected

        source = CatalogAssetSource(
            self.catalog, self.cache, fetcher=fetcher, source_fingerprint="install-a"
        )
        first = source.read_asset("Record/Data/A.uasset")
        second = source.read_asset("Record/Data/A.uasset")
        self.assertEqual(first.digest, expected.digest)
        self.assertEqual(second.digest, expected.digest)
        self.assertEqual(self.requests, ["Record/Data/A.uasset"])
        self.assertEqual(
            [info.path for info in source.list_assets()],
            ["Record/Data/A.uasset", "Record/Data/B.uexp"],
        )

    def test_uncatalogued_path_is_not_fetched(self):
        def fetcher(path):
            raise AssertionError("fetcher should not be called")

        source = CatalogAssetSource(
            self.catalog, self.cache, fetcher=fetcher, source_fingerprint="install-a"
        )
        with self.assertRaises(ContractError):
            source.read_asset("Record/Data/Unknown.uasset")

    def test_missing_cache_without_fetcher_is_an_error(self):
        source = CatalogAssetSource(
            self.catalog, self.cache, source_fingerprint="install-a"
        )
        with self.assertRaises(ContractError):
            source.read_asset("Record/Data/A.uasset")

    def test_fetcher_must_return_bundle(self):
        source = CatalogAssetSource(
            self.catalog,
            self.cache,
            fetcher=lambda path: b"bytes",
            source_fingerprint="install-a",
        )
        with self.assertRaises(ContractError):
            source.read_asset("Record/Data/A.uasset")

    def test_listing_only_catalog_requires_source_fingerprint(self):
        source = CatalogAssetSource(
            self.catalog,
            self.cache,
            fetcher=lambda path: AssetBundle({"A.uasset": b"asset"}),
        )
        with self.assertRaises(CatalogError):
            source.read_asset("Record/Data/A.uasset")

    def test_callable_source_fingerprint_is_evaluated_on_each_read(self):
        revision = {"value": "install-a"}
        payloads = {"install-a": b"old bytes", "install-b": b"new bytes"}
        calls = []

        def fetcher(path):
            calls.append((revision["value"], path))
            return AssetBundle({"A.uasset": payloads[revision["value"]]})

        source = CatalogAssetSource(
            self.catalog,
            self.cache,
            fetcher=fetcher,
            source_fingerprint=lambda: revision["value"],
        )
        self.assertEqual(source.source_fingerprint, "install-a")
        self.assertEqual(source.read_asset("Record/Data/A.uasset").files["A.uasset"], b"old bytes")
        self.assertEqual(source.read_asset("Record/Data/A.uasset").files["A.uasset"], b"old bytes")
        self.assertEqual(len(calls), 1)
        revision["value"] = "install-b"
        self.assertEqual(source.read_asset("Record/Data/A.uasset").files["A.uasset"], b"new bytes")
        self.assertEqual(len(calls), 2)

    def test_uasset_bundle_requires_catalogued_uexp_companion(self):
        catalog = AssetCatalog.from_listing(
            "Record/Data/DT_Test.uasset\nRecord/Data/DT_Test.uexp\n"
        )
        cache = AssetCache(Path(self.cache.root) / "pair-cache")
        source = CatalogAssetSource(
            catalog,
            cache,
            fetcher=lambda path: AssetBundle({"DT_Test.uasset": b"uasset only"}),
            source_fingerprint="install-a",
        )
        with self.assertRaises(CatalogError) as ctx:
            source.read_asset("Record/Data/DT_Test.uasset")
        self.assertIn("DT_Test.uexp", str(ctx.exception))
        self.assertFalse(cache.contains("Record/Data/DT_Test.uasset"))

    def test_cached_bundle_missing_companion_is_refetched(self):
        catalog = AssetCatalog.from_listing(
            "Record/Data/DT_Test.uasset\nRecord/Data/DT_Test.uexp\n"
        )
        cache = AssetCache(Path(self.cache.root) / "refetch-pair-cache")
        complete = {
            "DT_Test.uasset": b"complete uasset",
            "DT_Test.uexp": b"complete uexp",
        }
        source = CatalogAssetSource(
            catalog,
            cache,
            fetcher=lambda path: AssetBundle(complete),
            source_fingerprint="install-a",
        )
        # Seed a same-fingerprint cache record that predates companion checks.
        entries = source._expected_entries(catalog, "Record/Data/DT_Test.uasset")
        source_fingerprint = source._bundle_fingerprint(entries, "install-a")
        cache.write_asset(
            "Record/Data/DT_Test.uasset",
            AssetBundle({"DT_Test.uasset": b"incomplete uasset"}),
            fingerprint=source_fingerprint,
        )
        bundle = source.read_asset("Record/Data/DT_Test.uasset")
        self.assertEqual(bundle.files, complete)

    def test_unverified_companion_requires_source_fingerprint(self):
        asset_data = b"verified uasset"
        catalog = AssetCatalog([
            CatalogEntry(
                path="Record/Data/DT_Test.uasset",
                size=len(asset_data),
                sha256=hashlib.sha256(asset_data).hexdigest(),
            ),
            CatalogEntry(path="Record/Data/DT_Test.uexp", size_known=False),
        ])
        cache = AssetCache(Path(self.cache.root) / "unverified-companion-cache")
        source = CatalogAssetSource(
            catalog,
            cache,
            fetcher=lambda path: AssetBundle({
                "DT_Test.uasset": asset_data,
                "DT_Test.uexp": b"unverified uexp",
            }),
        )
        with self.assertRaises(CatalogError):
            source.read_asset("Record/Data/DT_Test.uasset")
        self.assertFalse(cache.contains("Record/Data/DT_Test.uasset"))

        fingerprinted = CatalogAssetSource(
            catalog,
            cache,
            fetcher=lambda path: AssetBundle({
                "DT_Test.uasset": asset_data,
                "DT_Test.uexp": b"unverified uexp",
            }),
            source_fingerprint="install-a",
        )
        self.assertEqual(
            fingerprinted.read_asset("Record/Data/DT_Test.uasset").files["DT_Test.uexp"],
            b"unverified uexp",
        )
        self.assertTrue(cache.contains("Record/Data/DT_Test.uasset"))

    def test_unverified_ubulk_companion_is_rejected_without_source_fingerprint(self):
        path = "Record/Data/DT_Test.uasset"
        uasset_data = b"verified uasset"
        uexp_data = b"verified uexp"
        ubulk_data = b"unverified ubulk"
        catalog = AssetCatalog([
            CatalogEntry(
                path=path,
                size=len(uasset_data),
                sha256=hashlib.sha256(uasset_data).hexdigest(),
            ),
            CatalogEntry(
                path="Record/Data/DT_Test.uexp",
                size=len(uexp_data),
                sha256=hashlib.sha256(uexp_data).hexdigest(),
            ),
            CatalogEntry(path="Record/Data/DT_Test.ubulk", size_known=False),
        ])
        bundle = AssetBundle({
            "DT_Test.uasset": uasset_data,
            "DT_Test.uexp": uexp_data,
            "DT_Test.ubulk": ubulk_data,
        })
        cache = AssetCache(Path(self.cache.root) / "ubulk-cache")
        source = CatalogAssetSource(catalog, cache, fetcher=lambda asset_path: bundle)
        with self.assertRaises(CatalogError) as ctx:
            source.read_asset(path)
        self.assertIn("DT_Test.ubulk", str(ctx.exception))
        self.assertFalse(cache.contains(path))

        fingerprinted = CatalogAssetSource(
            catalog,
            cache,
            fetcher=lambda asset_path: bundle,
            source_fingerprint="install-a",
        )
        self.assertEqual(fingerprinted.read_asset(path).files, bundle.files)
        self.assertTrue(cache.contains(path))

    def test_cached_unverified_ubulk_companion_is_not_returned(self):
        path = "Record/Data/DT_Test.uasset"
        uasset_data = b"verified uasset"
        uexp_data = b"verified uexp"
        catalog = AssetCatalog([
            CatalogEntry(
                path=path,
                size=len(uasset_data),
                sha256=hashlib.sha256(uasset_data).hexdigest(),
            ),
            CatalogEntry(
                path="Record/Data/DT_Test.uexp",
                size=len(uexp_data),
                sha256=hashlib.sha256(uexp_data).hexdigest(),
            ),
            CatalogEntry(path="Record/Data/DT_Test.ubulk", size_known=False),
        ])
        cache = AssetCache(Path(self.cache.root) / "cached-ubulk-cache")
        bundle = AssetBundle({
            "DT_Test.uasset": uasset_data,
            "DT_Test.uexp": uexp_data,
            "DT_Test.ubulk": b"unverified ubulk",
        })
        source = CatalogAssetSource(catalog, cache)
        entries = source._expected_entries(catalog, path)
        cache.write_asset(
            path,
            bundle,
            fingerprint=source._bundle_fingerprint(entries, None),
        )
        with self.assertRaises(CatalogError):
            source.read_asset(path)

    def test_hashed_ubulk_companion_is_verified_without_source_fingerprint(self):
        path = "Record/Data/DT_Test.uasset"
        files = {
            "DT_Test.uasset": b"verified uasset",
            "DT_Test.uexp": b"verified uexp",
            "DT_Test.ubulk": b"verified ubulk",
        }
        catalog = AssetCatalog([
            CatalogEntry(
                path="Record/Data/" + name,
                size=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
            )
            for name, data in files.items()
        ])
        cache = AssetCache(Path(self.cache.root) / "hashed-ubulk-cache")
        calls = []

        def fetcher(asset_path):
            calls.append(asset_path)
            return AssetBundle(files)

        source = CatalogAssetSource(catalog, cache, fetcher=fetcher)
        self.assertEqual(source.read_asset(path).files, files)
        self.assertEqual(source.read_asset(path).files, files)
        self.assertEqual(calls, [path])

    def test_explicit_zero_size_rejects_nonempty_payload(self):
        path = "Record/Data/Zero.uasset"
        catalog = AssetCatalog([CatalogEntry(path=path, size=0)])
        cache = AssetCache(Path(self.cache.root) / "zero-size-cache")
        source = CatalogAssetSource(
            catalog,
            cache,
            fetcher=lambda asset_path: AssetBundle({"Zero.uasset": b"not empty"}),
            source_fingerprint="install-a",
        )
        with self.assertRaises(CatalogError) as ctx:
            source.read_asset(path)
        self.assertIn("size mismatch", str(ctx.exception))
        self.assertFalse(cache.contains(path))

        empty = CatalogAssetSource(
            catalog,
            cache,
            fetcher=lambda asset_path: AssetBundle({"Zero.uasset": b""}),
            source_fingerprint="install-a",
        )
        self.assertEqual(empty.read_asset(path).files["Zero.uasset"], b"")
        self.assertTrue(cache.contains(path))

    def test_json_explicit_zero_size_rejects_nonempty_payload(self):
        path = "Record/Data/Zero.uasset"
        catalog = AssetCatalog.from_json(json.dumps({
            "version": 1,
            "assets": [{"path": path, "size": 0}],
        }))
        self.assertTrue(catalog.get(path).size_known)
        cache = AssetCache(Path(self.cache.root) / "json-zero-size-cache")
        source = CatalogAssetSource(
            catalog,
            cache,
            fetcher=lambda asset_path: AssetBundle({"Zero.uasset": b"not empty"}),
            source_fingerprint="install-a",
        )
        with self.assertRaises(CatalogError):
            source.read_asset(path)
        self.assertFalse(cache.contains(path))

    def test_changed_source_fingerprint_refetches_instead_of_returning_stale_cache(self):
        payloads = {"install-a": b"old bytes", "install-b": b"new bytes"}
        calls = []

        def make_source(revision):
            def fetcher(path):
                calls.append((revision, path))
                return AssetBundle({"A.uasset": payloads[revision]})

            return CatalogAssetSource(
                self.catalog,
                self.cache,
                fetcher=fetcher,
                source_fingerprint=revision,
            )

        first = make_source("install-a").read_asset("Record/Data/A.uasset")
        self.assertEqual(first.files["A.uasset"], b"old bytes")
        second = make_source("install-b").read_asset("Record/Data/A.uasset")
        self.assertEqual(second.files["A.uasset"], b"new bytes")
        self.assertEqual(
            calls,
            [
                ("install-a", "Record/Data/A.uasset"),
                ("install-b", "Record/Data/A.uasset"),
            ],
        )

    def test_catalog_sha256_changes_invalidate_cache_and_mismatches_are_rejected(self):
        path = "Record/Data/A.uasset"
        old_data = b"old asset"
        new_data = b"new asset!!"
        old_catalog = AssetCatalog([CatalogEntry(
            path=path,
            size=len(old_data),
            sha256=hashlib.sha256(old_data).hexdigest(),
        )])
        calls = []

        def fetch(data):
            def fetcher(asset_path):
                calls.append((asset_path, data))
                return AssetBundle({"A.uasset": data})
            return fetcher

        first = CatalogAssetSource(old_catalog, self.cache, fetcher=fetch(old_data))
        self.assertEqual(first.read_asset(path).files["A.uasset"], old_data)
        self.assertEqual(first.read_asset(path).files["A.uasset"], old_data)
        self.assertEqual(len(calls), 1)

        new_catalog = AssetCatalog([CatalogEntry(
            path=path,
            size=len(new_data),
            sha256=hashlib.sha256(new_data).hexdigest(),
        )])
        second = CatalogAssetSource(new_catalog, self.cache, fetcher=fetch(new_data))
        self.assertEqual(second.read_asset(path).files["A.uasset"], new_data)
        self.assertEqual(len(calls), 2)

        wrong_catalog = AssetCatalog([CatalogEntry(
            path=path,
            size=len(new_data),
            sha256=hashlib.sha256(b"expected different").hexdigest(),
        )])
        bad_cache = AssetCache(Path(self.cache.root) / "bad-cache")
        bad = CatalogAssetSource(wrong_catalog, bad_cache, fetcher=fetch(new_data))
        with self.assertRaises(CatalogError):
            bad.read_asset(path)
        self.assertFalse(bad_cache.contains(path))

    def test_catalog_provider_is_resolved_on_each_read(self):
        current = {"catalog": AssetCatalog.from_listing("Record/Data/A.uasset\n")}
        source = CatalogAssetSource(
            lambda: current["catalog"],
            self.cache,
            fetcher=lambda asset_path: AssetBundle({"A.uasset": b"asset"}),
            source_fingerprint="install-a",
        )
        self.assertEqual(source.read_asset("Record/Data/A.uasset").files["A.uasset"], b"asset")
        current["catalog"] = AssetCatalog.from_listing(
            "Record/Data/A.uasset\nRecord/Data/B.uexp\n"
        )
        self.assertIn("Record/Data/B.uexp", source.catalog)
        self.assertEqual(
            [info.path for info in source.list_assets()],
            ["Record/Data/A.uasset", "Record/Data/B.uexp"],
        )

    def test_concurrent_cache_swap_does_not_return_other_source_bytes(self):
        path = "Record/Data/A.uasset"
        source_a = CatalogAssetSource(
            self.catalog,
            self.cache,
            fetcher=lambda asset_path: AssetBundle({"A.uasset": b"source-a bytes"}),
            source_fingerprint="install-a",
        )
        source_b = CatalogAssetSource(
            self.catalog,
            self.cache,
            fetcher=lambda asset_path: AssetBundle({"A.uasset": b"source-b bytes"}),
            source_fingerprint="install-b",
        )
        source_a.read_asset(path)
        snapshot_a = self.cache._load_index()
        source_b.read_asset(path)

        class SwapCache(AssetCache):
            def __init__(self, root, snapshot):
                super().__init__(root)
                self._snapshot = snapshot
                self.loads = 0

            def _load_index(self):
                self.loads += 1
                if self.loads == 1:
                    return self._snapshot
                return super()._load_index()

        def fail_fetch(asset_path):
            raise AssertionError("matching cached snapshot should be used")

        racing_cache = SwapCache(self.cache.root, snapshot_a)
        racing_source = CatalogAssetSource(
            self.catalog,
            racing_cache,
            fetcher=fail_fetch,
            source_fingerprint="install-a",
        )
        # Old code checked the fingerprint and read the bundle from separate
        # index loads, so the swap to install-b between them returned b"source-b".
        loaded = racing_source.read_asset(path)
        self.assertEqual(loaded.files["A.uasset"], b"source-a bytes")
        self.assertEqual(racing_cache.loads, 1)

    def test_legacy_cache_record_without_fingerprint_is_refetched(self):
        path = "Record/Data/A.uasset"
        self.cache.write_asset(path, AssetBundle({"A.uasset": b"old"}))
        source = CatalogAssetSource(
            self.catalog,
            self.cache,
            fetcher=lambda asset_path: AssetBundle({"A.uasset": b"fresh"}),
            source_fingerprint="install-a",
        )
        self.assertEqual(source.read_asset(path).files["A.uasset"], b"fresh")


if __name__ == "__main__":
    unittest.main()
