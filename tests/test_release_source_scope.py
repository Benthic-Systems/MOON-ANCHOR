"""Check the committed source archive scope without changing the checkout."""
import io
import os
from pathlib import Path
import shutil
import subprocess
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]


class ReleaseSourceScopeTests(unittest.TestCase):
    def test_git_archive_excludes_planner_reference_trees(self):
        if not (ROOT / ".git").exists() or not shutil.which("git"):
            self.skipTest("requires a Git checkout")
        # Other tests and CI may supply Git command-line configuration or
        # repository overrides. Archive this checkout with a clean Git context.
        keep = {"GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM"}
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_") or k.upper() in keep}
        data = subprocess.check_output(
            ["git", "-C", str(ROOT), "archive", "--format=zip", "HEAD"], env=env
        )
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
        for prefix in ("data/ap-planner/", "tools/ap-planner/"):
            self.assertFalse(any(name.startswith(prefix) for name in names), prefix)
        for required in (
            "LICENSE",
            "moonanchor/__init__.py",
            "tools/build_windows_exe.py",
            "tools/website/landing.html",
        ):
            self.assertIn(required, names)


if __name__ == "__main__":
    unittest.main()
