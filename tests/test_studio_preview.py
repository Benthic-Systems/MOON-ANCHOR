"""Synthetic-only tests for the Workbench's local Studio preview."""
import base64
from dataclasses import replace
import json
import os
from pathlib import Path
import struct
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import zlib

from moonanchor.studio_preview import (
    PreviewError, PreviewSession, STUDIO, TWICE_SOURCE, _static_files,
    image_dimensions, read_selection, studio_preview_available,
)


def synthetic_files(root):
    skeleton = {
        "skeleton": {"spine": "3.8.99", "width": 32, "height": 32},
        "bones": [{"name": "root"}, {"name": "arm", "parent": "root", "x": 10}],
        "slots": [{"name": "slot", "bone": "arm", "attachment": "square"}],
        "skins": [{"name": "default", "attachments": {
            "slot": {"square": {"type": "region", "width": 16, "height": 8}}
        }}],
        "animations": {"move": {"bones": {"arm": {"rotate": [
            {"time": 0, "angle": 0}, {"time": 1, "angle": 45}
        ]}}}},
    }
    atlas = ("page.png\nsize: 16,16\nformat: RGBA8888\nfilter: Nearest,Nearest\n"
             "repeat: none\nsquare\n  xy: 0,0\n  size: 16,8\n"
             "  orig: 16,8\n  offset: 0,0\n  index: -1\n")
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    pixels = b"".join(b"\0" + bytes([220, 100, 45, 255]) * 16 for _ in range(16))
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 16, 16, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))
    paths = [root / "skeleton.json", root / "character.atlas", root / "page.png"]
    paths[0].write_text(json.dumps(skeleton), encoding="utf-8")
    paths[1].write_text(atlas, encoding="utf-8")
    paths[2].write_bytes(png)
    return paths


def oriented_jpeg():
    # 16x8 synthetic RGB JPEG with EXIF orientation 6 (90-degree rotation).
    # Embedded fixture avoids a Pillow dependency in the test suite.
    return base64.b64decode(
        "/9j/4AAQSkZJRgABAQAAAQABAAD/4QAiRXhpZgAATU0AKgAAAAgAAQESAAMAAAABAAYAAAAAAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAAIABADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwB1FFFfKH3J/9k="
    )


@unittest.skipUnless(
    studio_preview_available() or (Path(__file__).resolve().parents[1] / ".git").exists(),
    "source-only Studio files are not present in this distribution",
)
class StudioPreviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.paths = synthetic_files(Path(self.temp.name))

    def test_scoped_source_integrity_and_packaged_availability(self):
        missing = Path(self.temp.name) / "missing"
        self.assertFalse(studio_preview_available(missing))
        self.assertTrue(studio_preview_available())
        root = Path(self.temp.name) / "studio"
        shutil.copytree(STUDIO, root)
        routes = _static_files(root)
        self.assertEqual(len([name for name in routes if name.startswith("twice/")]), 44)
        self.assertTrue(all(name.endswith(".js") for name in routes if name.startswith("twice/")))
        source = root / TWICE_SOURCE
        module = source / "src/index.js"
        original = module.read_bytes()
        module.write_bytes(original + b"\n// altered")
        self.assertFalse(studio_preview_available(root))
        with self.assertRaisesRegex(PreviewError, "source file.*integrity"):
            _static_files(root)
        module.write_bytes(original)
        manifest = source / "SHA256SUMS.json"
        manifest.write_bytes(manifest.read_bytes() + b" ")
        with self.assertRaisesRegex(PreviewError, "manifest.*integrity"):
            _static_files(root)
        shutil.copyfile(STUDIO / TWICE_SOURCE / "SHA256SUMS.json", manifest)
        module.unlink()
        self.assertFalse(studio_preview_available(root))
        module.write_bytes(original)
        (root / "workbench-preview/preview.js").write_bytes(b"altered")
        self.assertFalse(studio_preview_available(root))
        with self.assertRaisesRegex(PreviewError, "Studio file.*integrity"):
            _static_files(root)

    def test_serves_verified_bytes_when_files_change_after_verification(self):
        import secrets
        root = Path(self.temp.name) / "studio"
        shutil.copytree(STUDIO, root)
        targets = {
            "app/preview.js": root / "workbench-preview/preview.js",
            "twice/src/index.js": root / TWICE_SOURCE / "src/index.js",
        }
        originals = {route: path.read_bytes() for route, path in targets.items()}
        import hashlib
        digests = {hashlib.sha256(data).hexdigest(): targets[route]
                   for route, data in originals.items()}
        compare = secrets.compare_digest
        changed = set()

        def change_after_verification(actual, expected):
            result = compare(actual, expected)
            if result and expected in digests:
                digests[expected].write_bytes(b"changed after verification")
                changed.add(expected)
            return result

        with mock.patch("moonanchor.studio_preview.secrets.compare_digest",
                        side_effect=change_after_verification):
            session = PreviewSession(read_selection(self.paths), root=root)
        self.addCleanup(session.close)
        self.assertEqual(changed, set(digests))
        prefix = session.url.rsplit("app/", 1)[0]
        for route, original in originals.items():
            with self.subTest(route=route), urlopen(prefix + route) as response:
                self.assertEqual(response.read(), original)
        with self.assertRaisesRegex(PreviewError, "integrity"):
            _static_files(root)

    def test_bundled_file_and_total_limits_fail_closed(self):
        root = Path(self.temp.name) / "studio"
        shutil.copytree(STUDIO, root)
        with mock.patch("moonanchor.studio_preview.MAX_BUNDLED_FILE", 8):
            with self.assertRaisesRegex(PreviewError, "size limit"):
                _static_files(root)
            self.assertFalse(studio_preview_available(root))
        with mock.patch("moonanchor.studio_preview.MAX_BUNDLED_TOTAL", 1000):
            with self.assertRaisesRegex(PreviewError, "size limit"):
                _static_files(root)
        self.assertTrue(studio_preview_available(root))

    def test_explicit_selection_and_snapshot_routes(self):
        with self.assertRaises(PreviewError):
            read_selection(self.paths[:2])
        with self.assertRaises(PreviewError):
            read_selection([*self.paths, self.paths[-1]])
        selected = read_selection(self.paths)
        session = PreviewSession(selected)
        self.addCleanup(session.close)
        self.paths[0].write_text("changed after selection", encoding="utf-8")
        prefix = session.url.rsplit("app/", 1)[0]
        with urlopen(prefix + "input/skeleton") as response:
            self.assertEqual(response.read(), selected[0].data)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
        for path in ("input/other", "../outside", "private/file", "input/page/9"):
            with self.assertRaises(HTTPError) as caught:
                urlopen(prefix + path)
            self.assertEqual(caught.exception.code, 404)
        with self.assertRaises(HTTPError):
            urlopen(Request(prefix + "close", method="POST"))
        with urlopen(Request(prefix + "close", method="POST", headers={"Origin": session.origin})) as response:
            self.assertEqual(response.status, 204)
        for _ in range(100):
            if session.closed:
                break
            time.sleep(.01)
        self.assertTrue(session.closed)

    def test_invalid_inputs(self):
        self.paths[2].write_bytes(b"not an image")
        with self.assertRaisesRegex(PreviewError, "image"):
            read_selection(self.paths)
        self.paths[0].write_text("{", encoding="utf-8")
        with self.assertRaises(PreviewError):
            read_selection(self.paths)

    def test_image_metadata_and_limits_before_preview(self):
        png = self.paths[2].read_bytes()
        self.assertEqual(image_dimensions(png, ".png"), (16, 16))
        # Header-only metadata fixtures never enter an image decoder.
        jpeg = bytes.fromhex("ffd8ffc00008080010002001")
        webp = b"RIFF" + bytes(4) + b"WEBPVP8X" + bytes(8) + bytes([31, 0, 0, 15, 0, 0])
        self.assertEqual(image_dimensions(jpeg, ".jpg"), (32, 16))
        self.assertEqual(image_dimensions(webp, ".webp"), (32, 16))
        with self.assertRaises(PreviewError):
            image_dimensions(b"broken", ".png")
        other = self.paths[2].with_name("second.png")
        other.write_bytes(png)
        with mock.patch("moonanchor.studio_preview.MAX_PIXELS", 400):
            with self.assertRaisesRegex(PreviewError, "pixel limit"):
                read_selection([*self.paths, other])
        # Change only the declared dimensions in a small header.
        self.paths[2].write_bytes(png[:16] + struct.pack(">II", 4097, 1) + png[24:])
        with self.assertRaisesRegex(PreviewError, "pixel limit"):
            read_selection(self.paths)

    def test_jpeg_exif_orientation_preserves_raw_limits(self):
        jpeg = oriented_jpeg()
        page = self.paths[2].with_name("page.jpg")
        page.write_bytes(jpeg)
        self.assertEqual(image_dimensions(jpeg, ".jpg"), (16, 8))
        selected = read_selection([*self.paths[:2], page])
        self.assertEqual(selected[-1].dimensions, (16, 8))
        with mock.patch("moonanchor.studio_preview.MAX_PIXELS", 127):
            with self.assertRaisesRegex(PreviewError, "pixel limit"):
                read_selection([*self.paths[:2], page])
        other = page.with_name("second.jpg")
        other.write_bytes(jpeg)
        with mock.patch("moonanchor.studio_preview.MAX_PIXELS", 255):
            with self.assertRaisesRegex(PreviewError, "pixel limit"):
                read_selection([*self.paths[:2], page, other])
        # Mutate only the stored JPEG SOF header's width and height.
        sof = jpeg.index(b"\xff\xc0")
        for h, w in ((8, 4097), (4097, 8), (0, 16)):
            page.write_bytes(jpeg[:sof+5] + struct.pack(">HH", h, w) + jpeg[sof+9:])
            with self.assertRaisesRegex(PreviewError, "pixel limit"):
                read_selection([*self.paths[:2], page])

    @unittest.skipUnless(os.environ.get("STUDIO_TEST_BROWSER"), "optional browser unavailable")
    def test_workbench_launches_local_browser_controller(self):
        import tkinter as tk
        import webbrowser
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest("Tk display unavailable: " + str(exc))
        root.withdraw()
        def destroy_root():
            try:
                root.destroy()
            except tk.TclError:
                pass
        self.addCleanup(destroy_root)
        from moonanchor.gui import ModCreatorWindow
        from moonanchor.workbench import WorkbenchProject
        project = WorkbenchProject()
        window = ModCreatorWindow(root, project=project, standalone=True)
        self.addCleanup(lambda: window.close(confirm=False))
        before = project.to_dict()
        calls = []

        class LocalBrowser(webbrowser.BaseBrowser):
            def open(self, url, new=0, autoraise=True):
                calls.append(url)
                env = dict(os.environ, CHROME_PATH=os.environ["STUDIO_TEST_BROWSER"], STUDIO_TEST_URL=url)
                script = Path(__file__).with_name("workbench_preview_browser.mjs")
                subprocess.run(["node", str(script)], env=env, check=True, timeout=150)
                return True

        browser = LocalBrowser()
        with mock.patch.object(webbrowser, "_tryorder", ["studio-test"]), \
             mock.patch.dict(webbrowser._browsers, {"studio-test": (lambda: browser, None)}), \
             mock.patch("moonanchor.gui.filedialog.askopenfilenames", return_value=tuple(map(str, self.paths))), \
             mock.patch("moonanchor.gui.messagebox.askyesno", return_value=True):
            window.open_studio_preview()
        self.assertEqual(len(calls), 1)
        self.assertTrue(window._studio_preview.closed)
        self.assertEqual(project.to_dict(), before)

    @unittest.skipUnless(os.environ.get("STUDIO_TEST_BROWSER"), "optional browser unavailable")
    def test_jpeg_orientation_in_browser(self):
        page = self.paths[2].with_name("page.jpg")
        page.write_bytes(oriented_jpeg())
        atlas = self.paths[1].read_text(encoding="utf-8")
        self.paths[1].write_text(
            atlas.replace("page.png", "page.jpg").replace("size: 16,16", "size: 16,8"),
            encoding="utf-8",
        )
        selected = read_selection([*self.paths[:2], page])
        session = PreviewSession(selected)
        self.addCleanup(session.close)
        # The decode view must not change the original file snapshot served.
        with urlopen(session.url.rsplit("app/", 1)[0] + "input/page/0") as response:
            self.assertEqual(response.read(), oriented_jpeg())
        env = dict(os.environ, CHROME_PATH=os.environ["STUDIO_TEST_BROWSER"], STUDIO_TEST_URL=session.url)
        script = Path(__file__).with_name("workbench_preview_browser.mjs")
        subprocess.run(["node", str(script)], env=env, check=True, timeout=150)
        self.assertTrue(session.closed)
        self.assertEqual(page.read_bytes(), oriented_jpeg())

        # Simulate a bad manifest dimension; the post-decode exact-size guard
        # must remain active even for orientation-tagged JPEGs.
        malformed = PreviewSession((*selected[:2], replace(selected[-1], dimensions=(8, 16))))
        self.addCleanup(malformed.close)
        env.update(STUDIO_TEST_URL=malformed.url, STUDIO_TEST_DIMENSION_MISMATCH="1")
        subprocess.run(["node", str(script)], env=env, check=True, timeout=150)
        self.assertTrue(malformed.closed)

        # Keep the atlas and selected-image manifest aligned at 8x16 so browser
        # decoding runs. The actual synthetic JPEG SOF remains 16x8; that must
        # be rejected by the post-decode exact-size guard, not the header check.
        decoded_atlas = replace(
            selected[1], data=selected[1].data.replace(b"size: 16,8", b"size: 8,16")
        )
        decoded_selection = (
            selected[0], decoded_atlas, replace(selected[-1], dimensions=(8, 16))
        )
        self.assertEqual(image_dimensions(oriented_jpeg(), ".jpg"), (16, 8))
        self.assertEqual(decoded_selection[-1].dimensions, (8, 16))
        decoded_mismatch = PreviewSession(decoded_selection)
        self.addCleanup(decoded_mismatch.close)
        env.pop("STUDIO_TEST_DIMENSION_MISMATCH", None)
        env.update(
            STUDIO_TEST_URL=decoded_mismatch.url,
            STUDIO_TEST_DECODED_DIMENSION_MISMATCH="1",
        )
        subprocess.run(["node", str(script)], env=env, check=True, timeout=150)
        self.assertTrue(decoded_mismatch.closed)

    def test_workbench_button_and_optional_browser(self):
        try:
            import tkinter as tk
            root = tk.Tk()
        except Exception as exc:
            self.skipTest("Tk display unavailable: " + str(exc))
        root.withdraw()
        def destroy_root():
            try:
                root.destroy()
            except tk.TclError:
                pass
        self.addCleanup(destroy_root)
        from moonanchor.gui import ModCreatorWindow
        from moonanchor.workbench import WorkbenchProject
        project = WorkbenchProject()
        window = ModCreatorWindow(root, project=project, standalone=True)
        self.addCleanup(lambda: window.close(confirm=False))
        before = project.to_dict()
        def widgets(parent):
            for child in parent.winfo_children():
                yield child
                yield from widgets(child)
        button = next(w for w in widgets(root)
                      if w.winfo_class() == "TButton" and w.cget("text") == "Studio preview")
        with mock.patch("moonanchor.gui.filedialog.askopenfilenames", return_value=tuple(map(str, self.paths))), \
             mock.patch("moonanchor.gui.messagebox.askyesno", return_value=False), \
             mock.patch("moonanchor.gui.webbrowser.open", return_value=True) as browser:
            button.invoke()
            browser.assert_not_called()
            with mock.patch("moonanchor.gui.messagebox.askyesno", return_value=True):
                button.invoke()
            browser.assert_called_once()
            url = browser.call_args.args[0]
            self.assertIsNotNone(window._studio_preview)
            self.assertEqual(project.to_dict(), before)
            if os.environ.get("STUDIO_TEST_BROWSER"):
                env = dict(os.environ, CHROME_PATH=os.environ["STUDIO_TEST_BROWSER"], STUDIO_TEST_URL=url)
                script = Path(__file__).with_name("workbench_preview_browser.mjs")
                subprocess.run(["node", str(script)], env=env, check=True, timeout=150)
                self.assertTrue(window._studio_preview.closed)
                wrong = self.paths[2].with_name("other.png")
                wrong.write_bytes(self.paths[2].read_bytes())
                with mock.patch("moonanchor.gui.filedialog.askopenfilenames",
                                return_value=tuple(map(str, [*self.paths[:2], wrong]))), \
                     mock.patch("moonanchor.gui.messagebox.askyesno", return_value=True):
                    button.invoke()
                env.update(STUDIO_TEST_URL=browser.call_args.args[0], STUDIO_TEST_MISSING="1")
                subprocess.run(["node", str(script)], env=env, check=True, timeout=150)
                self.assertTrue(window._studio_preview.closed)
                self.assertEqual(project.to_dict(), before)
            with mock.patch("moonanchor.gui.messagebox.askyesno", return_value=True):
                button.invoke()
            self.assertFalse(window._studio_preview.closed)
        preview = window._studio_preview
        window.close(confirm=False)
        if preview:
            self.assertTrue(preview.closed)


if __name__ == "__main__":
    unittest.main()
