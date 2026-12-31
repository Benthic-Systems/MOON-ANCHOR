"""Synthetic hardening checks independent of the optional browser suite."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
from urllib.request import urlopen

from moonanchor import studio_preview
from moonanchor.studio_preview import PreviewError, PreviewSession, read_selection


def selection_files(root):
    skeleton = root / "skeleton.json"
    atlas = root / "character.atlas"
    page = root / "page.png"
    skeleton.write_text(json.dumps({"skeleton": {"spine": "3.8.99"}}), encoding="utf-8")
    atlas.write_text("page.png\nsize: 16,16\n", encoding="utf-8")
    page.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(4) + b"IHDR" + (16).to_bytes(4, "big") * 2)
    return [skeleton, atlas, page]


class StudioHardeningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.paths = selection_files(Path(self.temp.name))

    def test_selected_file_and_aggregate_byte_caps(self):
        original = self.paths[0].read_bytes()
        with mock.patch.object(studio_preview, "MAX_FILE", len(original)):
            self.assertEqual(read_selection(self.paths)[0].data, original)
            self.paths[0].write_bytes(original + b" ")
            with self.assertRaisesRegex(PreviewError, "16 MiB limit"):
                read_selection(self.paths)
        self.paths[0].write_bytes(original)
        total = sum(path.stat().st_size for path in self.paths)
        with mock.patch.object(studio_preview, "MAX_TOTAL", total - 1):
            with self.assertRaisesRegex(PreviewError, "preview size limit"):
                read_selection(self.paths)

    def test_selection_and_preview_keep_source_files_unchanged(self):
        before = {path: hashlib.sha256(path.read_bytes()).digest() for path in self.paths}
        selected = read_selection(self.paths)
        session = PreviewSession(selected)
        self.addCleanup(session.close)
        base = session.url.rsplit("app/", 1)[0]
        for index, route in enumerate(("input/skeleton", "input/atlas", "input/page/0")):
            with urlopen(base + route) as response:
                self.assertEqual(response.read(), selected[index].data)
        self.assertEqual(before, {path: hashlib.sha256(path.read_bytes()).digest() for path in self.paths})

    @unittest.skipUnless(shutil.which("node"), "Node.js is unavailable")
    def test_native_runtime_and_atlas_page_metadata_guards(self):
        script = Path(__file__).with_name("studio_hardening.mjs")
        result = subprocess.run(["node", str(script)], check=True, capture_output=True, text=True, timeout=30)
        self.assertIn("atlas page bounds and native Spine version checks passed", result.stdout)
