"""Synthetic Studio checks, including byte-level read-only guarantees."""
import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest
from urllib.request import urlopen
from unittest import mock
import zlib

from moonanchor.studio_preview import PreviewError, PreviewSession, read_selection
from moonanchor.workbench import WorkbenchProject

FIXTURE = Path(__file__).parent / "fixtures/studio-synthetic"


def png(width, height, color):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    rows = (b"\0" + bytes(color) * width) * height
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def hashes(paths):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


class StudioHealthTests(unittest.TestCase):
    def test_snapshot_preserves_project_and_all_sources(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ("figure.json", "figure.atlas"):
                shutil.copyfile(FIXTURE / name, root / name)
            (root / "body.png").write_bytes(png(16, 16, (200, 80, 30, 255)))
            (root / "hand.png").write_bytes(png(8, 8, (30, 180, 200, 255)))
            project = WorkbenchProject()
            project.save(root / "sample.moonproject")
            sources = [root / name for name in ("figure.json", "figure.atlas", "body.png", "hand.png")]
            files = [*sources, root / "sample.moonproject"]
            before = hashes(files)
            state = project.to_dict()
            session = PreviewSession(read_selection(sources))
            try:
                prefix = session.url.rsplit("app/", 1)[0]
                for route, path in zip(("input/skeleton", "input/atlas", "input/page/0", "input/page/1"), sources):
                    with urlopen(prefix + route) as response:
                        self.assertEqual(response.read(), path.read_bytes())
                self.assertEqual(project.to_dict(), state)
            finally:
                session.close()
            self.assertEqual(hashes(files), before)
            self.assertEqual(project.to_dict(), state)

    def test_selection_limits_and_bad_inputs(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            skeleton, atlas, page = (root / name for name in ("figure.json", "figure.atlas", "body.png"))
            skeleton.write_text("{}", encoding="utf-8")
            atlas.write_text("body.png", encoding="utf-8")
            page.write_bytes(png(1, 1, (1, 2, 3, 255)))
            paths = [skeleton, atlas, page]
            for limit, value in (("MAX_FILE", 4), ("MAX_TOTAL", 5), ("MAX_PIXELS", 0)):
                with self.subTest(limit=limit), mock.patch("moonanchor.studio_preview." + limit, value):
                    with self.assertRaises(PreviewError):
                        read_selection(paths)
            skeleton.write_bytes(b"\xff")
            with self.assertRaisesRegex(PreviewError, "UTF-8"):
                read_selection(paths)
            skeleton.write_text("[]", encoding="utf-8")
            with self.assertRaisesRegex(PreviewError, "JSON"):
                read_selection(paths)
            with self.assertRaises(PreviewError):
                read_selection(paths + [page] * 16)

    @unittest.skipUnless(shutil.which("node"), "Node unavailable")
    def test_runtime_health_and_playback(self):
        subprocess.run(["node", "--no-warnings", "--loader", "./tests/studio_loader.mjs",
                        "./tests/studio_health.mjs"], check=True, timeout=30)


if __name__ == "__main__":
    unittest.main()
