from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest import mock
import warnings
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import load_staged_build
from moonanchor import ProcessCheckError, cli as cli_module
from moonanchor.adapters.record import (
    BUNDLE_FORMAT_VERSION,
    BUNDLE_PROFILE,
    BUNDLE_SUFFIX,
    BundleError,
    ModBundle,
    PakInfo,
    RECORD_PAK_MOUNT_POINT,
    RECORD_PAK_VERSION,
    RepakCli,
    build_mod_bundle,
    load_mod_bundle,
    verify_mod_bundle,
)
from moonanchor.adapters.record import bundle as bundle_module


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def write_stage(base, *, mod_id="bundle-mod", data=b"staged data", format_version="1.1.0"):
    stage = base / "stage"
    path = "Record/Content/Test/New.uasset"
    target = path
    destination = stage / "files" / path
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)
    document = {
        "version": 2,
        "mod_id": mod_id,
        "format_version": format_version,
        "files": [
            {
                "path": path,
                "target": target,
                "sha256": sha256(data),
                "size": len(data),
                "changed": True,
            }
        ],
    }
    (stage / "build.json").write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return stage, load_staged_build(stage), path, sha256(data)


def write_manifest(
    base,
    *,
    mod_id="bundle-mod",
    format_version="1.1.0",
    content=("content/notes.json",),
    contents=None,
):
    root = base / "source"
    root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "format_version": format_version,
        "id": mod_id,
        "content": list(content),
    }
    if format_version == "1.1.0":
        manifest["operations"] = [
            {
                "op": "datatable.set_cell",
                "target": "Record/Content/Test/New.uasset",
                "params": {"row": "Row", "property": "Col", "value": 1},
            }
        ]
    for name in content:
        data = (contents or {}).get(name, b'{"title":"Title","description":"Description"}')
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    manifest_path = root / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_path


class FakeRepak(RepakCli):
    def __init__(self, staged_path, staged_sha, pak_bytes=b"bundle pak bytes"):
        super().__init__("fake-repak")
        self.staged_path = staged_path
        self.staged_sha = staged_sha
        self.pak_bytes = pak_bytes
        self.pack_calls = 0
        self.info_calls = 0
        self.hash_calls = 0

    def pack_directory(self, input_dir, output_pak, **kwargs):
        self.pack_calls += 1
        Path(output_pak).write_bytes(self.pak_bytes)
        return Path(output_pak)

    def pak_info(self, pak_path):
        self.info_calls += 1
        return PakInfo(RECORD_PAK_MOUNT_POINT, RECORD_PAK_VERSION, 1)

    def hash_list(self, pak_path):
        self.hash_calls += 1
        return {self.staged_path: self.staged_sha}


def read_archive_entries(path):
    with zipfile.ZipFile(path, "r") as archive:
        return [
            (info.filename, archive.read(info))
            for info in archive.infolist()
        ]


def write_archive_entries(path, entries):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with zipfile.ZipFile(path, "w") as archive:
            for name, data in entries:
                archive.writestr(name, data)


def rewrite_as_zip64(data, entries):
    eocd = data[-22:]
    if eocd[:4] != b"PK\x05\x06":
        raise AssertionError("missing EOCD")
    fields = struct.unpack("<4sHHHHIIH", eocd)
    comment_size = fields[-1]
    comment = data[len(data) - comment_size :]
    zip64_offset = len(data) - 22
    zip64 = struct.pack(
        "<4sQ2H2I4Q",
        b"PK\x06\x06",
        44,
        45,
        45,
        0,
        0,
        entries,
        entries,
        fields[5],
        fields[6],
    )
    locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, zip64_offset, 1)
    sentinel = struct.pack(
        "<4sHHHHIIH",
        b"PK\x05\x06",
        0,
        0,
        0xFFFF,
        0xFFFF,
        0xFFFFFFFF,
        0xFFFFFFFF,
        comment_size,
    )
    return data[:-22] + zip64 + locator + sentinel + comment


def replace_entry(entries, name, transform):
    replaced = []
    for entry_name, data in entries:
        if entry_name == name:
            data = transform(data)
        replaced.append((entry_name, data))
    return replaced


class ModBundleBuildAndLoadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)

    def make_bundle(self, *, mod_id="bundle-mod", data=b"staged data", pak_bytes=b"bundle pak bytes"):
        self.stage, self.staged, self.staged_path, self.staged_sha = write_stage(
            self.base, mod_id=mod_id, data=data
        )
        self.manifest_path = write_manifest(self.base, mod_id=mod_id)
        self.repak = FakeRepak(self.staged_path, self.staged_sha, pak_bytes)
        self.output = self.base / "dist" / "bundle-mod.moonmod"
        result = build_mod_bundle(
            self.staged, self.manifest_path, self.output, self.repak
        )
        return result

    def test_build_bundle_is_deterministic_and_loads(self):
        result = self.make_bundle()
        self.assertEqual(result.mod_id, "bundle-mod")
        self.assertEqual(result.profile, BUNDLE_PROFILE)
        self.assertEqual(result.manifest_format_version, "1.1.0")
        self.assertEqual(result.pak_sha256, sha256(b"bundle pak bytes"))
        self.assertEqual(result.pak_size, len(b"bundle pak bytes"))
        self.assertEqual(result.pak_version, RECORD_PAK_VERSION)
        self.assertEqual(result.mount_point, RECORD_PAK_MOUNT_POINT)
        self.assertEqual(result.archive_sha256, sha256(self.output.read_bytes()))
        self.assertEqual(result.archive_size, self.output.stat().st_size)
        self.assertEqual(
            [item.path for item in result.source_files],
            ["source/files/content/notes.json"],
        )
        self.assertNotIn("bundle pak bytes", repr(result))
        self.assertEqual(self.repak.pack_calls, 1)
        self.assertEqual(self.repak.info_calls, 1)
        self.assertEqual(self.repak.hash_calls, 1)

        entries = read_archive_entries(self.output)
        self.assertEqual(
            [name for name, _data in entries],
            [
                "bundle.json",
                "payload/bundle-mod.pak",
                "source/files/content/notes.json",
                "source/manifest.json",
            ],
        )
        with zipfile.ZipFile(self.output, "r") as archive:
            for info in archive.infolist():
                self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))
                self.assertEqual(info.compress_type, zipfile.ZIP_STORED)

        second = self.base / "dist" / "second.moonmod"
        build_mod_bundle(self.staged, self.manifest_path, second, self.repak)
        self.assertEqual(self.output.read_bytes(), second.read_bytes())
        self.assertEqual(
            sorted(path.name for path in self.output.parent.iterdir()),
            ["bundle-mod.moonmod", "second.moonmod"],
        )

        loaded = load_mod_bundle(self.output)
        self.assertIsInstance(loaded, ModBundle)
        self.assertEqual(loaded.mod_id, result.mod_id)
        self.assertEqual(loaded.archive_sha256, result.archive_sha256)
        self.assertEqual(loaded.source_files, result.source_files)
        self.assertEqual(loaded.pak_data, b"bundle pak bytes")
        self.assertEqual(loaded.profile, BUNDLE_PROFILE)

        payload = verify_mod_bundle(loaded, self.repak)
        self.assertEqual(payload.mod_id, "bundle-mod")
        self.assertEqual(payload.files[0].path, "Record/Content/Paks/bundle-mod_P.pak")
        self.assertEqual(payload.files[0].data, b"bundle pak bytes")
        self.assertFalse(payload.allow_replace)
        self.assertEqual(self.repak.pack_calls, 2)
        self.assertEqual(self.repak.info_calls, 3)
        self.assertEqual(self.repak.hash_calls, 3)

    def test_bundle_supports_format_1_0_0_and_nested_source(self):
        self.stage, self.staged, path, digest = write_stage(
            self.base, format_version="1.0.0"
        )
        manifest = write_manifest(
            self.base,
            format_version="1.0.0",
            content=("content/notes.json", "content/sub/more.json"),
            contents={
                "content/notes.json": b'{"title":"One","description":"First"}',
                "content/sub/more.json": b'{"title":"Two","description":"Second"}',
            },
        )
        output = self.base / "format-1.moonmod"
        repak = FakeRepak(path, digest)
        result = build_mod_bundle(self.staged, manifest, output, repak)
        self.assertEqual(result.manifest_format_version, "1.0.0")
        self.assertEqual(len(result.source_files), 2)
        loaded = load_mod_bundle(output)
        self.assertEqual(loaded.manifest_format_version, "1.0.0")
        self.assertEqual(
            [item.path for item in loaded.source_files],
            [
                "source/files/content/notes.json",
                "source/files/content/sub/more.json",
            ],
        )

    def test_build_enforces_size_caps_and_recursion_errors(self):
        pak_bytes = b"123456789"
        stage, staged, staged_path, staged_sha = write_stage(
            self.base / "cap-pak"
        )
        manifest = write_manifest(self.base / "cap-pak")
        repak = FakeRepak(staged_path, staged_sha, pak_bytes)
        with mock.patch.object(bundle_module, "_MAX_PAK_BYTES", len(pak_bytes) - 1):
            output = self.base / "too-big-pak.moonmod"
            with self.assertRaises(BundleError) as ctx:
                build_mod_bundle(staged, manifest, output, repak)
            self.assertIn("too large", str(ctx.exception))
            self.assertFalse(output.exists())

        stage, staged, staged_path, staged_sha = write_stage(
            self.base / "cap-archive"
        )
        manifest = write_manifest(self.base / "cap-archive")
        repak = FakeRepak(staged_path, staged_sha, pak_bytes)
        output = self.base / "too-big-archive.moonmod"
        with mock.patch.object(bundle_module, "_MAX_ARCHIVE_BYTES", 1):
            with self.assertRaises(BundleError) as ctx:
                build_mod_bundle(staged, manifest, output, repak)
        self.assertIn("too large", str(ctx.exception))
        self.assertFalse(output.exists())
        self.assertEqual(list(output.parent.glob(".moonanchor-bundle-*")), [])

        raw_manifest = (
            '{"format_version":"1.1.0","id":"bundle-mod",'
            '"content":["content/notes.json"],"operations":['
            '{"op":"datatable.set_cell",'
            '"target":"Record/Content/Test/New.uasset",'
            '"params":{"x":'
            + "[" * 1500
            + "]" * 1500
            + "}}]}"
        ).encode("utf-8")
        deep_root = self.base / "deep-op"
        content = deep_root / "content" / "notes.json"
        content.parent.mkdir(parents=True)
        content.write_bytes(b'{"title":"Title","description":"Description"}')
        deep_manifest = deep_root / "manifest.json"
        deep_manifest.write_bytes(raw_manifest)
        with self.assertRaises(BundleError):
            build_mod_bundle(
                staged,
                deep_manifest,
                self.base / "deep-op.moonmod",
                repak,
            )

    def test_build_bundle_rejects_bad_outputs_and_manifest(self):
        self.make_bundle()
        with self.assertRaises(BundleError):
            build_mod_bundle(
                self.staged,
                self.manifest_path,
                self.output,
                self.repak,
            )
        with self.assertRaises(BundleError) as ctx:
            build_mod_bundle(
                self.staged,
                self.manifest_path,
                self.base / "wrong.zip",
                self.repak,
            )
        self.assertIn(".moonmod", str(ctx.exception))
        with self.assertRaises(BundleError):
            build_mod_bundle(
                self.staged,
                self.manifest_path,
                self.stage / "inside.moonmod",
                self.repak,
            )
        other = write_manifest(self.base / "other", mod_id="other-mod")
        with self.assertRaises(BundleError) as ctx:
            build_mod_bundle(
                self.staged,
                other,
                self.base / "mismatch.moonmod",
                self.repak,
            )
        self.assertIn("mod id", str(ctx.exception))
        with self.assertRaises(BundleError):
            build_mod_bundle(
                self.staged, self.base / "missing.json", self.base / "x.moonmod", self.repak
            )
        with self.assertRaises(BundleError):
            build_mod_bundle(
                "not-a-stage",
                self.manifest_path,
                self.base / "y.moonmod",
                self.repak,
            )
        with self.assertRaises(BundleError):
            build_mod_bundle(
                self.staged,
                self.manifest_path,
                self.base / "z.moonmod",
                object(),
            )
        self.assertTrue((self.base / "dist" / "bundle-mod.moonmod").is_file())


class ModBundleValidationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.stage, self.staged, self.staged_path, self.staged_sha = write_stage(
            self.base
        )
        self.manifest_path = write_manifest(self.base)
        self.repak = FakeRepak(self.staged_path, self.staged_sha)
        self.bundle_path = self.base / "source.moonmod"
        build_mod_bundle(
            self.staged, self.manifest_path, self.bundle_path, self.repak
        )
        self.entries = read_archive_entries(self.bundle_path)

    def mutate(self, entries, name="tampered.moonmod"):
        target = self.base / name
        write_archive_entries(target, entries)
        return target

    def metadata(self, entries):
        for name, data in entries:
            if name == "bundle.json":
                return json.loads(data.decode("utf-8"))
        raise AssertionError("no bundle.json")

    def set_metadata(self, entries, document):
        raw = json.dumps(document, indent=2, sort_keys=True).encode("utf-8")
        return replace_entry(entries, "bundle.json", lambda _data: raw)

    def test_tampered_hashes_and_members_are_rejected(self):
        cases = []
        pak = replace_entry(
            self.entries,
            "payload/bundle-mod.pak",
            lambda data: data[:-1] + b"X",
        )
        cases.append(("pak tampered", pak))
        metadata = self.metadata(self.entries)
        metadata["pak"]["sha256"] = "0" * 64
        cases.append(
            ("pak metadata hash", self.set_metadata(self.entries, metadata))
        )
        source = replace_entry(
            self.entries,
            "source/files/content/notes.json",
            lambda _data: b'{"title":"Evil","description":"Changed"}',
        )
        cases.append(("source tampered", source))
        manifest = replace_entry(
            self.entries,
            "source/manifest.json",
            lambda data: data.replace(b"bundle-mod", b"other-mod"),
        )
        cases.append(("manifest tampered", manifest))
        cases.append(("missing member", self.entries[:-1]))
        cases.append(
            (
                "extra member",
                self.entries + [("payload/extra.txt", b"extra")],
            )
        )
        cases.append(
            (
                "traversal member",
                self.entries + [("../evil.txt", b"evil")],
            )
        )
        duplicate = self.entries + [self.entries[0]]
        cases.append(("duplicate member", duplicate))
        for label, entries in cases:
            with self.subTest(label=label):
                path = self.mutate(entries, f"{label.replace(' ', '-')}.moonmod")
                with self.assertRaises(BundleError):
                    load_mod_bundle(path)

    def test_metadata_schema_and_compatibility_errors(self):
        metadata = self.metadata(self.entries)
        changes = (
            ("bundle_version", 2, "unsupported bundle format version"),
            ("profile", "other.pc", "unsupported bundle profile"),
            ("mod_id", "Other Mod", "invalid bundle mod id"),
            ("manifest_format_version", "9.9.9", "unsupported bundle manifest"),
        )
        for key, value, needle in changes:
            with self.subTest(key=key):
                changed = self.metadata(self.entries)
                changed[key] = value
                path = self.mutate(
                    self.set_metadata(self.entries, changed), f"{key}.moonmod"
                )
                with self.assertRaises(BundleError) as ctx:
                    load_mod_bundle(path)
                self.assertIn(needle, str(ctx.exception))

        for key, value, needle in (
            ("version", "V10", "unsupported bundle pak version"),
            ("mount_point", "../../../Other/", "unsupported bundle pak mount"),
            ("path", "payload/evil.pak", "does not match"),
            ("sha256", "bad", "sha256"),
            ("size", 10**12, "size"),
        ):
            with self.subTest(pak_key=key):
                changed = self.metadata(self.entries)
                changed["pak"][key] = value
                path = self.mutate(
                    self.set_metadata(self.entries, changed), f"pak-{key}.moonmod"
                )
                with self.assertRaises(BundleError) as ctx:
                    load_mod_bundle(path)
                self.assertIn(needle, str(ctx.exception))

        changed = self.metadata(self.entries)
        changed["extra"] = True
        path = self.mutate(self.set_metadata(self.entries, changed), "extra-key.moonmod")
        with self.assertRaises(BundleError):
            load_mod_bundle(path)

        changed = self.metadata(self.entries)
        changed["source"]["files"][0]["path"] = "source/files/other.json"
        path = self.mutate(
            self.set_metadata(self.entries, changed), "source-path.moonmod"
        )
        with self.assertRaises(BundleError):
            load_mod_bundle(path)

    def test_unsupported_compression_and_deep_json_are_rejected(self):
        target = self.base / "lzma.moonmod"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with zipfile.ZipFile(target, "w") as archive:
                for name, data in self.entries:
                    if name == "source/files/content/notes.json":
                        archive.writestr(
                            name, data, compress_type=zipfile.ZIP_LZMA
                        )
                    else:
                        archive.writestr(name, data)
        with self.assertRaises(BundleError) as ctx:
            load_mod_bundle(target)
        self.assertIn("unsupported compression", str(ctx.exception))

        deep = b'{"x":' + b"[" * 50000 + b"]" * 50000 + b"}"
        path = self.mutate(
            replace_entry(self.entries, "bundle.json", lambda _data: deep),
            "deep.moonmod",
        )
        with self.assertRaises(BundleError):
            load_mod_bundle(path)

    def test_invalid_manifest_operations_are_rejected(self):
        cases = (
            (
                "bad-op",
                {
                    "op": "BAD OP!",
                    "target": "Record/Content/Test/New.uasset",
                    "params": {},
                },
            ),
            (
                "bad-target",
                {
                    "op": "datatable.set_cell",
                    "target": "../../evil\\path",
                    "params": {},
                },
            ),
            (
                "nan-params",
                {
                    "op": "datatable.set_cell",
                    "target": "Record/Content/Test/New.uasset",
                    "params": {"x": float("nan")},
                },
            ),
        )
        for label, operation in cases:
            with self.subTest(label=label):
                document = {
                    "format_version": "1.1.0",
                    "id": "bundle-mod",
                    "content": ["content/notes.json"],
                    "operations": [operation],
                }
                raw = json.dumps(document).encode("utf-8")
                entries = replace_entry(
                    self.entries,
                    "source/manifest.json",
                    lambda _data: raw,
                )
                metadata = self.metadata(entries)
                metadata["source"]["manifest"]["sha256"] = sha256(raw)
                metadata["source"]["manifest"]["size"] = len(raw)
                path = self.mutate(
                    self.set_metadata(entries, metadata),
                    f"operation-{label}.moonmod",
                )
                with self.assertRaises(BundleError):
                    load_mod_bundle(path)

    def test_posix_fifo_and_symlink_are_rejected(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("FIFO test requires POSIX mkfifo")
        fifo = self.base / "fifo.moonmod"
        os.mkfifo(fifo)
        with self.assertRaises(BundleError) as ctx:
            load_mod_bundle(fifo)
        self.assertIn("regular file", str(ctx.exception))
        link = self.base / "link.moonmod"
        os.symlink(self.bundle_path, link)
        with self.assertRaises(BundleError) as ctx:
            load_mod_bundle(link)
        self.assertIn("link", str(ctx.exception))

    def test_pak_size_cap_is_enforced(self):
        metadata = self.metadata(self.entries)
        metadata["pak"]["size"] = bundle_module._MAX_PAK_BYTES + 1
        path = self.mutate(
            self.set_metadata(self.entries, metadata), "too-big.moonmod"
        )
        with self.assertRaises(BundleError) as ctx:
            load_mod_bundle(path)
        self.assertIn("size", str(ctx.exception))

    def test_manifest_consistency_and_malformed_archives(self):
        changed_manifest = replace_entry(
            self.entries,
            "source/manifest.json",
            lambda data: json.dumps(
                {
                    "format_version": "1.1.0",
                    "id": "bundle-mod",
                    "content": ["content/other.json"],
                    "operations": [
                        {
                            "op": "datatable.set_cell",
                            "target": "Record/Content/Test/New.uasset",
                            "params": {"row": "Row", "property": "Col", "value": 1},
                        }
                    ],
                }
            ).encode("utf-8"),
        )
        metadata = self.metadata(self.entries)
        metadata["source"]["manifest"]["sha256"] = sha256(
            dict(changed_manifest)["source/manifest.json"]
        )
        metadata["source"]["manifest"]["size"] = len(
            dict(changed_manifest)["source/manifest.json"]
        )
        path = self.mutate(
            self.set_metadata(changed_manifest, metadata),
            "manifest-mismatch.moonmod",
        )
        with self.assertRaises(BundleError) as ctx:
            load_mod_bundle(path)
        self.assertIn("source files do not match", str(ctx.exception))

        with self.assertRaises(BundleError):
            write_archive_entries(
                self.base / "dupe-key.moonmod",
                replace_entry(
                    self.entries,
                    "bundle.json",
                    lambda _data: b'{"bundle_version": 1, "bundle_version": 1}',
                ),
            )
            load_mod_bundle(self.base / "dupe-key.moonmod")

        (self.base / "truncated.moonmod").write_bytes(b"not a zip file")
        with self.assertRaises(BundleError):
            load_mod_bundle(self.base / "truncated.moonmod")
        with self.assertRaises(BundleError):
            load_mod_bundle(self.base / "missing.moonmod")
        with self.assertRaises(BundleError):
            load_mod_bundle(self.base)

    def test_archive_limits_are_checked_before_zipfile_parsing(self):
        many = self.base / "many-members.moonmod"
        with zipfile.ZipFile(many, "w") as archive:
            for index in range(bundle_module._MAX_ARCHIVE_MEMBERS + 1):
                archive.writestr(f"entry-{index}.txt", b"x")
        with mock.patch.object(
            bundle_module.zipfile,
            "ZipFile",
            side_effect=AssertionError("ZipFile constructed"),
        ):
            for label, path in (
                ("many members", many),
                (
                    "zip64 count",
                    self.mutate_zip64(
                        self.entries,
                        bundle_module._MAX_ARCHIVE_MEMBERS + 1,
                        "zip64-count",
                    ),
                ),
                (
                    "central directory",
                    self.bundle_path,
                ),
            ):
                with self.subTest(label=label):
                    if label == "central directory":
                        with mock.patch.object(
                            bundle_module,
                            "_MAX_CENTRAL_DIRECTORY_BYTES",
                            1,
                        ):
                            with self.assertRaises(BundleError) as ctx:
                                load_mod_bundle(path)
                    else:
                        with self.assertRaises(BundleError) as ctx:
                            load_mod_bundle(path)
                    self.assertTrue(
                        "too many archive members" in str(ctx.exception)
                        or "central directory is too large"
                        in str(ctx.exception)
                    )
        valid_zip64 = self.mutate_zip64(
            self.entries, len(self.entries), "valid-zip64"
        )
        loaded = load_mod_bundle(valid_zip64)
        self.assertEqual(loaded.mod_id, "bundle-mod")

    def mutate_zip64(self, entries, member_count, name):
        raw = self.bundle_path.read_bytes()
        target = self.base / f"{name}.moonmod"
        target.write_bytes(rewrite_as_zip64(raw, member_count))
        return target

    def test_verify_rejects_constructed_bad_bundle(self):
        loaded = load_mod_bundle(self.bundle_path)
        bad = ModBundle(
            **{
                **loaded.__dict__,
                "pak_data": b"different pak bytes",
            }
        )
        repak = FakeRepak(self.staged_path, self.staged_sha, pak_bytes=b"different pak bytes")
        with self.assertRaises(BundleError):
            verify_mod_bundle(bad, repak)
        with self.assertRaises(BundleError):
            verify_mod_bundle(loaded, object())
        with self.assertRaises(BundleError):
            verify_mod_bundle(object(), self.repak)


class CliBundleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "game"
        paks = self.root / "Record/Content/Paks"
        paks.mkdir(parents=True)
        (paks / "Record-WindowsNoEditor.pak").write_bytes(b"base pak")
        executable = (
            self.root / "Record/Binaries/Win64/Record-Win64-Shipping.exe"
        )
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b"exe")
        (self.root / "Record/Content/Script.uep").write_bytes(b"uep")
        self.state = self.base / "state"
        self.stage, self.staged, self.staged_path, self.staged_sha = write_stage(
            self.base
        )
        self.manifest = write_manifest(self.base)
        self.pak_bytes = b"bundle pak bytes"
        self.info = PakInfo(RECORD_PAK_MOUNT_POINT, RECORD_PAK_VERSION, 1)

    def run_cli(self, args, *, env=None, ensure=None):
        stdout = io.StringIO()
        stderr = io.StringIO()
        def fake_pack(input_dir, output_pak, **kwargs):
            Path(output_pak).write_bytes(self.pak_bytes)
            return Path(output_pak)

        with (
            mock.patch.dict(os.environ, env or {}, clear=True),
            mock.patch.object(
                RepakCli,
                "pack_directory",
                side_effect=fake_pack,
            ),
            mock.patch.object(RepakCli, "pak_info", return_value=self.info),
            mock.patch.object(
                RepakCli,
                "hash_list",
                return_value={self.staged_path: self.staged_sha},
            ),
            mock.patch.object(
                cli_module, "ensure_game_not_running", side_effect=ensure
            ) as ensure_mock,
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = cli_module.main(args)
        return code, stdout.getvalue(), stderr.getvalue(), ensure_mock

    def test_cli_bundle_then_install_list_status_uninstall(self):
        output = self.base / "dist" / "bundle-mod.moonmod"
        code, stdout, stderr, ensure = self.run_cli(
            [
                "bundle",
                str(self.stage),
                "--manifest",
                str(self.manifest),
                "--output",
                str(output),
                "--repak",
                "fake-repak.exe",
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Bundled bundle-mod", stdout)
        self.assertIn(sha256(output.read_bytes()), stdout)
        self.assertTrue(output.is_file())

        env = {
            "MOONANCHOR_RECORD_DIR": str(self.root),
            "MOONANCHOR_STATE_DIR": str(self.state),
            "MOONANCHOR_REPAK": "fake-repak.exe",
        }
        code, stdout, stderr, ensure = self.run_cli(
            ["install", str(output)], env=env
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Install plan: bundle-mod", stdout)
        self.assertIn("Bundle: bundle-mod", stdout)
        self.assertIn("Dry run", stdout)
        self.assertFalse(self.state.exists())
        ensure.assert_not_called()

        code, stdout, stderr, ensure = self.run_cli(
            ["install", str(output), "--apply"],
            env=env,
            ensure=None,
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Installed bundle-mod", stdout)
        destination = self.root / "Record/Content/Paks/bundle-mod_P.pak"
        self.assertEqual(destination.read_bytes(), self.pak_bytes)
        ensure.assert_called_once()

        code, stdout, stderr, ensure = self.run_cli(["list"], env=env)
        self.assertEqual(code, 0, stderr)
        self.assertIn("Installed mods: 1", stdout)
        self.assertIn("bundle-mod: 1 file(s)", stdout)

        code, stdout, stderr, ensure = self.run_cli(["status"], env=env)
        self.assertEqual(code, 0, stderr)
        self.assertIn("[ok] bundle-mod", stdout)

        destination.write_bytes(b"tampered")
        code, stdout, stderr, ensure = self.run_cli(["status"], env=env)
        self.assertEqual(code, 1)
        self.assertIn("[failed] bundle-mod", stdout)

        destination.write_bytes(self.pak_bytes)
        code, stdout, stderr, ensure = self.run_cli(
            ["uninstall", "bundle-mod", "--apply"], env=env
        )
        self.assertEqual(code, 0, stderr)
        self.assertFalse(destination.exists())

    def test_cli_bundle_errors_are_reported(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            code, stdout, stderr, _ = self.run_cli(
                [
                    "install",
                    str(self.base / "missing.moonmod"),
                    "--game-root",
                    str(self.root),
                    "--state-dir",
                    str(self.state),
                ],
                env={},
            )
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("cannot open mod bundle", stderr)

        output = self.base / "dist" / "bundle-mod.moonmod"
        code, stdout, stderr, _ = self.run_cli(
            [
                "bundle",
                str(self.stage),
                "--manifest",
                str(self.manifest),
                "--output",
                str(output),
                "--repak",
                "fake-repak.exe",
            ]
        )
        self.assertEqual(code, 0, stderr)
        code, stdout, stderr, _ = self.run_cli(
            [
                "install",
                str(output),
                "--game-root",
                str(self.root),
                "--state-dir",
                str(self.state),
                "--repak",
                "fake-repak.exe",
                "--apply",
            ],
            env={"PATH": ""},
            ensure=ProcessCheckError(
                "game appears to be running; close the game before applying\x1b[31m"
            ),
        )
        self.assertEqual(code, 1)
        self.assertIn("game appears to be running", stderr)
        self.assertIn(r"\x1b", stderr)
        self.assertFalse(
            (self.root / "Record/Content/Paks/bundle-mod_P.pak").exists()
        )

    def test_bundle_exports(self):
        namespace = {}
        exec("from moonanchor.adapters.record import *", namespace)
        for name in (
            "BundleError",
            "BundleSourceFile",
            "ModBundle",
            "build_mod_bundle",
            "load_mod_bundle",
            "verify_mod_bundle",
            "BUNDLE_FORMAT_VERSION",
            "BUNDLE_PROFILE",
            "BUNDLE_SUFFIX",
        ):
            self.assertIn(name, namespace)
        self.assertEqual(BUNDLE_SUFFIX, ".moonmod")
        self.assertEqual(BUNDLE_PROFILE, "record.pc")
        self.assertEqual(BUNDLE_FORMAT_VERSION, 1)
        self.assertEqual(bundle_module.BUNDLE_PROFILE, BUNDLE_PROFILE)


if __name__ == "__main__":
    unittest.main()
