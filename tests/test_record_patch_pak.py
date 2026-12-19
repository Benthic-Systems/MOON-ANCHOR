from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import (
    AssetBundle,
    MemoryAssetSource,
    StagedBuild,
    StagedFile,
    build_mod,
    load_staged_build,
    stage_build,
)
from moonanchor import cli as cli_module
from moonanchor.adapters.record import (
    PatchPakError,
    RECORD_PAK_MOUNT_POINT,
    RECORD_PAK_VERSION,
    RepakCli,
    RepakError,
    build_patch_pak,
    record_registry,
)
from tests.test_record_datatable import build_fixture

TARGET = "Record/Content/Test/DT_Test.uasset"
UEXP_TARGET = "Record/Content/Test/DT_Test.uexp"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FakeRepakCli(RepakCli):
    def __init__(
        self,
        *,
        listing=None,
        pack_error=None,
        hash_error=None,
        write_bytes=b"fake pak bytes",
    ):
        super().__init__("fake-repak")
        self.listing = listing
        self.pack_error = pack_error
        self.hash_error = hash_error
        self.write_bytes = write_bytes
        self.pack_calls = []
        self.hash_calls = []
        self.input_files = None

    def pack_directory(
        self,
        input_dir,
        output_pak,
        *,
        version="V11",
        mount_point="../../../",
    ):
        input_root = Path(input_dir)
        self.input_files = {
            path.relative_to(input_root).as_posix(): path.read_bytes()
            for path in sorted(input_root.rglob("*"))
            if path.is_file()
        }
        self.pack_calls.append(
            {
                "version": version,
                "mount_point": mount_point,
                "files": tuple(self.input_files),
            }
        )
        if self.pack_error is not None:
            raise self.pack_error
        output = Path(output_pak)
        output.write_bytes(self.write_bytes)
        return output

    def hash_list(self, pak_path):
        self.hash_calls.append(Path(pak_path))
        if self.hash_error is not None:
            raise self.hash_error
        if self.listing is not None:
            return dict(self.listing)
        assert self.input_files is not None
        return {
            path: sha256(data) for path, data in self.input_files.items()
        }


class PatchPakBuilderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        fixture = build_fixture()
        self.bundle = AssetBundle({
            "DT_Test.uasset": fixture["uasset"],
            "DT_Test.uexp": fixture["uexp"],
        })
        self.source = MemoryAssetSource({TARGET: self.bundle})
        self.registry = record_registry()

    def write_mod(self, root, operations=None, *, mod_id="pipeline-test", value=9):
        root = Path(root)
        (root / "content").mkdir(parents=True, exist_ok=True)
        (root / "content" / "notes.json").write_text(
            json.dumps({"title": "Patch pak test", "description": "Synthetic test."}),
            encoding="utf-8",
        )
        if operations is None:
            operations = [
                {
                    "op": "datatable.set_cell",
                    "target": TARGET,
                    "params": {"row": "Alpha", "property": "Level", "value": value},
                }
            ]
        (root / "manifest.json").write_text(
            json.dumps(
                {
                    "format_version": "1.1.0",
                    "id": mod_id,
                    "content": ["content/notes.json"],
                    "operations": operations,
                }
            ),
            encoding="utf-8",
        )
        return root / "manifest.json"

    def make_staged(self, name="mod", *, mod_id="pipeline-test", value=9):
        manifest = self.write_mod(
            self.base / name, mod_id=mod_id, value=value
        )
        result = build_mod(manifest, self.source, self.registry)
        stage = stage_build(result, self.base / f"{name}-stage")
        return load_staged_build(stage)

    def manual_staged(self, files, *, mod_id="manual-test"):
        return StagedBuild(
            root=self.base / "manual-stage",
            mod_id=mod_id,
            format_version="1.1.0",
            files=tuple(files),
        )

    def manual_file(self, path, data, *, changed=True, target=None, **overrides):
        values = {
            "path": path,
            "target": target or path,
            "data": data,
            "sha256": sha256(data),
            "size": len(data),
            "changed": changed,
        }
        values.update(overrides)
        return StagedFile(**values)

    def test_packages_only_changed_files_and_verifies_pak(self):
        staged = self.make_staged()
        changed = staged.changed_files
        self.assertEqual(len(changed), 2)
        expected = {item.path: item.sha256 for item in changed}
        fake = FakeRepakCli(listing=expected)
        output = self.base / "packages" / "pipeline-test.pak"
        result = build_patch_pak(staged, output, fake)

        self.assertEqual(result.path, output)
        self.assertEqual(result.mod_id, "pipeline-test")
        self.assertEqual(result.pak_version, RECORD_PAK_VERSION)
        self.assertEqual(result.mount_point, RECORD_PAK_MOUNT_POINT)
        self.assertEqual(result.sha256, sha256(b"fake pak bytes"))
        self.assertEqual(result.size, len(b"fake pak bytes"))
        self.assertEqual(
            [(item.path, item.sha256, item.size) for item in result.files],
            sorted(
                (
                    item.path,
                    item.sha256,
                    len(item.data),
                )
                for item in changed
            ),
        )
        self.assertEqual(output.read_bytes(), b"fake pak bytes")
        self.assertEqual(
            sorted(fake.input_files),
            sorted(item.path for item in changed),
        )
        for item in changed:
            self.assertEqual(fake.input_files[item.path], item.data)
        self.assertEqual(
            fake.pack_calls,
            [
                {
                    "version": "V11",
                    "mount_point": "../../../",
                    "files": tuple(sorted(expected)),
                }
            ],
        )
        self.assertEqual(len(fake.hash_calls), 1)
        self.assertEqual(
            sorted(path.name for path in output.parent.iterdir()),
            ["pipeline-test.pak"],
        )

    def test_overwrites_existing_regular_output_only_after_verification(self):
        staged = self.make_staged()
        expected = {
            item.path: item.sha256 for item in staged.changed_files
        }
        output = self.base / "existing.pak"
        output.write_bytes(b"old pak")
        fake = FakeRepakCli(listing=expected, write_bytes=b"new pak")
        result = build_patch_pak(staged, output, fake)
        self.assertEqual(output.read_bytes(), b"new pak")
        self.assertEqual(result.size, len(b"new pak"))

    def test_unchanged_targets_are_excluded_from_patch_pak(self):
        staged = self.manual_staged([
            self.manual_file("Record/Content/A.uasset", b"changed", changed=True),
            self.manual_file("Record/Content/B.uasset", b"unchanged", changed=False),
        ])
        fake = FakeRepakCli()
        output = self.base / "out.pak"
        result = build_patch_pak(staged, output, fake)
        self.assertEqual(
            fake.input_files,
            {"Record/Content/A.uasset": b"changed"},
        )
        self.assertEqual(
            [(item.path, item.sha256) for item in result.files],
            [("Record/Content/A.uasset", sha256(b"changed"))],
        )
        self.assertEqual((self.base / "out.pak").read_bytes(), b"fake pak bytes")

    def test_noop_stage_is_rejected_without_running_repak(self):
        staged = self.make_staged("noop", mod_id="noop-mod", value=5)
        self.assertEqual(staged.changed_files, ())
        fake = FakeRepakCli()
        with self.assertRaises(PatchPakError) as ctx:
            build_patch_pak(staged, self.base / "noop.pak", fake)
        self.assertIn("no changed files", str(ctx.exception))
        self.assertEqual(fake.pack_calls, [])
        self.assertFalse((self.base / "noop.pak").exists())

    def test_invalid_staged_content_is_rejected_before_packing(self):
        valid = self.manual_file("Record/Content/A.uasset", b"a")
        cases = [
            (
                "non-record path",
                self.manual_staged([
                    self.manual_file("Engine/Content/A.uasset", b"a")
                ]),
                "must start with 'Record/'",
            ),
            (
                "pak replacement",
                self.manual_staged([
                    self.manual_file("Record/Content/Paks/evil.pak", b"a")
                ]),
                "must not replace files under Record/Content/Paks",
            ),
            (
                "case collision",
                self.manual_staged([
                    self.manual_file("Record/Content/A.uasset", b"a"),
                    self.manual_file("Record/Content/a.uasset", b"b"),
                ]),
                "duplicate or case-colliding",
            ),
            (
                "bad size",
                self.manual_staged([replace(valid, size=2)]),
                "invalid size",
            ),
            (
                "bad sha",
                self.manual_staged([replace(valid, sha256="0" * 64)]),
                "integrity",
            ),
            (
                "nonboolean changed",
                self.manual_staged([replace(valid, changed="yes")]),
                "non-boolean changed",
            ),
            (
                "mixed changed flags",
                self.manual_staged([
                    replace(valid, changed=True),
                    self.manual_file(
                        "Record/Content/A.uexp",
                        b"b",
                        changed=False,
                        target="Record/Content/A.uasset",
                    ),
                ]),
                "mixes changed and unchanged",
            ),
            ("empty stage", self.manual_staged([]), "no files"),
        ]
        for label, staged, needle in cases:
            with self.subTest(case=label):
                fake = FakeRepakCli()
                with self.assertRaises(PatchPakError) as ctx:
                    build_patch_pak(staged, self.base / f"{label}.pak", fake)
                self.assertIn(needle, str(ctx.exception))
                self.assertEqual(fake.pack_calls, [])
                self.assertFalse((self.base / f"{label}.pak").exists())

    def test_rejects_invalid_repak_and_unsafe_output_paths(self):
        staged = self.make_staged()
        expected = {
            item.path: item.sha256 for item in staged.changed_files
        }
        fake = FakeRepakCli(listing=expected)
        with self.assertRaises(PatchPakError):
            build_patch_pak(staged, self.base / "out.pak", object())
        with self.assertRaises(PatchPakError):
            build_patch_pak(staged, "", fake)
        with self.assertRaises(PatchPakError):
            build_patch_pak(staged, b"out.pak", fake)
        with self.assertRaises(PatchPakError):
            build_patch_pak(staged, staged.root / "out.pak", fake)
        occupied = self.base / "occupied"
        occupied.mkdir()
        with self.assertRaises(PatchPakError):
            build_patch_pak(staged, occupied, fake)
        self.assertEqual(fake.pack_calls, [])

        link_path = self.base / "link"
        tricky_output = Path(str(link_path) + "/../stage")
        original_is_symlink = Path.is_symlink

        def fake_symlink(path):
            return path == link_path or original_is_symlink(path)

        with mock.patch.object(Path, "is_symlink", fake_symlink):
            with self.assertRaises(PatchPakError) as ctx:
                build_patch_pak(staged, tricky_output, fake)
        self.assertIn("link", str(ctx.exception))
        self.assertFalse((self.base / "stage").exists())
        self.assertEqual(fake.pack_calls, [])

    def test_repak_and_verification_failures_preserve_existing_output(self):
        staged = self.make_staged()
        expected = {
            item.path: item.sha256 for item in staged.changed_files
        }
        output = self.base / "existing.pak"
        output.write_bytes(b"old verified pak")
        cases = [
            (
                "pack error",
                FakeRepakCli(pack_error=RepakError("pack failed")),
                "cannot pack",
            ),
            (
                "hash error",
                FakeRepakCli(listing=expected, hash_error=RepakError("hash failed")),
                "cannot verify",
            ),
            (
                "missing digest",
                FakeRepakCli(listing={next(iter(expected)): None}),
                "verification failed",
            ),
            (
                "mismatched digest",
                FakeRepakCli(
                    listing={
                        path: ("0" * 64 if index == 0 else digest)
                        for index, (path, digest) in enumerate(expected.items())
                    }
                ),
                "verification failed",
            ),
        ]
        for label, fake, needle in cases:
            with self.subTest(case=label):
                with self.assertRaises(PatchPakError) as ctx:
                    build_patch_pak(staged, output, fake)
                self.assertIn(needle, str(ctx.exception))
                self.assertEqual(output.read_bytes(), b"old verified pak")
                leftovers = [
                    path.name
                    for path in output.parent.iterdir()
                    if path.name.startswith(".moonanchor-pak-")
                ]
                self.assertEqual(leftovers, [])


class CliPackageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        fixture = build_fixture()
        (self.base / "mod" / "content").mkdir(parents=True)
        (self.base / "mod" / "content" / "notes.json").write_text(
            json.dumps({"title": "CLI patch", "description": "Synthetic."}),
            encoding="utf-8",
        )
        manifest = self.base / "mod" / "manifest.json"
        manifest.write_text(
            json.dumps(
                {
                    "format_version": "1.1.0",
                    "id": "cli-patch",
                    "content": ["content/notes.json"],
                    "operations": [
                        {
                            "op": "datatable.set_cell",
                            "target": TARGET,
                            "params": {
                                "row": "Alpha",
                                "property": "Level",
                                "value": 21,
                            },
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        result = build_mod(
            manifest,
            MemoryAssetSource({
                TARGET: AssetBundle({
                    "DT_Test.uasset": fixture["uasset"],
                    "DT_Test.uexp": fixture["uexp"],
                })
            }),
            record_registry(),
        )
        self.stage = stage_build(result, self.base / "stage")
        self.staged = load_staged_build(self.stage)

    def test_package_command_uses_repak_option_or_environment(self):
        expected = {
            item.path: item.sha256 for item in self.staged.changed_files
        }

        def fake_pack(self_cli, input_dir, output_pak, **kwargs):
            Path(output_pak).write_bytes(b"cli pak")
            return Path(output_pak)

        for use_env in (False, True):
            with self.subTest(use_env=use_env):
                output = self.base / f"cli-{use_env}.pak"
                args = ["package", str(self.stage), "--output", str(output)]
                if not use_env:
                    args.extend(["--repak", "fake-repak.exe"])
                stdout = io.StringIO()
                stderr = io.StringIO()
                env_patch = (
                    mock.patch.dict(
                        os.environ, {"MOONANCHOR_REPAK": "fake-repak.exe"}
                    )
                    if use_env
                    else mock.patch.dict(os.environ, {})
                )
                with (
                    env_patch,
                    mock.patch.object(
                        RepakCli, "pack_directory", new=fake_pack
                    ),
                    mock.patch.object(
                        RepakCli, "hash_list", return_value=dict(expected)
                    ),
                    redirect_stdout(stdout),
                    redirect_stderr(stderr),
                ):
                    if not use_env:
                        os.environ.pop("MOONANCHOR_REPAK", None)
                    code = cli_module.main(args)
                self.assertEqual(code, 0, stderr.getvalue())
                self.assertIn("Packaged cli-patch", stdout.getvalue())
                self.assertIn(sha256(b"cli pak"), stdout.getvalue())
                self.assertEqual(output.read_bytes(), b"cli pak")

    def test_package_command_requires_repak_and_escapes_errors(self):
        output = self.base / "missing.pak"
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.dict(os.environ, {}),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            os.environ.pop("MOONANCHOR_REPAK", None)
            code = cli_module.main(
                ["package", str(self.stage), "--output", str(output)]
            )
        self.assertEqual(code, 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("repak executable is required", stderr.getvalue())
        self.assertFalse(output.exists())

        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.object(
                RepakCli,
                "pack_directory",
                side_effect=RepakError("failed \x1b[31m"),
            ),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = cli_module.main(
                [
                    "package",
                    str(self.stage),
                    "--output",
                    str(output),
                    "--repak",
                    "fake-repak.exe",
                ]
            )
        self.assertEqual(code, 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertTrue(stderr.getvalue().isascii())
        self.assertIn(r"\x1b", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
