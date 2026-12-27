"""Test the Windows prerequisite collection policy without Windows."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "windows_runtime_policy_test", ROOT / "tools" / "windows_runtime_policy.py"
)
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)


class WindowsRuntimePolicyTests(unittest.TestCase):
    def test_only_known_prerequisites_are_external(self):
        for name in (
            "_internal/API-MS-WIN-CRT-RUNTIME-L1-1-0.DLL",
            r"_internal\VCRUNTIME140_1.dll",
            "ucrtbase.dll",
        ):
            self.assertTrue(policy.is_prerequisite(name), name)
        for name in ("libffi-8.dll", "libssl-3-x64.dll", "python312.dll",
                     "vcruntime140_debug.dll", "example.pyd"):
            self.assertFalse(policy.is_prerequisite(name), name)

    def test_partition_preserves_other_entries(self):
        entries = [
            ("python312.dll", "source", "BINARY"),
            ("VCRUNTIME140.dll", "source", "BINARY"),
            ("libffi-8.dll", "source", "BINARY"),
        ]
        kept, external = policy.without_prerequisites(entries)
        self.assertEqual(kept, [entries[0], entries[2]])
        self.assertEqual(external, [entries[1]])


if __name__ == "__main__":
    unittest.main()
