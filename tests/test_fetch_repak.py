import hashlib
import http.client
import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import warnings
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def load_tool(name, filename):
    path = ROOT / "tools" / filename
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_archive(members=None, *, include_extra=False, duplicate=False, symlink=False, directory=False):
    if members is None:
        members = {
            "repak.exe": b"fake-repak-exe",
            "LICENSE-APACHE": b"apache license",
            "LICENSE-MIT": b"mit license",
            "README.md": b"repak readme",
        }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            info = zipfile.ZipInfo(name)
            if symlink:
                info.external_attr = (0o120777 << 16)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                archive.writestr(info, content)
                if duplicate and name == "repak.exe":
                    archive.writestr(zipfile.ZipInfo(name), content)
        if include_extra:
            archive.writestr("extra.txt", b"extra")
        if directory:
            archive.writestr("subdir/", b"")
    return buffer.getvalue()


class FetchRepakTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tool = load_tool("moonanchor_fetch_repak", "fetch_repak.py")

    def test_pinned_repak_release_constants(self):
        self.assertEqual(self.tool.REPAK_VERSION, "0.2.3")
        self.assertIn("v0.2.3", self.tool.REPAK_URL)
        self.assertIn(self.tool.REPAK_ASSET, self.tool.REPAK_URL)
        self.assertRegex(self.tool.REPAK_SHA256, r"^[0-9a-f]{64}$")
        self.assertEqual(self.tool.REPAK_SIZE, 2_022_374)
        self.assertEqual(
            self.tool.REPAK_FILES,
            ("repak.exe", "LICENSE-APACHE", "LICENSE-MIT", "README.md"),
        )

    def test_extract_verifies_and_writes_expected_files_once(self):
        data = make_archive()
        digest = hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "repak"
            paths = self.tool.extract_repak_archive(
                data,
                output,
                expected_size=len(data),
                expected_sha256=digest,
            )
            self.assertEqual(
                [path.name for path in paths],
                list(self.tool.REPAK_FILES),
            )
            self.assertEqual((output / "repak.exe").read_bytes(), b"fake-repak-exe")
            self.assertEqual(
                (output / "LICENSE-APACHE").read_bytes(), b"apache license"
            )
            with self.assertRaisesRegex(
                self.tool.RepakFetchError, "refusing to overwrite"
            ):
                self.tool.extract_repak_archive(
                    data,
                    output,
                    expected_size=len(data),
                    expected_sha256=digest,
                )

    def test_rejects_wrong_size_or_hash(self):
        data = make_archive()
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "repak"
            for kwargs in (
                {"expected_size": len(data) + 1, "expected_sha256": hashlib.sha256(data).hexdigest()},
                {"expected_size": len(data), "expected_sha256": "0" * 64},
            ):
                with self.subTest(**kwargs):
                    with self.assertRaises(self.tool.RepakFetchError):
                        self.tool.extract_repak_archive(data, output, **kwargs)
            self.assertFalse(output.exists())

    def test_rejects_unsafe_or_incomplete_archives(self):
        cases = (
            ("missing", make_archive({"repak.exe": b"x"})),
            ("extra", make_archive(include_extra=True)),
            ("duplicate", make_archive(duplicate=True)),
            ("symlink", make_archive(symlink=True)),
            ("directory", make_archive(directory=True)),
            (
                "nested",
                make_archive(
                    {
                        "repak.exe": b"x",
                        "LICENSE-APACHE": b"a",
                        "LICENSE-MIT": b"m",
                        "README.md": b"r",
                        "../escape": b"bad",
                    }
                ),
            ),
            ("empty-exe", make_archive({"repak.exe": b"", "LICENSE-APACHE": b"a", "LICENSE-MIT": b"m", "README.md": b"r"})),
        )
        for label, data in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as temp:
                with self.assertRaises(self.tool.RepakFetchError):
                    self.tool.extract_repak_archive(
                        data,
                        Path(temp) / "repak",
                        expected_size=len(data),
                        expected_sha256=hashlib.sha256(data).hexdigest(),
                    )

    def test_partial_write_failure_removes_partial_file(self):
        data = make_archive()
        digest = hashlib.sha256(data).hexdigest()
        real_open = Path.open

        class FailingHandle:
            def __init__(self, handle):
                self.handle = handle

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.handle.close()
                return False

            def write(self, content):
                self.handle.write(content[:4])
                raise OSError("disk full")

        def fake_open(path_self, *args, **kwargs):
            handle = real_open(path_self, *args, **kwargs)
            if path_self.name == "repak.exe":
                return FailingHandle(handle)
            return handle

        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "repak"
            with mock.patch.object(self.tool.Path, "open", fake_open):
                with self.assertRaisesRegex(
                    self.tool.RepakFetchError, "cannot write repak"
                ):
                    self.tool.extract_repak_archive(
                        data,
                        output,
                        expected_size=len(data),
                        expected_sha256=digest,
                    )
            self.assertFalse((output / "repak.exe").exists())
            self.assertEqual(list(output.iterdir()), [])

    def test_fetch_repak_uses_https_and_bounded_read(self):
        data = make_archive()

        class Response:
            def __init__(self, url):
                self.url = url
                self.read_sizes = []

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def geturl(self):
                return self.url

            def read(self, size):
                self.read_sizes.append(size)
                return data[:size]

        response = Response(self.tool.REPAK_URL)
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch.object(self.tool.urllib.request, "urlopen", return_value=response) as urlopen:
                paths = self.tool.fetch_repak(
                    Path(temp) / "repak",
                    expected_size=len(data),
                    expected_sha256=hashlib.sha256(data).hexdigest(),
                )
            self.assertEqual(len(paths), 4)
            self.assertEqual(response.read_sizes, [len(data) + 1])
            self.assertEqual(urlopen.call_args.kwargs["timeout"], 60.0)

            insecure = Response("http://example.test/repak.zip")
            with mock.patch.object(self.tool.urllib.request, "urlopen", return_value=insecure):
                with self.assertRaisesRegex(self.tool.RepakFetchError, "HTTPS"):
                    self.tool.fetch_repak(Path(temp) / "insecure")

            with mock.patch.object(
                self.tool.urllib.request, "urlopen"
            ) as urlopen:
                with self.assertRaisesRegex(
                    self.tool.RepakFetchError, "HTTPS"
                ):
                    self.tool.fetch_repak(
                        Path(temp) / "http-initial",
                        url="http://example.test/repak.zip",
                        expected_size=len(data),
                        expected_sha256=hashlib.sha256(data).hexdigest(),
                    )
            urlopen.assert_not_called()

            with mock.patch.object(
                self.tool.urllib.request,
                "urlopen",
                side_effect=http.client.IncompleteRead(b"partial"),
            ):
                with self.assertRaisesRegex(
                    self.tool.RepakFetchError, "cannot download repak"
                ):
                    self.tool.fetch_repak(
                        Path(temp) / "truncated",
                        expected_size=len(data),
                        expected_sha256=hashlib.sha256(data).hexdigest(),
                    )


if __name__ == "__main__":
    unittest.main()
