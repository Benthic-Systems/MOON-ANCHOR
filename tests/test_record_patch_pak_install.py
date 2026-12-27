from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import (
    InstallError,
    InstallPlannedFile,
    Installer,
    InstallPayload,
    InstallPayloadFile,
    StagedBuild,
    StagedFile,
)
from moonanchor import cli as cli_module
import moonanchor
import moonanchor.adapters.record as record_adapter
from moonanchor.adapters.record import (
    PakInfo,
    PatchPak,
    PatchPakError,
    PatchPakFile,
    RECORD_PAK_INSTALL_DIR,
    RECORD_PAK_MOUNT_POINT,
    RECORD_PAK_VERSION,
    RECORD_PATCH_PAK_SUFFIX,
    RepakCli,
    RepakError,
    build_patch_pak,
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
        self.assertEqual(len(repak.info_calls), 1)
        self.assertEqual(len(repak.hash_calls), 1)
        self.assertNotEqual(repak.info_calls[0], self.pak_path)
        self.assertNotEqual(repak.hash_calls[0], self.pak_path)

    def test_verify_patch_pak_uses_snapshot_when_source_changes_during_verification(self):
        source = self.pak_path
        original_bytes = self.pak_bytes
        raced_bytes = b"raced pak bytes"
        listing_a = dict(self.listing)
        listing_b = {"Record/Content/Test/Raced.uasset": sha256(b"raced")}

        class MutatingRepak(PinnedRepakCli):
            def pak_info(self, pak_path):
                seen = Path(pak_path).read_bytes()
                self.observed.append(seen)
                source.write_bytes(raced_bytes)
                return PakInfo(
                    RECORD_PAK_MOUNT_POINT,
                    RECORD_PAK_VERSION,
                    len(listing_a) if seen == original_bytes else len(listing_b),
                )

            def hash_list(self, pak_path):
                seen = Path(pak_path).read_bytes()
                self.observed.append(seen)
                source.write_bytes(original_bytes)
                return dict(listing_a if seen == original_bytes else listing_b)

        repak = MutatingRepak()
        repak.observed = []
        patch_pak = self.verify(repak=repak)
        self.assertEqual(repak.observed, [original_bytes, original_bytes])
        self.assertEqual(
            [(item.path, item.sha256) for item in patch_pak.files],
            list(sorted(listing_a.items())),
        )
        payload = patch_pak_install_payload(patch_pak)
        self.assertEqual(payload.files[0].data, original_bytes)

        repak2 = MutatingRepak()
        repak2.observed = []
        patch_pak2 = self.verify(repak=repak2)
        # Leave the raced bytes in place: installation must refuse them.
        source.write_bytes(raced_bytes)
        with self.assertRaises(PatchPakError) as ctx:
            patch_pak_install_payload(patch_pak2)
        self.assertIn("changed after verification", str(ctx.exception))

        class LeaveChangedRepak(MutatingRepak):
            def hash_list(self, pak_path):
                seen = Path(pak_path).read_bytes()
                self.observed.append(seen)
                return dict(listing_a if seen == original_bytes else listing_b)

        source.write_bytes(original_bytes)
        repak3 = LeaveChangedRepak()
        repak3.observed = []
        with self.assertRaises(PatchPakError) as ctx:
            self.verify(repak=repak3)
        self.assertIn("changed during verification", str(ctx.exception))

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
            ), "invalid patch pak mod id"),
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
            ("paks directory entry", lambda: self.verify(
                repak=self.make_repak(listing={
                    "Record/Content/Paks": sha256(b"a")
                })
            ), "must not be under Record/Content/Paks"),
            ("paks ancestor entry", lambda: self.verify(
                repak=self.make_repak(listing={
                    "Record/Content": sha256(b"a")
                })
            ), "must not be under Record/Content/Paks"),
            ("record root entry", lambda: self.verify(
                repak=self.make_repak(listing={"Record": sha256(b"a")})
            ), "must start with 'Record/'"),
            ("entry prefix collision", lambda: self.verify(
                repak=self.make_repak(listing={
                    "Record/A": sha256(b"a"),
                    "Record/A/B": sha256(b"b"),
                })
            ), "collides"),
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

        with self.assertRaises(PatchPakError) as ctx:
            patch_pak_install_payload(object())
        self.assertIn("must be a PatchPak", str(ctx.exception))
        for label, changes, needle in (
            ("wrong version", {"pak_version": "V8B"}, "unsupported patch pak version"),
            (
                "wrong mount",
                {"mount_point": "../../../Other/"},
                "unsupported patch pak mount point",
            ),
            ("bad digest", {"sha256": "bad"}, "invalid digest or size"),
            ("bad size", {"size": -1}, "invalid digest or size"),
        ):
            with self.subTest(case=label):
                bad = replace(patch_pak, **changes)
                object.__setattr__(
                    bad, "_verification", patch_pak._verification
                )
                with self.assertRaises(PatchPakError) as ctx:
                    patch_pak_install_payload(bad)
                self.assertIn(needle, str(ctx.exception))

    def test_patch_pak_install_payload_rejects_bad_verified_metadata(self):
        wrong_version = verify_patch_pak(
            self.pak_path,
            self.make_repak(
                info=PakInfo(RECORD_PAK_MOUNT_POINT, "V8B", 2)
            ),
            mod_id="my-mod",
            version="V8B",
        )
        with self.assertRaises(PatchPakError) as ctx:
            patch_pak_install_payload(wrong_version)
        self.assertIn("unsupported patch pak version", str(ctx.exception))

        wrong_mount = verify_patch_pak(
            self.pak_path,
            self.make_repak(
                info=PakInfo("../../../Other/", RECORD_PAK_VERSION, 2)
            ),
            mod_id="my-mod",
            mount_point="../../../Other/",
        )
        with self.assertRaises(PatchPakError) as ctx:
            patch_pak_install_payload(wrong_mount)
        self.assertIn("unsupported patch pak mount point", str(ctx.exception))

        invalid_snapshot = self.verify()
        object.__setattr__(invalid_snapshot, "_verified_data", b"not the pak")
        with self.assertRaises(PatchPakError) as ctx:
            patch_pak_install_payload(invalid_snapshot)
        self.assertIn("verified snapshot is invalid", str(ctx.exception))

        missing_snapshot = self.verify()
        object.__setattr__(missing_snapshot, "_verified_data", None)
        with self.assertRaises(PatchPakError) as ctx:
            patch_pak_install_payload(missing_snapshot)
        self.assertIn("verified snapshot is missing", str(ctx.exception))

    def test_verify_and_payload_accept_symlinked_ancestor_path(self):
        real_dir = self.base / "real-dir"
        real_dir.mkdir()
        self.pak_path = real_dir / "ancestor-mod.pak"
        self.pak_path.write_bytes(self.pak_bytes)
        link_dir = self.base / "link-dir"
        try:
            link_dir.symlink_to(real_dir, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"Symbolic links unavailable: {exc}")
        linked_path = link_dir / "ancestor-mod.pak"
        patch_pak = verify_patch_pak(
            linked_path, self.make_repak(), mod_id="ancestor-mod"
        )
        self.assertEqual(patch_pak.sha256, sha256(self.pak_bytes))
        payload = patch_pak_install_payload(patch_pak)
        self.assertEqual(payload.files[0].data, self.pak_bytes)

        file_link = self.base / "linked-pak.pak"
        try:
            file_link.symlink_to(self.pak_path)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"Symbolic links unavailable: {exc}")
        with self.assertRaises(PatchPakError):
            verify_patch_pak(
                file_link, self.make_repak(), mod_id="ancestor-mod"
            )

    def test_patch_pak_install_payload_requires_verified_provenance(self):
        forged = PatchPak(
            path=self.pak_path,
            mod_id="my-mod",
            sha256=sha256(self.pak_bytes),
            size=len(self.pak_bytes),
            pak_version=RECORD_PAK_VERSION,
            mount_point=RECORD_PAK_MOUNT_POINT,
            files=(
                PatchPakFile(
                    path="Record/Content/Test/DT_Test.uasset",
                    sha256=sha256(b"uasset"),
                    size=5,
                ),
            ),
        )
        with self.assertRaises(PatchPakError) as ctx:
            patch_pak_install_payload(forged)
        self.assertIn("must be produced by", str(ctx.exception))
        verified = self.verify()
        self.assertEqual(
            patch_pak_install_payload(verified).files[0].data,
            self.pak_bytes,
        )

    def test_verify_patch_pak_rejects_snapshot_change_during_verification(self):
        class MutatingRepak(PinnedRepakCli):
            def hash_list(self, pak_path):
                Path(pak_path).write_bytes(b"mutated snapshot")
                return super().hash_list(pak_path)

        repak = MutatingRepak(
            info=self.info, listing=dict(self.listing)
        )
        with self.assertRaises(PatchPakError) as ctx:
            self.verify(repak=repak)
        self.assertIn("changed during verification", str(ctx.exception))

    def test_patch_pak_install_path_uses_patch_suffix_and_rejects_unsafe_ids(self):
        self.assertEqual(
            patch_pak_install_path("my-mod"),
            f"Record/Content/Paks/my-mod{RECORD_PATCH_PAK_SUFFIX}",
        )
        self.assertEqual(RECORD_PATCH_PAK_SUFFIX, "_P.pak")
        self.assertEqual(RECORD_PAK_INSTALL_DIR, "Record/Content/Paks")
        for bad in (
            "../evil",
            "My-Mod",
            "with/slash",
            "",
            "con",
            "prn",
            "aux",
            "nul",
            "com1",
            "com9",
            "lpt1",
            "lpt9",
        ):
            with self.subTest(mod_id=bad):
                with self.assertRaises(PatchPakError):
                    patch_pak_install_path(bad)

    def test_reserved_windows_mod_ids_are_rejected_by_verify_and_path(self):
        for mod_id in (
            "con",
            "prn",
            "aux",
            "nul",
            "com1",
            "com9",
            "lpt1",
            "lpt9",
        ):
            with self.subTest(mod_id=mod_id):
                with self.assertRaises(PatchPakError):
                    verify_patch_pak(
                        self.pak_path, self.make_repak(), mod_id=mod_id
                    )
                with self.assertRaises(PatchPakError):
                    patch_pak_install_path(mod_id)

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
        self.base = Path(temp.name).resolve()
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
                "mutable file data",
                InstallPayload(
                    "payload-mod",
                    (
                        replace(
                            self.file,
                            data=bytearray(self.file.data),
                            sha256=sha256(bytes(self.file.data)),
                        ),
                    ),
                ),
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

    def test_install_record_creation_never_overwrites_existing_record(self):
        record = self.installer.apply_install(self.payload)
        record_path = self.state / "installs/payload-mod.json"
        original = record_path.read_bytes()
        with self.assertRaises(InstallError) as ctx:
            self.installer._write_record(replace(record, created_dirs=()))
        self.assertIn("already installed", str(ctx.exception))
        self.assertEqual(record_path.read_bytes(), original)
        leftovers = [
            path.name
            for path in record_path.parent.iterdir()
            if path.name.startswith(".moonanchor-")
        ]
        self.assertEqual(leftovers, [])

    def test_plan_install_wraps_destination_stat_failure(self):
        from moonanchor import install as install_module

        destination = self.root / "Record/Content/New/data.bin"
        destination.parent.mkdir(parents=True)
        destination.write_bytes(b"original")
        real_sha = install_module._sha256_file

        def racing_sha(path):
            digest, size = real_sha(path)
            if path == destination:
                path.unlink()
            return digest, size

        with mock.patch.object(
            install_module, "_sha256_file", side_effect=racing_sha
        ):
            with self.assertRaises(InstallError) as ctx:
                self.installer.plan_install(self.payload)
        self.assertIn("cannot inspect existing destination", str(ctx.exception))

    def test_all_records_skips_record_removed_during_listing(self):
        self.installer.apply_install(self.payload)
        real_load = self.installer._load_record

        def racing_load(mod_id):
            self.installer._record_path(mod_id).unlink()
            return real_load(mod_id)

        with mock.patch.object(
            self.installer, "_load_record", side_effect=racing_load
        ):
            self.assertEqual(self.installer._all_records(), ())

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

        real_write = install_module._atomic_write_new

        def failing_write(path, data):
            if Path(path).name == "data.bin":
                raise OSError("simulated payload write failure")
            return real_write(path, data)

        with mock.patch.object(
            install_module, "_atomic_write_new", side_effect=failing_write
        ):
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

    def test_create_publish_primitive_rejects_existing_destination(self):
        from moonanchor import install as install_module

        destination = self.base / "existing.bin"
        destination.write_bytes(b"winner")
        with self.assertRaises(InstallError) as ctx:
            install_module._atomic_write_new(destination, b"loser")
        self.assertIn("destination appeared during install", str(ctx.exception))
        self.assertEqual(destination.read_bytes(), b"winner")
        leftovers = [
            path.name
            for path in destination.parent.iterdir()
            if path.name.startswith(".moonanchor-")
        ]
        self.assertEqual(leftovers, [])

    def test_concurrent_installs_with_same_mod_id_have_one_record(self):
        (self.root / "Record/Content").mkdir(parents=True)
        installer_a = Installer(self.root, self.state)
        installer_b = Installer(self.root, self.state)
        data_a = b"same-id-a"
        data_b = b"same-id-b"
        payload_a = InstallPayload(
            "shared-mod",
            (
                InstallPayloadFile(
                    path="Record/Content/RaceA/a.bin",
                    data=data_a,
                    sha256=sha256(data_a),
                    size=len(data_a),
                ),
            ),
            allow_replace=False,
        )
        payload_b = InstallPayload(
            "shared-mod",
            (
                InstallPayloadFile(
                    path="Record/Content/RaceB/b.bin",
                    data=data_b,
                    sha256=sha256(data_b),
                    size=len(data_b),
                ),
            ),
            allow_replace=False,
        )
        before_files = {
            path.relative_to(self.root).as_posix(): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file()
        }
        before_dirs = sorted(
            path.relative_to(self.root).as_posix()
            for path in self.root.rglob("*")
            if path.is_dir()
        )
        barrier = threading.Barrier(2)
        outcomes = []

        def run(installer, payload):
            barrier.wait(timeout=10)
            try:
                outcomes.append(("ok", installer.apply_install(payload)))
            except BaseException as exc:
                outcomes.append(("error", exc))

        threads = [
            threading.Thread(target=run, args=(installer_a, payload_a)),
            threading.Thread(target=run, args=(installer_b, payload_b)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
            self.assertFalse(thread.is_alive())

        successes = [value for kind, value in outcomes if kind == "ok"]
        errors = [value for kind, value in outcomes if kind == "error"]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], InstallError)
        self.assertIn("already installed", str(errors[0]))
        winner = successes[0]
        self.assertEqual(winner.mod_id, "shared-mod")
        installed_paths = [
            item.path for item in winner.files
        ]
        self.assertEqual(len(installed_paths), 1)
        winner_path = installed_paths[0]
        loser_path = (
            "Record/Content/RaceB/b.bin"
            if winner_path == "Record/Content/RaceA/a.bin"
            else "Record/Content/RaceA/a.bin"
        )
        self.assertTrue((self.root / winner_path).is_file())
        self.assertFalse((self.root / loser_path).exists())
        self.assertTrue((self.state / "installs/shared-mod.json").exists())
        self.assertEqual(installer_a.verify_install("shared-mod").mod_id, "shared-mod")
        installer_a.apply_uninstall("shared-mod")
        self.assertEqual(
            {
                path.relative_to(self.root).as_posix(): path.read_bytes()
                for path in self.root.rglob("*")
                if path.is_file()
            },
            before_files,
        )
        self.assertEqual(
            sorted(
                path.relative_to(self.root).as_posix()
                for path in self.root.rglob("*")
                if path.is_dir()
            ),
            before_dirs,
        )

    def test_create_install_does_not_overwrite_concurrent_file(self):
        from moonanchor import install as install_module

        destination = self.root / "Record/Content/New/data.bin"
        destination.parent.mkdir(parents=True)
        real_mkdirs = install_module.Installer._mkdirs_below

        def racing_mkdirs(installer, parent, created, managed_dirs=frozenset()):
            real_mkdirs(installer, parent, created, managed_dirs)
            if installer is self.installer and not destination.exists():
                destination.write_bytes(b"concurrent winner")

        with mock.patch.object(
            install_module.Installer, "_mkdirs_below", racing_mkdirs
        ):
            with self.assertRaises(InstallError) as ctx:
                self.installer.apply_install(self.payload)
        self.assertIn("destination appeared during install", str(ctx.exception))
        self.assertEqual(destination.read_bytes(), b"concurrent winner")
        self.assertFalse((self.state / "installs/payload-mod.json").exists())

    def test_concurrent_create_installs_have_one_winner(self):
        destination = self.root / "Record/Content/New/data.bin"
        destination.parent.mkdir(parents=True)
        barrier = threading.Barrier(2)
        installer_a = Installer(self.root, self.state)
        installer_b = Installer(self.root, self.state)
        data_a = b"payload-a"
        data_b = b"payload-b"
        payload_a = InstallPayload(
            "mod-a",
            (
                InstallPayloadFile(
                    path="Record/Content/New/data.bin",
                    data=data_a,
                    sha256=sha256(data_a),
                    size=len(data_a),
                ),
            ),
            allow_replace=False,
        )
        payload_b = InstallPayload(
            "mod-b",
            (
                InstallPayloadFile(
                    path="Record/Content/New/data.bin",
                    data=data_b,
                    sha256=sha256(data_b),
                    size=len(data_b),
                ),
            ),
            allow_replace=False,
        )
        outcomes = []

        def run(installer, payload):
            barrier.wait(timeout=10)
            try:
                outcomes.append(("ok", installer.apply_install(payload)))
            except BaseException as exc:
                outcomes.append(("error", exc))

        threads = [
            threading.Thread(target=run, args=(installer_a, payload_a)),
            threading.Thread(target=run, args=(installer_b, payload_b)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
            self.assertFalse(thread.is_alive())
        successes = [value for kind, value in outcomes if kind == "ok"]
        errors = [value for kind, value in outcomes if kind == "error"]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], InstallError)
        installed = destination.read_bytes()
        self.assertIn(installed, (data_a, data_b))
        winner_id = successes[0].mod_id
        self.assertTrue((self.state / "installs" / f"{winner_id}.json").exists())
        other_id = "mod-b" if winner_id == "mod-a" else "mod-a"
        self.assertFalse((self.state / "installs" / f"{other_id}.json").exists())
        self.assertEqual(successes[0].files[0].sha256, sha256(installed))

    def test_concurrent_same_mod_id_replace_installs_do_not_clobber_winner(self):
        destination = self.root / "Record/Content/Replace/field.bin"
        destination.parent.mkdir(parents=True)
        destination.write_bytes(b"original")
        barrier = threading.Barrier(2)
        data_a = b"replacement-a"
        data_b = b"replacement-b"

        def make_payload(data):
            return InstallPayload(
                "replace-mod",
                (
                    InstallPayloadFile(
                        path="Record/Content/Replace/field.bin",
                        data=data,
                        sha256=sha256(data),
                        size=len(data),
                    ),
                ),
                allow_replace=True,
            )

        installer_a = Installer(self.root, self.state)
        installer_b = Installer(self.root, self.state)
        outcomes = []

        def run(installer, payload):
            barrier.wait(timeout=10)
            try:
                outcomes.append(("ok", installer.apply_install(payload)))
            except BaseException as exc:
                outcomes.append(("error", exc))

        threads = [
            threading.Thread(target=run, args=(installer_a, make_payload(data_a))),
            threading.Thread(target=run, args=(installer_b, make_payload(data_b))),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
            self.assertFalse(thread.is_alive())

        successes = [value for kind, value in outcomes if kind == "ok"]
        errors = [value for kind, value in outcomes if kind == "error"]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], InstallError)
        self.assertIn("already installed", str(errors[0]))
        winner = successes[0]
        installed = destination.read_bytes()
        self.assertIn(installed, (data_a, data_b))
        self.assertEqual(winner.files[0].sha256, sha256(installed))
        installer_a.verify_install("replace-mod")
        installer_a.apply_uninstall("replace-mod")
        self.assertEqual(destination.read_bytes(), b"original")

    def test_concurrent_installs_into_fresh_root_remove_shared_directories(self):
        for order in (("mod-a", "mod-b"), ("mod-b", "mod-a")):
            with self.subTest(uninstall_order=order):
                root = self.base / f"fresh-{order[0]}"
                root.mkdir()
                state = self.base / f"fresh-state-{order[0]}"
                barrier = threading.Barrier(2)
                outcomes = []

                def run(mod_id, filename):
                    data = mod_id.encode("utf-8")
                    payload = InstallPayload(
                        mod_id,
                        (
                            InstallPayloadFile(
                                path=f"Record/Content/Paks/{filename}",
                                data=data,
                                sha256=sha256(data),
                                size=len(data),
                            ),
                        ),
                        allow_replace=False,
                    )
                    barrier.wait(timeout=10)
                    try:
                        outcomes.append(
                            ("ok", Installer(root, state).apply_install(payload))
                        )
                    except BaseException as exc:
                        outcomes.append(("error", exc))

                threads = [
                    threading.Thread(
                        target=run, args=("mod-a", "mod-a_P.pak")
                    ),
                    threading.Thread(
                        target=run, args=("mod-b", "mod-b_P.pak")
                    ),
                ]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=15)
                    self.assertFalse(thread.is_alive())
                self.assertEqual(
                    [kind for kind, _ in outcomes], ["ok", "ok"]
                )
                installer = Installer(root, state)
                for mod_id in order:
                    installer.verify_install(mod_id)
                    installer.apply_uninstall(mod_id)
                self.assertEqual(
                    [path for path in root.rglob("*")],
                    [],
                )

    def test_build_patch_pak_output_can_be_installed(self):
        data = b"asset-bytes"
        target = "Record/Content/Test/DT_Test.uasset"
        staged = StagedBuild(
            root=self.base / "build-stage",
            mod_id="built-mod",
            format_version="1.1.0",
            files=(
                StagedFile(
                    path=target,
                    target=target,
                    data=data,
                    sha256=sha256(data),
                    size=len(data),
                    changed=True,
                ),
            ),
        )
        pak_bytes = b"built patch pak bytes"
        listing = {target: sha256(data)}

        class PackingRepakCli(PinnedRepakCli):
            def pack_directory(
                self,
                input_dir,
                output_pak,
                *,
                version="V11",
                mount_point="../../../",
            ):
                output = Path(output_pak)
                output.write_bytes(pak_bytes)
                return output

        repak = PackingRepakCli(
            info=PakInfo(
                RECORD_PAK_MOUNT_POINT,
                RECORD_PAK_VERSION,
                len(listing),
            ),
            listing=listing,
        )
        built = build_patch_pak(staged, self.base / "dist" / "built-mod.pak", repak)
        payload = patch_pak_install_payload(built)
        installer = Installer(self.root, self.state)
        installer.apply_install(payload)
        destination = self.root / "Record/Content/Paks/built-mod_P.pak"
        self.assertEqual(destination.read_bytes(), pak_bytes)
        installer.verify_install("built-mod")
        installer.apply_uninstall("built-mod")
        self.assertFalse(destination.exists())

    def test_state_lock_rejects_existing_link(self):
        state = self.base / "link-state"
        state.mkdir()
        lock_path = state / ".lock"
        lock_path.write_bytes(b"")
        original_is_symlink = Path.is_symlink

        def fake_symlink(path):
            return path == lock_path or original_is_symlink(path)

        installer = Installer(self.root, state)
        with mock.patch.object(Path, "is_symlink", fake_symlink):
            with self.assertRaises(InstallError) as ctx:
                installer.apply_install(self.payload)
        self.assertIn("link", str(ctx.exception))
        self.assertFalse((state / "installs/payload-mod.json").exists())
        self.assertFalse((self.root / "Record/Content/New/data.bin").exists())

    def test_cross_process_fresh_state_lock_serializes_conflicting_installs(self):
        root = self.base / "proc-game"
        target = root / "Record/Content/Shared/target.bin"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"original")
        state = self.base / "proc-state"
        start_file = self.base / "proc-go"
        script = (
            "import hashlib, pathlib, sys, time\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from moonanchor import InstallError, Installer, InstallPayload, InstallPayloadFile\n"
            "root = pathlib.Path(sys.argv[1])\n"
            "state = pathlib.Path(sys.argv[2])\n"
            "mod_id = sys.argv[3]\n"
            "start_file = pathlib.Path(sys.argv[4])\n"
            "data = mod_id.encode()\n"
            "payload = InstallPayload(\n"
            "    mod_id,\n"
            "    (InstallPayloadFile(\n"
            "        'Record/Content/Shared/target.bin',\n"
            "        data, hashlib.sha256(data).hexdigest(), len(data)\n"
            "    ),),\n"
            "    allow_replace=True,\n"
            ")\n"
            "print('ready', flush=True)\n"
            "while not start_file.exists():\n"
            "    time.sleep(0.01)\n"
            "try:\n"
            "    Installer(root, state).apply_install(payload)\n"
            "    print('installed', mod_id)\n"
            "except InstallError as exc:\n"
            "    print('rejected', str(exc))\n"
        )
        processes = [
            subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    script,
                    str(root),
                    str(state),
                    mod_id,
                    str(start_file),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for mod_id in ("proc-mod-a", "proc-mod-b")
        ]
        for process in processes:
            self.assertEqual(process.stdout.readline().strip(), "ready")
        start_file.write_bytes(b"go")
        outcomes = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=30)
            self.assertEqual(process.returncode, 0, stderr)
            self.assertNotIn("Traceback", stderr)
            outcomes.append(stdout.strip())
        installed = [
            outcome for outcome in outcomes if outcome.startswith("installed ")
        ]
        rejected = [
            outcome for outcome in outcomes if outcome.startswith("rejected ")
        ]
        self.assertEqual(len(installed), 1)
        self.assertEqual(len(rejected), 1)
        winner_id = installed[0].split(" ", 1)[1]
        records = sorted(
            path.name
            for path in (state / "installs").iterdir()
            if path.name.endswith(".json")
        )
        self.assertEqual(records, [f"{winner_id}.json"])
        self.assertEqual(target.read_bytes(), winner_id.encode())
        installer = Installer(root, state)
        installer.verify_install(winner_id)
        installer.apply_uninstall(winner_id)
        self.assertEqual(target.read_bytes(), b"original")
        self.assertEqual(
            sorted(path.name for path in (state / "installs").iterdir()),
            [],
        )

    def test_cross_process_state_lock_timeout_and_release(self):
        from moonanchor import install as install_module

        state = self.base / "timeout-state"
        script = (
            "import pathlib, sys, time\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from moonanchor import Installer\n"
            "root = pathlib.Path(sys.argv[1])\n"
            "state = pathlib.Path(sys.argv[2])\n"
            "with Installer(root, state)._state_lock():\n"
            "    print('locked', flush=True)\n"
            "    time.sleep(1.0)\n"
        )
        process = subprocess.Popen(
            [
                sys.executable,
                "-B",
                "-c",
                script,
                str(self.root),
                str(state),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            self.assertEqual(process.stdout.readline().strip(), "locked")
            destination = self.root / "Record/Content/New/data.bin"
            parent_installer = Installer(self.root, state)
            with mock.patch.object(install_module, "_STATE_LOCK_TIMEOUT", 0.2):
                with self.assertRaises(InstallError) as ctx:
                    parent_installer.apply_install(self.payload)
                with self.assertRaises(InstallError) as plan_ctx:
                    parent_installer.plan_install(self.payload)
            self.assertIn("timed out waiting for state lock", str(ctx.exception))
            self.assertIn(
                "timed out waiting for state lock", str(plan_ctx.exception)
            )
            self.assertFalse(destination.exists())
            stdout, stderr = process.communicate(timeout=15)
            self.assertEqual(process.returncode, 0, stderr)
            self.assertEqual(stdout, "")
        finally:
            if process.poll() is None:
                process.kill()
            try:
                process.communicate(timeout=15)
            except (OSError, subprocess.TimeoutExpired):
                pass
        parent_installer.apply_install(self.payload)
        self.assertEqual(destination.read_bytes(), b"payload")

    def test_verify_and_plan_uninstall_wait_for_state_lock(self):
        from moonanchor import install as install_module

        self.installer.apply_install(self.payload)
        script = (
            "import pathlib, sys, time\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from moonanchor import Installer\n"
            "root = pathlib.Path(sys.argv[1])\n"
            "state = pathlib.Path(sys.argv[2])\n"
            "with Installer(root, state)._state_lock():\n"
            "    print('locked', flush=True)\n"
            "    time.sleep(1.0)\n"
        )
        process = subprocess.Popen(
            [
                sys.executable,
                "-B",
                "-c",
                script,
                str(self.root),
                str(self.state),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            self.assertEqual(process.stdout.readline().strip(), "locked")
            with mock.patch.object(install_module, "_STATE_LOCK_TIMEOUT", 0.2):
                for label, action in (
                    (
                        "verify",
                        lambda: self.installer.verify_install("payload-mod"),
                    ),
                    (
                        "plan-uninstall",
                        lambda: self.installer.plan_uninstall("payload-mod"),
                    ),
                ):
                    with self.subTest(action=label):
                        with self.assertRaises(InstallError) as ctx:
                            action()
                        self.assertIn(
                            "timed out waiting for state lock",
                            str(ctx.exception),
                        )
            stdout, stderr = process.communicate(timeout=15)
            self.assertEqual(process.returncode, 0, stderr)
            self.assertEqual(stdout, "")
        finally:
            if process.poll() is None:
                process.kill()
            try:
                process.communicate(timeout=15)
            except (OSError, subprocess.TimeoutExpired):
                pass
        self.assertEqual(
            self.installer.verify_install("payload-mod").mod_id,
            "payload-mod",
        )

    def test_read_only_state_locks_allow_concurrent_readers(self):
        from moonanchor import install as install_module

        self.installer.apply_install(self.payload)
        script = (
            "import pathlib, sys, time\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from moonanchor import Installer\n"
            "root = pathlib.Path(sys.argv[1])\n"
            "state = pathlib.Path(sys.argv[2])\n"
            "with Installer(root, state)._state_lock(read_only=True):\n"
            "    print('locked', flush=True)\n"
            "    time.sleep(1.0)\n"
        )
        process = subprocess.Popen(
            [
                sys.executable,
                "-B",
                "-c",
                script,
                str(self.root),
                str(self.state),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            self.assertEqual(process.stdout.readline().strip(), "locked")
            other_data = b"other"
            other = InstallPayload(
                "other-mod",
                (
                    InstallPayloadFile(
                        path="Record/Content/Other/other.bin",
                        data=other_data,
                        sha256=sha256(other_data),
                        size=len(other_data),
                    ),
                ),
                allow_replace=False,
            )
            with mock.patch.object(install_module, "_STATE_LOCK_TIMEOUT", 0.2):
                self.assertEqual(
                    self.installer.verify_install("payload-mod").mod_id,
                    "payload-mod",
                )
                self.assertEqual(
                    self.installer.plan_uninstall("payload-mod").mod_id,
                    "payload-mod",
                )
                self.assertEqual(
                    self.installer.plan_install(other).mod_id, "other-mod"
                )
                with self.assertRaises(InstallError) as ctx:
                    self.installer.apply_install(other)
            self.assertIn("timed out waiting for state lock", str(ctx.exception))
            self.assertFalse(
                (self.root / "Record/Content/Other/other.bin").exists()
            )
            stdout, stderr = process.communicate(timeout=15)
            self.assertEqual(process.returncode, 0, stderr)
            self.assertEqual(stdout, "")
        finally:
            if process.poll() is None:
                process.kill()
            try:
                process.communicate(timeout=15)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def test_read_operation_propagates_keyboard_interrupt_when_lock_appears(self):
        calls = []

        def interrupting_plan(staged):
            calls.append(1)
            self.state.mkdir(exist_ok=True)
            (self.state / ".lock").write_bytes(b"")
            raise KeyboardInterrupt()

        with mock.patch.object(
            self.installer,
            "_plan_install_unlocked",
            side_effect=interrupting_plan,
        ):
            with self.assertRaises(KeyboardInterrupt):
                self.installer.plan_install(self.payload)
        self.assertEqual(len(calls), 1)

    def test_read_operations_reject_linked_state_directory_without_lock(self):
        self.installer.apply_install(self.payload)
        (self.state / ".lock").unlink()
        original_is_symlink = Path.is_symlink

        def fake_symlink(path):
            return path == self.installer.state_root or original_is_symlink(path)

        with mock.patch.object(Path, "is_symlink", fake_symlink):
            for label, action in (
                (
                    "verify",
                    lambda: self.installer.verify_install("payload-mod"),
                ),
                (
                    "plan-uninstall",
                    lambda: self.installer.plan_uninstall("payload-mod"),
                ),
                (
                    "plan-install",
                    lambda: self.installer.plan_install(self.payload),
                ),
            ):
                with self.subTest(action=label):
                    with self.assertRaises(InstallError) as ctx:
                        action()
                    self.assertIn("link", str(ctx.exception))

    def test_apply_uninstall_rechecks_files_after_locked_plan(self):
        self.installer.apply_install(self.payload)
        destination = self.root / "Record/Content/New/data.bin"
        real_plan = self.installer._plan_uninstall_unlocked
        calls = []

        def racing_plan(mod_id):
            result = real_plan(mod_id)
            calls.append(1)
            if len(calls) == 2:
                destination.write_bytes(b"user changed file")
            return result

        with mock.patch.object(
            self.installer, "_plan_uninstall_unlocked", side_effect=racing_plan
        ):
            with self.assertRaises(InstallError) as ctx:
                self.installer.apply_uninstall("payload-mod")
        self.assertIn("modified since install", str(ctx.exception))
        self.assertEqual(destination.read_bytes(), b"user changed file")
        self.assertTrue(
            (self.state / "installs/payload-mod.json").exists()
        )
        self.assertEqual(len(calls), 2)

    def test_apply_uninstall_rechecks_replaced_files_before_restore(self):
        from moonanchor import install as install_module

        target = self.root / "Record/Content/New/restore.bin"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"original")
        new_data = b"installed"
        payload = InstallPayload(
            "restore-mod",
            (
                InstallPayloadFile(
                    path="Record/Content/New/restore.bin",
                    data=new_data,
                    sha256=sha256(new_data),
                    size=len(new_data),
                ),
            ),
        )
        installer = Installer(self.root, self.state)
        installer.apply_install(payload)
        real_load_blob = installer._load_blob
        load_calls = []

        def racing_load_blob(digest, size):
            data = real_load_blob(digest, size)
            load_calls.append(1)
            # plan_uninstall verifies blob twice before the mutation loop.
            if len(load_calls) == 3:
                target.write_bytes(b"user modified")
            return data

        with mock.patch.object(
            installer, "_load_blob", side_effect=racing_load_blob
        ):
            with self.assertRaises(InstallError) as ctx:
                installer.apply_uninstall("restore-mod")
        self.assertIn("modified since install", str(ctx.exception))
        self.assertEqual(target.read_bytes(), b"user modified")
        self.assertTrue((self.state / "installs/restore-mod.json").exists())

    def test_apply_install_rejects_oversized_install_record(self):
        from moonanchor import install as install_module

        with mock.patch.object(install_module, "_MAX_RECORD_BYTES", 16):
            with self.assertRaises(InstallError) as plan_ctx:
                self.installer.plan_install(self.payload)
            with self.assertRaises(InstallError) as ctx:
                self.installer.apply_install(self.payload)
        self.assertIn("too large", str(plan_ctx.exception))
        self.assertIn("too large", str(ctx.exception))
        self.assertFalse((self.root / "Record/Content/New/data.bin").exists())
        self.assertFalse(
            (self.state / "installs/payload-mod.json").exists()
        )
        blobs_dir = self.state / "blobs"
        if blobs_dir.exists():
            self.assertEqual(
                [path for path in blobs_dir.rglob("*") if path.is_file()], []
            )

    def test_plan_record_prediction_matches_steady_state_apply(self):
        captured = []
        real_encode = self.installer._encode_record

        def capture(record):
            captured.append(record)
            return real_encode(record)

        with mock.patch.object(
            self.installer, "_encode_record", side_effect=capture
        ):
            self.installer.plan_install(self.payload)
            record = self.installer.apply_install(self.payload)
        self.assertEqual(len(captured), 4)
        for captured_record in captured:
            self.assertEqual(captured_record, record)

    @unittest.skipIf(os.name == "nt", "POSIX hard-link fallback")
    def test_atomic_write_new_falls_back_when_links_unsupported(self):
        from moonanchor import install as install_module

        target = self.base / "fallback.bin"
        link_errors = list(
            dict.fromkeys(
                (
                    errno.EPERM,
                    errno.EOPNOTSUPP,
                    getattr(errno, "ENOTSUP", errno.EOPNOTSUPP),
                    errno.ENOSYS,
                )
            )
        )
        for error_number in link_errors:
            with self.subTest(errno=error_number):
                target.unlink(missing_ok=True)
                with mock.patch.object(
                    install_module.os,
                    "link",
                    side_effect=OSError(error_number, "links unsupported"),
                ):
                    install_module._atomic_write_new(target, b"fallback")
                self.assertEqual(target.read_bytes(), b"fallback")
                target.write_bytes(b"existing")
                with mock.patch.object(
                    install_module.os,
                    "link",
                    side_effect=OSError(error_number, "links unsupported"),
                ):
                    with self.assertRaises(InstallError):
                        install_module._atomic_write_new(target, b"new")
                self.assertEqual(target.read_bytes(), b"existing")
                self.assertEqual(
                    [
                        item
                        for item in self.base.iterdir()
                        if item.name.startswith(".moonanchor-")
                    ],
                    [],
                )
        target.unlink(missing_ok=True)
        calls = []
        real_fsync = install_module.os.fsync

        def fsync_then_fail(fd):
            calls.append(1)
            if len(calls) == 2:
                raise OSError(errno.ENOSPC, "disk full")
            return real_fsync(fd)

        with mock.patch.object(
            install_module.os,
            "link",
            side_effect=OSError(errno.EPERM, "links unsupported"),
        ), mock.patch.object(
            install_module.os, "fsync", side_effect=fsync_then_fail
        ):
            with self.assertRaises(InstallError) as ctx:
                install_module._atomic_write_new(target, b"partial")
        self.assertIn("cannot create destination", str(ctx.exception))
        self.assertFalse(target.exists())
        self.assertEqual(
            [
                item
                for item in self.base.iterdir()
                if item.name.startswith(".moonanchor-")
            ],
            [],
        )

    def test_write_exclusive_new_cleans_up_partial_file_on_failure(self):
        from moonanchor import install as install_module

        target = self.base / "partial.bin"
        with mock.patch.object(
            install_module.os, "fsync", side_effect=OSError("disk full")
        ):
            with self.assertRaises(OSError):
                install_module._write_exclusive_new(target, b"partial")
        self.assertFalse(target.exists())

    def test_concurrent_directory_removal_rolls_back_oversized_record(self):
        from moonanchor import install as install_module

        existing = self.root / "Record/Existing/data.bin"
        existing.parent.mkdir(parents=True)
        existing.write_bytes(b"original")
        other_dir = self.root / "Record/Other"
        other_dir.mkdir(parents=True)
        new_data = b"replacement"
        extra_data = b"newfile"
        payload = InstallPayload(
            "race-record-mod",
            (
                InstallPayloadFile(
                    path="Record/Existing/data.bin",
                    data=new_data,
                    sha256=sha256(new_data),
                    size=len(new_data),
                ),
                InstallPayloadFile(
                    path="Record/Other/new.bin",
                    data=extra_data,
                    sha256=sha256(extra_data),
                    size=len(extra_data),
                ),
            ),
        )
        predicted = []
        real_encode = self.installer._encode_record

        def capture(record):
            predicted.append(record)
            return real_encode(record)

        with mock.patch.object(
            self.installer, "_encode_record", side_effect=capture
        ):
            self.installer.plan_install(payload)
        self.assertEqual(len(predicted), 1)
        self.assertEqual(predicted[0].created_dirs, ())
        with mock.patch.object(install_module, "_MAX_RECORD_BYTES", 10**9):
            predicted_length = len(real_encode(predicted[0]))
        real_plan = self.installer._plan_install_unlocked
        plan_calls = []

        def racing_plan(staged):
            result = real_plan(staged)
            plan_calls.append(1)
            if len(plan_calls) == 2:
                other_dir.rmdir()
            return result

        with mock.patch.object(
            install_module, "_MAX_RECORD_BYTES", predicted_length
        ), mock.patch.object(
            self.installer, "_plan_install_unlocked", side_effect=racing_plan
        ):
            with self.assertRaises(InstallError) as ctx:
                self.installer.apply_install(payload)
        self.assertEqual(len(plan_calls), 2)
        self.assertIn("too large", str(ctx.exception))
        self.assertEqual(existing.read_bytes(), b"original")
        self.assertFalse((other_dir / "new.bin").exists())
        self.assertFalse(other_dir.exists())
        self.assertFalse(
            (self.state / "installs/race-record-mod.json").exists()
        )
        blobs_dir = self.state / "blobs"
        if blobs_dir.exists():
            self.assertEqual(
                [path for path in blobs_dir.rglob("*") if path.is_file()], []
            )

    def test_state_reads_are_bounded_and_regular_file_only(self):
        from moonanchor import install as install_module

        target = self.root / "Record/Content/New/data.bin"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"original")
        new_data = b"replacement"
        payload = InstallPayload(
            "bounded-mod",
            (
                InstallPayloadFile(
                    path="Record/Content/New/data.bin",
                    data=new_data,
                    sha256=sha256(new_data),
                    size=len(new_data),
                ),
            ),
            allow_replace=True,
        )
        record = self.installer.apply_install(payload)
        blob = self.state / "blobs" / record.files[0].original_sha256
        self.assertTrue(blob.is_file())
        blob.write_bytes(b"x" * (len(b"original") + 1))
        with self.assertRaises(InstallError) as ctx:
            self.installer.verify_install("bounded-mod")
        self.assertIn("failed integrity check", str(ctx.exception))

        record_path = self.state / "installs" / "bounded-mod.json"
        self.assertEqual(
            self.installer._load_record("bounded-mod").mod_id, "bounded-mod"
        )
        record_path.write_bytes(b"x" * 1000)
        with mock.patch.object(install_module, "_MAX_RECORD_BYTES", 100):
            with self.assertRaises(InstallError) as ctx:
                self.installer._load_record("bounded-mod")
        self.assertIn("too large", str(ctx.exception))
        directory = self.base / "not-a-file"
        directory.mkdir()
        with self.assertRaises(InstallError) as ctx:
            install_module._read_regular_file(
                directory,
                missing_message="missing regular file",
                read_label="test file",
            )
        self.assertIn("missing regular file", str(ctx.exception))

    def test_rejected_apply_install_does_not_create_state(self):
        existing = self.root / "Record/Content/New/data.bin"
        existing.parent.mkdir(parents=True)
        existing.write_bytes(b"original")
        data = b"replacement"
        payload = InstallPayload(
            "no-replace-mod",
            (
                InstallPayloadFile(
                    path="Record/Content/New/data.bin",
                    data=data,
                    sha256=sha256(data),
                    size=len(data),
                ),
            ),
            allow_replace=False,
        )
        with self.assertRaises(InstallError) as ctx:
            self.installer.apply_install(payload)
        self.assertIn("must not replace", str(ctx.exception))
        self.assertFalse(self.state.exists())
        self.assertEqual(existing.read_bytes(), b"original")

    def test_install_source_rejects_cross_type_file_records(self):
        data = b"payload"
        staged_file = StagedFile(
            path="Record/Content/New/data.bin",
            target="Record/Content/New/data.bin",
            data=data,
            sha256=sha256(data),
            size=len(data),
        )
        payload = InstallPayload(
            "cross-type-mod", (staged_file,), allow_replace=False
        )
        staged = StagedBuild(
            root=self.base / "cross-stage",
            mod_id="cross-type-mod",
            format_version="1.1.0",
            files=(
                InstallPayloadFile(
                    path="Record/Content/New/data.bin",
                    data=data,
                    sha256=sha256(data),
                    size=len(data),
                ),
            ),
        )
        for source in (payload, staged):
            with self.subTest(source=type(source).__name__):
                with self.assertRaises(InstallError) as ctx:
                    self.installer.plan_install(source)
                self.assertIn("invalid file record", str(ctx.exception))
                with self.assertRaises(InstallError):
                    self.installer.apply_install(source)
        self.assertFalse(self.state.exists())

    def test_plan_install_rejects_too_many_files(self):
        from moonanchor import install as install_module

        data_a = b"a"
        data_b = b"b"
        payload = InstallPayload(
            "many-files-mod",
            (
                InstallPayloadFile(
                    path="Record/Content/New/a.bin",
                    data=data_a,
                    sha256=sha256(data_a),
                    size=len(data_a),
                ),
                InstallPayloadFile(
                    path="Record/Content/New/b.bin",
                    data=data_b,
                    sha256=sha256(data_b),
                    size=len(data_b),
                ),
            ),
        )
        with mock.patch.object(install_module, "_MAX_RECORD_FILES", 1):
            with self.assertRaises(InstallError) as ctx:
                self.installer.plan_install(payload)
            with self.assertRaises(InstallError):
                self.installer.apply_install(payload)
        self.assertIn("too many files", str(ctx.exception))
        self.assertFalse((self.root / "Record/Content/New/a.bin").exists())
        self.assertFalse((self.root / "Record/Content/New/b.bin").exists())

    @unittest.skipUnless(os.name == "nt", "Windows short-name semantics")
    def test_short_alias_cannot_bypass_owned_destination(self):
        import ctypes

        target = self.root / "Record/Content/Paks/verylongmodname_P.pak"
        target.parent.mkdir(parents=True)
        data = b"owned"
        self.installer.apply_install(
            InstallPayload(
                "owner-mod",
                (
                    InstallPayloadFile(
                        path="Record/Content/Paks/verylongmodname_P.pak",
                        data=data,
                        sha256=sha256(data),
                        size=len(data),
                    ),
                ),
                allow_replace=False,
            )
        )
        buffer = ctypes.create_unicode_buffer(1024)
        length = ctypes.windll.kernel32.GetShortPathNameW(
            str(target), buffer, len(buffer)
        )
        if not length:
            self.skipTest("GetShortPathNameW unavailable")
        short_name = Path(buffer.value).name
        if short_name.casefold() == target.name.casefold():
            self.skipTest("8.3 short names unavailable")
        alias_data = b"alias"
        alias_payload = InstallPayload(
            "alias-mod",
            (
                InstallPayloadFile(
                    path=f"Record/Content/Paks/{short_name}",
                    data=alias_data,
                    sha256=sha256(alias_data),
                    size=len(alias_data),
                ),
            ),
            allow_replace=True,
        )
        with self.assertRaises(InstallError) as ctx:
            self.installer.plan_install(alias_payload)
        self.assertIn("already managed", str(ctx.exception))

    @unittest.skipUnless(os.name == "nt", "Windows extended-length path semantics")
    def test_extended_root_spelling_matches_normal_root(self):
        root = self.root.resolve()
        extended_root = Path("\\\\?\\" + str(root))
        extended_state = Path(
            "\\\\?\\" + str(self.state.resolve(strict=False))
        )
        extended_installer = Installer(extended_root, extended_state)
        extended_installer.apply_install(self.payload)
        self.assertEqual(
            self.installer.verify_install("payload-mod").mod_id,
            "payload-mod",
        )
        self.assertEqual(
            self.installer.apply_uninstall("payload-mod").mod_id,
            "payload-mod",
        )

    @unittest.skipIf(os.name == "nt", "Reserved filenames cannot exist on Windows")
    def test_legacy_reserved_mod_id_record_can_be_verified_and_uninstalled(self):
        target_relative = "Record/Content/Legacy/file.bin"
        target = self.root.joinpath(*target_relative.split("/"))
        target.parent.mkdir(parents=True)
        installed = b"installed"
        original = b"original"
        target.write_bytes(installed)
        state = self.base / "legacy-state"
        blobs = state / "blobs"
        blobs.mkdir(parents=True)
        (blobs / sha256(original)).write_bytes(original)
        installs = state / "installs"
        installs.mkdir()
        record = {
            "version": 1,
            "root": str(self.root.resolve()),
            "mod_id": "aux",
            "files": [
                {
                    "path": target_relative,
                    "sha256": sha256(installed),
                    "size": len(installed),
                    "existed_before": True,
                    "original_sha256": sha256(original),
                    "original_size": len(original),
                }
            ],
            "created_dirs": [],
        }
        (installs / "aux.json").write_text(
            json.dumps(record), encoding="utf-8"
        )
        installer = Installer(self.root, state)
        self.assertEqual(installer._all_records()[0].mod_id, "aux")
        self.assertEqual(installer.verify_install("aux").mod_id, "aux")
        self.assertEqual(
            installer.plan_install(self.payload).mod_id, "payload-mod"
        )
        new_reserved = InstallPayload(
            "aux",
            (
                InstallPayloadFile(
                    path="Record/Content/New/other.bin",
                    data=b"other",
                    sha256=sha256(b"other"),
                    size=5,
                ),
            ),
        )
        with self.assertRaises(InstallError):
            installer.plan_install(new_reserved)
        plan = installer.plan_uninstall("aux")
        self.assertEqual(plan.files[0].action, "restore")
        installer.apply_uninstall("aux")
        self.assertEqual(target.read_bytes(), original)
        self.assertFalse((installs / "aux.json").exists())

    def test_casefold_colliding_directories_are_rejected_at_plan(self):
        first_dir = "straße" if os.name == "nt" else "A"
        second_dir = "strasse" if os.name == "nt" else "a"
        data_a = b"a"
        data_b = b"b"
        payload = InstallPayload(
            "case-dirs-mod",
            (
                InstallPayloadFile(
                    path=f"Record/{first_dir}/x.bin",
                    data=data_a,
                    sha256=sha256(data_a),
                    size=len(data_a),
                ),
                InstallPayloadFile(
                    path=f"Record/{second_dir}/y.bin",
                    data=data_b,
                    sha256=sha256(data_b),
                    size=len(data_b),
                ),
            ),
            allow_replace=False,
        )
        with self.assertRaises(InstallError) as ctx:
            self.installer.plan_install(payload)
        self.assertIn("collid", str(ctx.exception).lower())
        with self.assertRaises(InstallError):
            self.installer.apply_install(payload)
        self.assertEqual(list(self.root.rglob("*")), [])
        self.assertFalse(
            (self.state / "installs/case-dirs-mod.json").exists()
        )

    def test_plan_rejects_case_conflicting_directory_of_installed_mod(self):
        data_a = b"a"
        data_b = b"b"
        self.installer.apply_install(
            InstallPayload(
                "owner-dir-mod",
                (
                    InstallPayloadFile(
                        path="Record/A/a.bin",
                        data=data_a,
                        sha256=sha256(data_a),
                        size=len(data_a),
                    ),
                ),
                allow_replace=False,
            )
        )
        challenger = InstallPayload(
            "challenger-mod",
            (
                InstallPayloadFile(
                    path="Record/a/b.bin",
                    data=data_b,
                    sha256=sha256(data_b),
                    size=len(data_b),
                ),
            ),
            allow_replace=False,
        )
        with self.assertRaises(InstallError) as ctx:
            self.installer.plan_install(challenger)
        self.assertIn("conflict", str(ctx.exception).lower())

    def test_plan_rejects_case_conflicting_preexisting_directory(self):
        (self.root / "Record/A").mkdir(parents=True)
        data = b"data"
        payload = InstallPayload(
            "preexisting-dir-mod",
            (
                InstallPayloadFile(
                    path="Record/a/new.bin",
                    data=data,
                    sha256=sha256(data),
                    size=len(data),
                ),
            ),
            allow_replace=False,
        )
        with self.assertRaises(InstallError) as ctx:
            self.installer.plan_install(payload)
        self.assertIn("case-collid", str(ctx.exception).lower())

    def test_plan_rejects_case_colliding_existing_file(self):
        existing = self.root / "Record/base.bin"
        existing.parent.mkdir(parents=True)
        existing.write_bytes(b"original")
        data = b"replacement"
        payload = InstallPayload(
            "case-file-mod",
            (
                InstallPayloadFile(
                    path="Record/BASE.bin",
                    data=data,
                    sha256=sha256(data),
                    size=len(data),
                ),
            ),
            allow_replace=True,
        )
        with self.assertRaises(InstallError) as ctx:
            self.installer.plan_install(payload)
        self.assertIn("case-collid", str(ctx.exception).lower())
        with self.assertRaises(InstallError):
            self.installer.apply_install(payload)
        self.assertEqual(existing.read_bytes(), b"original")
        self.assertEqual(
            [entry.name for entry in existing.parent.iterdir()], ["base.bin"]
        )
        self.assertFalse((self.state / "installs/case-file-mod.json").exists())

    def test_symlink_loop_resolution_error_becomes_install_error(self):
        target = self.root / "Record/Content/New/data.bin"
        real_resolve = Path.resolve

        def looping_resolve(path, strict=False):
            if path == target:
                raise RuntimeError("Symlink loop")
            return real_resolve(path, strict=strict)

        with mock.patch.object(Path, "resolve", looping_resolve):
            with self.assertRaises(InstallError) as ctx:
                self.installer.plan_install(self.payload)
            self.assertIn("cannot resolve", str(ctx.exception))
            with self.assertRaises(InstallError):
                self.installer.apply_install(self.payload)
        self.assertFalse(target.exists())
        self.assertFalse((self.state / "installs/payload-mod.json").exists())

    def test_installer_resolution_error_becomes_install_error(self):
        real_resolve = Path.resolve

        def looping_resolve(path, strict=False):
            if path == self.state:
                raise RuntimeError("Symlink loop")
            return real_resolve(path, strict=strict)

        with mock.patch.object(Path, "resolve", looping_resolve):
            with self.assertRaises(InstallError) as ctx:
                Installer(self.root, self.state)
        self.assertIn("cannot resolve state directory", str(ctx.exception))

    def test_plan_rejects_directory_case_colliding_with_existing_file(self):
        existing = self.root / "Record/foo"
        existing.parent.mkdir(parents=True)
        existing.write_bytes(b"original")
        data = b"new"
        payload = InstallPayload(
            "file-dir-case-mod",
            (
                InstallPayloadFile(
                    path="Record/Foo/x.bin",
                    data=data,
                    sha256=sha256(data),
                    size=len(data),
                ),
            ),
            allow_replace=False,
        )
        with self.assertRaises(InstallError) as ctx:
            self.installer.plan_install(payload)
        self.assertIn("case-collid", str(ctx.exception).lower())
        self.assertEqual(existing.read_bytes(), b"original")

    def test_same_process_state_lock_waiter_honors_timeout(self):
        from moonanchor import install as install_module

        self.installer.apply_install(self.payload)
        held = threading.Event()
        release = threading.Event()

        def hold_lock():
            with self.installer._state_lock():
                held.set()
                release.wait(timeout=10)

        holder = threading.Thread(target=hold_lock)
        holder.start()
        try:
            self.assertTrue(held.wait(timeout=10))
            with mock.patch.object(install_module, "_STATE_LOCK_TIMEOUT", 0.2):
                with self.assertRaises(InstallError) as ctx:
                    self.installer.verify_install("payload-mod")
            self.assertIn("timed out waiting for state lock", str(ctx.exception))
        finally:
            release.set()
            holder.join(timeout=15)
            self.assertFalse(holder.is_alive())

    @unittest.skipUnless(os.name == "nt", "Windows extended-length path semantics")
    def test_legacy_extended_root_record_can_be_verified_and_uninstalled(self):
        target_relative = "Record/Content/Legacy/file.bin"
        target = self.root.joinpath(*target_relative.split("/"))
        target.parent.mkdir(parents=True)
        installed = b"installed"
        original = b"original"
        target.write_bytes(installed)
        state = self.base / "extended-root-state"
        blobs = state / "blobs"
        blobs.mkdir(parents=True)
        (blobs / sha256(original)).write_bytes(original)
        installs = state / "installs"
        installs.mkdir()
        record = {
            "version": 1,
            "root": "\\\\?\\" + str(self.root.resolve()),
            "mod_id": "legacy-root-mod",
            "files": [
                {
                    "path": target_relative,
                    "sha256": sha256(installed),
                    "size": len(installed),
                    "existed_before": True,
                    "original_sha256": sha256(original),
                    "original_size": len(original),
                }
            ],
            "created_dirs": [],
        }
        (installs / "legacy-root-mod.json").write_text(
            json.dumps(record), encoding="utf-8"
        )
        installer = Installer(self.root, state)
        self.assertEqual(
            installer.verify_install("legacy-root-mod").mod_id,
            "legacy-root-mod",
        )
        installer.apply_uninstall("legacy-root-mod")
        self.assertEqual(target.read_bytes(), original)
        self.assertFalse((installs / "legacy-root-mod.json").exists())

    def test_plan_install_rejects_existing_parent_file(self):
        parent_file = self.root / "Record/Content/New"
        parent_file.parent.mkdir(parents=True)
        parent_file.write_bytes(b"not a directory")
        payload = InstallPayload(
            "parent-file-mod",
            (
                InstallPayloadFile(
                    path="Record/Content/New/file.bin",
                    data=b"payload",
                    sha256=sha256(b"payload"),
                    size=len(b"payload"),
                ),
            ),
            allow_replace=False,
        )
        with self.assertRaises(InstallError) as ctx:
            self.installer.plan_install(payload)
        self.assertIn("destination parent is not a directory", str(ctx.exception))
        self.assertEqual(parent_file.read_bytes(), b"not a directory")

    def test_failed_replace_install_prunes_orphan_backup_blobs(self):
        from moonanchor import install as install_module

        existing = self.root / "Record/Content/New/data.bin"
        existing.parent.mkdir(parents=True)
        existing.write_bytes(b"original")
        new_data = b"replacement"
        extra_data = b"extra"
        payload = InstallPayload(
            "blob-mod",
            (
                InstallPayloadFile(
                    path="Record/Content/New/data.bin",
                    data=new_data,
                    sha256=sha256(new_data),
                    size=len(new_data),
                ),
                InstallPayloadFile(
                    path="Record/Content/New/extra.bin",
                    data=extra_data,
                    sha256=sha256(extra_data),
                    size=len(extra_data),
                ),
            ),
        )
        real_write_new = install_module._atomic_write_new

        def failing_write_new(path, data, **kwargs):
            if Path(path).name == "extra.bin":
                raise OSError("simulated create failure")
            return real_write_new(path, data, **kwargs)

        with mock.patch.object(
            install_module, "_atomic_write_new", side_effect=failing_write_new
        ):
            with self.assertRaises(InstallError):
                self.installer.apply_install(payload)
        self.assertEqual(existing.read_bytes(), b"original")
        blobs: list[Path] = []
        blobs_dir = self.state / "blobs"
        if blobs_dir.exists():
            blobs = [
                path for path in blobs_dir.rglob("*") if path.is_file()
            ]
        self.assertEqual(blobs, [])
        self.assertFalse(
            (self.state / "installs/blob-mod.json").exists()
        )

    def test_rollback_applied_continues_when_path_resolution_fails(self):
        from moonanchor import install as install_module

        directory = self.root / "Record/Content/Rollback"
        directory.mkdir(parents=True)
        file_a = directory / "a.bin"
        file_b = directory / "b.bin"
        file_a.write_bytes(b"new-a")
        file_b.write_bytes(b"new-b")
        planned_a = InstallPlannedFile(
            path="Record/Content/Rollback/a.bin",
            action="replace",
            current_sha256=sha256(b"old-a"),
            new_sha256=sha256(b"new-a"),
            size=len(b"new-a"),
        )
        planned_b = InstallPlannedFile(
            path="Record/Content/Rollback/b.bin",
            action="replace",
            current_sha256=sha256(b"old-b"),
            new_sha256=sha256(b"new-b"),
            size=len(b"new-b"),
        )
        real_safe = install_module._safe_below

        def failing_safe(root, relative, label, **kwargs):
            if relative.endswith("a.bin"):
                raise InstallError("simulated resolution failure")
            return real_safe(root, relative, label, **kwargs)

        with mock.patch.object(install_module, "_safe_below", failing_safe):
            rollback_ok = self.installer._rollback_applied([
                (planned_a, b"old-a"),
                (planned_b, b"old-b"),
            ])
        self.assertFalse(rollback_ok)
        self.assertEqual(file_b.read_bytes(), b"old-b")
        self.assertEqual(file_a.read_bytes(), b"new-a")

    def test_failed_rollback_keeps_original_backup_blob(self):
        from moonanchor import install as install_module

        target = self.root / "Record/Content/New/data.bin"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"ORIGINAL")
        new_data = b"NEWDATA"
        payload = InstallPayload(
            "rollback-blob-mod",
            (
                InstallPayloadFile(
                    path="Record/Content/New/data.bin",
                    data=new_data,
                    sha256=sha256(new_data),
                    size=len(new_data),
                ),
            ),
        )
        real_write = install_module._atomic_write

        def failing_rollback_write(path, data):
            if path == target and data == b"ORIGINAL":
                raise OSError("rollback restore failed")
            return real_write(path, data)

        with (
            mock.patch.object(
                install_module.Installer,
                "_write_record",
                side_effect=InstallError("record write failed"),
            ),
            mock.patch.object(
                install_module,
                "_atomic_write",
                side_effect=failing_rollback_write,
            ),
        ):
            with self.assertRaises(InstallError) as ctx:
                self.installer.apply_install(payload)
        self.assertIn("record write failed", str(ctx.exception))
        self.assertEqual(target.read_bytes(), b"NEWDATA")
        blob_path = self.state / "blobs" / sha256(b"ORIGINAL")
        self.assertTrue(blob_path.is_file())
        self.assertEqual(self.installer._load_blob(sha256(b"ORIGINAL"), 8), b"ORIGINAL")
        self.assertFalse(
            (self.state / "installs/rollback-blob-mod.json").exists()
        )

    def test_uninstall_rollback_resolution_failure_preserves_original_error(self):
        from moonanchor import install as install_module

        directory = self.root / "Record/Content/UninstallRollback"
        directory.mkdir(parents=True)
        file_a = directory / "a.bin"
        file_b = directory / "b.bin"
        file_a.write_bytes(b"old-a")
        file_b.write_bytes(b"old-b")
        new_a = b"new-a"
        new_b = b"new-b"
        payload = InstallPayload(
            "uninstall-rollback-mod",
            (
                InstallPayloadFile(
                    path="Record/Content/UninstallRollback/a.bin",
                    data=new_a,
                    sha256=sha256(new_a),
                    size=len(new_a),
                ),
                InstallPayloadFile(
                    path="Record/Content/UninstallRollback/b.bin",
                    data=new_b,
                    sha256=sha256(new_b),
                    size=len(new_b),
                ),
            ),
        )
        self.installer.apply_install(payload)
        real_write = install_module._atomic_write
        real_safe = install_module._safe_below
        state = {"fail_safe": False}

        def failing_write(path, data):
            if path == file_b:
                state["fail_safe"] = True
                raise OSError("uninstall write failure")
            return real_write(path, data)

        def failing_safe(root, relative, label, **kwargs):
            if state["fail_safe"] and relative.endswith("a.bin"):
                raise InstallError("rollback resolution failure")
            return real_safe(root, relative, label, **kwargs)

        with (
            mock.patch.object(
                install_module, "_atomic_write", failing_write
            ),
            mock.patch.object(install_module, "_safe_below", failing_safe),
        ):
            with self.assertRaises(InstallError) as ctx:
                self.installer.apply_uninstall("uninstall-rollback-mod")
        self.assertIn("uninstall write failure", str(ctx.exception))
        self.assertTrue(
            (self.state / "installs/uninstall-rollback-mod.json").exists()
        )

    def test_plan_install_rejects_prefix_and_case_collisions(self):
        self.installer.apply_install(self.payload)

        def file_entry(path, data):
            return InstallPayloadFile(
                path=path,
                data=data,
                sha256=sha256(data),
                size=len(data),
            )

        for label, payload in (
            (
                "casefold descendant of file",
                InstallPayload(
                    "prefix-mod-a",
                    (
                        file_entry("Record/Content/New/Existing", b"a"),
                        file_entry("Record/Content/New/existing/child.bin", b"b"),
                    ),
                    allow_replace=False,
                ),
            ),
            (
                "descendant of installed file",
                InstallPayload(
                    "prefix-mod-b",
                    (file_entry("Record/Content/New/data.bin/child.bin", b"c"),),
                    allow_replace=False,
                ),
            ),
            (
                "ancestor of installed file",
                InstallPayload(
                    "prefix-mod-c",
                    (file_entry("Record/Content/New", b"d"),),
                    allow_replace=False,
                ),
            ),
        ):
            with self.subTest(case=label):
                with self.assertRaises(InstallError) as ctx:
                    self.installer.plan_install(payload)
                self.assertTrue(
                    "collides" in str(ctx.exception)
                    or "is beneath" in str(ctx.exception),
                    str(ctx.exception),
                )

    def test_plan_install_rejects_reserved_mod_id(self):
        for mod_id in ("con", "nul", "com1", "lpt9"):
            with self.subTest(mod_id=mod_id):
                with self.assertRaises(InstallError):
                    self.installer.plan_install(
                        InstallPayload(mod_id, (self.file,))
                    )

    def test_read_only_operations_work_with_read_only_lock(self):
        self.installer.apply_install(self.payload)
        lock_path = self.state / ".lock"
        original_mode = stat.S_IMODE(lock_path.stat().st_mode)
        lock_path.chmod(stat.S_IREAD)
        try:
            self.assertEqual(
                self.installer.verify_install("payload-mod").mod_id,
                "payload-mod",
            )
            self.assertEqual(
                self.installer.plan_uninstall("payload-mod").mod_id,
                "payload-mod",
            )
            other_data = b"other"
            other = InstallPayload(
                "other-mod",
                (
                    InstallPayloadFile(
                        path="Record/Content/New/other.bin",
                        data=other_data,
                        sha256=sha256(other_data),
                        size=len(other_data),
                    ),
                ),
                allow_replace=False,
            )
            self.assertEqual(
                self.installer.plan_install(other).mod_id, "other-mod"
            )
        finally:
            lock_path.chmod(original_mode)

    def test_plan_retries_if_state_lock_appears_during_unlocked_read(self):
        calls = []
        real_plan = self.installer._plan_install_unlocked

        def racing_plan(staged):
            calls.append(1)
            result = real_plan(staged)
            if len(calls) == 1:
                self.state.mkdir()
                (self.state / ".lock").write_bytes(b"")
            return result

        with mock.patch.object(
            self.installer, "_plan_install_unlocked", side_effect=racing_plan
        ):
            plan = self.installer.plan_install(self.payload)
        self.assertEqual(len(calls), 2)
        self.assertEqual(plan.mod_id, "payload-mod")

    def test_state_lock_rejects_non_regular_opened_file(self):
        from moonanchor import install as install_module

        with mock.patch.object(
            install_module.os,
            "fstat",
            return_value=SimpleNamespace(
                st_mode=stat.S_IFDIR | 0o700,
                st_dev=0,
                st_ino=0,
            ),
        ):
            with self.assertRaises(InstallError) as ctx:
                self.installer.apply_install(self.payload)
        self.assertIn("not a regular file", str(ctx.exception))

    @unittest.skipIf(os.name == "nt", "POSIX FIFO semantics")
    def test_read_only_state_lock_rejects_fifo_without_blocking(self):
        self.installer.apply_install(self.payload)
        lock_path = self.state / ".lock"
        lock_path.unlink()
        try:
            os.mkfifo(lock_path)
        except (AttributeError, OSError) as exc:
            lock_path.unlink(missing_ok=True)
            self.skipTest(f"FIFOs unavailable: {exc}")
        script = (
            "import pathlib, sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from moonanchor import InstallError, Installer\n"
            "root = pathlib.Path(sys.argv[1])\n"
            "state = pathlib.Path(sys.argv[2])\n"
            "try:\n"
            "    Installer(root, state).verify_install('payload-mod')\n"
            "except InstallError as exc:\n"
            "    print(str(exc))\n"
            "else:\n"
            "    print('NO ERROR')\n"
        )
        try:
            completed = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    script,
                    str(self.root),
                    str(self.state),
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
        finally:
            lock_path.unlink(missing_ok=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn(
            "state lock is not a regular file", completed.stdout
        )

    def test_mkdirs_handles_concurrently_created_directory(self):
        from moonanchor import install as install_module

        destination = self.root / "Record/Content/New/data.bin"
        real_mkdir = Path.mkdir
        created_first = {"done": False}

        def racing_mkdir(path, *args, **kwargs):
            if (
                path == self.root / "Record"
                and not created_first["done"]
            ):
                created_first["done"] = True
                real_mkdir(path, *args, **kwargs)
                raise FileExistsError("simulated concurrent directory creation")
            return real_mkdir(path, *args, **kwargs)

        with mock.patch.object(Path, "mkdir", racing_mkdir):
            self.installer.apply_install(self.payload)
        self.assertEqual(destination.read_bytes(), b"payload")
        self.installer.verify_install("payload-mod")

    def test_safe_below_normalizes_windows_extended_paths(self):
        from moonanchor import install as install_module
        from moonanchor.contracts import strip_extended_path_prefix

        target = self.root / "Record/Content/Test/data.bin"
        expected_root = self.root.resolve()
        if os.name == "nt":
            real_resolve = Path.resolve

            def extended_resolve(path, strict=False):
                resolved = real_resolve(path, strict=strict)
                if path in (target, self.root):
                    return Path("\\\\?\\" + str(resolved))
                return resolved

            with mock.patch.object(Path, "resolve", extended_resolve):
                resolved = install_module._safe_below(
                    self.root, "Record/Content/Test/data.bin", "destination"
                )
            self.assertEqual(resolved, target)
        self.assertEqual(
            str(strip_extended_path_prefix(Path("\\\\?\\C:\\Game\\File"))),
            "C:\\Game\\File",
        )
        self.assertEqual(
            str(strip_extended_path_prefix(Path("\\\\?\\UNC\\server\\share\\File"))),
            "\\\\server\\share\\File",
        )
        self.assertEqual(
            str(strip_extended_path_prefix(Path("\\\\?\\unc\\server\\share\\File"))),
            "\\\\server\\share\\File",
        )
        volume_path = Path("\\\\?\\Volume{1234}\\Game")
        self.assertEqual(
            str(strip_extended_path_prefix(volume_path)),
            "\\\\?\\Volume{1234}\\Game",
        )
        if os.name == "nt":
            self.assertTrue(
                strip_extended_path_prefix(volume_path).is_absolute()
            )
        self.assertEqual(expected_root, self.root.resolve())

    @unittest.skipUnless(os.name == "nt", "Windows extended path semantics")
    def test_is_within_normalizes_extended_windows_paths(self):
        from moonanchor.contracts import strip_extended_path_prefix
        from moonanchor import install as install_module

        self.assertTrue(
            strip_extended_path_prefix(
                Path("\\\\?\\C:\\Game\\File")
            ).is_relative_to(strip_extended_path_prefix(Path("C:\\Game")))
        )
        self.assertFalse(
            strip_extended_path_prefix(
                Path("\\\\?\\C:\\Other\\File")
            ).is_relative_to(strip_extended_path_prefix(Path("C:\\Game")))
        )
        self.assertTrue(
            install_module._is_within(
                Path("\\\\?\\C:\\Game\\File"), Path("C:\\Game")
            )
        )
        self.assertFalse(
            install_module._is_within(
                Path("\\\\?\\C:\\Other\\File"), Path("C:\\Game")
            )
        )


class ExportsTests(unittest.TestCase):
    def test_public_all_names_resolve_and_wildcard_import_works(self):
        for module in (moonanchor, record_adapter):
            with self.subTest(module=module.__name__):
                self.assertIsInstance(module.__all__, list)
                for name in module.__all__:
                    self.assertIsInstance(name, str)
                    self.assertTrue(
                        hasattr(module, name),
                        f"{module.__name__}.{name} is missing",
                    )
        namespace = {}
        exec("from moonanchor.adapters.record import *", namespace)
        self.assertEqual(
            namespace["RECORD_PAK_INSTALL_DIR"], "Record/Content/Paks"
        )
        self.assertEqual(namespace["RECORD_PATCH_PAK_SUFFIX"], "_P.pak")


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
            mock.patch("moonanchor.processes.iter_running_processes", return_value=()),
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
        env = {
            "MOONANCHOR_REPAK": "fake-repak.exe",
        }
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.dict(os.environ, env),
            mock.patch("moonanchor.processes.iter_running_processes", return_value=()),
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

    def test_cli_install_pak_default_mod_id_accepts_patch_filename(self):
        for filename, expected_id in (
            ("suffix-mod_P.pak", "suffix-mod"),
            ("lower-mod_p.pak", "lower-mod"),
        ):
            with self.subTest(filename=filename):
                source = self.base / "dist" / filename
                source.write_bytes(self.pak_bytes)
                game = self.base / f"game-{expected_id}"
                paks = game / "Record/Content/Paks"
                paks.mkdir(parents=True)
                state = self.base / f"state-{expected_id}"
                code, stdout, stderr = self.run_cli(
                    [
                        "install-pak",
                        str(source),
                        "--game-root",
                        str(game),
                        "--state-dir",
                        str(state),
                        "--repak",
                        "fake-repak.exe",
                    ]
                )
                self.assertEqual(code, 0, stderr)
                self.assertIn(f"Install plan: {expected_id}", stdout)
                self.assertIn(
                    f"Record/Content/Paks/{expected_id}_P.pak", stdout
                )
                code, stdout, stderr = self.run_cli(
                    [
                        "install-pak",
                        str(source),
                        "--game-root",
                        str(game),
                        "--state-dir",
                        str(state),
                        "--repak",
                        "fake-repak.exe",
                        "--apply",
                    ]
                )
                self.assertEqual(code, 0, stderr)
                self.assertEqual(
                    (paks / f"{expected_id}_P.pak").read_bytes(),
                    self.pak_bytes,
                )

    def test_cli_install_pak_errors_are_escaped_and_safe(self):
        common = [
            "--game-root",
            str(self.root),
            "--state-dir",
            str(self.state),
        ]
        with mock.patch.dict(os.environ, {"PATH": ""}):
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
