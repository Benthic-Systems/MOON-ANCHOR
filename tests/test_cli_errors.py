import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class CliErrorTests(unittest.TestCase):
    def test_duplicate_keys_are_escaped_on_all_cli_errors(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            manifest = Path(temp) / "manifest.json"
            key = json.dumps("\x1b]0;title\x07\u202e\n")
            manifest.write_text("{" + key + ": 1, " + key + ": 2}", encoding="utf-8")
            for script in ("validate.py", "importer.py", "preview.py"):
                with self.subTest(script=script):
                    result = subprocess.run(
                        [sys.executable, "-B", str(ROOT / script), str(manifest)],
                        capture_output=True, text=True, encoding="utf-8", timeout=5,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(result.stdout, "")
                    self.assertIn("duplicate key", result.stderr)
                    self.assertIn(r"\x1b", result.stderr)
                    self.assertIn(r"\x07", result.stderr)
                    self.assertIn(r"\u202e", result.stderr)
                    self.assertIn(r"\n", result.stderr)
                    self.assertTrue(all(
                        char == "\n" or 32 <= ord(char) <= 126 for char in result.stderr
                    ))


if __name__ == "__main__":
    unittest.main()
