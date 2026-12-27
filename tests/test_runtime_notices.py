"""Validate version-specific notices against the bundled runtime."""
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "runtime_notice_build", ROOT / "tools" / "build_windows_exe.py"
)
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


class RuntimeNoticeTests(unittest.TestCase):
    def test_notices_are_staged_only_for_matching_dlls(self):
        with tempfile.TemporaryDirectory() as temp:
            built = Path(temp)
            internal = built / "_internal"
            internal.mkdir()
            dll = internal / "libffi-8.dll"
            dll.write_bytes(b"synthetic runtime")
            expected = hashlib.sha256(dll.read_bytes()).hexdigest()
            with mock.patch.object(tool, "_RUNTIME_NOTICE_DLLS", {dll.name: expected}):
                tool._stage_runtime_notices(built)
                for relative in tool._RUNTIME_NOTICE_FILES:
                    self.assertEqual(
                        (built / "licenses" / relative).read_bytes(),
                        (ROOT / "licenses" / relative).read_bytes(),
                    )

    def test_unknown_or_missing_runtime_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            built = Path(temp)
            with mock.patch.object(tool, "_RUNTIME_NOTICE_DLLS", {"libffi-8.dll": "0" * 64}):
                with self.assertRaisesRegex(tool.WindowsExeError, "unrecognized"):
                    tool._stage_runtime_notices(built)
                internal = built / "_internal"
                internal.mkdir()
                (internal / "libffi-8.dll").write_bytes(b"unknown")
                with self.assertRaisesRegex(tool.WindowsExeError, "unrecognized"):
                    tool._stage_runtime_notices(built)
            self.assertFalse((built / "licenses").exists())


if __name__ == "__main__":
    unittest.main()
