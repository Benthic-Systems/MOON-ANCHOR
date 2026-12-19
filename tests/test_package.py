import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import moonanchor
from moonanchor import ContentRecord, LoadedMod, load_mod, render_preview, validate


class PackageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.manifest = self.root / "manifest.json"
        self.manifest.write_text(json.dumps({
            "format_version": "1.0.0",
            "id": "package-sample",
            "content": ["item.json"],
        }), encoding="utf-8")
        (self.root / "item.json").write_text(
            json.dumps({"title": "Light", "description": "A light."}),
            encoding="utf-8",
        )

    def run_module(self, *args):
        return subprocess.run(
            [sys.executable, "-B", "-m", "moonanchor", *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )

    def test_public_api(self):
        self.assertEqual(validate(self.manifest), ("1.0.0", 1))
        mod = load_mod(self.manifest)
        self.assertIsInstance(mod, LoadedMod)
        self.assertIsInstance(mod.content[0], ContentRecord)
        self.assertIn("MOON ANCHOR preview", render_preview(mod))
        self.assertTrue(moonanchor.__version__)

    def test_unified_cli(self):
        expected = {
            "validate": "Valid format 1.0.0; checked 1 content file(s)",
            "preview": "MOON ANCHOR preview",
        }
        for command, needle in expected.items():
            with self.subTest(command=command):
                result = self.run_module(command, str(self.manifest))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(needle, result.stdout)

        result = self.run_module("inspect", str(self.manifest))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["id"], "package-sample")

    def test_unified_cli_error_is_escaped(self):
        self.manifest.write_text('{"\\u001b[31m": 1, "\\u001b[31m": 2}', encoding="utf-8")
        for command in ("validate", "inspect", "preview"):
            with self.subTest(command=command):
                result = self.run_module(command, str(self.manifest))
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertIn("duplicate key", result.stderr)
                self.assertIn(r"\x1b", result.stderr)
                self.assertTrue(result.stderr.isascii())


if __name__ == "__main__":
    unittest.main()
