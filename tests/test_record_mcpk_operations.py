from dataclasses import replace
import hashlib
import json
from pathlib import Path
import struct
import sys
import tempfile
from types import MappingProxyType
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import (
    API_VERSION,
    AssetBundle,
    BuildError,
    ModOperation,
    OperationConflictHandler,
    OperationDiagnosticHandler,
    OperationHandler,
    OperationPayloadHandler,
    build_mod,
    load_staged_build,
    preflight_mod,
    stage_build,
)
from moonanchor.adapters.record import (
    MAX_MCPK_ARCHIVE_BYTES,
    MAX_MCPK_DIRECTORIES,
    MAX_MCPK_FILES,
    MAX_SCRIPT_ARCHIVE_BYTES,
    McpkArchive,
    McpkCodec,
    McpkDirectory,
    McpkError,
    McpkFile,
    McpkOperationError,
    McpkReplaceEntryHandler,
    SCRIPT_ARCHIVE_TARGET,
    record_registry,
)
from moonanchor.adapters.record import mcpk as mcpk_module
from moonanchor.conformance import MemoryAssetSource, check_codec_roundtrip
from moonanchor.manifest import MAX_PAYLOAD_BYTES
from tests.test_record_codecs import build_mcpk

OP = "mcpk.replace_entry"
CODEC = "record.mcpk"
MCPK_FILE = "Script.uep"
ORIGINAL = build_mcpk()


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def make_op(params=None, *, target=SCRIPT_ARCHIVE_TARGET, op_name=OP):
    if params is None:
        params = {
            "dir_hash": 1,
            "name_hash": 0x101,
            "payload": "raw/script.bin",
            "expected_stored_size": 3,
        }
    return ModOperation(op_name, target, params)


def pack_mcpk(directories, *, tag_a=0x6F8CF000, tag_b=0x427A2103):
    directory_records = []
    file_records = []
    payload = bytearray()
    slot = 0
    for dir_hash, files in directories:
        start_slot = slot
        for name_hash, raw_size, data in files:
            file_records.append(
                (name_hash, len(payload), len(data), raw_size)
            )
            payload.extend(data)
            slot += 1
        directory_records.append(
            (dir_hash, start_slot * 16, len(files))
        )
    header_size = 24
    directory_offset = header_size
    file_offset = directory_offset + len(directory_records) * 12
    data_start = file_offset + slot * 16
    return b"".join(
        (
            struct.pack(
                "<4sIIIII",
                b"MCPK",
                tag_a,
                tag_b,
                directory_offset,
                file_offset,
                data_start,
            ),
            b"".join(
                struct.pack("<III", *record)
                for record in directory_records
            ),
            b"".join(
                struct.pack("<IIII", *record) for record in file_records
            ),
            bytes(payload),
        )
    )


def write_manifest(base, operations, payload_files=None, *, version="1.2.0"):
    root = Path(base)
    (root / "content").mkdir(parents=True, exist_ok=True)
    (root / "content" / "notes.json").write_text(
        json.dumps(
            {"title": "MCPK test", "description": "Synthetic MCPK operation."}
        ),
        encoding="utf-8",
    )
    payloads = []
    for name, data in (payload_files or {}).items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        payloads.append(
            {"path": name, "sha256": sha256(data), "size": len(data)}
        )
    document = {
        "format_version": version,
        "id": "mcpk-test",
        "content": ["content/notes.json"],
        "operations": operations,
    }
    if version == "1.2.0":
        document["payloads"] = payloads
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps(document), encoding="utf-8")
    return manifest


class McpkReplaceEntryHandlerTests(unittest.TestCase):
    def setUp(self):
        self.handler = McpkReplaceEntryHandler()
        self.bundle = AssetBundle({MCPK_FILE: ORIGINAL})
        self.codec = McpkCodec()
        self.value = self.codec.decode(self.bundle)

    def test_handler_protocols_constants_and_registry(self):
        self.assertEqual(self.handler.op, OP)
        self.assertEqual(self.handler.codec_id, CODEC)
        self.assertEqual(self.handler.api_version, API_VERSION)
        self.assertIsInstance(self.handler, OperationHandler)
        self.assertIsInstance(self.handler, OperationPayloadHandler)
        self.assertIsInstance(self.handler, OperationConflictHandler)
        self.assertIsInstance(self.handler, OperationDiagnosticHandler)
        self.assertEqual(MAX_MCPK_ARCHIVE_BYTES, 256 * 1024 * 1024)
        self.assertEqual(MAX_MCPK_ARCHIVE_BYTES, MAX_SCRIPT_ARCHIVE_BYTES)
        self.assertEqual(MAX_MCPK_DIRECTORIES, 4096)
        self.assertEqual(MAX_MCPK_FILES, 65536)
        self.assertEqual(mcpk_module._MAX_MCPK_PAYLOAD_BYTES, MAX_PAYLOAD_BYTES)
        registry = record_registry()
        self.assertIn(OP, registry.operation_ids)
        self.assertIn(CODEC, registry.codec_ids)
        self.assertEqual(registry.operation(OP).codec_id, CODEC)

    def test_validate_accepts_exact_schema_and_rejects_malformed_params(self):
        self.assertIsNone(self.handler.validate(make_op()))
        self.assertIsNone(
            self.handler.validate(
                make_op(
                    {
                        "dir_hash": 0xFFFFFFFF,
                        "name_hash": 0,
                        "payload": "raw/Script.uep",
                        "expected_stored_size": 0,
                        "expected_sha256": "0" * 64,
                        "raw_size": 0,
                    }
                )
            )
        )
        missing_expected = {
            "dir_hash": 1,
            "name_hash": 0x101,
            "payload": "raw/script.bin",
        }
        invalid = [
            object(),
            make_op(op_name="raw.replace_asset"),
            make_op(target="Record/Content/Other.uep"),
            ModOperation(OP, SCRIPT_ARCHIVE_TARGET, {}),
            make_op(missing_expected),
            make_op({**missing_expected, "expected_stored_size": 3, "extra": 1}),
            make_op({**missing_expected, "expected_stored_size": -1}),
            make_op({**missing_expected, "expected_stored_size": 2**32}),
            make_op({**missing_expected, "expected_stored_size": True}),
            make_op({**missing_expected, "expected_stored_size": "3"}),
            make_op({**missing_expected, "expected_stored_size": 3, "dir_hash": "1"}),
            make_op({**missing_expected, "expected_stored_size": 3, "dir_hash": False}),
            make_op({**missing_expected, "expected_stored_size": 3, "dir_hash": 2**32}),
            make_op({**missing_expected, "expected_stored_size": 3, "name_hash": -1}),
            make_op({**missing_expected, "expected_stored_size": 3, "name_hash": True}),
            make_op({**missing_expected, "expected_stored_size": 3, "payload": 5}),
            make_op({**missing_expected, "expected_stored_size": 3, "payload": ""}),
            make_op({**missing_expected, "expected_stored_size": 3, "payload": "../escape"}),
            make_op({**missing_expected, "expected_stored_size": 3, "payload": "raw/Bad:Name.bin"}),
            make_op({**missing_expected, "expected_stored_size": 3, "payload": "CON"}),
            make_op({**missing_expected, "expected_stored_size": 3, "raw_size": -1}),
            make_op({**missing_expected, "expected_stored_size": 3, "raw_size": 2**32}),
            make_op({**missing_expected, "expected_stored_size": 3, "raw_size": True}),
            make_op({**missing_expected, "expected_stored_size": 3, "raw_size": "5"}),
            make_op({**missing_expected, "expected_stored_size": 3, "expected_sha256": "A" * 64}),
            make_op({**missing_expected, "expected_stored_size": 3, "expected_sha256": "0" * 63}),
            make_op({**missing_expected, "expected_stored_size": 3, "expected_sha256": 5}),
            make_op({**missing_expected, "expected_stored_size": 3, "expected_sha256": None}),
        ]
        for operation in invalid:
            with self.subTest(operation=getattr(operation, "params", operation)):
                with self.assertRaises(McpkOperationError):
                    self.handler.validate(operation)

    def test_conflict_key_and_diagnostics(self):
        operation = make_op(
            {
                "dir_hash": 1,
                "name_hash": 0x101,
                "payload": "raw/script.bin",
                "expected_stored_size": 3,
                "expected_sha256": sha256(b"AAA"),
            }
        )
        self.assertEqual(self.handler.conflict_key(operation), "mcpk entry 1:257")
        updated = self.handler.apply_with_payloads(
            self.value,
            operation,
            MappingProxyType({"raw/script.bin": b"XYZ"}),
        )
        self.assertEqual(
            self.handler.describe_change(operation, self.value, updated),
            "mcpk entry 1:257 (1 entry): stored_size 3 -> 3; "
            "raw_size 30 -> 30 (unchanged); archive bytes 108 -> 108 (+0)",
        )
        raw_changed = self.handler.apply_with_payloads(
            self.value,
            make_op(
                {
                    "dir_hash": 1,
                    "name_hash": 0x101,
                    "payload": "raw/script.bin",
                    "expected_stored_size": 3,
                    "raw_size": 31,
                }
            ),
            {"raw/script.bin": b"AAA"},
        )
        self.assertIsNot(raw_changed, self.value)
        self.assertIn(
            "raw_size 30 -> 31 (changed)",
            self.handler.describe_change(operation, self.value, raw_changed),
        )
        resized = self.handler.apply_with_payloads(
            self.value,
            operation,
            {"raw/script.bin": b"HELLO"},
        )
        self.assertEqual(
            self.handler.describe_change(operation, self.value, resized),
            "mcpk entry 1:257 (1 entry): stored_size 3 -> 5; "
            "raw_size 30 -> 30 (unchanged); archive bytes 108 -> 110 (+2)",
        )
        with self.assertRaises(McpkOperationError):
            self.handler.describe_change(operation, "bad", self.value)
        with self.assertRaises(McpkOperationError):
            self.handler.describe_change(operation, self.value, "bad")

    def test_apply_requires_payload_pipeline_and_fails_closed(self):
        operation = make_op()
        self.handler.validate(operation)
        with self.assertRaises(McpkOperationError) as ctx:
            self.handler.apply(self.value, operation)
        self.assertIn("requires manifest-declared payloads", str(ctx.exception))
        with self.assertRaises(McpkOperationError):
            self.handler.apply_with_payloads("not an archive", operation, {})
        with self.assertRaises(McpkOperationError):
            self.handler.apply_with_payloads(self.value, operation, ["bad"])
        with self.assertRaises(McpkOperationError) as ctx:
            self.handler.apply_with_payloads(self.value, operation, {})
        self.assertIn("not declared in manifest payloads", str(ctx.exception))
        with self.assertRaises(McpkOperationError) as ctx:
            self.handler.apply_with_payloads(
                self.value,
                operation,
                {"raw/script.bin": "not bytes"},
            )
        self.assertIn("must contain bytes", str(ctx.exception))
        with mock.patch.object(mcpk_module, "_MAX_MCPK_PAYLOAD_BYTES", 2):
            with self.assertRaises(McpkOperationError) as ctx:
                self.handler.apply_with_payloads(
                    self.value, operation, {"raw/script.bin": b"XYZ"}
                )
            self.assertIn("exceeds 2 bytes", str(ctx.exception))

    def test_identical_replacement_is_an_identity_noop(self):
        operation = make_op(
            {
                "dir_hash": 1,
                "name_hash": 0x101,
                "payload": "raw/script.bin",
                "expected_stored_size": 3,
            }
        )
        result = self.handler.apply_with_payloads(
            self.value,
            operation,
            MappingProxyType({"raw/script.bin": b"AAA"}),
        )
        self.assertIs(result, self.value)

    def test_selection_guards_reject_stale_or_missing_entries(self):
        base = {
            "dir_hash": 1,
            "name_hash": 0x101,
            "payload": "raw/script.bin",
        }
        with self.assertRaises(McpkOperationError) as ctx:
            self.handler.apply_with_payloads(
                self.value,
                make_op({**base, "expected_stored_size": 4}),
                {"raw/script.bin": b"XYZ"},
            )
        self.assertIn("stored size mismatch: expected 4, found 3", str(ctx.exception))
        self.assertIn("selection may be stale", str(ctx.exception))
        with self.assertRaises(McpkOperationError) as ctx:
            self.handler.apply_with_payloads(
                self.value,
                make_op(
                    {
                        **base,
                        "expected_stored_size": 3,
                        "expected_sha256": sha256(b"BBB"),
                    }
                ),
                {"raw/script.bin": b"XYZ"},
            )
        self.assertIn("stored payload SHA-256 mismatch", str(ctx.exception))
        self.assertIn("selection may be stale", str(ctx.exception))
        with self.assertRaises(McpkOperationError) as ctx:
            self.handler.apply_with_payloads(
                self.value,
                make_op(
                    {
                        **base,
                        "dir_hash": 9,
                        "expected_stored_size": 3,
                    }
                ),
                {"raw/script.bin": b"XYZ"},
            )
        self.assertIn("found no entry", str(ctx.exception))
        with self.assertRaises(McpkOperationError) as ctx:
            self.handler.apply_with_payloads(
                self.value,
                make_op(
                    {
                        **base,
                        "name_hash": 0x999,
                        "expected_stored_size": 3,
                    }
                ),
                {"raw/script.bin": b"XYZ"},
            )
        self.assertIn("found no entry", str(ctx.exception))
        with self.assertRaises(McpkOperationError):
            self.handler.apply_with_payloads(
                self.value,
                make_op(
                    {
                        **base,
                        "expected_stored_size": 3,
                        "expected_sha256": "not-a-digest",
                    }
                ),
                {"raw/script.bin": b"XYZ"},
            )

    def test_apply_with_payloads_accepts_bytes_like_and_preserves_layout(self):
        operation = make_op()
        updated = self.handler.apply_with_payloads(
            self.value,
            operation,
            MappingProxyType({"raw/script.bin": bytearray(b"XYZ")}),
        )
        self.assertIsInstance(updated, McpkArchive)
        self.assertEqual(self.handler.apply_with_payloads(
            self.value,
            make_op(
                {
                    "dir_hash": 1,
                    "name_hash": 0x101,
                    "payload": "raw/script.bin",
                    "expected_stored_size": 3,
                    "expected_sha256": sha256(b"AAA"),
                }
            ),
            {"raw/script.bin": memoryview(b"XYZ")},
        ), updated)
        self.assertEqual(updated.tag_a, self.value.tag_a)
        self.assertEqual(updated.tag_b, self.value.tag_b)
        self.assertEqual(
            [directory.dir_hash for directory in updated.directories],
            [1, 2],
        )
        self.assertEqual(
            [[item.name_hash for item in directory.files]
             for directory in updated.directories],
            [[0x101, 0x102], [0x201]],
        )
        self.assertEqual(
            [item.data_offset for item in updated.directories[0].files],
            [4, 0],
        )
        self.assertEqual(
            updated.directories[0].files[0].data, b"XYZ"
        )
        self.assertEqual(
            updated.directories[0].files[0].stored_size, 3
        )
        self.assertEqual(updated.directories[0].files[0].raw_size, 30)
        self.assertEqual(updated.directories[0].files[1].data, b"BBBB")
        self.assertEqual(updated.directories[1].files[0].data, b"CCCCC")
        rebuilt = self.codec.encode(updated, self.bundle)
        self.assertEqual(len(rebuilt.files[MCPK_FILE]), len(ORIGINAL))
        self.assertEqual(
            rebuilt.files[MCPK_FILE][:100],
            ORIGINAL[:100],
        )
        self.assertEqual(
            rebuilt.files[MCPK_FILE][103:],
            ORIGINAL[103:],
        )
        self.assertEqual(self.codec.decode(rebuilt), updated)

    def test_resize_recomputes_offsets_and_preserves_untouched_payloads(self):
        operation = make_op(
            {
                "dir_hash": 1,
                "name_hash": 0x101,
                "payload": "raw/script.bin",
                "expected_stored_size": 3,
            }
        )
        larger = self.handler.apply_with_payloads(
            self.value, operation, {"raw/script.bin": b"HELLO"}
        )
        larger_raw = self.codec.encode(larger, self.bundle).files[MCPK_FILE]
        self.assertEqual(len(larger_raw), 110)
        decoded = self.codec.decode(AssetBundle({MCPK_FILE: larger_raw}))
        self.assertEqual(
            [item.data_offset for item in decoded.directories[0].files],
            [4, 0],
        )
        self.assertEqual(decoded.directories[0].files[0].data, b"HELLO")
        self.assertEqual(decoded.directories[0].files[0].raw_size, 30)
        self.assertEqual(decoded.directories[0].files[1].data, b"BBBB")
        self.assertEqual(decoded.directories[0].files[1].data_offset, 0)
        self.assertEqual(decoded.directories[1].files[0].data, b"CCCCC")
        self.assertEqual(decoded.directories[1].files[0].data_offset, 9)
        self.assertEqual(
            self.codec.encode(decoded, AssetBundle({MCPK_FILE: larger_raw})).files[MCPK_FILE],
            larger_raw,
        )
        repeat = self.handler.apply_with_payloads(
            self.value, operation, {"raw/script.bin": b"HELLO"}
        )
        self.assertEqual(
            self.codec.encode(repeat, self.bundle).files[MCPK_FILE],
            larger_raw,
        )

        smaller = self.handler.apply_with_payloads(
            self.value, operation, {"raw/script.bin": b"Z"}
        )
        smaller_raw = self.codec.encode(smaller, self.bundle).files[MCPK_FILE]
        self.assertEqual(len(smaller_raw), 106)
        decoded = self.codec.decode(AssetBundle({MCPK_FILE: smaller_raw}))
        self.assertEqual(
            [item.data_offset for item in decoded.directories[0].files],
            [4, 0],
        )
        self.assertEqual(decoded.directories[0].files[0].data, b"Z")
        self.assertEqual(decoded.directories[0].files[1].data, b"BBBB")
        self.assertEqual(decoded.directories[1].files[0].data_offset, 5)
        self.assertEqual(decoded.directories[1].files[0].data, b"CCCCC")

    def test_resize_handles_reordered_directory_references(self):
        raw = build_mcpk(reordered=True)
        bundle = AssetBundle({MCPK_FILE: raw})
        decoded = self.codec.decode(bundle)
        updated = self.handler.apply_with_payloads(
            decoded,
            make_op(
                {
                    "dir_hash": 1,
                    "name_hash": 0x201,
                    "payload": "raw/script.bin",
                    "expected_stored_size": 5,
                }
            ),
            {"raw/script.bin": b"CCCCCCC"},
        )
        rebuilt_bundle = self.codec.encode(updated, bundle)
        rebuilt = self.codec.decode(rebuilt_bundle)
        self.assertEqual(rebuilt.get_file(1, 0x201).data, b"CCCCCCC")
        self.assertEqual(rebuilt.get_file(2, 0x101).data, b"AAA")
        self.assertEqual(rebuilt.get_file(2, 0x102).data, b"BBBB")
        self.assertEqual(
            [directory.dir_hash for directory in rebuilt.directories],
            [1, 2],
        )
        self.assertEqual(
            len(rebuilt_bundle.files[MCPK_FILE]),
            len(raw) + 2,
        )

    def test_raw_size_only_change_preserves_payload_and_sizes(self):
        updated = self.handler.apply_with_payloads(
            self.value,
            make_op(
                {
                    "dir_hash": 1,
                    "name_hash": 0x101,
                    "payload": "raw/script.bin",
                    "expected_stored_size": 3,
                    "raw_size": 99,
                }
            ),
            {"raw/script.bin": b"AAA"},
        )
        raw = self.codec.encode(updated, self.bundle).files[MCPK_FILE]
        self.assertEqual(len(raw), len(ORIGINAL))
        decoded = self.codec.decode(AssetBundle({MCPK_FILE: raw}))
        self.assertEqual(decoded.directories[0].files[0].data, b"AAA")
        self.assertEqual(decoded.directories[0].files[0].raw_size, 99)
        self.assertEqual(decoded.directories[0].files[1].data, b"BBBB")
        self.assertEqual(decoded.directories[1].files[0].data, b"CCCCC")

    def test_duplicate_identifiers_rejected_for_typed_edits(self):
        duplicate_dirs = pack_mcpk(
            [(1, [(0x10, 10, b"AA")]), (1, [(0x20, 20, b"BB")])]
        )
        bundle = AssetBundle({MCPK_FILE: duplicate_dirs})
        archive = check_codec_roundtrip(self.codec, bundle)
        with self.assertRaises(McpkOperationError) as ctx:
            self.handler.apply_with_payloads(
                archive,
                make_op(
                    {
                        "dir_hash": 1,
                        "name_hash": 0x10,
                        "payload": "raw/script.bin",
                        "expected_stored_size": 2,
                    }
                ),
                {"raw/script.bin": b"ZZ"},
            )
        self.assertIn("duplicate directory dir_hash 1", str(ctx.exception))

        duplicate_names = pack_mcpk(
            [(1, [(7, 10, b"AA"), (7, 20, b"BB")])]
        )
        bundle = AssetBundle({MCPK_FILE: duplicate_names})
        archive = check_codec_roundtrip(self.codec, bundle)
        with self.assertRaises(McpkOperationError) as ctx:
            self.handler.apply_with_payloads(
                archive,
                make_op(
                    {
                        "dir_hash": 1,
                        "name_hash": 7,
                        "payload": "raw/script.bin",
                        "expected_stored_size": 2,
                    }
                ),
                {"raw/script.bin": b"ZZ"},
            )
        self.assertIn("duplicate file name_hash 7", str(ctx.exception))

        repeated_across_dirs = pack_mcpk(
            [(1, [(7, 10, b"AA")]), (2, [(7, 20, b"BB")])]
        )
        bundle = AssetBundle({MCPK_FILE: repeated_across_dirs})
        archive = check_codec_roundtrip(self.codec, bundle)
        updated = self.handler.apply_with_payloads(
            archive,
            make_op(
                {
                    "dir_hash": 1,
                    "name_hash": 7,
                    "payload": "raw/script.bin",
                    "expected_stored_size": 2,
                }
            ),
            {"raw/script.bin": b"ZZ"},
        )
        raw = self.codec.encode(updated, bundle).files[MCPK_FILE]
        decoded = self.codec.decode(AssetBundle({MCPK_FILE: raw}))
        self.assertEqual(decoded.get_file(1, 7).data, b"ZZ")
        self.assertEqual(decoded.get_file(2, 7).data, b"BB")

    def test_typed_bounds_are_enforced_before_mutation(self):
        operation = make_op()
        with mock.patch.object(
            mcpk_module, "MAX_MCPK_ARCHIVE_BYTES", len(ORIGINAL) - 1
        ):
            with self.assertRaises(McpkOperationError) as ctx:
                self.handler.apply_with_payloads(
                    self.value, operation, {"raw/script.bin": b"XYZ"}
                )
            self.assertIn("exceeds", str(ctx.exception))
        with mock.patch.object(mcpk_module, "MAX_MCPK_DIRECTORIES", 1):
            with self.assertRaises(McpkOperationError) as ctx:
                self.handler.apply_with_payloads(
                    self.value, operation, {"raw/script.bin": b"XYZ"}
                )
            self.assertIn("1-directory typed-operation limit", str(ctx.exception))
        with mock.patch.object(mcpk_module, "MAX_MCPK_FILES", 2):
            with self.assertRaises(McpkOperationError) as ctx:
                self.handler.apply_with_payloads(
                    self.value, operation, {"raw/script.bin": b"XYZ"}
                )
            self.assertIn("2-file typed-operation limit", str(ctx.exception))

    def test_malformed_models_and_bundle_shapes_fail_closed(self):
        with self.assertRaises(McpkError):
            self.codec.decode(AssetBundle({"Other.uep": ORIGINAL}))
        with self.assertRaises(McpkError):
            self.codec.decode(
                AssetBundle({MCPK_FILE: ORIGINAL, "Other.uep": b"x"})
            )
        first_dir = self.value.directories[0]
        overlapping = McpkArchive(
            tag_a=self.value.tag_a,
            tag_b=self.value.tag_b,
            directories=(
                replace(
                    first_dir,
                    files=(
                        replace(first_dir.files[0], data_offset=0),
                        first_dir.files[1],
                    ),
                ),
                self.value.directories[1],
            ),
        )
        with self.assertRaises(McpkOperationError) as ctx:
            self.handler.apply_with_payloads(
                overlapping, make_op(), {"raw/script.bin": b"XYZ"}
            )
        self.assertIn("malformed", str(ctx.exception))
        with self.assertRaises(McpkOperationError):
            self.handler.apply_with_payloads(
                McpkArchive(self.value.tag_a, self.value.tag_b, ("bad",)),
                make_op(),
                {"raw/script.bin": b"XYZ"},
            )
        with self.assertRaises(McpkOperationError):
            self.handler.apply_with_payloads(
                McpkArchive(self.value.tag_a, self.value.tag_b, ()),
                make_op(),
                {"raw/script.bin": b"XYZ"},
            )

    def test_archive_structural_mutations_raise_mcpk_error(self):
        variants = []
        variants.append(("magic", b"XXXX" + ORIGINAL[4:]))
        variants.append(("truncated", ORIGINAL[:20]))
        bad = bytearray(ORIGINAL)
        struct.pack_into("<I", bad, 12, 25)
        variants.append(("dir_offset", bytes(bad)))
        bad = bytearray(ORIGINAL)
        struct.pack_into("<I", bad, 16, 49)
        variants.append(("file_offset", bytes(bad)))
        bad = bytearray(ORIGINAL)
        struct.pack_into("<I", bad, 20, 80)
        variants.append(("data_start", bytes(bad)))
        bad = bytearray(ORIGINAL)
        struct.pack_into("<I", bad, 28, 10)
        variants.append(("table_offset", bytes(bad)))
        bad = bytearray(ORIGINAL)
        struct.pack_into("<I", bad, 52, 100)
        variants.append(("data_gap", bytes(bad)))
        bad = bytearray(ORIGINAL)
        struct.pack_into("<I", bad, 56, 0xFFFFFFFF)
        variants.append(("stored_size", bytes(bad)))
        for label, raw in variants:
            with self.subTest(case=label):
                with self.assertRaises(McpkError):
                    self.codec.decode(AssetBundle({MCPK_FILE: raw}))


class McpkBuildPipelineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.source = MemoryAssetSource(
            {SCRIPT_ARCHIVE_TARGET: AssetBundle({MCPK_FILE: ORIGINAL})}
        )
        self.registry = record_registry()

    def _operation(self, **overrides):
        params = {
            "dir_hash": 1,
            "name_hash": 0x101,
            "payload": "raw/script.bin",
            "expected_stored_size": 3,
            "expected_sha256": sha256(b"AAA"),
        }
        params.update(overrides)
        return {"op": OP, "target": SCRIPT_ARCHIVE_TARGET, "params": params}

    def test_build_preflight_and_stage_replace_entry_with_verified_payload(self):
        manifest = write_manifest(
            self.base,
            [
                self._operation(
                    payload="raw/Script.uep.payload",
                    raw_size=99,
                )
            ],
            {"raw/Script.uep.payload": b"NEWDATA"},
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertEqual(len(result.outputs), 1)
        output = result.outputs[0]
        self.assertEqual(output.target, SCRIPT_ARCHIVE_TARGET)
        self.assertEqual(output.codec_id, CODEC)
        self.assertTrue(output.changed)
        self.assertEqual(len(result.files), 1)
        self.assertEqual(result.files[0].path, SCRIPT_ARCHIVE_TARGET)
        decoded = McpkCodec().decode(
            AssetBundle({MCPK_FILE: result.files[0].data})
        )
        self.assertEqual(decoded.get_file(1, 0x101).data, b"NEWDATA")
        self.assertEqual(decoded.get_file(1, 0x101).raw_size, 99)
        self.assertEqual(decoded.get_file(1, 0x102).data, b"BBBB")
        self.assertEqual(decoded.get_file(2, 0x201).data, b"CCCCC")
        self.assertEqual(len(result.diagnostics), 1)
        diagnostic = result.diagnostics[0]
        self.assertEqual(diagnostic.index, 1)
        self.assertEqual(diagnostic.op, OP)
        self.assertTrue(diagnostic.changed)
        self.assertEqual(
            diagnostic.description,
            "mcpk entry 1:257 (1 entry): stored_size 3 -> 7; "
            "raw_size 30 -> 99 (changed); archive bytes 108 -> 112 (+4)",
        )
        report = result.report()
        self.assertIn("1. mcpk.replace_entry -> " + SCRIPT_ARCHIVE_TARGET, report)
        self.assertIn(diagnostic.description, report)
        self.assertIn("[changed, codec=record.mcpk]", report)
        self.assertNotIn("compatible", report.lower())

        preflight = preflight_mod(manifest, self.source, self.registry)
        self.assertEqual(preflight.diagnostics, result.diagnostics)
        self.assertEqual(len(preflight.targets), 1)
        self.assertEqual(preflight.targets[0].target, SCRIPT_ARCHIVE_TARGET)
        self.assertEqual(preflight.targets[0].codec_id, CODEC)
        self.assertTrue(preflight.targets[0].changed)
        self.assertIn(diagnostic.description, preflight.report())

        staged_dir = stage_build(result, self.base / "stage")
        staged = load_staged_build(staged_dir)
        self.assertEqual(staged.mod_id, "mcpk-test")
        self.assertEqual(len(staged.files), 1)
        self.assertEqual(staged.files[0].path, SCRIPT_ARCHIVE_TARGET)
        self.assertEqual(staged.files[0].data, result.files[0].data)
        self.assertTrue(staged.files[0].changed)

    def test_identical_replacement_reports_unchanged(self):
        manifest = write_manifest(
            self.base,
            [self._operation()],
            {"raw/script.bin": b"AAA"},
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertFalse(result.outputs[0].changed)
        self.assertFalse(result.diagnostics[0].changed)
        self.assertEqual(result.files[0].data, ORIGINAL)
        self.assertIn("[unchanged]", result.report())
        self.assertEqual(
            result.diagnostics[0].description,
            "mcpk entry 1:257 (1 entry): stored_size 3 -> 3; "
            "raw_size 30 -> 30 (unchanged); archive bytes 108 -> 108 (+0)",
        )
        preflight = preflight_mod(manifest, self.source, self.registry)
        self.assertFalse(preflight.targets[0].changed)
        self.assertFalse(preflight.diagnostics[0].changed)

    def test_distinct_entries_in_one_manifest_apply_in_order(self):
        manifest = write_manifest(
            self.base,
            [
                self._operation(payload="raw/A.bin"),
                self._operation(
                    dir_hash=2,
                    name_hash=0x201,
                    payload="raw/C.bin",
                    expected_stored_size=5,
                    expected_sha256=sha256(b"CCCCC"),
                ),
            ],
            {"raw/A.bin": b"XYZ", "raw/C.bin": b"CCCCCCC"},
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertEqual(len(result.diagnostics), 2)
        self.assertEqual(
            [item.description for item in result.diagnostics],
            [
                "mcpk entry 1:257 (1 entry): stored_size 3 -> 3; "
                "raw_size 30 -> 30 (unchanged); archive bytes 108 -> 108 (+0)",
                "mcpk entry 2:513 (1 entry): stored_size 5 -> 7; "
                "raw_size 50 -> 50 (unchanged); archive bytes 108 -> 110 (+2)",
            ],
        )
        decoded = McpkCodec().decode(
            AssetBundle({MCPK_FILE: result.files[0].data})
        )
        self.assertEqual(decoded.get_file(1, 0x101).data, b"XYZ")
        self.assertEqual(decoded.get_file(1, 0x102).data, b"BBBB")
        self.assertEqual(decoded.get_file(2, 0x201).data, b"CCCCCCC")

    def test_conflicts_stale_selection_and_codec_mixing_fail(self):
        same_entry = write_manifest(
            self.base / "same",
            [
                self._operation(payload="raw/A.bin"),
                self._operation(payload="raw/B.bin"),
            ],
            {"raw/A.bin": b"XYZ", "raw/B.bin": b"PQR"},
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(same_entry, self.source, self.registry)
        message = str(ctx.exception)
        self.assertIn("conflicting operations 1 and 2", message)
        self.assertIn("mcpk entry 1:257", message)

        mixed = write_manifest(
            self.base / "mixed",
            [
                self._operation(payload="raw/A.bin"),
                {
                    "op": "raw.replace_asset",
                    "target": SCRIPT_ARCHIVE_TARGET,
                    "params": {"files": {MCPK_FILE: "raw/raw.bin"}},
                },
            ],
            {"raw/A.bin": b"XYZ", "raw/raw.bin": b"raw"},
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(mixed, self.source, self.registry)
        message = str(ctx.exception)
        self.assertIn("conflicting codecs", message)
        self.assertIn("record.mcpk", message)
        self.assertIn("record.raw", message)

        stale = write_manifest(
            self.base / "stale",
            [self._operation(expected_stored_size=4)],
            {"raw/script.bin": b"XYZ"},
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(stale, self.source, self.registry)
        message = str(ctx.exception)
        self.assertIn("stored size mismatch", message)
        self.assertIn("selection may be stale", message)

    def test_payload_requirements_integrity_and_manifest_version(self):
        old_manifest = write_manifest(
            self.base / "old",
            [self._operation()],
            {"raw/script.bin": b"XYZ"},
            version="1.1.0",
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(old_manifest, self.source, self.registry)
        self.assertIn("not declared in manifest payloads", str(ctx.exception))

        manifest = write_manifest(
            self.base / "tampered",
            [self._operation()],
            {"raw/script.bin": b"XYZ"},
        )
        payload_file = self.base / "tampered" / "raw" / "script.bin"
        payload_file.write_bytes(b"PQR")
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        self.assertIn("SHA-256 mismatch", str(ctx.exception))
        payload_file.write_bytes(b"TOO-LONG")
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        self.assertIn("size mismatch", str(ctx.exception))

    def test_manifest_mutations_fail_closed(self):
        manifest = write_manifest(
            self.base / "mutations",
            [self._operation()],
            {"raw/script.bin": b"XYZ"},
        )
        base_document = json.loads(manifest.read_text(encoding="utf-8"))
        mutations = [
            lambda document: document["operations"][0]["params"].pop(
                "expected_stored_size"
            ),
            lambda document: document["operations"][0]["params"].update(
                {"expected_stored_size": -1}
            ),
            lambda document: document["operations"][0]["params"].update(
                {"expected_stored_size": True}
            ),
            lambda document: document["operations"][0]["params"].update(
                {"dir_hash": 2**32}
            ),
            lambda document: document["operations"][0]["params"].update(
                {"payload": "../escape"}
            ),
            lambda document: document["operations"][0]["params"].update(
                {"expected_sha256": "A" * 64}
            ),
            lambda document: document["operations"][0]["params"].update(
                {"expected_sha256": "0" * 63}
            ),
            lambda document: document["operations"][0]["params"].update(
                {"raw_size": 2**32}
            ),
            lambda document: document["operations"][0]["params"].update(
                {"extra": 1}
            ),
            lambda document: document["operations"][0].update(
                {"op": "mcpk.unknown"}
            ),
        ]
        for index, mutate in enumerate(mutations, start=1):
            document = json.loads(json.dumps(base_document))
            mutate(document)
            manifest.write_text(json.dumps(document), encoding="utf-8")
            with self.subTest(mutation=index):
                with self.assertRaises(BuildError):
                    build_mod(manifest, self.source, self.registry)


if __name__ == "__main__":
    unittest.main()
