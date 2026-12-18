import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from importer import load_mod
from preview import render_preview


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manifest = self.root / "manifest.json"
        self.data = {
            "format_version": "1.0.0",
            "id": "preview-sample",
            "content": ["first.json", "second.json"],
        }
        self.write_json("manifest.json", self.data)
        self.write_json("first.json", {"title": "First", "description": "One."})
        self.write_json("second.json", {"title": "Second", "description": "Two."})

    def write_json(self, name, data):
        (self.root / name).write_text(json.dumps(data), encoding="utf-8")

    def run_preview(self):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "preview.py"), str(self.manifest)],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    def test_preview_shows_content_in_manifest_order(self):
        output = render_preview(load_mod(self.manifest))
        self.assertIn("MOON ANCHOR preview", output)
        self.assertIn("preview-sample", output)
        self.assertIn("1.0.0", output)
        self.assertIn("Content: 2", output)
        self.assertIn("first.json", output)
        self.assertIn("One.", output)
        self.assertLess(output.index("First"), output.index("Second"))
        result = self.run_preview()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, output + "\n")
        self.assertEqual(result.stderr, "")

    def test_controls_and_unicode_are_escaped(self):
        self.write_json(
            "first.json",
            {
                "title": "Light\x1b[31m\r\nNext",
                "description": "Text\u202e\u2603\t\\end",
            },
        )
        output = render_preview(load_mod(self.manifest))
        self.assertTrue(output.isascii())
        self.assertNotIn("\x1b", output)
        self.assertNotIn("\r", output)
        self.assertNotIn("\t", output)
        self.assertIn(r"\x1b", output)
        self.assertIn(r"\u202e", output)
        self.assertIn(r"\n", output)
        self.assertTrue(all(char == "\n" or 32 <= ord(char) <= 126 for char in output))
        result = self.run_preview()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, output + "\n")

    def test_text_is_never_executed(self):
        marker = self.root / "marker.txt"
        text = f"__import__('pathlib').Path({str(marker)!r}).write_text('executed')"
        self.write_json("first.json", {"title": "Text", "description": text})
        result = self.run_preview()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("write_text", result.stdout)
        self.assertFalse(marker.exists())

    def test_invalid_manifest_produces_no_preview(self):
        self.data["format_version"] = "2.0.0"
        self.write_json("manifest.json", self.data)
        result = self.run_preview()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("Invalid:", result.stderr)

    def test_missing_content_produces_no_preview(self):
        (self.root / "second.json").unlink()
        result = self.run_preview()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("Invalid:", result.stderr)

    def test_missing_manifest_produces_no_preview(self):
        self.manifest.unlink()
        result = self.run_preview()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("Invalid:", result.stderr)

    def test_error_messages_escape_untrusted_keys(self):
        key = json.dumps("\x1b[31m\u202e\n")
        self.manifest.write_text("{" + key + ": 1, " + key + ": 2}", encoding="utf-8")
        result = self.run_preview()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn(r"\x1b", result.stderr)
        self.assertIn(r"\u202e", result.stderr)
        self.assertTrue(all(char == "\n" or 32 <= ord(char) <= 126 for char in result.stderr))


if __name__ == "__main__":
    unittest.main()
