import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from validate import validate
from importer import load_mod


class ValidationEdgeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.manifest = self.root / "manifest.json"
        self.manifest.write_text(json.dumps({
            "format_version": "1.0.0",
            "id": "sample",
            "content": ["item.json"],
        }), encoding="utf-8")
        self.item = self.root / "item.json"
        self.item.write_text('{"title":"Light","description":"A light."}', encoding="utf-8")

    def assert_rejected(self, manifest):
        for reader in (validate, load_mod):
            with self.subTest(reader=reader.__name__):
                with self.assertRaises((ValueError, OSError)):
                    reader(manifest)

    def test_missing_manifest(self):
        self.assert_rejected(self.root / "missing.json")

    def test_missing_content(self):
        self.item.unlink()
        self.assert_rejected(self.manifest)

    def test_malformed_json_and_encoding(self):
        for payload in (b"{", b"[]", b'{"title":"\xff"}'):
            with self.subTest(payload=payload):
                self.item.write_bytes(payload)
                self.assert_rejected(self.manifest)

    def test_oversized_content(self):
        self.item.write_bytes(b" " * 65537)
        self.assert_rejected(self.manifest)

    def test_duplicate_content_keys(self):
        self.item.write_text('{"title":"One","title":"Two","description":"Text"}', encoding="utf-8")
        self.assert_rejected(self.manifest)

    def test_linked_content_rejected(self):
        target = self.root / "target.json"
        self.item.rename(target)
        try:
            self.item.symlink_to(target)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"Symbolic links unavailable: {exc}")
        self.assert_rejected(self.manifest)


if __name__ == "__main__":
    unittest.main()
