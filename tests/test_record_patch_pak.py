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
import moonanchor.adapters.record.patch_pak as patch_pak_module
from moonanchor.adapters.record import (
    PakInfo,
    PatchPakError,
    RECORD_PAK_MOUNT_POINT,
    RECORD_PAK_VERSION,
    RepakCli,
    RepakError,
    build_patch_pak,
    record_registry,
    verify_patch_pak,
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
        info=None,
        pack_error=None,
        hash_error=None,
        info_error=None,
        write_bytes=b"fake pak bytes",
    ):
        super().__init__("fake-repak")
        self.listing = listing
        self.info = info
        self.pack_error = pack_error
        self.hash_error = hash_error
        self.info_error = info_error
        self.write_bytes = write_bytes
        self.pack_calls = []
        self.hash_calls = []
        self.info_calls = []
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

    def pak_info(self, pak_path):
        self.info_calls.append(Path(pak_path))
        if self.info_error is not None:
            raise self.info_error
        if self.info is not None:
            return self.info
        assert self.input_files is not None
        return PakInfo(
            mount_point="../../../",
            version="V11",
            file_count=len(self.input_files),
        )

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
        self.assertEqual(len(fake.info_calls), 1)
        self.assertEqual(len(fake.hash_calls), 1)
        self.assertEqual(
            sorted(path.name for path in output.parent.iterdir()),
            ["pipeline-test.pak"],
        )

    def test_rejects_existing_and_non_pak_outputs(self):
        staged = self.make_staged()
        expected = {
            item.path: item.sha256 for item in staged.changed_files
        }
        fake = FakeRepakCli(listing=expected)
        existing_pak = self.base / "existing.pak"
        existing_pak.write_bytes(b"old pak")
        with self.assertRaises(PatchPakError) as ctx:
            build_patch_pak(staged, existing_pak, fake)
        self.assertIn("already exists", str(ctx.exception))
        self.assertEqual(existing_pak.read_bytes(), b"old pak")

        existing_non_pak = self.base / "notes.txt"
        existing_non_pak.write_text("keep me", encoding="utf-8")
        with self.assertRaises(PatchPakError) as ctx:
            build_patch_pak(staged, existing_non_pak, fake)
        self.assertIn(".pak extension", str(ctx.exception))
        self.assertEqual(existing_non_pak.read_text(encoding="utf-8"), "keep me")

        with self.assertRaises(PatchPakError) as ctx:
            build_patch_pak(staged, self.base / "new.bin", fake)
        self.assertIn(".pak extension", str(ctx.exception))
        self.assertEqual(fake.pack_calls, [])

    def test_legacy_stage_is_rejected_before_packing(self):
        staged = self.make_staged("legacy", mod_id="legacy-mod", value=5)
        metadata_path = staged.root / "build.json"
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        metadata["version"] = 1
        for record in metadata["files"]:
            record.pop("changed")
        metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
        legacy = load_staged_build(staged.root)
        self.assertEqual(legacy.stage_version, 1)
        self.assertTrue(all(item.changed for item in legacy.files))
        fake = FakeRepakCli()
        with self.assertRaises(PatchPakError) as ctx:
            build_patch_pak(legacy, self.base / "legacy.pak", fake)
        self.assertIn("legacy or unsupported staged build", str(ctx.exception))
        self.assertEqual(fake.pack_calls, [])
        self.assertFalse((self.base / "legacy.pak").exists())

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
                "paks directory entry",
                self.manual_staged([
                    self.manual_file("Record/Content/Paks", b"a")
                ]),
                "must not replace files under Record/Content/Paks",
            ),
            (
                "paks ancestor entry",
                self.manual_staged([
                    self.manual_file("Record/Content", b"a")
                ]),
                "must not replace files under Record/Content/Paks",
            ),
            (
                "entry prefix collision",
                self.manual_staged([
                    self.manual_file("Record/A", b"a"),
                    self.manual_file("Record/A/B", b"b"),
                ]),
                "path collision",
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
        occupied = self.base / "occupied.pak"
        occupied.mkdir()
        with self.assertRaises(PatchPakError):
            build_patch_pak(staged, occupied, fake)
        self.assertEqual(fake.pack_calls, [])

        link_path = self.base / "link"
        tricky_output = Path(str(link_path) + "/../stage.pak")
        original_is_symlink = Path.is_symlink

        def fake_symlink(path):
            return path == link_path or original_is_symlink(path)

        with mock.patch.object(Path, "is_symlink", fake_symlink):
            with self.assertRaises(PatchPakError) as ctx:
                build_patch_pak(staged, tricky_output, fake)
        self.assertIn("link", str(ctx.exception))
        self.assertFalse((self.base / "stage.pak").exists())
        self.assertEqual(fake.pack_calls, [])

    def test_output_resolution_runtime_error_becomes_patch_pak_error(self):
        staged = self.make_staged()
        expected = {item.path: item.sha256 for item in staged.changed_files}
        fake = FakeRepakCli(listing=expected)
        output = self.base / "loop-output.pak"
        real_resolve = Path.resolve

        def looping_resolve(path, strict=False):
            if path == output:
                raise RuntimeError("Symlink loop")
            return real_resolve(path, strict=strict)

        with mock.patch.object(Path, "resolve", looping_resolve):
            with self.assertRaises(PatchPakError) as ctx:
                build_patch_pak(staged, output, fake)
        self.assertIn("cannot resolve patch pak output", str(ctx.exception))
        self.assertEqual(fake.pack_calls, [])
        self.assertFalse(output.exists())

    def test_output_path_containment_normalizes_windows_extended_paths(self):
        if os.name != "nt":
            self.skipTest("Windows extended-length paths")
        stage_root = self.base / "stage"
        output_inside = stage_root / "out.pak"
        output_outside = self.base / "outside.pak"
        staged = type("Staged", (), {"root": str(stage_root)})()
        real_resolve = Path.resolve

        def extended_resolve(path, strict=False):
            resolved = real_resolve(path, strict=strict)
            if path in (output_inside, output_outside):
                return Path("\\\\?\\" + str(resolved))
            return resolved

        with mock.patch.object(Path, "resolve", extended_resolve):
            with self.assertRaises(PatchPakError) as ctx:
                patch_pak_module._validate_output_path(staged, output_inside)
            self.assertIn("must not be inside", str(ctx.exception))
            self.assertEqual(
                patch_pak_module._validate_output_path(staged, output_outside),
                output_outside,
            )

    def test_bool_file_count_is_rejected_by_build_and_verify(self):
        staged = self.manual_staged([
            self.manual_file("Record/Content/A.uasset", b"a")
        ])
        listing = {"Record/Content/A.uasset": sha256(b"a")}
        repak = FakeRepakCli(
            info=PakInfo(
                RECORD_PAK_MOUNT_POINT,
                RECORD_PAK_VERSION,
                True,
            ),
            listing=listing,
        )
        with self.assertRaises(PatchPakError) as ctx:
            build_patch_pak(staged, self.base / "bool-count.pak", repak)
        self.assertIn("file count", str(ctx.exception))
        real_pak = self.base / "real-count.pak"
        real_pak.write_bytes(b"fake pak bytes")
        with self.assertRaises(PatchPakError) as ctx:
            verify_patch_pak(real_pak, repak, mod_id="bool-count")
        self.assertIn("file count", str(ctx.exception))

    def test_build_patch_pak_rejects_mutated_snapshot_during_verification(self):
        staged = self.make_staged()
        expected = {
            item.path: item.sha256 for item in staged.changed_files
        }

        class MutatingRepakCli(FakeRepakCli):
            def hash_list(self, pak_path):
                Path(pak_path).write_bytes(b"mutated verified bytes")
                return super().hash_list(pak_path)

        fake = MutatingRepakCli(listing=expected)
        output = self.base / "mutated-snapshot.pak"
        with self.assertRaises(PatchPakError) as ctx:
            build_patch_pak(staged, output, fake)
        self.assertIn("changed during verification", str(ctx.exception))
        self.assertFalse(output.exists())

    def test_build_patch_pak_rejects_invalid_staged_root(self):
        staged = self.make_staged()
        expected = {
            item.path: item.sha256 for item in staged.changed_files
        }
        fake = FakeRepakCli(listing=expected)
        for bad_root in (None, b"bytes-root", ""):
            with self.subTest(root=bad_root):
                bad_staged = replace(staged, root=bad_root)
                with self.assertRaises(PatchPakError):
                    build_patch_pak(
                        bad_staged, self.base / "bad-root.pak", fake
                    )
                self.assertFalse((self.base / "bad-root.pak").exists())

    def test_build_patch_pak_rejects_malformed_hash_list_results(self):
        staged = self.make_staged()
        expected = {
            item.path: item.sha256 for item in staged.changed_files
        }
        first_path = sorted(expected)[0]
        cases = [
            ("none", None),
            ("list", list(expected)),
            ("non-string key", {1: expected[first_path]}),
            ("invalid digest", {first_path: None}),
            ("wrong path", {"Engine/Content/Test.uasset": expected[first_path]}),
            ("empty", {}),
        ]
        for label, result in cases:
            with self.subTest(case=label):
                fake = FakeRepakCli(listing=expected)
                output = self.base / f"malformed-hash-{label.replace(' ', '-')}.pak"
                with mock.patch.object(
                    fake, "hash_list", return_value=result
                ):
                    with self.assertRaises(PatchPakError) as ctx:
                        build_patch_pak(staged, output, fake)
                self.assertIn(
                    "verification failed", str(ctx.exception)
                )
                self.assertFalse(output.exists())

    def test_publication_primitive_rejects_existing_destination(self):
        source = self.base / "source.pak"
        destination = self.base / "destination.pak"
        source.write_bytes(b"loser")
        destination.write_bytes(b"winner")
        with self.assertRaises(PatchPakError) as ctx:
            patch_pak_module._publish_no_overwrite(source, destination)
        self.assertIn("already exists", str(ctx.exception))
        self.assertEqual(destination.read_bytes(), b"winner")
        self.assertEqual(source.read_bytes(), b"loser")
        self.assertTrue(source.exists())

    @unittest.skipIf(os.name == "nt", "POSIX hard-link fallback")
    def test_publish_falls_back_when_links_unsupported(self):
        normal_source = self.base / "normal-source.pak"
        normal_destination = self.base / "normal-destination.pak"
        normal_source.write_bytes(b"normal")
        patch_pak_module._publish_no_overwrite(
            normal_source, normal_destination
        )
        expected_mode = stat.S_IMODE(normal_destination.stat().st_mode)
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
                source = self.base / f"source-{error_number}.pak"
                destination = self.base / f"destination-{error_number}.pak"
                source.write_bytes(b"pakbytes")
                with mock.patch.object(
                    patch_pak_module.os,
                    "link",
                    side_effect=OSError(error_number, "links unsupported"),
                ):
                    patch_pak_module._publish_no_overwrite(source, destination)
                self.assertEqual(destination.read_bytes(), b"pakbytes")
                self.assertEqual(
                    stat.S_IMODE(destination.stat().st_mode), expected_mode
                )
                self.assertFalse(source.exists())
                source.write_bytes(b"loser")
                destination.write_bytes(b"winner")
                with mock.patch.object(
                    patch_pak_module.os,
                    "link",
                    side_effect=OSError(error_number, "links unsupported"),
                ):
                    with self.assertRaises(PatchPakError) as ctx:
                        patch_pak_module._publish_no_overwrite(
                            source, destination
                        )
                self.assertIn("already exists", str(ctx.exception))
                self.assertEqual(destination.read_bytes(), b"winner")
                self.assertTrue(source.exists())

    def test_exclusive_file_write_cleans_up_partial_destination(self):
        destination = self.base / "partial.pak"
        with mock.patch.object(
            patch_pak_module.os, "fsync", side_effect=OSError("disk full")
        ):
            with self.assertRaises(OSError):
                patch_pak_module._write_exclusive_file(
                    destination, b"partial"
                )
        self.assertFalse(destination.exists())

    @unittest.skipIf(os.name == "nt", "POSIX FIFO semantics")
    def test_read_pak_file_rejects_fifo_without_blocking(self):
        fifo = self.base / "fifo.pak"
        try:
            os.mkfifo(fifo)
        except (AttributeError, OSError) as exc:
            self.skipTest(f"FIFOs unavailable: {exc}")
        script = (
            "import pathlib, sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from moonanchor.adapters.record.patch_pak import (\n"
            "    PatchPakError, _read_pak_file,\n"
            ")\n"
            "try:\n"
            "    _read_pak_file(pathlib.Path(sys.argv[1]))\n"
            "except PatchPakError as exc:\n"
            "    print(str(exc))\n"
            "else:\n"
            "    print('NO ERROR')\n"
        )
        completed = subprocess.run(
            [sys.executable, "-B", "-c", script, str(fifo)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("not a regular file", completed.stdout)

    def test_concurrent_publication_has_one_atomic_winner(self):
        staged = self.make_staged()
        output = self.base / "race.pak"
        barrier = threading.Barrier(2)
        real_publish = patch_pak_module._publish_no_overwrite

        def synchronized_publish(source, destination):
            barrier.wait(timeout=10)
            return real_publish(source, destination)

        fakes = [
            FakeRepakCli(write_bytes=b"pak-a"),
            FakeRepakCli(write_bytes=b"pak-b"),
        ]
        outcomes = []

        def run(fake):
            try:
                outcomes.append(("ok", build_patch_pak(staged, output, fake)))
            except BaseException as exc:
                outcomes.append(("error", exc))

        with mock.patch.object(
            patch_pak_module,
            "_publish_no_overwrite",
            synchronized_publish,
        ):
            threads = [
                threading.Thread(target=run, args=(fake,)) for fake in fakes
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=15)
                self.assertFalse(thread.is_alive())
        self.assertEqual(len(outcomes), 2)
        successes = [value for kind, value in outcomes if kind == "ok"]
        errors = [value for kind, value in outcomes if kind == "error"]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], PatchPakError)
        self.assertIn("already exists", str(errors[0]))
        published = output.read_bytes()
        self.assertIn(published, {b"pak-a", b"pak-b"})
        self.assertEqual(successes[0].sha256, sha256(published))
        leftovers = [
            path.name
            for path in self.base.iterdir()
            if path.name.startswith(".moonanchor-pak-")
        ]
        self.assertEqual(leftovers, [])

    def test_repak_and_verification_failures_leave_no_output(self):
        staged = self.make_staged()
        expected = {
            item.path: item.sha256 for item in staged.changed_files
        }
        file_count = len(expected)
        output = self.base / "fresh.pak"
        cases = [
            (
                "pack error",
                FakeRepakCli(pack_error=RepakError("pack failed")),
                "cannot pack",
            ),
            (
                "info error",
                FakeRepakCli(
                    listing=expected, info_error=RepakError("info failed")
                ),
                "cannot inspect",
            ),
            (
                "wrong mount point",
                FakeRepakCli(
                    listing=expected,
                    info=PakInfo(
                        mount_point="../../../Other/",
                        version="V11",
                        file_count=file_count,
                    ),
                ),
                "mount point",
            ),
            (
                "wrong version",
                FakeRepakCli(
                    listing=expected,
                    info=PakInfo(
                        mount_point="../../../",
                        version="V8B",
                        file_count=file_count,
                    ),
                ),
                "version",
            ),
            (
                "wrong file count",
                FakeRepakCli(
                    listing=expected,
                    info=PakInfo(
                        mount_point="../../../",
                        version="V11",
                        file_count=file_count - 1,
                    ),
                ),
                "file count",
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
                self.assertFalse(output.exists())
                leftovers = [
                    path.name
                    for path in self.base.iterdir()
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
                        RepakCli,
                        "pak_info",
                        return_value=PakInfo(
                            "../../../", "V11", len(expected)
                        ),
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
            mock.patch.dict(os.environ, {"PATH": ""}),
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
