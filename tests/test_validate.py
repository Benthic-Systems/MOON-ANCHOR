import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from validate import validate


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manifest = self.root / "manifest.json"
        self.data = {"format_version": "1.0.0", "id": "sample", "content": ["item.json"]}
        (self.root / "item.json").write_text(json.dumps({"title": "Light", "description": "A light."}), encoding="utf-8")

    def write_manifest(self):
        self.manifest.write_text(json.dumps(self.data), encoding="utf-8")

    def test_valid_and_entry_point(self):
        self.write_manifest()
        self.assertEqual(validate(self.manifest), ("1.0.0", 1))
        result = subprocess.run([sys.executable, "-B", str(ROOT / "validate.py"), str(self.manifest)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("checked 1", result.stdout)

    def test_invalid_versions(self):
        for version in ["1", "2.0.0", "1.0.0-beta", 1, None]:
            with self.subTest(version=version):
                self.data["format_version"] = version
                self.write_manifest()
                with self.assertRaises(ValueError):
                    validate(self.manifest)

    def test_unsafe_paths(self):
        for path in ["../item.json", "/item.json", "C:/item.json", "a\\item.json", "a//item.json", "con.json", "run.py", "./item.json", "item.json:stream"]:
            with self.subTest(path=path):
                self.data["content"] = [path]
                self.write_manifest()
                with self.assertRaises(ValueError):
                    validate(self.manifest)

    def test_executable_fields_rejected(self):
        self.write_manifest()
        (self.root / "item.json").write_text('{"title":"Light","description":"Text","script":"code"}', encoding="utf-8")
        with self.assertRaises(ValueError):
            validate(self.manifest)

    def test_duplicate_content_and_keys(self):
        self.data["content"] = ["item.json", "item.json"]
        self.write_manifest()
        with self.assertRaises(ValueError):
            validate(self.manifest)
        self.manifest.write_text('{"format_version":"1.0.0","format_version":"1.0.0"}', encoding="utf-8")
        with self.assertRaises(ValueError):
            validate(self.manifest)

    def test_content_path_normalizes_extended_windows_paths(self):
        from moonanchor.manifest import content_path

        if os.name != "nt":
            self.skipTest("Windows extended-length paths")
        self.write_manifest()
        root = self.root.resolve()
        content = root / "item.json"
        real_resolve = Path.resolve

        def extended_resolve(path, strict=False):
            resolved = real_resolve(path, strict=strict)
            if path in (content, root):
                return Path("\\\\?\\" + str(resolved))
            return resolved

        with mock.patch.object(Path, "resolve", extended_resolve):
            self.assertEqual(
                content_path(root, "item.json"),
                root / "item.json",
            )

    def test_invalid_exit_code(self):
        self.data["format_version"] = "bad"
        self.write_manifest()
        result = subprocess.run([sys.executable, "-B", str(ROOT / "validate.py"), str(self.manifest)], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Invalid:", result.stderr)


if __name__ == "__main__":
    unittest.main()
