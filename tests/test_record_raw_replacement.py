from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import random
import sys
import tempfile
from types import MappingProxyType
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import (
    API_VERSION,
    AdapterRegistry,
    AssetBundle,
    BuildError,
    ContractError,
    LoadedMod,
    MemoryAssetSource,
    ModOperation,
    OperationConflictHandler,
    OperationDiagnosticHandler,
    OperationHandler,
    OperationPayloadHandler,
    PayloadRecord,
    build_mod,
    check_codec_roundtrip,
    load_mod,
    load_staged_build,
    preflight_mod,
    read_validated_manifest,
    stage_build,
    validate,
)
from moonanchor.adapters.record import (
    BundleError,
    RawAssetCodec,
    RawAssetError,
    RawAssetOperationError,
    RawReplaceAssetHandler,
    build_mod_bundle,
    build_mod_catalog,
    load_mod_bundle,
    load_mod_catalog,
    record_registry,
    verify_mod_bundle,
    verify_mod_catalog,
)
from moonanchor.manifest import (
    MAX_PAYLOAD_BYTES,
    MAX_PAYLOAD_FILES,
    MAX_TOTAL_PAYLOAD_BYTES,
)
from tests.test_record_bundle import (
    FakeRepak,
    read_archive_entries,
    write_archive_entries,
    write_manifest as write_old_manifest,
    write_stage,
)

TARGET = "Record/Content/Test/DT_Test.uasset"
TARGET2 = "Record/Content/Test/DT_Other.uasset"
SINGLE_TARGET = "Record/Content/Test/Blob.bin"
RAW_TARGET = "Record/Content/Test/New.uasset"
OP = "raw.replace_asset"
RAW_CODEC = "record.raw"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def payload_entry(path, data):
    return {"path": path, "sha256": sha256(data), "size": len(data)}


def make_document(
    operations,
    payloads,
    *,
    version="1.2.0",
    mod_id="raw-test",
    content=None,
):
    document = {
        "format_version": version,
        "id": mod_id,
        "content": list(content or ["content/notes.json"]),
    }
    if version in ("1.1.0", "1.2.0"):
        document["operations"] = operations
    if version == "1.2.0":
        document["payloads"] = payloads
    return document


def write_manifest_dir(base, document, *, payload_files=None, name="manifest.json"):
    root = Path(base)
    (root / "content").mkdir(parents=True, exist_ok=True)
    (root / "content" / "notes.json").write_text(
        json.dumps({"title": "Raw test", "description": "Synthetic raw replacement."}),
        encoding="utf-8",
    )
    for relative, data in (payload_files or {}).items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    manifest = root / name
    manifest.write_text(json.dumps(document), encoding="utf-8")
    return manifest


def make_mod(
    root,
    operations,
    payload_files,
    *,
    mod_id="raw-test",
    version="1.2.0",
    payloads=None,
):
    if payloads is None:
        payloads = [
            payload_entry(path, data)
            for path, data in (payload_files or {}).items()
        ]
    document = make_document(
        operations,
        payloads,
        version=version,
        mod_id=mod_id,
    )
    return write_manifest_dir(root, document, payload_files=payload_files)


def raw_operation(files, *, target=TARGET):
    return {
        "op": OP,
        "target": target,
        "params": {"files": files},
    }


def raw_bundle_operation(payload_uasset="raw/DT_Test.uasset", payload_uexp="raw/DT_Test.uexp", *, target=TARGET):
    return raw_operation(
        {
            "DT_Test.uasset": payload_uasset,
            "DT_Test.uexp": payload_uexp,
        },
        target=target,
    )


def raw_bundle():
    return AssetBundle(
        {
            "DT_Test.uasset": b"old-uasset",
            "DT_Test.uexp": b"old-uexp",
        }
    )


def raw_payloads():
    return {
        "raw/DT_Test.uasset": b"new-uasset-bytes",
        "raw/DT_Test.uexp": b"new-uexp-bytes",
    }


def rewrite_member(entries, name, transform):
    rewritten = []
    found = False
    for entry_name, data in entries:
        if entry_name == name:
            data = transform(data)
            found = True
        rewritten.append((entry_name, data))
    if not found:
        raise AssertionError(f"missing archive member {name!r}")
    return rewritten


class RawAssetCodecTests(unittest.TestCase):
    def test_codec_roundtrips_arbitrary_bundle_bytes_exactly(self):
        codec = RawAssetCodec()
        self.assertEqual(codec.codec_id, RAW_CODEC)
        self.assertEqual(codec.api_version, API_VERSION)
        bundle = AssetBundle(
            {
                "DT_Test.uasset": bytes(range(256)),
                "DT_Test.uexp": b"\x00\xffsynthetic\x01",
            }
        )
        decoded = check_codec_roundtrip(codec, bundle)
        self.assertIs(decoded, bundle)
        rebuilt = codec.encode(decoded, bundle)
        self.assertEqual(rebuilt.digest, bundle.digest)
        self.assertEqual(rebuilt.files["DT_Test.uasset"], bundle.files["DT_Test.uasset"])
        self.assertEqual(rebuilt.files["DT_Test.uexp"], bundle.files["DT_Test.uexp"])

    def test_codec_rejects_non_bundles_and_changed_file_sets(self):
        codec = RawAssetCodec()
        bundle = raw_bundle()
        with self.assertRaises(RawAssetError):
            codec.decode({"files": {}})
        with self.assertRaises(RawAssetError):
            codec.encode({"files": {}}, bundle)
        with self.assertRaises(RawAssetError):
            codec.encode(bundle, ["not", "a", "bundle"])
        with self.assertRaises(RawAssetError):
            codec.encode(bundle.with_file("Extra.bin", b"extra"), bundle)
        with self.assertRaises(RawAssetError):
            codec.encode(AssetBundle({"DT_Test.uasset": b"only"}), bundle)


class RawReplaceAssetHandlerTests(unittest.TestCase):
    def setUp(self):
        self.handler = RawReplaceAssetHandler()
        self.bundle = raw_bundle()
        self.payload_bytes = raw_payloads()

    def test_handler_satisfies_public_protocols(self):
        self.assertEqual(self.handler.op, OP)
        self.assertEqual(self.handler.codec_id, RAW_CODEC)
        self.assertEqual(self.handler.api_version, API_VERSION)
        self.assertIsInstance(self.handler, OperationHandler)
        self.assertIsInstance(self.handler, OperationPayloadHandler)
        self.assertIsInstance(self.handler, OperationConflictHandler)
        self.assertIsInstance(self.handler, OperationDiagnosticHandler)
        registry = record_registry()
        self.assertIn(OP, registry.operation_ids)
        self.assertIn(RAW_CODEC, registry.codec_ids)
        self.assertEqual(registry.operation(OP).codec_id, RAW_CODEC)

    def test_validate_accepts_exact_schema_and_rejects_malformed_params(self):
        valid = ModOperation(
            OP,
            TARGET,
            {"files": {"DT_Test.uasset": "raw/DT_Test.uasset"}},
        )
        self.assertIsNone(self.handler.validate(valid))

        too_many = {f"F{index}.bin": "raw/F.bin" for index in range(65)}
        invalid = [
            object(),
            ModOperation("datatable.set_cell", TARGET, {}),
            ModOperation(OP, TARGET, {}),
            ModOperation(OP, TARGET, {"files": {}, "extra": True}),
            ModOperation(OP, TARGET, {"files": [], }),
            ModOperation(OP, TARGET, {"files": {}}),
            ModOperation(OP, TARGET, {"files": too_many}),
            ModOperation(OP, TARGET, {"files": {"": "raw/a"}}),
            ModOperation(OP, TARGET, {"files": {"../a": "raw/a"}}),
            ModOperation(OP, TARGET, {"files": {"CON": "raw/a"}}),
            ModOperation(OP, TARGET, {"files": {"A.uasset": 5}}),
            ModOperation(OP, TARGET, {"files": {"A.uasset": None}}),
            ModOperation(OP, TARGET, {"files": {"A.uasset": ""}}),
            ModOperation(OP, TARGET, {"files": {"A.uasset": "../escape"}}),
            ModOperation(OP, TARGET, {"files": {"A.uasset": "raw/Bad:Name.bin"}}),
            ModOperation(
                OP,
                TARGET,
                {"files": {"A.uasset": "raw/a", "a.uasset": "raw/b"}},
            ),
        ]
        for operation in invalid:
            with self.subTest(operation=getattr(operation, "params", operation)):
                with self.assertRaises(RawAssetOperationError):
                    self.handler.validate(operation)

    def test_conflict_key_and_descriptions(self):
        operation = ModOperation(
            OP,
            TARGET,
            {"files": {"DT_Test.uasset": "raw/DT_Test.uasset", "DT_Test.uexp": "raw/DT_Test.uexp"}},
        )
        self.assertEqual(self.handler.conflict_key(operation), "raw asset bundle")
        updated = self.handler.apply_with_payloads(
            self.bundle, operation, self.payload_bytes
        )
        old_total = sum(len(data) for data in self.bundle.files.values())
        new_total = sum(len(data) for data in updated.files.values())
        self.assertEqual(
            self.handler.describe_change(operation, self.bundle, updated),
            f"asset bundle 2 file(s) (DT_Test.uasset, DT_Test.uexp): "
            f"{old_total} -> {new_total} bytes",
        )
        identical = self.handler.apply_with_payloads(
            self.bundle,
            operation,
            {
                "raw/DT_Test.uasset": self.bundle.files["DT_Test.uasset"],
                "raw/DT_Test.uexp": self.bundle.files["DT_Test.uexp"],
            },
        )
        self.assertIs(identical, self.bundle)
        self.assertEqual(
            self.handler.describe_change(operation, self.bundle, identical),
            f"asset bundle 2 file(s) (DT_Test.uasset, DT_Test.uexp): "
            f"{old_total} -> {old_total} bytes",
        )
        with self.assertRaises(RawAssetOperationError):
            self.handler.describe_change(
                operation,
                self.bundle,
                AssetBundle({"DT_Test.uasset": b"only"}),
            )

    def test_apply_requires_the_payload_pipeline(self):
        operation = ModOperation(
            OP, TARGET, {"files": {"DT_Test.uasset": "raw/DT_Test.uasset"}}
        )
        self.handler.validate(operation)
        with self.assertRaises(RawAssetOperationError) as ctx:
            self.handler.apply(self.bundle, operation)
        self.assertIn("manifest-declared payloads", str(ctx.exception))

    def test_apply_with_payloads_replaces_whole_bundle_immutably(self):
        operation = ModOperation(
            OP,
            TARGET,
            {
                "files": {
                    "DT_Test.uasset": "raw/DT_Test.uasset",
                    "DT_Test.uexp": "raw/DT_Test.uexp",
                }
            },
        )
        payloads = MappingProxyType(self.payload_bytes)
        updated = self.handler.apply_with_payloads(self.bundle, operation, payloads)
        self.assertIsInstance(updated, AssetBundle)
        self.assertEqual(
            set(updated.files), {"DT_Test.uasset", "DT_Test.uexp"}
        )
        self.assertEqual(updated.files["DT_Test.uasset"], b"new-uasset-bytes")
        self.assertEqual(updated.files["DT_Test.uexp"], b"new-uexp-bytes")
        self.assertEqual(self.bundle.files["DT_Test.uasset"], b"old-uasset")
        self.assertEqual(self.bundle.files["DT_Test.uexp"], b"old-uexp")
        codec = RawAssetCodec()
        rebuilt = codec.encode(updated, self.bundle)
        self.assertEqual(rebuilt.files, updated.files)
        self.assertEqual(codec.decode(rebuilt), updated)
        self.assertIs(
            self.handler.apply_with_payloads(
                self.bundle,
                operation,
                {
                    "raw/DT_Test.uasset": self.bundle.files["DT_Test.uasset"],
                    "raw/DT_Test.uexp": self.bundle.files["DT_Test.uexp"],
                },
            ),
            self.bundle,
        )
        bytearray_payloads = {
            "raw/DT_Test.uasset": bytearray(b"new-uasset-bytes"),
            "raw/DT_Test.uexp": memoryview(b"new-uexp-bytes"),
        }
        self.assertEqual(
            self.handler.apply_with_payloads(
                self.bundle, operation, bytearray_payloads
            ).files,
            updated.files,
        )

    def test_apply_with_payloads_rejects_invalid_bundle_and_payloads(self):
        operation = ModOperation(
            OP, TARGET, {"files": {"DT_Test.uasset": "raw/DT_Test.uasset"}}
        )
        with self.assertRaises(RawAssetOperationError):
            self.handler.apply_with_payloads("not a bundle", operation, {})
        with self.assertRaises(RawAssetOperationError) as ctx:
            self.handler.apply_with_payloads(
                AssetBundle({"DT_Test.uasset": b"old"}), operation, {}
            )
        self.assertIn("not declared in manifest payloads", str(ctx.exception))
        with self.assertRaises(RawAssetOperationError):
            self.handler.apply_with_payloads(
                self.bundle, operation, MappingProxyType({})
            )
        with self.assertRaises(RawAssetOperationError):
            self.handler.apply_with_payloads(
                self.bundle, ModOperation(OP, TARGET, {"files": {}}), {}
            )

        missing_operation = ModOperation(
            OP,
            TARGET,
            {"files": {"DT_Test.uasset": "raw/DT_Test.uasset"}},
        )
        with self.assertRaises(RawAssetOperationError) as ctx:
            self.handler.apply_with_payloads(
                AssetBundle({"DT_Test.uasset": b"old", "DT_Test.uexp": b"old"}),
                missing_operation,
                self.payload_bytes,
            )
        self.assertIn("missing bundle file(s)", str(ctx.exception))
        self.assertIn("DT_Test.uexp", str(ctx.exception))

        extra_operation = ModOperation(
            OP,
            TARGET,
            {
                "files": {
                    "DT_Test.uasset": "raw/DT_Test.uasset",
                    "DT_Test.uexp": "raw/DT_Test.uexp",
                    "DT_Test.extra": "raw/DT_Test.extra",
                }
            },
        )
        with self.assertRaises(RawAssetOperationError) as ctx:
            self.handler.apply_with_payloads(
                self.bundle, extra_operation, self.payload_bytes
            )
        self.assertIn("unexpected bundle file(s)", str(ctx.exception))
        self.assertIn("DT_Test.extra", str(ctx.exception))

        wrong_payload = ModOperation(
            OP,
            TARGET,
            {"files": {"DT_Test.uasset": "raw/DT_Test.uasset"}},
        )
        with self.assertRaises(RawAssetOperationError):
            self.handler.apply_with_payloads(
                AssetBundle({"DT_Test.uasset": b"old"}),
                wrong_payload,
                {"raw/DT_Test.uasset": "not bytes"},
            )
        with self.assertRaises(RawAssetOperationError):
            self.handler.apply_with_payloads(
                self.bundle, operation, ["not", "a", "mapping"]
            )


class RawManifestTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)

    def valid_document(self):
        operations = [raw_bundle_operation()]
        payloads = [
            payload_entry("raw/DT_Test.uasset", b"uasset"),
            payload_entry("raw/DT_Test.uexp", b"uexp"),
        ]
        return make_document(operations, payloads)

    def test_manifest_1_2_0_validates_loads_and_serializes_payloads(self):
        document = self.valid_document()
        manifest = write_manifest_dir(self.base / "valid", document)
        self.assertEqual(validate(manifest), ("1.2.0", 1))
        data = read_validated_manifest(manifest)
        self.assertEqual(data["format_version"], "1.2.0")
        self.assertEqual(
            data["payloads"],
            (
                {
                    "path": "raw/DT_Test.uasset",
                    "sha256": sha256(b"uasset"),
                    "size": 6,
                },
                {
                    "path": "raw/DT_Test.uexp",
                    "sha256": sha256(b"uexp"),
                    "size": 4,
                },
            ),
        )
        mod = load_mod(manifest)
        self.assertIsInstance(mod, LoadedMod)
        self.assertEqual(mod.format_version, "1.2.0")
        self.assertEqual(
            mod.payloads,
            (
                PayloadRecord("raw/DT_Test.uasset", sha256(b"uasset"), 6),
                PayloadRecord("raw/DT_Test.uexp", sha256(b"uexp"), 4),
            ),
        )
        self.assertEqual(mod.operations[0].op, OP)

        from moonanchor import importer as importer_module

        stream = io.StringIO()
        with redirect_stdout(stream):
            self.assertEqual(importer_module.main([str(manifest)]), 0)
        inspected = json.loads(stream.getvalue())
        self.assertEqual(
            inspected["payloads"],
            [
                {"path": "raw/DT_Test.uasset", "sha256": sha256(b"uasset"), "size": 6},
                {"path": "raw/DT_Test.uexp", "sha256": sha256(b"uexp"), "size": 4},
            ],
        )

    def test_manifest_versions_and_payload_schema_reject_invalid_documents(self):
        document = self.valid_document()
        operations = document["operations"]
        payloads = document["payloads"]

        def changed(**overrides):
            result = dict(document)
            result.update(overrides)
            return result

        cases = [
            ("1.0 with payloads", changed(format_version="1.0.0")),
            (
                "1.1 with payloads",
                {key: value for key, value in changed(format_version="1.1.0").items() if key != "payloads"} | {"payloads": payloads},
            ),
            (
                "1.2 missing payloads",
                {key: value for key, value in document.items() if key != "payloads"},
            ),
            ("1.2 missing operations", {key: value for key, value in document.items() if key != "operations"}),
            ("1.2 empty operations", changed(operations=[])),
            ("1.2 extra field", changed(extra=True)),
            ("1.2 payloads not list", changed(payloads={})),
            ("1.2 empty payloads", changed(payloads=[])),
            (
                "1.2 too many payloads",
                changed(
                    payloads=[
                        {
                            "path": f"raw/F{index}.bin",
                            "sha256": "0" * 64,
                            "size": 0,
                        }
                        for index in range(MAX_PAYLOAD_FILES + 1)
                    ]
                ),
            ),
            ("1.2 payload not object", changed(payloads=["raw/a"])),
            ("1.2 payload missing field", changed(payloads=[{"path": "raw/a", "sha256": "0" * 64}])),
            ("1.2 payload extra field", changed(payloads=[{**payloads[0], "extra": 1}])),
            ("1.2 payload bad path", changed(payloads=[{**payloads[0], "path": "../escape"}])),
            ("1.2 payload absolute path", changed(payloads=[{**payloads[0], "path": "/abs/path"}])),
            ("1.2 payload backslash", changed(payloads=[{**payloads[0], "path": "raw\\a.bin"}])),
            ("1.2 payload control", changed(payloads=[{**payloads[0], "path": "raw/a\x00.bin"}])),
            ("1.2 payload reserved", changed(payloads=[{**payloads[0], "path": "raw/CON.bin"}])),
            ("1.2 payload non-string", changed(payloads=[{**payloads[0], "path": 5}])),
            ("1.2 payload uppercase sha", changed(payloads=[{**payloads[0], "sha256": "A" * 64}])),
            ("1.2 payload short sha", changed(payloads=[{**payloads[0], "sha256": "0" * 63}])),
            ("1.2 payload nonhex sha", changed(payloads=[{**payloads[0], "sha256": "g" * 64}])),
            ("1.2 payload negative size", changed(payloads=[{**payloads[0], "size": -1}])),
            ("1.2 payload bool size", changed(payloads=[{**payloads[0], "size": True}])),
            ("1.2 payload huge size", changed(payloads=[{**payloads[0], "size": MAX_PAYLOAD_BYTES + 1}])),
            ("1.2 payload nonint size", changed(payloads=[{**payloads[0], "size": "6"}])),
            (
                "1.2 duplicate payload",
                changed(payloads=[payloads[0], payloads[0]]),
            ),
            (
                "1.2 casefold duplicate payload",
                changed(
                    payloads=[
                        payload_entry("raw/A.bin", b"a"),
                        payload_entry("raw/a.bin", b"b"),
                    ]
                ),
            ),
            (
                "1.2 content collision",
                changed(payloads=[payload_entry("content/notes.json", b"{}")]),
            ),
            (
                "1.2 total size overflow",
                changed(
                    payloads=[
                        {
                            "path": f"raw/Big{index}.bin",
                            "sha256": "0" * 64,
                            "size": MAX_PAYLOAD_BYTES,
                        }
                        for index in range((MAX_TOTAL_PAYLOAD_BYTES // MAX_PAYLOAD_BYTES) + 1)
                    ]
                ),
            ),
        ]
        for index, (label, bad_document) in enumerate(cases):
            with self.subTest(label=label):
                manifest = write_manifest_dir(
                    self.base / f"bad-{index}",
                    bad_document,
                )
                with self.assertRaises((ValueError, TypeError)):
                    validate(manifest)

    def test_manifest_1_2_0_fuzz_mutations_fail_closed(self):
        document = self.valid_document()
        manifest = write_manifest_dir(self.base / "fuzz", document)
        raw = manifest.read_bytes()
        rng = random.Random(17)
        for _ in range(40):
            mutated = bytearray(raw)
            for _ in range(rng.randint(1, 4)):
                if not mutated:
                    break
                position = rng.randrange(len(mutated))
                mutated[position] = rng.randrange(256)
            manifest.write_bytes(bytes(mutated))
            try:
                validate(manifest)
            except (ValueError, OSError):
                continue
            except Exception as exc:
                self.fail(f"unexpected {type(exc).__name__}: {exc}")
            else:
                # Only mutations that still form a valid manifest may pass.
                self.assertEqual(validate(manifest)[0], "1.2.0")


class RawBuildPipelineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.source = MemoryAssetSource({TARGET: raw_bundle()})
        self.registry = record_registry()

    def test_build_preflight_and_stage_replace_whole_bundle(self):
        payload_bytes = raw_payloads()
        manifest = make_mod(
            self.base / "mod",
            [raw_bundle_operation()],
            payload_bytes,
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertEqual(result.format_version, "1.2.0")
        self.assertEqual(len(result.outputs), 1)
        output = result.outputs[0]
        self.assertEqual(output.target, TARGET)
        self.assertEqual(output.codec_id, RAW_CODEC)
        self.assertTrue(output.changed)
        files_by_path = {item.path: item for item in result.files}
        self.assertEqual(
            set(files_by_path),
            {
                "Record/Content/Test/DT_Test.uasset",
                "Record/Content/Test/DT_Test.uexp",
            },
        )
        self.assertEqual(
            files_by_path["Record/Content/Test/DT_Test.uasset"].data,
            b"new-uasset-bytes",
        )
        self.assertEqual(
            files_by_path["Record/Content/Test/DT_Test.uexp"].data,
            b"new-uexp-bytes",
        )
        self.assertEqual(len(result.diagnostics), 1)
        diagnostic = result.diagnostics[0]
        self.assertTrue(diagnostic.changed)
        self.assertEqual(
            diagnostic.description,
            "asset bundle 2 file(s) (DT_Test.uasset, DT_Test.uexp): 18 -> 30 bytes",
        )
        report = result.report()
        self.assertIn(
            "1. raw.replace_asset -> Record/Content/Test/DT_Test.uasset [changed]",
            report,
        )
        self.assertIn(diagnostic.description, report)

        preflight = preflight_mod(manifest, self.source, self.registry)
        self.assertEqual(preflight.format_version, "1.2.0")
        self.assertEqual(preflight.targets[0].codec_id, RAW_CODEC)
        self.assertTrue(preflight.targets[0].changed)
        self.assertEqual(preflight.diagnostics, result.diagnostics)
        self.assertIn(diagnostic.description, preflight.report())

        stage = stage_build(result, self.base / "stage")
        staged = load_staged_build(stage)
        self.assertEqual(staged.mod_id, "raw-test")
        self.assertEqual(staged.format_version, "1.2.0")
        self.assertEqual(
            {item.path: item for item in staged.files}["Record/Content/Test/DT_Test.uasset"].data,
            b"new-uasset-bytes",
        )
        self.assertTrue(all(item.changed for item in staged.files))

    def test_identical_replacement_is_unchanged(self):
        payload_bytes = {
            "raw/DT_Test.uasset": b"old-uasset",
            "raw/DT_Test.uexp": b"old-uexp",
        }
        manifest = make_mod(
            self.base / "same",
            [raw_bundle_operation()],
            payload_bytes,
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertFalse(result.outputs[0].changed)
        self.assertFalse(result.diagnostics[0].changed)
        self.assertEqual(
            result.diagnostics[0].description,
            "asset bundle 2 file(s) (DT_Test.uasset, DT_Test.uexp): 18 -> 18 bytes",
        )
        self.assertIn("[unchanged]", result.report())
        staged = load_staged_build(
            stage_build(result, self.base / "same-stage")
        )
        self.assertFalse(any(item.changed for item in staged.files))

    def test_single_file_and_multiple_targets_build(self):
        source = MemoryAssetSource(
            {
                SINGLE_TARGET: AssetBundle({"Blob.bin": b"old-blob"}),
                TARGET2: AssetBundle({"DT_Other.uasset": b"other-old"}),
            }
        )
        payload_bytes = {
            "raw/Blob.bin": b"new-blob",
            "raw/DT_Other.uasset": b"other-new",
        }
        operations = [
            raw_operation({"Blob.bin": "raw/Blob.bin"}, target=SINGLE_TARGET),
            raw_operation(
                {"DT_Other.uasset": "raw/DT_Other.uasset"}, target=TARGET2
            ),
        ]
        manifest = make_mod(self.base / "multi", operations, payload_bytes)
        result = build_mod(manifest, source, self.registry)
        self.assertEqual(
            [item.target for item in result.outputs],
            [SINGLE_TARGET, TARGET2],
        )
        files = {item.path: item.data for item in result.files}
        self.assertEqual(files[SINGLE_TARGET], b"new-blob")
        self.assertEqual(files[TARGET2], b"other-new")

    def test_build_verifies_payload_files_and_reports_failures(self):
        operation = raw_bundle_operation()
        payload_bytes = raw_payloads()

        manifest = make_mod(self.base / "missing-file", [operation], payload_bytes)
        (manifest.parent / "raw" / "DT_Test.uexp").unlink()
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        self.assertIn("DT_Test.uexp", str(ctx.exception))

        declared = [
            payload_entry("raw/DT_Test.uasset", payload_bytes["raw/DT_Test.uasset"]),
            {
                "path": "raw/DT_Test.uexp",
                "sha256": sha256(payload_bytes["raw/DT_Test.uexp"]),
                "size": len(payload_bytes["raw/DT_Test.uexp"]) + 1,
            },
        ]
        manifest = make_mod(
            self.base / "wrong-size", [operation], payload_bytes, payloads=declared
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        self.assertIn("size mismatch", str(ctx.exception))

        declared = [
            payload_entry("raw/DT_Test.uasset", payload_bytes["raw/DT_Test.uasset"]),
            {
                "path": "raw/DT_Test.uexp",
                "sha256": "0" * 64,
                "size": len(payload_bytes["raw/DT_Test.uexp"]),
            },
        ]
        manifest = make_mod(
            self.base / "wrong-hash", [operation], payload_bytes, payloads=declared
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        self.assertIn("SHA-256 mismatch", str(ctx.exception))

        manifest = make_mod(self.base / "not-declared", [operation], payload_bytes)
        document = json.loads(manifest.read_text(encoding="utf-8"))
        document["payloads"] = [payload_entry("raw/DT_Test.uasset", payload_bytes["raw/DT_Test.uasset"])]
        manifest.write_text(json.dumps(document), encoding="utf-8")
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        self.assertIn("not declared in manifest payloads", str(ctx.exception))

        manifest = make_mod(
            self.base / "partial",
            [
                raw_operation(
                    {"DT_Test.uasset": "raw/DT_Test.uasset"}
                )
            ],
            payload_bytes,
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        self.assertIn("must supply every bundle file exactly", str(ctx.exception))

        malformed = make_mod(
            self.base / "malformed-schema",
            [raw_operation({"DT_Test.uasset": 5})],
            payload_bytes,
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(malformed, self.source, self.registry)
        self.assertIn("operation 1 is invalid", str(ctx.exception))

    def test_raw_operation_requires_1_2_0_payloads_and_conflicts_with_other_codecs(self):
        payload_bytes = raw_payloads()
        old_manifest = make_mod(
            self.base / "old-version",
            [raw_bundle_operation()],
            payload_bytes,
            version="1.1.0",
        )
        self.assertEqual(validate(old_manifest), ("1.1.0", 1))
        with self.assertRaises(BuildError) as ctx:
            build_mod(old_manifest, self.source, self.registry)
        self.assertIn("not declared in manifest payloads", str(ctx.exception))

        mixed_manifest = make_mod(
            self.base / "mixed",
            [
                raw_bundle_operation(),
                {
                    "op": "datatable.set_cell",
                    "target": TARGET,
                    "params": {"row": "Alpha", "property": "Level", "value": 1},
                },
            ],
            payload_bytes,
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(mixed_manifest, self.source, self.registry)
        self.assertIn("conflicting codecs", str(ctx.exception))

        two_raw_manifest = make_mod(
            self.base / "two-raw",
            [
                raw_bundle_operation(),
                raw_bundle_operation(
                    payload_uasset="raw/other.uasset",
                    payload_uexp="raw/other.uexp",
                ),
            ],
            {
                **payload_bytes,
                "raw/other.uasset": b"another-uasset",
                "raw/other.uexp": b"another-uexp",
            },
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(two_raw_manifest, self.source, self.registry)
        self.assertIn("conflicting operations 1 and 2", str(ctx.exception))
        self.assertIn("raw asset bundle", str(ctx.exception))

        missing_target_manifest = make_mod(
            self.base / "missing-target",
            [raw_bundle_operation(target="Record/Content/Test/Missing.uasset")],
            payload_bytes,
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(missing_target_manifest, self.source, self.registry)
        self.assertIn("not present in the asset source", str(ctx.exception))

    def test_payload_path_cannot_reference_the_manifest(self):
        manifest = write_manifest_dir(
            self.base / "self-ref",
            make_document(
                [raw_operation({"Blob.bin": "mod.json"}, target=SINGLE_TARGET)],
                [{"path": "mod.json", "sha256": "0" * 64, "size": 1}],
            ),
            name="mod.json",
        )
        self.assertEqual(validate(manifest), ("1.2.0", 1))
        source = MemoryAssetSource({SINGLE_TARGET: AssetBundle({"Blob.bin": b"old"})})
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, source, self.registry)
        self.assertIn("must not reference the manifest", str(ctx.exception))

    def test_linked_payload_paths_are_rejected(self):
        source = MemoryAssetSource({SINGLE_TARGET: AssetBundle({"Blob.bin": b"old"})})
        outside = self.base / "outside.bin"
        outside.write_bytes(b"outside-bytes")
        link_root = self.base / "linked"
        (link_root / "content").mkdir(parents=True)
        (link_root / "raw").mkdir()
        (link_root / "content" / "notes.json").write_text(
            json.dumps({"title": "Linked", "description": "Synthetic link test."}),
            encoding="utf-8",
        )
        link = link_root / "raw" / "link.bin"
        try:
            os.symlink(outside, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation is not available on this platform")
        document = make_document(
            [raw_operation({"Blob.bin": "raw/link.bin"}, target=SINGLE_TARGET)],
            [payload_entry("raw/link.bin", b"outside-bytes")],
        )
        manifest = link_root / "manifest.json"
        manifest.write_text(json.dumps(document), encoding="utf-8")
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, source, self.registry)
        self.assertIn("linked payload paths are forbidden", str(ctx.exception))

    def test_payload_aware_operation_handler_capability(self):
        class PayloadHandler:
            op = "toy.payload"
            codec_id = RAW_CODEC
            api_version = API_VERSION

            def __init__(self):
                self.payloads_seen = None

            def validate(self, operation):
                if not isinstance(operation, ModOperation) or operation.op != self.op:
                    raise ContractError("toy.payload requires its own operation")
                if set(operation.params) != {"value"}:
                    raise ContractError("toy.payload requires only value")

            def apply(self, value, operation):
                raise AssertionError("apply() must not be called for payload-aware handlers")

            def apply_with_payloads(self, value, operation, payloads):
                self.payloads_seen = payloads
                name = operation.params["value"]
                if name not in payloads:
                    raise ContractError(f"missing payload: {name}")
                if not isinstance(value, AssetBundle):
                    raise ContractError("toy.payload requires an AssetBundle")
                path = next(iter(value.files))
                return value.with_file(path, payloads[name])

        handler = PayloadHandler()
        registry = record_registry()
        registry.register_operation(handler)
        source = MemoryAssetSource(
            {SINGLE_TARGET: AssetBundle({"Blob.bin": b"old"})}
        )
        manifest = make_mod(
            self.base / "capability",
            [
                {
                    "op": "toy.payload",
                    "target": SINGLE_TARGET,
                    "params": {"value": "raw/Blob.bin"},
                }
            ],
            {"raw/Blob.bin": b"new"},
        )
        result = build_mod(manifest, source, registry)
        self.assertEqual(
            result.files[0].data,
            b"new",
        )
        self.assertIsInstance(handler.payloads_seen, MappingProxyType)
        self.assertEqual(handler.payloads_seen["raw/Blob.bin"], b"new")
        with self.assertRaises(TypeError):
            handler.payloads_seen["raw/new.bin"] = b"x"

        class NonCallablePayloadHandler(PayloadHandler):
            op = "toy.badpayload"
            apply_with_payloads = 5

        registry2 = record_registry()
        registry2.register_operation(NonCallablePayloadHandler())
        manifest2 = make_mod(
            self.base / "bad-capability",
            [
                {
                    "op": "toy.badpayload",
                    "target": SINGLE_TARGET,
                    "params": {"value": "raw/Blob.bin"},
                }
            ],
            {"raw/Blob.bin": b"new"},
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest2, source, registry2)
        self.assertIn("apply_with_payloads must be callable", str(ctx.exception))


class RawBundleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)

    def make_bundle_case(self, *, mod_id="raw-bundle"):
        stage, staged, staged_path, staged_sha = write_stage(
            self.base, mod_id=mod_id, format_version="1.2.0"
        )
        payload = b"synthetic replacement bytes"
        manifest = make_mod(
            self.base / "source",
            [raw_operation({"New.uasset": "raw/New.uasset"}, target=RAW_TARGET)],
            {"raw/New.uasset": payload},
            mod_id=mod_id,
        )
        output = self.base / "dist" / f"{mod_id}.moonmod"
        repak = FakeRepak(staged_path, staged_sha)
        result = build_mod_bundle(staged, manifest, output, repak)
        return result, output, repak, payload

    def rewrite_metadata(self, entries, transform):
        def apply(data):
            metadata = json.loads(data.decode("utf-8"))
            transform(metadata)
            return (json.dumps(metadata, indent=2, sort_keys=True) + "\n").encode("utf-8")

        return rewrite_member(entries, "bundle.json", apply)

    def rewrite_manifest(self, entries, transform):
        def apply(data):
            document = json.loads(data.decode("utf-8"))
            transform(document)
            return json.dumps(document, separators=(",", ":")).encode("utf-8")

        rewritten = rewrite_member(entries, "source/manifest.json", apply)
        manifest_data = next(
            data for name, data in rewritten if name == "source/manifest.json"
        )
        metadata = json.loads(
            next(data for name, data in rewritten if name == "bundle.json").decode("utf-8")
        )
        metadata["source"]["manifest"]["sha256"] = sha256(manifest_data)
        metadata["source"]["manifest"]["size"] = len(manifest_data)
        metadata_bytes = (
            json.dumps(metadata, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        return [
            ("bundle.json", metadata_bytes) if name == "bundle.json" else (name, data)
            for name, data in rewritten
        ]

    def test_bundle_1_2_0_includes_and_verifies_source_payloads(self):
        result, output, repak, payload = self.make_bundle_case()
        self.assertEqual(result.manifest_format_version, "1.2.0")
        self.assertEqual(
            [item.path for item in result.source_files],
            ["source/files/content/notes.json"],
        )
        self.assertEqual(
            [item.path for item in result.source_payloads],
            ["source/payloads/raw/New.uasset"],
        )
        self.assertEqual(result.source_payloads[0].sha256, sha256(payload))
        self.assertEqual(result.source_payloads[0].size, len(payload))
        entries = read_archive_entries(output)
        self.assertEqual(
            [name for name, _data in entries],
            [
                "bundle.json",
                "payload/raw-bundle.pak",
                "source/files/content/notes.json",
                "source/manifest.json",
                "source/payloads/raw/New.uasset",
            ],
        )
        loaded = load_mod_bundle(output)
        self.assertEqual(loaded.manifest_format_version, "1.2.0")
        self.assertEqual(loaded.source_payloads, result.source_payloads)
        self.assertEqual(loaded.source_files, result.source_files)
        self.assertEqual(loaded.pak_data, repak.pak_bytes)

    def test_bundle_1_2_0_is_deterministic_and_installs_through_verify(self):
        result, output, repak, payload = self.make_bundle_case()
        stage = load_staged_build(self.base / "stage")
        second = self.base / "dist" / "second.moonmod"
        build_mod_bundle(
            stage,
            self.base / "source" / "manifest.json",
            second,
            repak,
        )
        self.assertEqual(output.read_bytes(), second.read_bytes())
        loaded = load_mod_bundle(output)
        install_payload = verify_mod_bundle(loaded, repak)
        self.assertEqual(install_payload.mod_id, "raw-bundle")
        self.assertEqual(
            install_payload.files[0].path,
            "Record/Content/Paks/raw-bundle_P.pak",
        )
        self.assertEqual(install_payload.files[0].data, b"bundle pak bytes")

    def test_bundle_1_2_0_rejects_tampered_payloads_and_metadata(self):
        result, output, repak, payload = self.make_bundle_case()
        entries = read_archive_entries(output)
        payload_member = "source/payloads/raw/New.uasset"

        tampered = rewrite_member(
            entries, payload_member, lambda _data: b"x" * len(payload)
        )
        path = self.base / "tampered-payload.moonmod"
        write_archive_entries(path, tampered)
        with self.assertRaises(BundleError):
            load_mod_bundle(path)

        extra_payload_member = entries + [
            ("source/payloads/raw/Extra.bin", b"extra")
        ]
        path = self.base / "extra-payload-member.moonmod"
        write_archive_entries(path, extra_payload_member)
        with self.assertRaises(BundleError):
            load_mod_bundle(path)

        missing_payload_member = [
            entry for entry in entries if entry[0] != payload_member
        ]
        path = self.base / "missing-payload-member.moonmod"
        write_archive_entries(path, missing_payload_member)
        with self.assertRaises(BundleError):
            load_mod_bundle(path)

        manifest_pin = self.rewrite_manifest(
            entries,
            lambda document: document["payloads"][0].update(
                {"sha256": "0" * 64}
            ),
        )
        path = self.base / "manifest-pin.moonmod"
        write_archive_entries(path, manifest_pin)
        with self.assertRaises(BundleError) as ctx:
            load_mod_bundle(path)
        self.assertIn("manifest integrity check", str(ctx.exception))

        metadata_pin = self.rewrite_metadata(
            entries,
            lambda metadata: metadata["source"]["payloads"][0].update(
                {"sha256": "0" * 64}
            ),
        )
        path = self.base / "metadata-pin.moonmod"
        write_archive_entries(path, metadata_pin)
        with self.assertRaises(BundleError):
            load_mod_bundle(path)

        metadata_missing = self.rewrite_metadata(
            entries,
            lambda metadata: metadata["source"].pop("payloads"),
        )
        path = self.base / "metadata-missing.moonmod"
        write_archive_entries(path, metadata_missing)
        with self.assertRaises(BundleError):
            load_mod_bundle(path)

        metadata_size = self.rewrite_metadata(
            entries,
            lambda metadata: metadata["source"]["payloads"][0].update(
                {"size": len(payload) - 1}
            ),
        )
        path = self.base / "metadata-size.moonmod"
        write_archive_entries(path, metadata_size)
        with self.assertRaises(BundleError):
            load_mod_bundle(path)

        metadata_path = self.rewrite_metadata(
            entries,
            lambda metadata: metadata["source"]["payloads"][0].update(
                {"path": "source/payloads/raw/Other.uasset"}
            ),
        )
        path = self.base / "metadata-path.moonmod"
        write_archive_entries(path, metadata_path)
        with self.assertRaises(BundleError):
            load_mod_bundle(path)

    def test_catalog_supports_1_2_0_bundles_with_source_payloads(self):
        result, output, repak, payload = self.make_bundle_case(
            mod_id="raw-catalog"
        )
        catalog_path = self.base / "catalog.json"
        build_mod_catalog([output], catalog_path)
        loaded = load_mod_catalog(catalog_path)
        self.assertEqual(len(loaded.entries), 1)
        entry = loaded.entries[0]
        self.assertEqual(entry.mod_id, "raw-catalog")
        self.assertEqual(entry.manifest_format_version, "1.2.0")
        self.assertEqual(entry.source_file_count, 1)
        verified = verify_mod_catalog(loaded)
        self.assertEqual(verified, (entry,))

    def test_old_bundle_format_has_no_payload_metadata(self):
        stage, staged, staged_path, staged_sha = write_stage(
            self.base / "old", mod_id="old-bundle", format_version="1.1.0"
        )
        manifest = write_old_manifest(
            self.base / "old", mod_id="old-bundle", format_version="1.1.0"
        )
        repak = FakeRepak(staged_path, staged_sha)
        output = self.base / "old" / "dist" / "old-bundle.moonmod"
        result = build_mod_bundle(staged, manifest, output, repak)
        self.assertEqual(result.source_payloads, ())
        entries = read_archive_entries(output)
        metadata = json.loads(
            next(data for name, data in entries if name == "bundle.json").decode("utf-8")
        )
        self.assertNotIn("payloads", metadata["source"])
        loaded = load_mod_bundle(output)
        self.assertEqual(loaded.source_payloads, ())

        bad_metadata = self.rewrite_metadata(
            entries,
            lambda value: value["source"].update({"payloads": []}),
        )
        bad_path = self.base / "old" / "dist" / "old-extra.moonmod"
        write_archive_entries(bad_path, bad_metadata)
        with self.assertRaises(BundleError):
            load_mod_bundle(bad_path)


if __name__ == "__main__":
    unittest.main()
