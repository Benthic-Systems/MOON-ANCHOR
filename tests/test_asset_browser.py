import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import AssetBundle, AssetCache
from moonanchor.adapters.record import (
    CatalogAssetSource,
)
from moonanchor.discovery import (
    AssetBrowser,
    BrowserError,
    DirectoryAssetSource,
    catalog_from_directory,
)
from tests.test_record_codecs import build_locres
from tests.test_record_datatable import build_fixture

DT_PATH = "Record/Content/Test/DT_Test.uasset"
DT_UEXP = "Record/Content/Test/DT_Test.uexp"
LOCRES_PATH = "Record/Content/Localization/Game/en/Game.locres"
SCRIPT_PATH = "Record/Content/Script.uep"
OTHER_PATH = "Record/Content/Misc/readme.bin"


class AssetBrowserTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.assets = self.base / "assets"
        bundle = build_fixture()["bundle"]
        dt_dir = self.assets / "Record" / "Content" / "Test"
        dt_dir.mkdir(parents=True)
        (dt_dir / "DT_Test.uasset").write_bytes(
            bundle.files["DT_Test.uasset"]
        )
        (dt_dir / "DT_Test.uexp").write_bytes(
            bundle.files["DT_Test.uexp"]
        )
        locres_dir = (
            self.assets
            / "Record"
            / "Content"
            / "Localization"
            / "Game"
            / "en"
        )
        locres_dir.mkdir(parents=True)
        (locres_dir / "Game.locres").write_bytes(build_locres())
        script_dir = self.assets / "Record" / "Content"
        (script_dir / "Script.uep").write_bytes(b"opaque script archive")
        misc_dir = self.assets / "Record" / "Content" / "Misc"
        misc_dir.mkdir()
        (misc_dir / "readme.bin").write_bytes(b"notes")
        self.catalog = catalog_from_directory(self.assets)
        self.source = DirectoryAssetSource(self.assets, self.catalog)
        self.browser = AssetBrowser(self.catalog, self.source)

    def by_path(self, path):
        return next(
            asset for asset in self.browser.assets() if asset.path == path
        )

    def test_catalog_and_capability_classification(self):
        self.assertEqual(
            self.catalog.paths,
            tuple(
                sorted(
                    (
                        DT_PATH,
                        DT_UEXP,
                        LOCRES_PATH,
                        SCRIPT_PATH,
                        OTHER_PATH,
                    )
                )
            ),
        )
        unreal = self.by_path(DT_PATH)
        self.assertEqual(unreal.asset_type, "unreal")
        self.assertEqual(unreal.capabilities, ("parameters",))
        self.assertTrue(unreal.supported)
        locres = self.by_path(LOCRES_PATH)
        self.assertEqual(locres.asset_type, "localization")
        self.assertEqual(locres.capabilities, ("localization",))
        self.assertTrue(locres.supported)
        companion = self.by_path(DT_UEXP)
        self.assertFalse(companion.supported)
        self.assertIn("Companion", companion.reason)
        script = self.by_path(SCRIPT_PATH)
        self.assertEqual(script.asset_type, "script")
        self.assertFalse(script.supported)
        self.assertIn("not supported", script.reason)
        other = self.by_path(OTHER_PATH)
        self.assertEqual(other.asset_type, "other")
        self.assertFalse(other.supported)

    def test_search_and_filters(self):
        self.assertEqual(
            [asset.path for asset in self.browser.search("dt_test")],
            [DT_PATH, DT_UEXP],
        )
        self.assertEqual(
            [asset.path for asset in self.browser.search("game.locres")],
            [LOCRES_PATH],
        )
        self.assertEqual(
            [
                asset.path
                for asset in self.browser.search(
                    asset_type="localization"
                )
            ],
            [LOCRES_PATH],
        )
        self.assertEqual(
            [
                asset.path
                for asset in self.browser.search(
                    capability="parameters"
                )
            ],
            [DT_PATH],
        )
        supported = self.browser.search(supported_only=True)
        self.assertEqual(
            [asset.path for asset in supported],
            [LOCRES_PATH, DT_PATH],
        )
        self.assertEqual(len(self.browser.search(limit=1)), 1)
        with self.assertRaises(BrowserError):
            self.browser.search(123)  # type: ignore[arg-type]

    def test_open_supported_and_unsupported_assets(self):
        opened = self.browser.open(DT_PATH)
        self.assertEqual(opened.kind, "datatable")
        self.assertEqual(opened.target, DT_PATH)
        self.assertTrue(opened.source_file.is_file())
        self.assertIsNone(opened.cache_root)
        localization = self.browser.open(LOCRES_PATH)
        self.assertEqual(localization.kind, "locres")
        with self.assertRaisesRegex(BrowserError, "Unsupported asset"):
            self.browser.open(DT_UEXP)
        catalog_only = AssetBrowser(self.catalog, None)
        with self.assertRaisesRegex(BrowserError, "No asset source"):
            catalog_only.open(DT_PATH)

    def test_directory_source_rejects_missing_or_uncatalogued_files(self):
        with self.assertRaisesRegex(BrowserError, "not in the folder catalog"):
            self.source.read_asset("Record/Content/Missing.uasset")
        (self.assets / "Record" / "Content" / "Misc" / "readme.bin").unlink()
        with self.assertRaises(BrowserError):
            self.source.read_asset(OTHER_PATH)

    def test_catalog_asset_source_reports_local_cache_root(self):
        cache = AssetCache(self.base / "cache")
        bundle = build_fixture()["bundle"]
        source = CatalogAssetSource(
            self.catalog,
            cache,
            fetcher=lambda path: AssetBundle(
                {
                    "DT_Test.uasset": bundle.files["DT_Test.uasset"],
                    "DT_Test.uexp": bundle.files["DT_Test.uexp"],
                }
            ),
            source_fingerprint="synthetic-install",
        )
        browser = AssetBrowser(self.catalog, source)
        opened = browser.open(DT_PATH)
        self.assertEqual(opened.kind, "datatable")
        self.assertEqual(opened.cache_root, cache.root)
        self.assertTrue(cache.contains(DT_PATH))

    def test_empty_folder_is_rejected(self):
        empty = self.base / "empty"
        empty.mkdir()
        with self.assertRaisesRegex(BrowserError, "empty"):
            catalog_from_directory(empty)


if __name__ == "__main__":
    unittest.main()
