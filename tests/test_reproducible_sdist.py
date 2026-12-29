import io
from pathlib import Path
import tarfile
import tempfile
import unittest

from tools.reproducible_sdist import normalize_sdist


class ReproducibleSdistTests(unittest.TestCase):
    def test_normalization_is_repeatable_and_preserves_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / f"{i}.tar.gz" for i in range(2)]
            for i, path in enumerate(paths):
                with tarfile.open(path, "w:gz") as archive:
                    names = ["pkg/a", "pkg/b"] if i == 0 else ["pkg/b", "pkg/a"]
                    for name in names:
                        data = name.encode()
                        info = tarfile.TarInfo(name)
                        info.size = len(data)
                        info.mtime = 100 + i
                        info.uid = 100 + i
                        archive.addfile(info, io.BytesIO(data))
                normalize_sdist(path, 1700000000)
                normalize_sdist(path, 1700000000, check=True)
            self.assertEqual(paths[0].read_bytes(), paths[1].read_bytes())
            with tarfile.open(paths[0]) as archive:
                self.assertEqual(archive.extractfile("pkg/a").read(), b"pkg/a")

    def test_rejects_links_without_changing_input(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.tar.gz"
            with tarfile.open(path, "w:gz") as archive:
                info = tarfile.TarInfo("pkg/link")
                info.type = tarfile.SYMTYPE
                info.linkname = "../outside"
                archive.addfile(info)
            original = path.read_bytes()
            with self.assertRaises(ValueError):
                normalize_sdist(path, 1700000000)
            self.assertEqual(path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
