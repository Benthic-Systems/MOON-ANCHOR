import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import moonanchor.install as install_module
from moonanchor import InstallPayload, InstallPayloadFile, Installer, InstallError


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def payload(mod_id: str, files: dict[str, bytes], *, allow_replace=False):
    return InstallPayload(
        mod_id,
        tuple(
            InstallPayloadFile(
                path=path,
                data=data,
                sha256=sha256(data),
                size=len(data),
            )
            for path, data in files.items()
        ),
        allow_replace=allow_replace,
    )


class InstallerUpdateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "game"
        self.root.mkdir()
        (self.root / "Record" / "Data").mkdir(parents=True)
        (self.root / "Record" / "Content" / "Paks").mkdir(parents=True)
        self.stock_config = self.root / "Record" / "Data" / "config.bin"
        self.stock_config.write_bytes(b"original config")
        self.state = self.base / "state"
        self.installer = Installer(self.root, self.state)
        self.v1 = payload(
            "demo-mod",
            {
                "Record/Data/config.bin": b"mod v1 config",
                "Record/Content/Paks/demo-mod_P.pak": b"pak v1",
            },
            allow_replace=True,
        )
        self.v2 = payload(
            "demo-mod",
            {
                "Record/Data/config.bin": b"mod v2 config",
                "Record/Content/Paks/demo-mod_P.pak": b"pak v2",
                "Record/Content/Paks/extra.bin": b"extra file",
            },
            allow_replace=True,
        )
        self.v3 = payload(
            "demo-mod",
            {
                "Record/Content/Paks/demo-mod_P.pak": b"pak v3",
            },
            allow_replace=True,
        )

    def read(self, relative):
        return (self.root / relative).read_bytes()

    def test_plan_update_is_read_only_and_shows_exact_changes(self):
        self.installer.apply_install(self.v1)
        before = {
            str(path.relative_to(self.root)): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file()
        }
        plan = self.installer.plan_update("demo-mod", self.v2)
        self.assertEqual(plan.mod_id, "demo-mod")
        actions = {item.path: item.action for item in plan.files}
        self.assertEqual(
            actions,
            {
                "Record/Content/Paks/demo-mod_P.pak": "replace",
                "Record/Content/Paks/extra.bin": "create",
                "Record/Data/config.bin": "replace",
            },
        )
        config = next(
            item for item in plan.files if item.path == "Record/Data/config.bin"
        )
        self.assertEqual(config.current_sha256, sha256(b"mod v1 config"))
        self.assertEqual(config.new_sha256, sha256(b"mod v2 config"))
        self.assertEqual(config.size, len(b"mod v2 config"))
        after = {
            str(path.relative_to(self.root)): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file()
        }
        self.assertEqual(before, after)
        self.assertEqual(
            self.installer.verify_install("demo-mod").mod_id, "demo-mod"
        )

    def test_update_preserves_original_backup_and_uninstall_restores(self):
        self.installer.apply_install(self.v1)
        self.installer.apply_update("demo-mod", self.v2)
        self.assertEqual(self.read("Record/Data/config.bin"), b"mod v2 config")
        self.assertEqual(
            self.read("Record/Content/Paks/demo-mod_P.pak"), b"pak v2"
        )
        self.assertEqual(
            self.read("Record/Content/Paks/extra.bin"), b"extra file"
        )
        record = self.installer.verify_install("demo-mod")
        config = next(
            item for item in record.files if item.path == "Record/Data/config.bin"
        )
        self.assertTrue(config.existed_before)
        self.assertEqual(config.original_sha256, sha256(b"original config"))
        self.assertEqual(
            config.original_size, len(b"original config")
        )
        self.installer.apply_uninstall("demo-mod")
        self.assertEqual(self.read("Record/Data/config.bin"), b"original config")
        self.assertFalse(
            (self.root / "Record/Content/Paks/demo-mod_P.pak").exists()
        )
        self.assertFalse(
            (self.root / "Record/Content/Paks/extra.bin").exists()
        )

    def test_update_can_restore_removed_stock_file_and_delete_removed_new_file(self):
        self.installer.apply_install(self.v1)
        self.installer.apply_update("demo-mod", self.v2)
        plan = self.installer.plan_update("demo-mod", self.v3)
        actions = {item.path: item.action for item in plan.files}
        self.assertEqual(
            actions,
            {
                "Record/Content/Paks/demo-mod_P.pak": "replace",
                "Record/Content/Paks/extra.bin": "remove",
                "Record/Data/config.bin": "restore",
            },
        )
        restore = next(
            item for item in plan.files if item.action == "restore"
        )
        self.assertEqual(restore.new_sha256, sha256(b"original config"))
        self.installer.apply_update("demo-mod", self.v3)
        self.assertEqual(self.read("Record/Data/config.bin"), b"original config")
        self.assertFalse(
            (self.root / "Record/Content/Paks/extra.bin").exists()
        )
        self.assertEqual(
            self.read("Record/Content/Paks/demo-mod_P.pak"), b"pak v3"
        )
        record = self.installer.verify_install("demo-mod")
        self.assertEqual(
            [item.path for item in record.files],
            ["Record/Content/Paks/demo-mod_P.pak"],
        )
        self.installer.apply_uninstall("demo-mod")
        self.assertEqual(self.read("Record/Data/config.bin"), b"original config")
        self.assertFalse(
            (self.root / "Record/Content/Paks/demo-mod_P.pak").exists()
        )
        self.assertFalse((self.state / "installs/demo-mod.json").exists())

    def test_update_rejects_modified_installed_file_wrong_mod_and_noop(self):
        self.installer.apply_install(self.v1)
        with self.assertRaisesRegex(InstallError, "already up to date"):
            self.installer.plan_update("demo-mod", self.v1)
        other = payload("other-mod", {"Record/Content/Paks/x.bin": b"x"})
        with self.assertRaisesRegex(InstallError, "update bundle is for mod"):
            self.installer.plan_update("demo-mod", other)
        (self.root / "Record/Content/Paks/demo-mod_P.pak").write_bytes(
            b"tampered"
        )
        with self.assertRaises(InstallError):
            self.installer.plan_update("demo-mod", self.v2)

    def test_update_conflict_with_other_mod_is_rejected(self):
        self.installer.apply_install(self.v1)
        other = payload(
            "other-mod", {"Record/Content/Paks/other_P.pak": b"other"}
        )
        self.installer.apply_install(other)
        conflict = payload(
            "demo-mod",
            {
                "Record/Content/Paks/demo-mod_P.pak": b"pak v2",
                "Record/Content/Paks/other_P.pak": b"steal",
            },
        )
        with self.assertRaisesRegex(InstallError, "already managed"):
            self.installer.plan_update("demo-mod", conflict)
        self.assertEqual(
            self.read("Record/Content/Paks/other_P.pak"), b"other"
        )

    def test_update_failure_rolls_back_files_and_record(self):
        self.installer.apply_install(self.v1)
        real_write = install_module._atomic_write
        calls = {"count": 0}

        def flaky_write(path, data):
            calls["count"] += 1
            if calls["count"] == 2:
                raise OSError("simulated disk failure")
            return real_write(path, data)

        with mock.patch.object(install_module, "_atomic_write", flaky_write):
            with self.assertRaisesRegex(InstallError, "update failed"):
                self.installer.apply_update("demo-mod", self.v2)
        self.assertEqual(self.read("Record/Data/config.bin"), b"mod v1 config")
        self.assertEqual(
            self.read("Record/Content/Paks/demo-mod_P.pak"), b"pak v1"
        )
        self.assertFalse(
            (self.root / "Record/Content/Paks/extra.bin").exists()
        )
        record = self.installer.verify_install("demo-mod")
        self.assertEqual(len(record.files), 2)


if __name__ == "__main__":
    unittest.main()
