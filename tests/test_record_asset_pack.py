from pathlib import Path
import hashlib
import io
import json
import stat
import struct
import sys
import tempfile
import unittest
import warnings
import zipfile
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import (
    AssetBundle,
    BuildError,
    ContractError,
    MemoryAssetSource,
    ModOperation,
    OperationAssetPackHandler,
    OperationHandler,
    build_mod,
    load_staged_build,
    preflight_mod,
    stage_build,
)
from moonanchor.adapters.record import (
    MAX_ASSET_PACK_FILES,
    MAX_ASSET_PACK_FILE_BYTES,
    MAX_ASSET_PACK_TOTAL_BYTES,
    RawAssetPackError,
    RawAssetPackHandler,
    build_mod_bundle,
    load_mod_bundle,
    record_registry,
    verify_mod_bundle,
)
from moonanchor.adapters.record.raw import _read_asset_pack
from tests.test_record_patch_pak import FakeRepakCli

TARGET = "Record/Content/Test"
OP = "raw.asset_pack"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def make_zip(entries, compression=zipfile.ZIP_DEFLATED):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as archive:
        for name, data in entries:
            if isinstance(name, zipfile.ZipInfo):
                archive.writestr(name, data)
            else:
                archive.writestr(name, data)
    return buffer.getvalue()


def write_mod(base, entries, *, mod_id="asset-pack", payload_name="raw/pack.zip",
              target=TARGET, compression=zipfile.ZIP_DEFLATED, extra_ops=()):
    root = Path(base)
    (root / "content").mkdir(parents=True, exist_ok=True)
    (root / "content" / "notes.json").write_text(
        json.dumps({"title": "Saber pack", "description": "Opaque asset pack."}),
        encoding="utf-8",
    )
    payload_dir = (root / payload_name).parent
    payload_dir.mkdir(parents=True, exist_ok=True)
    payload = make_zip(entries, compression)
    (root / payload_name).write_bytes(payload)
    manifest = {
        "format_version": "1.2.0",
        "id": mod_id,
        "content": ["content/notes.json"],
        "payloads": [
            {
                "path": payload_name,
                "sha256": sha256(payload),
                "size": len(payload),
            }
        ],
        "operations": [
            {
                "op": OP,
                "target": target,
                "params": {"payload": payload_name},
            },
            *extra_ops,
        ],
    }
    manifest_path = root / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_path, payload


class RawAssetPackHandlerTests(unittest.TestCase):
    def setUp(self):
        self.handler = RawAssetPackHandler()
        self.payload = make_zip([
            ("Sub/A.uasset", b"uasset"),
            ("Sub/A.uexp", b"uexp"),
        ])
        self.operation = ModOperation(
            OP, TARGET, {"payload": "raw/pack.zip"}
        )

    def test_handler_is_registered_and_satisfies_optional_protocol(self):
        self.assertIn("raw.asset_pack", record_registry().operation_ids)
        self.assertIsInstance(self.handler, OperationHandler)
        self.assertIsInstance(self.handler, OperationAssetPackHandler)
        self.assertEqual(self.handler.api_version, 1)
        self.assertEqual(self.handler.codec_id, "record.raw")
        for label, operation in (
            ("not an operation", {"op": OP}),
            ("wrong op", ModOperation("raw.replace_asset", TARGET, {"payload": "raw/pack.zip"})),
            ("missing payload", ModOperation(OP, TARGET, {})),
            ("unknown param", ModOperation(OP, TARGET, {"payload": "raw/pack.zip", "extra": 1})),
            ("non-string payload", ModOperation(OP, TARGET, {"payload": 5})),
            ("unsafe payload", ModOperation(OP, TARGET, {"payload": "../pack.zip"})),
        ):
            with self.subTest(label=label):
                with self.assertRaises(ContractError):
                    self.handler.validate(operation)
        with self.assertRaises(ContractError):
            self.handler.apply(None, self.operation)

    def test_handler_requires_declared_bytes_and_valid_zip(self):
        self.handler.validate(self.operation)
        self.assertEqual(self.handler.conflict_key(self.operation), "asset pack")
        with self.assertRaises(ContractError) as ctx:
            self.handler.apply_asset_pack(self.operation, {})
        self.assertIn("not declared", str(ctx.exception))
        with self.assertRaises(ContractError):
            self.handler.apply_asset_pack(self.operation, {"raw/pack.zip": "text"})
        with self.assertRaises(ContractError) as ctx:
            self.handler.apply_asset_pack(self.operation, {"raw/pack.zip": b"not-a-zip"})
        self.assertIn("not a valid ZIP", str(ctx.exception))
        files = self.handler.apply_asset_pack(
            self.operation, {"raw/pack.zip": self.payload}
        )
        self.assertEqual(files, {"Sub/A.uasset": b"uasset", "Sub/A.uexp": b"uexp"})

    def test_archive_rejects_unsafe_or_unsupported_entries(self):
        bad_cases = {
            "traversal": [("../evil.bin", b"x")],
            "absolute": [("/abs.bin", b"x")],
            "duplicate": [("A.bin", b"x"), ("A.bin", b"y")],
            "case-collision": [("A.bin", b"x"), ("a.bin", b"y")],
            "empty": [],
            "directory-only": [("Only/", b"")],
        }
        for label, entries in bad_cases.items():
            with self.subTest(label=label):
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    data = make_zip(entries)
                with self.assertRaises(RawAssetPackError):
                    _read_asset_pack(data)
        with self.assertRaises(RawAssetPackError):
            _read_asset_pack(make_zip([("A.bin", b"x")], zipfile.ZIP_BZIP2))
        link = zipfile.ZipInfo("link.bin")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with self.assertRaises(RawAssetPackError):
            _read_asset_pack(make_zip([(link, b"target")]))
        with mock.patch("moonanchor.adapters.record.raw.MAX_ASSET_PACK_FILES", 1):
            with self.assertRaises(RawAssetPackError):
                _read_asset_pack(make_zip([("A.bin", b"x"), ("B.bin", b"y")]))
        with mock.patch("moonanchor.adapters.record.raw.MAX_ASSET_PACK_FILE_BYTES", 2):
            with self.assertRaises(RawAssetPackError):
                _read_asset_pack(make_zip([("A.bin", b"xyz")]))
        with mock.patch("moonanchor.adapters.record.raw.MAX_ASSET_PACK_TOTAL_BYTES", 3):
            with self.assertRaises(RawAssetPackError):
                _read_asset_pack(make_zip([("A.bin", b"xy"), ("B.bin", b"zw")]))
        self.assertGreater(MAX_ASSET_PACK_FILES, 1)
        self.assertGreater(MAX_ASSET_PACK_FILE_BYTES, 2)
        self.assertGreater(MAX_ASSET_PACK_TOTAL_BYTES, 3)

    def test_archive_rejects_encrypted_corrupt_and_unsafe_directory_entries(self):
        data = bytearray(make_zip([("A.bin", b"hello")]))
        local = data.find(b"PK\x03\x04")
        central = data.find(b"PK\x01\x02")
        for position, offset in ((local, 6), (central, 8)):
            flags = struct.unpack_from("<H", data, position + offset)[0]
            struct.pack_into("<H", data, position + offset, flags | 0x1)
        with self.assertRaisesRegex(RawAssetPackError, "encrypted"):
            _read_asset_pack(bytes(data))

        corrupt = bytearray(make_zip([("A.bin", b"hello")]))
        central = corrupt.find(b"PK\x01\x02")
        struct.pack_into("<I", corrupt, central + 16, 0)
        with self.assertRaisesRegex(RawAssetPackError, "cannot read"):
            _read_asset_pack(bytes(corrupt))

        with self.assertRaisesRegex(RawAssetPackError, "unsafe directory entry"):
            _read_asset_pack(make_zip([("../", b""), ("ok.bin", b"x")]))

    def test_archive_end_is_bounded_before_zip_parsing(self):
        data = bytearray(make_zip([("A.bin", b"x")]))
        eocd = data.rfind(b"PK\x05\x06")
        too_many = bytearray(data)
        struct.pack_into("<H", too_many, eocd + 10, MAX_ASSET_PACK_FILES + 1)
        with mock.patch(
            "moonanchor.adapters.record.raw.zipfile.ZipFile",
            side_effect=AssertionError("zip parsed before bounds check"),
        ):
            with self.assertRaisesRegex(RawAssetPackError, "too many entries"):
                _read_asset_pack(bytes(too_many))
        oversized = bytearray(data)
        struct.pack_into("<I", oversized, eocd + 12, 0x7FFFFFFF)
        with mock.patch(
            "moonanchor.adapters.record.raw.zipfile.ZipFile",
            side_effect=AssertionError("zip parsed before bounds check"),
        ):
            with self.assertRaisesRegex(
                RawAssetPackError, "central directory is too large"
            ):
                _read_asset_pack(bytes(oversized))
        missing_zip64 = bytearray(data)
        struct.pack_into("<H", missing_zip64, eocd + 10, 0xFFFF)
        with self.assertRaisesRegex(RawAssetPackError, "ZIP64 end record is missing"):
            _read_asset_pack(bytes(missing_zip64))

    def test_zip64_end_record_is_used_for_bounds(self):
        data = bytearray(make_zip([("A.bin", b"x"), ("B.bin", b"y")]))
        eocd = data.rfind(b"PK\x05\x06")
        directory_size = struct.unpack_from("<I", data, eocd + 12)[0]
        directory_offset = struct.unpack_from("<I", data, eocd + 16)[0]
        record = struct.pack(
            "<4sQ2H2I4Q",
            b"PK\x06\x06",
            44,
            45,
            45,
            0,
            0,
            2,
            2,
            directory_size,
            directory_offset,
        )
        locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, eocd, 1)
        data[eocd:eocd] = record + locator
        zip64_eocd = eocd + len(record) + len(locator)
        struct.pack_into("<H", data, zip64_eocd + 8, 0xFFFF)
        struct.pack_into("<H", data, zip64_eocd + 10, 0xFFFF)
        struct.pack_into("<I", data, zip64_eocd + 12, 0xFFFFFFFF)
        struct.pack_into("<I", data, zip64_eocd + 16, 0xFFFFFFFF)
        self.assertEqual(
            _read_asset_pack(bytes(data)), {"A.bin": b"x", "B.bin": b"y"}
        )

    def test_zip64_bounds_ignore_locator_offset(self):
        data = bytearray(make_zip([("A.bin", b"x")]))
        eocd = data.rfind(b"PK\x05\x06")
        directory_size = struct.unpack_from("<I", data, eocd + 12)[0]
        directory_offset = struct.unpack_from("<I", data, eocd + 16)[0]
        fake = struct.pack(
            "<4sQ2H2I4Q",
            b"PK\x06\x06", 44, 45, 45, 0, 0, 1, 1,
            directory_size, directory_offset,
        )
        real = struct.pack(
            "<4sQ2H2I4Q",
            b"PK\x06\x06", 44, 45, 45, 0, 0,
            MAX_ASSET_PACK_FILES + 1, MAX_ASSET_PACK_FILES + 1,
            directory_size, directory_offset,
        )
        locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, eocd, 1)
        data[eocd:eocd] = fake + real + locator
        zip64_eocd = eocd + len(fake) + len(real) + len(locator)
        for offset, value, fmt in (
            (8, 0xFFFF, "<H"),
            (10, 0xFFFF, "<H"),
            (12, 0xFFFFFFFF, "<I"),
            (16, 0xFFFFFFFF, "<I"),
        ):
            struct.pack_into(fmt, data, zip64_eocd + offset, value)
        with mock.patch(
            "moonanchor.adapters.record.raw.zipfile.ZipFile",
            side_effect=AssertionError("zip parsed before bounds check"),
        ):
            with self.assertRaisesRegex(RawAssetPackError, "too many entries"):
                _read_asset_pack(bytes(data))

    def test_directory_entries_are_ignored_when_safe(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("Sub/", b"")
            archive.writestr("Sub/A.bin", b"data")
        self.assertEqual(_read_asset_pack(buffer.getvalue()), {"Sub/A.bin": b"data"})


class RawAssetPackBuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.source = MemoryAssetSource({
            "Record/Content/Other.uasset": AssetBundle({"Other.uasset": b"other"}),
        })
        self.registry = record_registry()

    def test_build_preflight_stage_files_under_target_prefix(self):
        manifest, _payload = write_mod(
            self.base / "source",
            [("Sub/A.uasset", b"uasset"), ("Sub/A.uexp", b"uexp")],
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertEqual(len(result.outputs), 1)
        output = result.outputs[0]
        self.assertEqual(output.target, TARGET)
        self.assertTrue(output.changed)
        self.assertEqual(output.codec_id, "record.raw")
        self.assertEqual(
            [item.path for item in output.files],
            [TARGET + "/Sub/A.uasset", TARGET + "/Sub/A.uexp"],
        )
        self.assertEqual(
            [item.data for item in output.files], [b"uasset", b"uexp"]
        )
        self.assertEqual(result.diagnostics[0].changed, True)
        self.assertEqual(
            result.diagnostics[0].description, "asset pack: 2 file(s), 10 bytes"
        )
        report = result.report()
        self.assertIn("raw.asset_pack", report)
        self.assertIn(TARGET + "/Sub/A.uasset", report)

        preflight = preflight_mod(manifest, self.source, self.registry)
        self.assertEqual(len(preflight.targets), 1)
        self.assertEqual(preflight.targets[0].target, TARGET)
        self.assertTrue(preflight.targets[0].changed)
        self.assertIn("asset pack: 2 file(s), 10 bytes", preflight.report())

        stage = stage_build(result, self.base / "stage")
        loaded = load_staged_build(stage)
        self.assertEqual([item.path for item in loaded.files], [item.path for item in result.files])
        self.assertTrue(all(item.changed for item in loaded.files))
        self.assertEqual(
            (stage / "files" / TARGET / "Sub" / "A.uexp").read_bytes(), b"uexp"
        )

    def test_build_rejects_undeclared_payload_and_bad_archives(self):
        manifest, _payload = write_mod(
            self.base / "source",
            [("Sub/A.uasset", b"uasset")],
        )
        document = json.loads(manifest.read_text(encoding="utf-8"))
        document["operations"][0]["params"]["payload"] = "raw/other.zip"
        manifest.write_text(json.dumps(document), encoding="utf-8")
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        self.assertIn("not declared", str(ctx.exception))

        manifest, _payload = write_mod(
            self.base / "badzip",
            [("Sub/A.uasset", b"uasset")],
        )
        payload = manifest.parent / "raw" / "pack.zip"
        payload.write_bytes(b"not-a-zip")
        document = json.loads(manifest.read_text(encoding="utf-8"))
        document["payloads"][0]["sha256"] = sha256(payload.read_bytes())
        document["payloads"][0]["size"] = payload.stat().st_size
        manifest.write_text(json.dumps(document), encoding="utf-8")
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        self.assertIn("not a valid ZIP", str(ctx.exception))

    def test_build_rejects_staged_path_collision_with_single_target_operation(self):
        existing = "Record/Content/Test/Existing.uasset"
        source = MemoryAssetSource({
            "Record/Content/Other.uasset": AssetBundle({"Other.uasset": b"other"}),
            existing: AssetBundle({"Existing.uasset": b"old"}),
        })
        manifest, _payload = write_mod(
            self.base / "collision",
            [("Existing.uasset", "new"), ("Existing.uexp", "uexp")],
            payload_name="raw/collision.zip",
            extra_ops=[
                {
                    "op": "raw.replace_asset",
                    "target": existing,
                    "params": {
                        "files": {
                            "Existing.uasset": "raw/Existing.uasset",
                        }
                    },
                }
            ],
        )
        # Declare the raw replace payload too.
        document = json.loads(manifest.read_text(encoding="utf-8"))
        raw_payload = manifest.parent / "raw" / "Existing.uasset"
        raw_payload.write_bytes(b"replacement")
        document["payloads"].append({
            "path": "raw/Existing.uasset",
            "sha256": sha256(b"replacement"),
            "size": len(b"replacement"),
        })
        manifest.write_text(json.dumps(document), encoding="utf-8")
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, source, self.registry)
        self.assertIn("duplicate or case-colliding staged output path", str(ctx.exception))

    def test_duplicate_pack_on_same_target_and_mixed_targets_are_rejected(self):
        manifest, _payload = write_mod(
            self.base / "dup",
            [("A.bin", b"x")],
        )
        second = manifest.parent / "raw" / "pack2.zip"
        second.write_bytes(_payload)
        document = json.loads(manifest.read_text(encoding="utf-8"))
        document["payloads"].append({
            "path": "raw/pack2.zip",
            "sha256": sha256(_payload),
            "size": len(_payload),
        })
        document["operations"].append({
            "op": OP,
            "target": TARGET,
            "params": {"payload": "raw/pack2.zip"},
        })
        manifest.write_text(json.dumps(document), encoding="utf-8")
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        self.assertIn("conflicting operations", str(ctx.exception))

        existing = "Record/Content/Test/Existing.uasset"
        source = MemoryAssetSource({
            existing: AssetBundle({"Existing.uasset": b"old"}),
        })
        manifest, _payload = write_mod(
            self.base / "mixed",
            [("Existing.uasset", b"new")],
            target=TARGET,
            extra_ops=[{
                "op": "raw.replace_asset",
                "target": TARGET,
                "params": {"files": {"Existing.uasset": "raw/Existing.uasset"}},
            }],
        )
        document = json.loads(manifest.read_text(encoding="utf-8"))
        raw_payload = manifest.parent / "raw" / "Existing.uasset"
        raw_payload.write_bytes(b"replacement")
        document["payloads"].append({
            "path": "raw/Existing.uasset",
            "sha256": sha256(b"replacement"),
            "size": len(b"replacement"),
        })
        manifest.write_text(json.dumps(document), encoding="utf-8")
        with self.assertRaises(BuildError):
            build_mod(manifest, source, self.registry)

    def test_build_rejects_existing_asset_file_as_pack_prefix(self):
        source = MemoryAssetSource({
            TARGET: AssetBundle({"Test.uasset": b"old"}),
        })
        manifest, _payload = write_mod(
            self.base / "existing",
            [("A.bin", b"x")],
        )
        with self.assertRaisesRegex(
            BuildError, "cannot be used as an asset pack prefix"
        ):
            build_mod(manifest, source, self.registry)

    def test_build_rejects_nested_output_collisions(self):
        manifest, _payload = write_mod(
            self.base / "nested",
            [("A", b"x"), ("A/B", b"y")],
        )
        with self.assertRaisesRegex(BuildError, "collides with a directory"):
            build_mod(manifest, self.source, self.registry)

        first = self.base / "first"
        manifest, payload = write_mod(
            first,
            [("Sub/A.bin", b"x")],
            payload_name="raw/first.zip",
        )
        second = self.base / "second"
        second_manifest, second_payload = write_mod(
            second,
            [("a.bin", b"y")],
            payload_name="raw/second.zip",
            target=TARGET + "/Sub",
        )
        document = json.loads(manifest.read_text(encoding="utf-8"))
        document["payloads"][0]["sha256"] = sha256(payload)
        document["payloads"][0]["size"] = len(payload)
        document["payloads"].append({
            "path": "raw/second.zip",
            "sha256": sha256(second_payload),
            "size": len(second_payload),
        })
        second_document = json.loads(second_manifest.read_text(encoding="utf-8"))
        document["operations"].append(second_document["operations"][0])
        (first / "raw" / "second.zip").write_bytes(second_payload)
        manifest.write_text(json.dumps(document), encoding="utf-8")
        with self.assertRaisesRegex(
            BuildError, "duplicate or case-colliding staged output path"
        ):
            build_mod(manifest, self.source, self.registry)

    def test_patch_pak_and_bundle_include_all_pack_files(self):
        manifest, _payload = write_mod(
            self.base / "source",
            [("Sub/A.uasset", b"uasset"), ("Sub/A.uexp", b"uexp")],
        )
        result = build_mod(manifest, self.source, self.registry)
        stage = stage_build(result, self.base / "stage")
        loaded = load_staged_build(stage)
        repak = FakeRepakCli(write_bytes=b"fake pak bytes")
        # Build a deterministic fake pak whose reported hashes match the staged files.
        from moonanchor.adapters.record import build_patch_pak

        pak = build_patch_pak(loaded, self.base / "out.pak", repak)
        self.assertEqual(len(pak.files), 2)
        self.assertEqual(repak.input_files, {
            TARGET + "/Sub/A.uasset": b"uasset",
            TARGET + "/Sub/A.uexp": b"uexp",
        })
        output = self.base / "asset-pack.moonmod"
        bundle = build_mod_bundle(loaded, manifest, output, repak)
        self.assertEqual(bundle.mod_id, "asset-pack")
        loaded_bundle = load_mod_bundle(output)
        self.assertEqual(loaded_bundle.mod_id, "asset-pack")
        self.assertEqual(len(loaded_bundle.source_payloads), 1)
        payload = verify_mod_bundle(loaded_bundle, repak)
        self.assertTrue(payload.files)


if __name__ == "__main__":
    unittest.main()
