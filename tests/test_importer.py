import json
from dataclasses import FrozenInstanceError
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from importer import load_mod


class ImporterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manifest = self.root / "manifest.json"
        self.data = {
            "format_version": "1.0.0",
            "id": "sample",
            "content": ["first.json", "second.json"],
        }
        self.write_json("first.json", {"title": "First", "description": "One."})
        self.write_json("second.json", {"title": "Second", "description": "Two."})
        self.write_json("manifest.json", self.data)

    def write_json(self, name, value):
        (self.root / name).write_text(json.dumps(value), encoding="utf-8")

    def run_cli(self):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "importer.py"), str(self.manifest)],
            capture_output=True,
            text=True,
        )

    def test_load_preserves_order_and_returns_immutable_records(self):
        mod = load_mod(self.manifest)
        self.assertEqual(mod.format_version, "1.0.0")
        self.assertEqual(mod.id, "sample")
        self.assertIsInstance(mod.content, tuple)
        self.assertEqual([item.source for item in mod.content], ["first.json", "second.json"])
        self.assertEqual([item.title for item in mod.content], ["First", "Second"])
        self.assertEqual(mod.content[0].description, "One.")
        with self.assertRaises(FrozenInstanceError):
            mod.id = "changed"
        with self.assertRaises(FrozenInstanceError):
            mod.content[0].title = "Changed"

    def test_invalid_version_and_paths_are_rejected(self):
        for version, paths in [
            ("2.0.0", ["first.json"]),
            ("1.0.0", ["../first.json"]),
            ("1.0.0", ["C:/first.json"]),
            ("1.0.0", ["run.py"]),
            ("1.0.0", ["first.json", "first.json"]),
        ]:
            with self.subTest(version=version, paths=paths):
                self.data.update(format_version=version, content=paths)
                self.write_json("manifest.json", self.data)
                with self.assertRaises((ValueError, OSError)):
                    load_mod(self.manifest)

    def test_invalid_content_is_rejected(self):
        self.write_json("first.json", {"title": "First", "description": "One.", "script": "code"})
        with self.assertRaises((ValueError, OSError)):
            load_mod(self.manifest)

    def test_code_like_text_is_returned_without_execution(self):
        marker = self.root / "marker.txt"
        text = f"__import__('pathlib').Path({str(marker)!r}).write_text('executed')"
        self.write_json("first.json", {"title": "Text", "description": text})
        mod = load_mod(self.manifest)
        self.assertEqual(mod.content[0].description, text)
        self.assertFalse(marker.exists())

    def test_cli_outputs_json_and_reports_errors(self):
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["id"], "sample")
        self.assertEqual([item["title"] for item in data["content"]], ["First", "Second"])
        self.data["format_version"] = "invalid"
        self.write_json("manifest.json", self.data)
        result = self.run_cli()
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stderr)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
