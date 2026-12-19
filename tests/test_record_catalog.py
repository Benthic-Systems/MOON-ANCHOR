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

        source = CatalogAssetSource(self.catalog, self.cache, fetcher=fetcher)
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

        source = CatalogAssetSource(self.catalog, self.cache, fetcher=fetcher)
        with self.assertRaises(ContractError):
            source.read_asset("Record/Data/Unknown.uasset")

    def test_missing_cache_without_fetcher_is_an_error(self):
        source = CatalogAssetSource(self.catalog, self.cache)
        with self.assertRaises(ContractError):
            source.read_asset("Record/Data/A.uasset")

    def test_fetcher_must_return_bundle(self):
        source = CatalogAssetSource(self.catalog, self.cache, fetcher=lambda path: b"bytes")
        with self.assertRaises(ContractError):
            source.read_asset("Record/Data/A.uasset")


if __name__ == "__main__":
    unittest.main()
