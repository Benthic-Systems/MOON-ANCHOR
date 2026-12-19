from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import hashlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import (
    InstallError,
    Installer,
    InstallPayload,
    InstallPayloadFile,
)
from moonanchor import cli as cli_module
from moonanchor.adapters.record import (
    PakInfo,
    PatchPak,
    PatchPakError,
    RECORD_PAK_INSTALL_DIR,
    RECORD_PAK_MOUNT_POINT,
    RECORD_PAK_VERSION,
    RECORD_PATCH_PAK_SUFFIX,
    RepakCli,
    RepakError,
    patch_pak_install_path,
    patch_pak_install_payload,
    verify_patch_pak,
)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class PinnedRepakCli(RepakCli):
    def __init__(
        self,
        *,
        info=None,
        listing=None,
        info_error=None,
        hash_error=None,
    ):
        super().__init__("fake-repak")
        self.info = info
        self.listing = listing
        self.info_error = info_error
        self.hash_error = hash_error
        self.info_calls = []
        self.hash_calls = []

    def pak_info(self, pak_path):
        self.info_calls.append(Path(pak_path))
        if self.info_error is not None:
            raise self.info_error
        if self.info is not None:
            return self.info
        return PakInfo(RECORD_PAK_MOUNT_POINT, RECORD_PAK_VERSION, None)

    def hash_list(self, pak_path):
        self.hash_calls.append(Path(pak_path))
        if self.hash_error is not None:
            raise self.hash_error
        return self.listing


class PatchPakInstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "game"
        self.paks = self.root / "Record/Content/Paks"
        self.paks.mkdir(parents=True)
        self.base_pak = self.paks / "Record-WindowsNoEditor.pak"
        self.base_pak.write_bytes(b"base game pak")
        self.state = self.base / "state"
        self.pak_path = self.base / "dist" / "my-mod.pak"
        self.pak_path.parent.mkdir(parents=True)
        self.pak_bytes = b"verified patch pak bytes"
        self.pak_path.write_bytes(self.pak_bytes)
        self.listing = {
            "Record/Content/Test/DT_Test.uasset": sha256(b"uasset"),
            "Record/Content/Test/DT_Test.uexp": sha256(b"uexp"),
        }
        self.info = PakInfo(RECORD_PAK_MOUNT_POINT, RECORD_PAK_VERSION, 2)

    def make_repak(self, **overrides):
        values = {"info": self.info, "listing": dict(self.listing)}
        values.update(overrides)
        return PinnedRepakCli(**values)

    def verify(self, mod_id="my-mod", repak=None):
        return verify_patch_pak(
            self.pak_path,
            repak or self.make_repak(),
            mod_id=mod_id,
        )

    def payload(self, mod_id="my-mod"):
        return patch_pak_install_payload(self.verify(mod_id))

    def snapshot_root(self):
        return {
            path.relative_to(self.root).as_posix(): path.read_bytes()
            for path in sorted(self.root.rglob("*"))
            if path.is_file()
        }

    def test_verify_patch_pak_checks_repak_metadata_and_entries(self):
        repak = self.make_repak()
        result = self.verify(repak=repak)
        self.assertIsInstance(result, PatchPak)
        self.assertEqual(result.path, self.pak_path)
        self.assertEqual(result.mod_id, "my-mod")
        self.assertEqual(result.sha256, sha256(self.pak_bytes))
        self.assertEqual(result.size, len(self.pak_bytes))
        self.assertEqual(result.pak_version, RECORD_PAK_VERSION)
        self.assertEqual(result.mount_point, RECORD_PAK_MOUNT_POINT)
        self.assertEqual(
            [(item.path, item.sha256, item.size) for item in result.files],
            [
                (path, self.listing[path], None)
                for path in sorted(self.listing)
            ],
        )
        self.assertEqual(repak.info_calls, [self.pak_path])
        self.assertEqual(repak.hash_calls, [self.pak_path])

    def test_verify_patch_pak_rejects_invalid_inputs_and_failures(self):
        wrong_mount = self.make_repak(
            info=PakInfo("../../../Other/", RECORD_PAK_VERSION, 2)
        )
        wrong_version = self.make_repak(
            info=PakInfo(RECORD_PAK_MOUNT_POINT, "V8B", 2)
        )
        wrong_count = self.make_repak(
            info=PakInfo(RECORD_PAK_MOUNT_POINT, RECORD_PAK_VERSION, 1)
        )
        non_pak = self.base / "notes.txt"
        non_pak.write_bytes(self.pak_bytes)
        directory_pak = self.base / "folder.pak"
        directory_pak.mkdir()
        cases = [
            ("invalid repak", lambda: verify_patch_pak(
                self.pak_path, object(), mod_id="my-mod"
            ), "repak backend"),
            ("invalid mod id", lambda: verify_patch_pak(
                self.pak_path, self.make_repak(), mod_id="../evil"
            ), "invalid staged build mod id"),
            ("missing pak", lambda: verify_patch_pak(
                self.base / "missing.pak", self.make_repak(), mod_id="my-mod"
            ), "missing or not a regular file"),
            ("non-pak suffix", lambda: verify_patch_pak(
                non_pak, self.make_repak(), mod_id="my-mod"
            ), ".pak extension"),
            ("directory pak", lambda: verify_patch_pak(
                directory_pak, self.make_repak(), mod_id="my-mod"
            ), "missing or not a regular file"),
            ("bad path type", lambda: verify_patch_pak(
                b"patch.pak", self.make_repak(), mod_id="my-mod"
            ), "non-empty path"),
            ("info error", lambda: verify_patch_pak(
                self.pak_path,
                self.make_repak(info_error=RepakError("info failed")),
                mod_id="my-mod",
            ), "cannot inspect"),
            ("invalid info", lambda: verify_patch_pak(
                self.pak_path,
                self.make_repak(info=object()),
                mod_id="my-mod",
            ), "invalid pak metadata"),
            ("wrong mount", lambda: self.verify(repak=wrong_mount), "mount point"),
            ("wrong version", lambda: self.verify(repak=wrong_version), "version"),
            ("wrong count", lambda: self.verify(repak=wrong_count), "file count"),
            ("hash error", lambda: self.verify(
                repak=self.make_repak(hash_error=RepakError("hash failed"))
            ), "cannot verify"),
            ("empty pak", lambda: self.verify(
                repak=self.make_repak(listing={})
            ), "no entries"),
            ("wrong root", lambda: self.verify(
                repak=self.make_repak(listing={
                    "Engine/Content/Test.uasset": sha256(b"a")
                })
            ), "must start with 'Record/'"),
            ("pak folder entry", lambda: self.verify(
                repak=self.make_repak(listing={
                    "Record/Content/Paks/evil.pak": sha256(b"a")
                })
            ), "must not be under Record/Content/Paks"),
            ("bad entry path", lambda: self.verify(
                repak=self.make_repak(listing={"Record/../evil": sha256(b"a")})
            ), "invalid entry path"),
            ("bad digest", lambda: self.verify(
                repak=self.make_repak(listing={
                    "Record/Content/Test/A.uasset": "not-a-digest"
                })
            ), "invalid digest"),
            ("case collision", lambda: self.verify(
                repak=self.make_repak(listing={
                    "Record/Content/Test/A.uasset": sha256(b"a"),
                    "Record/Content/Test/a.uasset": sha256(b"b"),
                })
            ), "duplicate or case-colliding"),
        ]
        for label, action, needle in cases:
            with self.subTest(case=label):
                with self.assertRaises(PatchPakError) as ctx:
                    action()
                self.assertIn(needle, str(ctx.exception))

    def test_patch_pak_install_payload_rejects_changed_or_bad_pak(self):
        patch_pak = self.verify()
        self.pak_path.write_bytes(b"tampered after verification")
        with self.assertRaises(PatchPakError) as ctx:
            patch_pak_install_payload(patch_pak)
        self.assertIn("changed after verification", str(ctx.exception))

        self.pak_path.write_bytes(self.pak_bytes)
        payload = patch_pak_install_payload(patch_pak)
        self.assertEqual(payload.mod_id, "my-mod")
        self.assertFalse(payload.allow_replace)
        self.assertEqual(len(payload.files), 1)
        item = payload.files[0]
        self.assertEqual(item.path, f"{RECORD_PAK_INSTALL_DIR}/my-mod_P.pak")
        self.assertEqual(item.data, self.pak_bytes)
        self.assertEqual(item.sha256, sha256(self.pak_bytes))
        self.assertEqual(item.size, len(self.pak_bytes))

        for label, bad in (
            ("not a patch pak", object()),
            ("wrong version", replace(patch_pak, pak_version="V8B")),
            (
                "wrong mount",
                replace(patch_pak, mount_point="../../../Other/"),
            ),
            ("bad digest", replace(patch_pak, sha256="bad")),
        ):
            with self.subTest(case=label):
                with self.assertRaises(PatchPakError):
                    patch_pak_install_payload(bad)

    def test_patch_pak_install_path_uses_patch_suffix_and_rejects_unsafe_ids(self):
        self.assertEqual(
            patch_pak_install_path("my-mod"),
            f"Record/Content/Paks/my-mod{RECORD_PATCH_PAK_SUFFIX}",
        )
        self.assertEqual(RECORD_PATCH_PAK_SUFFIX, "_P.pak")
        self.assertEqual(RECORD_PAK_INSTALL_DIR, "Record/Content/Paks")
        for bad in ("../evil", "My-Mod", "with/slash", ""):
            with self.subTest(mod_id=bad):
                with self.assertRaises(PatchPakError):
                    patch_pak_install_path(bad)

    def test_installer_places_verifies_and_uninstalls_patch_pak(self):
        before = self.snapshot_root()
        payload = self.payload()
        installer = Installer(self.root, self.state)
        plan = installer.plan_install(payload)
        self.assertEqual(plan.mod_id, "my-mod")
        self.assertEqual(
            [(item.path, item.action, item.current_sha256) for item in plan.files],
            [
                (
                    "Record/Content/Paks/my-mod_P.pak",
                    "create",
                    None,
                )
            ],
        )
        self.assertEqual(self.snapshot_root(), before)
        self.assertFalse(self.state.exists())

        record = installer.apply_install(payload)
        destination = self.paks / "my-mod_P.pak"
        self.assertEqual(record.mod_id, "my-mod")
        self.assertEqual(len(record.files), 1)
        item = record.files[0]
        self.assertEqual(item.path, "Record/Content/Paks/my-mod_P.pak")
        self.assertEqual(item.sha256, sha256(self.pak_bytes))
        self.assertEqual(item.size, len(self.pak_bytes))
        self.assertFalse(item.existed_before)
        self.assertIsNone(item.original_sha256)
        self.assertEqual(destination.read_bytes(), self.pak_bytes)
        self.assertEqual(self.base_pak.read_bytes(), b"base game pak")
        self.assertEqual(installer.verify_install("my-mod"), record)
        self.assertEqual(
            installer.verify_install("my-mod").files[0].sha256,
            sha256(self.pak_bytes),
        )
        with self.assertRaises(InstallError):
            installer.plan_install(payload)

        uninstall_plan = installer.plan_uninstall("my-mod")
        self.assertEqual(
            [(item.path, item.action) for item in uninstall_plan.files],
            [("Record/Content/Paks/my-mod_P.pak", "remove")],
        )
        installer.apply_uninstall("my-mod")
        self.assertEqual(self.snapshot_root(), before)
        self.assertFalse((self.state / "installs/my-mod.json").exists())
        with self.assertRaises(InstallError):
            installer.verify_install("my-mod")

    def test_installer_refuses_to_replace_existing_files_for_patch_pak(self):
        destination = self.paks / "my-mod_P.pak"
        destination.write_bytes(b"unmanaged existing pak")
        installer = Installer(self.root, self.state)
        with self.assertRaises(InstallError) as ctx:
            installer.plan_install(self.payload())
        self.assertIn("must not replace an existing file", str(ctx.exception))
        self.assertEqual(destination.read_bytes(), b"unmanaged existing pak")
        self.assertFalse(self.state.exists())

    def test_patch_pak_install_removes_directories_it_created(self):
        root = self.base / "fresh-game"
        root.mkdir()
        installer = Installer(root, self.base / "fresh-state")
        payload = self.payload()
        installer.apply_install(payload)
        destination = root / "Record/Content/Paks/my-mod_P.pak"
        self.assertEqual(destination.read_bytes(), self.pak_bytes)
        installer.apply_uninstall("my-mod")
        self.assertFalse((root / "Record").exists())

    def test_tampered_installed_patch_pak_blocks_verify_and_uninstall(self):
        installer = Installer(self.root, self.state)
        payload = self.payload()
        installer.apply_install(payload)
        destination = self.paks / "my-mod_P.pak"
        destination.write_bytes(b"user changed pak")
        with self.assertRaises(InstallError):
            installer.verify_install("my-mod")
        with self.assertRaises(InstallError) as ctx:
            installer.plan_uninstall("my-mod")
        self.assertIn("modified since install", str(ctx.exception))
        with self.assertRaises(InstallError):
            installer.apply_uninstall("my-mod")
        self.assertEqual(destination.read_bytes(), b"user changed pak")
        self.assertTrue((self.state / "installs/my-mod.json").exists())


class InstallPayloadCoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "game"
        self.root.mkdir()
        self.state = self.base / "state"
        self.installer = Installer(self.root, self.state)
        data = b"payload"
        self.file = InstallPayloadFile(
            path="Record/Content/New/data.bin",
            data=data,
            sha256=sha256(data),
            size=len(data),
        )
        self.payload = InstallPayload("payload-mod", (self.file,))

    def test_installer_accepts_generic_payload(self):
        plan = self.installer.plan_install(self.payload)
        self.assertEqual(plan.mod_id, "payload-mod")
        self.assertEqual(plan.files[0].action, "create")
        record = self.installer.apply_install(self.payload)
        self.assertEqual(record.files[0].path, "Record/Content/New/data.bin")
        self.assertTrue(
            (self.root / "Record/Content/New/data.bin").is_file()
        )
        self.installer.apply_uninstall("payload-mod")
        self.assertFalse((self.root / "Record").exists())

    def test_installer_rejects_invalid_payloads(self):
        bad_digest = replace(self.file, sha256="0" * 64)
        bad_size = replace(self.file, size=1)
        cases = [
            ("not an install source", object(), "StagedBuild or InstallPayload"),
            (
                "bad allow_replace",
                InstallPayload("payload-mod", (self.file,), allow_replace="yes"),
                "allow_replace",
            ),
            (
                "empty payload",
                InstallPayload("payload-mod", ()),
                "no files",
            ),
            (
                "bad file record",
                InstallPayload("payload-mod", (object(),)),
                "invalid file record",
            ),
            (
                "bad file digest",
                InstallPayload("payload-mod", (bad_digest,)),
                "integrity",
            ),
            (
                "bad file size",
                InstallPayload("payload-mod", (bad_size,)),
                "integrity",
            ),
            (
                "unsafe path",
                InstallPayload(
                    "payload-mod",
                    (replace(self.file, path="../escape"),),
                ),
                "unsafe",
            ),
        ]
        for label, source, needle in cases:
            with self.subTest(case=label):
                with self.assertRaises(InstallError) as ctx:
                    self.installer.plan_install(source)
                self.assertIn(needle, str(ctx.exception))
                self.assertFalse(self.root.joinpath("Record").exists())

    def test_payload_without_replace_rejects_existing_file(self):
        destination = self.root / "Record/Content/New/data.bin"
        destination.parent.mkdir(parents=True)
        destination.write_bytes(b"existing")
        payload = replace(self.payload, allow_replace=False)
        with self.assertRaises(InstallError) as ctx:
            self.installer.plan_install(payload)
        self.assertIn("must not replace", str(ctx.exception))
        self.assertEqual(destination.read_bytes(), b"existing")

    def test_payload_install_rolls_back_on_write_failure(self):
        before = {
            path.relative_to(self.root).as_posix(): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file()
        }
        from moonanchor import install as install_module

        real_write = install_module._atomic_write

        def failing_write(path, data):
            if Path(path).name == "data.bin":
                raise OSError("simulated payload write failure")
            return real_write(path, data)

        with mock.patch.object(install_module, "_atomic_write", side_effect=failing_write):
            with self.assertRaises(InstallError) as ctx:
                self.installer.apply_install(self.payload)
        self.assertIn("simulated payload write failure", str(ctx.exception))
        self.assertEqual(
            {
                path.relative_to(self.root).as_posix(): path.read_bytes()
                for path in self.root.rglob("*")
                if path.is_file()
            },
            before,
        )
        self.assertFalse((self.state / "installs/payload-mod.json").exists())


class CliInstallPakTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "game"
        self.paks = self.root / "Record/Content/Paks"
        self.paks.mkdir(parents=True)
        (self.paks / "Record-WindowsNoEditor.pak").write_bytes(b"base pak")
        self.state = self.base / "state"
        self.pak_path = self.base / "dist" / "my-mod.pak"
        self.pak_path.parent.mkdir(parents=True)
        self.pak_bytes = b"cli patch pak bytes"
        self.pak_path.write_bytes(self.pak_bytes)
        self.listing = {
            "Record/Content/Test/DT_Test.uasset": sha256(b"uasset"),
        }
        self.info = PakInfo(RECORD_PAK_MOUNT_POINT, RECORD_PAK_VERSION, 1)

    def run_cli(self, args, *, repak_info=None, repak_listing=None, env=None):
        info = repak_info or self.info
        listing = self.listing if repak_listing is None else repak_listing
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.object(RepakCli, "pak_info", return_value=info),
            mock.patch.object(RepakCli, "hash_list", return_value=dict(listing)),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = cli_module.main(args)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_cli_install_pak_is_dry_run_by_default_then_applies_and_removes(self):
        common = [
            "--game-root",
            str(self.root),
            "--state-dir",
            str(self.state),
            "--repak",
            "fake-repak.exe",
        ]
        before = {
            path.relative_to(self.root).as_posix(): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file()
        }
        code, stdout, stderr = self.run_cli(
            ["install-pak", str(self.pak_path), *common]
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Install plan: my-mod", stdout)
        self.assertIn("Record/Content/Paks/my-mod_P.pak", stdout)
        self.assertIn("Dry run", stdout)
        self.assertFalse(self.state.exists())
        self.assertFalse((self.paks / "my-mod_P.pak").exists())

        code, stdout, stderr = self.run_cli(
            ["install-pak", str(self.pak_path), *common, "--apply"]
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Installed my-mod", stdout)
        destination = self.paks / "my-mod_P.pak"
        self.assertEqual(destination.read_bytes(), self.pak_bytes)

        code, stdout, stderr = self.run_cli(
            [
                "verify-install",
                "my-mod",
                "--game-root",
                str(self.root),
                "--state-dir",
                str(self.state),
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Verified install my-mod", stdout)

        code, stdout, stderr = self.run_cli(
            [
                "uninstall",
                "my-mod",
                "--game-root",
                str(self.root),
                "--state-dir",
                str(self.state),
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Dry run", stdout)
        self.assertTrue(destination.exists())

        code, stdout, stderr = self.run_cli(
            [
                "uninstall",
                "my-mod",
                "--game-root",
                str(self.root),
                "--state-dir",
                str(self.state),
                "--apply",
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Uninstalled my-mod", stdout)
        self.assertEqual(
            {
                path.relative_to(self.root).as_posix(): path.read_bytes()
                for path in self.root.rglob("*")
                if path.is_file()
            },
            before,
        )

    def test_cli_install_pak_uses_env_repak_and_explicit_mod_id(self):
        self.pak_path = self.base / "dist" / "artifact.pak"
        self.pak_path.write_bytes(self.pak_bytes)
        env = {"MOONANCHOR_REPAK": "fake-repak.exe"}
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(RepakCli, "pak_info", return_value=self.info),
            mock.patch.object(
                RepakCli, "hash_list", return_value=dict(self.listing)
            ),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = cli_module.main(
                [
                    "install-pak",
                    str(self.pak_path),
                    "--mod-id",
                    "explicit-mod",
                    "--game-root",
                    str(self.root),
                    "--state-dir",
                    str(self.state),
                    "--apply",
                ]
            )
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertIn("Installed explicit-mod", stdout.getvalue())
        self.assertEqual(
            (self.paks / "explicit-mod_P.pak").read_bytes(), self.pak_bytes
        )

        code, stdout, stderr = self.run_cli(
            [
                "install-pak",
                str(self.pak_path),
                "--game-root",
                str(self.root),
                "--state-dir",
                str(self.state),
                "--repak",
                "fake-repak.exe",
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Install plan: artifact", stdout)

    def test_cli_install_pak_errors_are_escaped_and_safe(self):
        common = [
            "--game-root",
            str(self.root),
            "--state-dir",
            str(self.state),
        ]
        with mock.patch.dict(os.environ, {}):
            os.environ.pop("MOONANCHOR_REPAK", None)
            code, stdout, stderr = self.run_cli(
                ["install-pak", str(self.pak_path), *common]
            )
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("repak executable is required", stderr)
        self.assertFalse((self.paks / "my-mod_P.pak").exists())

        code, stdout, stderr = self.run_cli(
            ["install-pak", str(self.pak_path), *common, "--repak", "fake-repak.exe"],
            repak_info=PakInfo("../../../Other/", RECORD_PAK_VERSION, 1),
        )
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("mount point", stderr)
        self.assertFalse((self.paks / "my-mod_P.pak").exists())

        code, stdout, stderr = self.run_cli(
            ["install-pak", str(self.pak_path), *common, "--repak", "fake-repak.exe"],
            repak_listing={"Record/../evil": sha256(b"a")},
        )
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("invalid entry path", stderr)
        self.assertTrue(stderr.isascii())


if __name__ == "__main__":
    unittest.main()
