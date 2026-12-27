from dataclasses import replace
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import (
    API_VERSION,
    AdapterRegistry,
    AssetBundle,
    BuildError,
    InstallError,
    Installer,
    MemoryAssetSource,
    StagedBuild,
    StagedFile,
    build_mod,
    load_mod,
    load_staged_build,
    read_validated_manifest,
    stage_build,
    validate,
)
from moonanchor import install as install_module
from moonanchor.adapters.record import (
    AssetCatalog,
    CatalogEntry,
    DataTableCodec,
    DataTableSetCellHandler,
    RecordProfile,
    record_registry,
)
from tests.test_record_datatable import build_fixture, fname, prop

TARGET = "Record/Content/Test/DT_Test.uasset"
UEXP_TARGET = "Record/Content/Test/DT_Test.uexp"


def fixture_bundle():
    fixture = build_fixture()
    return AssetBundle({
        "DT_Test.uasset": fixture["uasset"],
        "DT_Test.uexp": fixture["uexp"],
    })


def write_mod(root, operations, *, mod_id="pipeline-test", version="1.1.0"):
    root = Path(root)
    (root / "content").mkdir(parents=True, exist_ok=True)
    (root / "content" / "notes.json").write_text(
        json.dumps({"title": "Pipeline test", "description": "Synthetic test mod."}),
        encoding="utf-8",
    )
    document = {
        "format_version": version,
        "id": mod_id,
        "content": ["content/notes.json"],
        "operations": operations,
    }
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps(document), encoding="utf-8")
    return manifest


def cell_operation(row="Alpha", prop="Level", value=9):
    return {
        "op": "datatable.set_cell",
        "target": TARGET,
        "params": {"row": row, "property": prop, "value": value},
    }


class ManifestOperationsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)

    def test_example_datatable_patch_manifest_validates(self):
        example = ROOT / "examples/datatable-patch/manifest.json"
        self.assertEqual(validate(example), ("1.1.0", 1))
        mod = load_mod(example)
        self.assertEqual(mod.id, "datatable-patch-example")
        self.assertEqual(mod.operations[0].op, "datatable.set_cell")

    def test_example_locres_patch_manifest_validates(self):
        example = ROOT / "examples/locres-patch/manifest.json"
        self.assertEqual(validate(example), ("1.1.0", 1))
        mod = load_mod(example)
        self.assertEqual(mod.id, "locres-patch-example")
        self.assertEqual(mod.operations[0].op, "locres.replace_string")
        self.assertEqual(mod.operations[0].params["key"], "K3")

    def test_manifest_version_1_1_loads_operations(self):
        manifest = write_mod(
            self.base / "mod",
            [
                cell_operation(),
                cell_operation(prop="Title", value="Edited"),
            ],
            mod_id="ops-sample",
        )
        data = read_validated_manifest(manifest)
        self.assertEqual(data["format_version"], "1.1.0")
        self.assertEqual(len(data["operations"]), 2)
        self.assertEqual(validate(manifest), ("1.1.0", 1))
        mod = load_mod(manifest)
        self.assertEqual(mod.id, "ops-sample")
        self.assertEqual(len(mod.operations), 2)
        self.assertEqual(mod.operations[0].op, "datatable.set_cell")
        self.assertEqual(mod.operations[0].target, TARGET)
        self.assertEqual(mod.operations[0].params["value"], 9)
        with self.assertRaises(TypeError):
            mod.operations[0].params["value"] = 10

    def test_manifest_rejects_invalid_operation_schema(self):
        valid = cell_operation()
        cases = [
            ("1.0.0", [valid]),
            ("1.1.0", []),
            ("1.1.0", [valid] * 101),
            ("1.1.0", [{"op": "datatable.set_cell", "target": TARGET}]),
            ("1.1.0", [{**valid, "extra": 1}]),
            ("1.1.0", [{**valid, "op": "Bad Op"}]),
            ("1.1.0", [{**valid, "target": "../escape.uasset"}]),
            ("1.1.0", [{**valid, "params": []}]),
            ("1.1.0", [{**valid, "params": {"bad": float("nan")}}]),
            ("1.1.0", [{"op": "datatable.set_cell", "target": TARGET, "params": "x"}]),
        ]
        for version, operations in cases:
            with self.subTest(version=version, operations=str(operations)[:80]):
                document = {
                    "format_version": version,
                    "id": "bad-ops",
                    "content": ["content/notes.json"],
                    "operations": operations,
                }
                mod_dir = self.base / "bad"
                write_mod(mod_dir, [cell_operation()])
                manifest = mod_dir / "manifest.json"
                manifest.write_text(json.dumps(document), encoding="utf-8")
                with self.assertRaises((ValueError, TypeError)):
                    validate(manifest)

    def test_manifest_rejects_reserved_mod_ids(self):
        for mod_id in ("con", "prn", "aux", "nul", "com1", "com9", "lpt1", "lpt9"):
            with self.subTest(mod_id=mod_id):
                manifest = write_mod(
                    self.base / f"reserved-{mod_id}",
                    [cell_operation()],
                    mod_id=mod_id,
                )
                with self.assertRaises((ValueError, TypeError)):
                    validate(manifest)

    def test_duplicate_keys_inside_operations_are_rejected(self):
        mod_dir = self.base / "dup"
        write_mod(mod_dir, [cell_operation()])
        manifest = mod_dir / "manifest.json"
        text = manifest.read_text(encoding="utf-8").replace(
            '"value": 9', '"value": 9, "value": 10'
        )
        manifest.write_text(text, encoding="utf-8")
        with self.assertRaises(ValueError):
            load_mod(manifest)


class BuildPipelineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.bundle = fixture_bundle()
        self.source = MemoryAssetSource({TARGET: self.bundle})
        self.registry = record_registry()

    def make_build(self, operations, mod_id="pipeline-test"):
        manifest = write_mod(self.base / mod_id, operations, mod_id=mod_id)
        return build_mod(manifest, self.source, self.registry)

    def custom_bundle(self, alpha_props):
        fixture = build_fixture(
            raw_rows=[(fname("Alpha"), alpha_props)]
        )
        return AssetBundle({
            "DT_Test.uasset": fixture["uasset"],
            "DT_Test.uexp": fixture["uexp"],
        })

    def decode_files(self, output):
        return DataTableCodec().decode(AssetBundle({
            Path(item.path).name: item.data for item in output.files
        }))

    def test_build_applies_operations_and_is_deterministic(self):
        operations = [
            cell_operation("Alpha", "Level", 9),
            cell_operation("Alpha", "Rate", 2.25),
            cell_operation("Alpha", "Title", "Edited"),
        ]
        result = self.make_build(operations)
        self.assertEqual(result.format_version, "1.1.0")
        self.assertEqual(result.mod_id, "pipeline-test")
        self.assertEqual(len(result.outputs), 1)
        output = result.outputs[0]
        self.assertEqual(output.target, TARGET)
        self.assertEqual(output.codec_id, "record.datatable")
        self.assertTrue(output.changed)
        self.assertEqual(
            [item.path for item in output.files],
            [TARGET, UEXP_TARGET],
        )
        report = result.report()
        self.assertIn("MOON ANCHOR build report", report)
        self.assertIn("Mod: pipeline-test", report)
        self.assertIn("changed", report)
        for item in output.files:
            self.assertIn(item.sha256, report)
        again = self.make_build(operations)
        self.assertEqual(again.report(), report)
        self.assertEqual(
            [(item.path, item.data) for item in again.files],
            [(item.path, item.data) for item in result.files],
        )
        rebuilt = AssetBundle({
            Path(item.path).name: item.data for item in output.files
        })
        decoded = DataTableCodec().decode(rebuilt)
        alpha = decoded.row("Alpha")
        self.assertEqual(alpha.get("Level").value, 9)
        self.assertEqual(alpha.get("Rate").value, 2.25)
        self.assertEqual(alpha.get("Title").value, "Edited")
        self.assertEqual(decoded.row("Row_1").get("Title").value, "Second")
        # Original source bundle is pristine.
        self.assertEqual(
            self.source.read_asset(TARGET).files["DT_Test.uexp"],
            self.bundle.files["DT_Test.uexp"],
        )

    def test_noop_cell_edit_is_staged_unchanged(self):
        result = self.make_build([cell_operation("Alpha", "Level", 5)])
        output = result.outputs[0]
        self.assertFalse(output.changed)
        self.assertEqual(
            {item.path: item.data for item in output.files},
            {
                TARGET: self.bundle.files["DT_Test.uasset"],
                UEXP_TARGET: self.bundle.files["DT_Test.uexp"],
            },
        )

    def test_float32_rounding_passes_structural_verification(self):
        result = self.make_build([cell_operation("Alpha", "Rate", 0.1)])
        output = result.outputs[0]
        self.assertTrue(output.changed)
        rebuilt = AssetBundle({
            Path(item.path).name: item.data for item in output.files
        })
        decoded = DataTableCodec().decode(rebuilt)
        canonical = struct.unpack("<f", struct.pack("<f", 0.1))[0]
        self.assertNotEqual(canonical, 0.1)
        self.assertEqual(decoded.row("Alpha").get("Rate").value, canonical)
        self.assertAlmostEqual(
            decoded.row("Alpha").get("Rate").value,
            0.1,
            places=6,
        )

    def test_unrelated_edit_with_existing_nan_passes_structural_verification(self):
        bundle = self.custom_bundle([
            prop("Level", "IntProperty", struct.pack("<i", 5)),
            prop("Rate", "FloatProperty", struct.pack("<f", float("nan"))),
        ])
        manifest = write_mod(
            self.base / "nan-mod",
            [cell_operation("Alpha", "Level", 7)],
            mod_id="nan-mod",
        )
        result = build_mod(
            manifest,
            MemoryAssetSource({TARGET: bundle}),
            self.registry,
        )
        decoded = self.decode_files(result.outputs[0])
        self.assertEqual(decoded.row("Alpha").get("Level").value, 7)
        self.assertTrue(math.isnan(decoded.row("Alpha").get("Rate").value))

    def test_signed_zero_edit_is_preserved_and_verified(self):
        bundle = self.custom_bundle([
            prop("Rate", "FloatProperty", struct.pack("<f", 0.0)),
        ])
        manifest = write_mod(
            self.base / "signed-zero-mod",
            [cell_operation("Alpha", "Rate", -0.0)],
            mod_id="signed-zero-mod",
        )
        result = build_mod(
            manifest,
            MemoryAssetSource({TARGET: bundle}),
            self.registry,
        )
        output = result.outputs[0]
        self.assertTrue(output.changed)
        decoded = self.decode_files(output)
        value = decoded.row("Alpha").get("Rate").value
        self.assertEqual(math.copysign(1.0, value), -1.0)

    def test_build_rejects_bad_targets_duplicates_and_failures(self):
        failures = [
            (
                "unknown target",
                [{**cell_operation(), "target": "Record/Content/Test/Missing.uasset"}],
                "not present in the asset source",
            ),
            (
                "duplicate operation",
                [cell_operation(), cell_operation()],
                "duplicate operation",
            ),
            (
                "unknown operation handler",
                [{**cell_operation(), "op": "unknown.op"}],
                "operation 1 is invalid",
            ),
            (
                "handler validation failure",
                [
                    {
                        "op": "datatable.set_cell",
                        "target": TARGET,
                        "params": {"row": "Alpha", "property": "Level"},
                    }
                ],
                "operation 1 is invalid",
            ),
            (
                "handler apply failure",
                [cell_operation("MissingRow", "Level", 1)],
                "failed on target",
            ),
            (
                "bad value type",
                [cell_operation("Alpha", "Level", "not-an-int")],
                "failed on target",
            ),
        ]
        for label, operations, needle in failures:
            with self.subTest(case=label):
                manifest = write_mod(
                    self.base / f"bad-{label.replace(' ', '-')}",
                    operations,
                    mod_id="bad-build",
                )
                with self.assertRaises(BuildError) as ctx:
                    build_mod(manifest, self.source, self.registry)
                self.assertIn(needle, str(ctx.exception))

    def test_build_requires_registry_and_source_contracts(self):
        manifest = write_mod(self.base / "bad-contract", [cell_operation()])
        with self.assertRaises(BuildError):
            build_mod(manifest, self.source, object())
        with self.assertRaises(BuildError):
            build_mod(manifest, object(), self.registry)

    def test_build_rejects_codec_failing_noop_contract(self):
        class BrokenCodec(DataTableCodec):
            def encode(self, value, original):
                return original.with_file("DT_Test.uexp", original.read("DT_Test.uexp") + b"!")

        registry = AdapterRegistry()
        registry.register_codec(BrokenCodec())
        registry.register_operation(DataTableSetCellHandler())
        manifest = write_mod(self.base / "broken-codec", [cell_operation()])
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, registry)
        self.assertIn("no-op round-trip", str(ctx.exception))

    def test_build_rejects_codec_that_ignores_edits(self):
        class IgnoringCodec(DataTableCodec):
            def encode(self, value, original):
                return original

        registry = AdapterRegistry()
        registry.register_codec(IgnoringCodec())
        registry.register_operation(DataTableSetCellHandler())
        manifest = write_mod(self.base / "ignoring-codec", [cell_operation()])
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, registry)
        self.assertIn("structural verification", str(ctx.exception))


class StagingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.result = build_mod(
            write_mod(self.base / "mod", [cell_operation()]),
            MemoryAssetSource({TARGET: fixture_bundle()}),
            record_registry(),
        )

    def test_stage_and_load_roundtrip_deterministic(self):
        first = stage_build(self.result, self.base / "stage-a")
        second = stage_build(self.result, self.base / "stage-b")
        first_files = sorted(
            path.relative_to(first).as_posix()
            for path in first.rglob("*")
            if path.is_file()
        )
        second_files = sorted(
            path.relative_to(second).as_posix()
            for path in second.rglob("*")
            if path.is_file()
        )
        self.assertEqual(first_files, second_files)
        for relative in first_files:
            self.assertEqual(
                (first / relative).read_bytes(), (second / relative).read_bytes()
            )
        self.assertIn("build.json", first_files)
        self.assertIn("build-report.txt", first_files)
        self.assertEqual(
            (first / "build-report.txt").read_text(encoding="utf-8"),
            self.result.report(),
        )
        staged = load_staged_build(first)
        self.assertEqual(staged.mod_id, "pipeline-test")
        self.assertEqual(staged.format_version, "1.1.0")
        self.assertEqual(staged.stage_version, 2)
        self.assertEqual(
            [item.path for item in staged.files],
            [TARGET, UEXP_TARGET],
        )
        self.assertEqual(len(staged.changed_files), 2)
        self.assertTrue(all(item.changed for item in staged.files))
        for item in staged.files:
            self.assertEqual(item.data, (first / "files" / item.path).read_bytes())
            self.assertEqual(item.sha256, hashlib.sha256(item.data).hexdigest())
        with self.assertRaises(BuildError):
            stage_build(self.result, first)

    def test_noop_stage_marks_files_unchanged_and_loads_legacy_stage(self):
        noop_result = build_mod(
            write_mod(
                self.base / "noop-mod",
                [cell_operation("Alpha", "Level", 5)],
                mod_id="noop-mod",
            ),
            MemoryAssetSource({TARGET: fixture_bundle()}),
            record_registry(),
        )
        stage = stage_build(noop_result, self.base / "noop-stage")
        staged = load_staged_build(stage)
        self.assertTrue(all(not item.changed for item in staged.files))
        self.assertEqual(staged.changed_files, ())

        metadata = json.loads((stage / "build.json").read_text(encoding="utf-8"))
        metadata["version"] = 1
        for record in metadata["files"]:
            record.pop("changed")
        (stage / "build.json").write_text(
            json.dumps(metadata), encoding="utf-8"
        )
        legacy = load_staged_build(stage)
        self.assertEqual(legacy.stage_version, 1)
        self.assertTrue(all(item.changed for item in legacy.files))

    def test_load_rejects_tampered_artifacts_and_metadata(self):
        stage = stage_build(self.result, self.base / "stage")
        artifact = stage / "files" / TARGET
        original = artifact.read_bytes()
        artifact.write_bytes(original + b"tamper")
        with self.assertRaises(BuildError) as ctx:
            load_staged_build(stage)
        self.assertIn("integrity", str(ctx.exception))
        artifact.write_bytes(original)

        metadata = stage / "build.json"
        original_metadata = metadata.read_text(encoding="utf-8")
        tampered_docs = [
            original_metadata.replace('"version": 2', '"version": 3'),
            original_metadata.replace('"mod_id": "pipeline-test"', '"mod_id": "Bad Id"'),
            original_metadata.replace(
                '"path": "Record/Content/Test/DT_Test.uasset"',
                '"path": "../escape.uasset"',
            ),
            original_metadata.replace(
                '"format_version": "1.1.0"',
                '"format_version": "1.1.0", "unexpected": 1',
            ),
            original_metadata.replace('"changed": true', '"changed": "yes"', 1),
            '{"version":1,"version":1,"mod_id":"pipeline-test","format_version":"1.1.0","files":[]}',
        ]
        for index, text in enumerate(tampered_docs):
            with self.subTest(case=index):
                metadata.write_text(text, encoding="utf-8")
                with self.assertRaises(BuildError):
                    load_staged_build(stage)
        metadata.write_text(original_metadata, encoding="utf-8")
        missing = stage / "files" / UEXP_TARGET
        missing_data = missing.read_bytes()
        missing.unlink()
        with self.assertRaises(BuildError):
            load_staged_build(stage)
        missing.write_bytes(missing_data)
        load_staged_build(stage)

    def test_stage_rejects_nonempty_and_linked_directory(self):
        occupied = self.base / "occupied"
        occupied.mkdir()
        (occupied / "file.txt").write_text("x", encoding="utf-8")
        with self.assertRaises(BuildError):
            stage_build(self.result, occupied)
        with self.assertRaises(BuildError):
            stage_build(object(), self.base / "bad-result")

    def test_stage_build_rejects_invalid_mod_id(self):
        from moonanchor import BuildResult

        for mod_id in ("con", "nul", "com1", "bad_id"):
            with self.subTest(mod_id=mod_id):
                bad = BuildResult(
                    format_version="1.1.0",
                    mod_id=mod_id,
                    operations=(),
                    outputs=(),
                )
                stage = self.base / f"bad-stage-{mod_id}"
                with self.assertRaises(BuildError):
                    stage_build(bad, stage)
                self.assertFalse(stage.exists())
        bad = replace(self.result, mod_id="con")
        stage = self.base / "bad-stage-replaced"
        with self.assertRaises(BuildError):
            stage_build(bad, stage)
        self.assertFalse(stage.exists())

    def test_stage_and_load_reject_junction_paths(self):
        target_stage = self.base / "junction-stage"
        original_is_junction = Path.is_junction

        def fake_junction(path):
            return path == target_stage or original_is_junction(path)

        with mock.patch.object(Path, "is_junction", fake_junction):
            with self.assertRaises(BuildError):
                stage_build(self.result, target_stage)

        stage = stage_build(self.result, self.base / "real-stage")
        files_dir = stage / "files"

        def fake_nested_junction(path):
            return path == files_dir or original_is_junction(path)

        with mock.patch.object(Path, "is_junction", fake_nested_junction):
            with self.assertRaises(BuildError):
                load_staged_build(stage)

    def test_stage_and_load_reject_link_before_dotdot_normalization(self):
        link_path = self.base / "link"
        tricky_stage = Path(str(link_path) + "/../stage")
        self.assertIn("..", tricky_stage.parts)
        original_is_symlink = Path.is_symlink

        def fake_symlink(path):
            return path == link_path or original_is_symlink(path)

        with mock.patch.object(Path, "is_symlink", fake_symlink):
            with self.assertRaises(BuildError) as ctx:
                stage_build(self.result, tricky_stage)
            self.assertIn("link", str(ctx.exception))
            self.assertFalse((self.base / "stage").exists())
            real_stage = stage_build(self.result, self.base / "real-stage")
            tricky_load = Path(str(link_path) + "/../real-stage")
            with self.assertRaises(BuildError) as load_ctx:
                load_staged_build(tricky_load)
            self.assertIn("link", str(load_ctx.exception))
            self.assertTrue(real_stage.is_dir())


class InstallerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "game"
        self.root.mkdir()
        self.target_dir = self.root / "Record/Content/Test"
        self.target_dir.mkdir(parents=True)
        self.fixture = build_fixture()
        self.original = {
            "DT_Test.uasset": self.fixture["uasset"],
            "DT_Test.uexp": self.fixture["uexp"],
        }
        for name, data in self.original.items():
            (self.target_dir / name).write_bytes(data)
        (self.target_dir / "notes.txt").write_bytes(b"unrelated")
        self.state = self.base / "state"
        self.bundle = fixture_bundle()
        self.source = MemoryAssetSource({TARGET: self.bundle})
        self.stage_root = self.base / "mod"
        self.result = build_mod(
            write_mod(self.stage_root, [cell_operation("Alpha", "Level", 9)]),
            self.source,
            record_registry(),
        )
        self.stage = stage_build(self.result, self.base / "stage")
        self.staged = load_staged_build(self.stage)
        self.installer = Installer(self.root, self.state)

    def snapshot_root(self):
        return {
            path.relative_to(self.root).as_posix(): path.read_bytes()
            for path in sorted(self.root.rglob("*"))
            if path.is_file()
        }

    def test_dry_run_plan_writes_nothing(self):
        before = self.snapshot_root()
        plan = self.installer.plan_install(self.staged)
        self.assertEqual(plan.mod_id, "pipeline-test")
        self.assertEqual(
            [item.path for item in plan.files],
            [TARGET, UEXP_TARGET],
        )
        self.assertTrue(all(item.action == "replace" for item in plan.files))
        self.assertEqual(self.snapshot_root(), before)
        self.assertFalse(self.state.exists())

    def test_full_vertical_slice_install_verify_uninstall(self):
        before = self.snapshot_root()
        record = self.installer.apply_install(self.staged)
        self.assertEqual(record.mod_id, "pipeline-test")
        self.assertEqual(len(record.files), 2)
        self.assertTrue(all(item.existed_before for item in record.files))
        original_by_path = {
            TARGET: self.fixture["uasset"],
            UEXP_TARGET: self.fixture["uexp"],
        }
        for item in record.files:
            self.assertEqual(
                item.original_sha256,
                hashlib.sha256(original_by_path[item.path]).hexdigest(),
            )
            self.assertEqual(
                (self.root / item.path).read_bytes(),
                next(
                    staged.data
                    for staged in self.staged.files
                    if staged.path == item.path
                ),
            )
        self.assertEqual((self.target_dir / "notes.txt").read_bytes(), b"unrelated")
        patched = DataTableCodec().decode(AssetBundle({
            "DT_Test.uasset": (self.target_dir / "DT_Test.uasset").read_bytes(),
            "DT_Test.uexp": (self.target_dir / "DT_Test.uexp").read_bytes(),
        }))
        self.assertEqual(patched.row("Alpha").get("Level").value, 9)
        self.assertEqual(self.installer.verify_install("pipeline-test"), record)

        with self.assertRaises(InstallError):
            self.installer.plan_install(self.staged)

        second = build_mod(
            write_mod(
                self.base / "second-mod",
                [cell_operation("Alpha", "Level", 11)],
                mod_id="second-mod",
            ),
            self.source,
            record_registry(),
        )
        second_staged = load_staged_build(
            stage_build(second, self.base / "second-stage")
        )
        with self.assertRaises(InstallError) as ctx:
            self.installer.plan_install(second_staged)
        self.assertIn("already managed", str(ctx.exception))

        uninstall_plan = self.installer.plan_uninstall("pipeline-test")
        self.assertTrue(all(item.action == "restore" for item in uninstall_plan.files))
        self.assertEqual(
            (self.target_dir / "DT_Test.uasset").read_bytes(),
            next(f.data for f in self.staged.files if f.path == TARGET),
        )
        restored = self.installer.apply_uninstall("pipeline-test")
        self.assertEqual(restored.mod_id, "pipeline-test")
        self.assertEqual(self.snapshot_root(), before)
        with self.assertRaises(InstallError):
            self.installer.verify_install("pipeline-test")
        self.assertFalse((self.state / "installs/pipeline-test.json").exists())

    def test_created_file_and_directories_are_removed_on_uninstall(self):
        data = b"new file content"
        staged = StagedBuild(
            root=self.base / "manual-stage",
            mod_id="new-file",
            format_version="1.1.0",
            files=(
                StagedFile(
                    path="NewDir/Sub/new.bin",
                    target="NewDir/Sub/new.bin",
                    data=data,
                    sha256=hashlib.sha256(data).hexdigest(),
                    size=len(data),
                ),
            ),
        )
        plan = self.installer.plan_install(staged)
        self.assertEqual(plan.files[0].action, "create")
        record = self.installer.apply_install(staged)
        self.assertEqual(record.files[0].path, "NewDir/Sub/new.bin")
        self.assertFalse(record.files[0].existed_before)
        self.assertEqual((self.root / "NewDir/Sub/new.bin").read_bytes(), data)
        uninstall_plan = self.installer.plan_uninstall("new-file")
        self.assertEqual(uninstall_plan.files[0].action, "remove")
        self.installer.apply_uninstall("new-file")
        self.assertFalse((self.root / "NewDir").exists())

    def test_modified_installed_file_blocks_verify_and_uninstall(self):
        self.installer.apply_install(self.staged)
        target = self.root / TARGET
        target.write_bytes(b"tampered by user")
        with self.assertRaises(InstallError):
            self.installer.verify_install("pipeline-test")
        with self.assertRaises(InstallError) as ctx:
            self.installer.plan_uninstall("pipeline-test")
        self.assertIn("modified since install", str(ctx.exception))
        with self.assertRaises(InstallError):
            self.installer.apply_uninstall("pipeline-test")
        self.assertEqual(target.read_bytes(), b"tampered by user")
        self.assertTrue((self.state / "installs/pipeline-test.json").exists())

    def test_install_records_are_bound_to_game_root(self):
        self.installer.apply_install(self.staged)
        other_root = self.base / "other-game"
        other_root.mkdir()
        other_installer = Installer(other_root, self.state)
        for action in (
            lambda: other_installer.verify_install("pipeline-test"),
            lambda: other_installer.plan_uninstall("pipeline-test"),
            lambda: other_installer.apply_uninstall("pipeline-test"),
        ):
            with self.subTest(action=action):
                with self.assertRaises(InstallError) as ctx:
                    action()
                self.assertIn("another game root", str(ctx.exception))
        self.assertFalse((other_root / TARGET).exists())
        self.assertFalse((other_root / UEXP_TARGET).exists())
        self.assertTrue((self.state / "installs/pipeline-test.json").exists())
        self.assertTrue(self.installer.verify_install("pipeline-test"))

    def test_overlap_detection_is_case_insensitive(self):
        self.installer.apply_install(self.staged)
        lower_path = TARGET.lower()
        data = b"conflicting file"
        staged = StagedBuild(
            root=self.base / "case-stage",
            mod_id="case-conflict",
            format_version="1.1.0",
            files=(
                StagedFile(
                    path=lower_path,
                    target=lower_path,
                    data=data,
                    sha256=hashlib.sha256(data).hexdigest(),
                    size=len(data),
                ),
            ),
        )
        with self.assertRaises(InstallError) as ctx:
            self.installer.plan_install(staged)
        self.assertIn("already managed", str(ctx.exception))
        self.assertFalse((self.state / "installs/case-conflict.json").exists())

        same_mod_case = StagedBuild(
            root=self.base / "case-stage",
            mod_id="case-duplicate",
            format_version="1.1.0",
            files=(
                StagedFile(
                    path=TARGET,
                    target=TARGET,
                    data=data,
                    sha256=hashlib.sha256(data).hexdigest(),
                    size=len(data),
                ),
                StagedFile(
                    path=lower_path,
                    target=lower_path,
                    data=data,
                    sha256=hashlib.sha256(data).hexdigest(),
                    size=len(data),
                ),
            ),
        )
        self.installer.apply_uninstall("pipeline-test")
        with self.assertRaises(InstallError) as ctx:
            self.installer.plan_install(same_mod_case)
        self.assertIn("duplicate staged output path", str(ctx.exception))

    def test_failed_install_rolls_back_applied_files(self):
        before = self.snapshot_root()
        real_write = install_module._atomic_write

        def flaky_write(path, data):
            candidate = Path(path)
            if candidate.name.endswith(".uexp") and self.root in candidate.parents:
                raise OSError("simulated write failure")
            return real_write(path, data)

        with mock.patch.object(install_module, "_atomic_write", side_effect=flaky_write):
            with self.assertRaises(InstallError) as ctx:
                self.installer.apply_install(self.staged)
        self.assertIn("simulated write failure", str(ctx.exception))
        self.assertEqual(self.snapshot_root(), before)
        self.assertFalse((self.state / "installs/pipeline-test.json").exists())

    def test_installer_rejects_unsafe_configuration_and_records(self):
        with self.assertRaises(InstallError):
            Installer(self.root, self.root / ".state")
        with self.assertRaises(InstallError):
            Installer(self.root, self.base)
        state_file = self.base / "state-file"
        state_file.write_text("not a directory", encoding="utf-8")
        with self.assertRaises(InstallError):
            Installer(self.root, state_file)
        with self.assertRaises(InstallError):
            self.installer.verify_install("../evil")

        installs = self.state / "installs"
        installs.mkdir(parents=True)
        evil = {
            "version": 1,
            "mod_id": "evil",
            "files": [
                {
                    "path": "../escape.bin",
                    "sha256": "0" * 64,
                    "size": 1,
                    "existed_before": False,
                    "original_sha256": None,
                    "original_size": None,
                }
            ],
            "created_dirs": [],
        }
        (installs / "evil.json").write_text(json.dumps(evil), encoding="utf-8")
        with self.assertRaises(InstallError):
            self.installer.verify_install("evil")


class CliPipelineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "game"
        self.target_dir = self.root / "Record/Content/Test"
        self.target_dir.mkdir(parents=True)
        fixture = build_fixture()
        self.original = {
            "DT_Test.uasset": fixture["uasset"],
            "DT_Test.uexp": fixture["uexp"],
        }
        for name, data in self.original.items():
            (self.target_dir / name).write_bytes(data)
        self.state = self.base / "state"
        self.result = build_mod(
            write_mod(self.base / "mod", [cell_operation("Alpha", "Level", 9)]),
            MemoryAssetSource({TARGET: fixture_bundle()}),
            record_registry(),
        )
        self.stage = stage_build(self.result, self.base / "stage")

    def run_cli(self, *arguments, env=None):
        # Explicit dependency injection of a deterministic platform provider
        # into the real CLI guard path; never via an environment variable.
        bootstrap = (
            "import moonanchor.cli as cli, moonanchor.processes as processes; "
            "processes.iter_running_processes = lambda **kwargs: (); "
            "raise SystemExit(cli.main(%r))" % (list(arguments),)
        )
        return subprocess.run(
            [sys.executable, "-B", "-c", bootstrap],
            cwd=ROOT,
            env=dict(os.environ if env is None else env),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )

    def test_cli_install_is_dry_run_by_default_then_applies_and_restores(self):
        common = [
            "--game-root",
            str(self.root),
            "--state-dir",
            str(self.state),
        ]
        result = self.run_cli("install", str(self.stage), *common)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Dry run", result.stdout)
        self.assertFalse(self.state.exists())
        self.assertEqual(
            (self.target_dir / "DT_Test.uasset").read_bytes(),
            self.original["DT_Test.uasset"],
        )

        result = self.run_cli("install", str(self.stage), *common, "--apply")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Installed pipeline-test", result.stdout)
        self.assertNotEqual(
            (self.target_dir / "DT_Test.uexp").read_bytes(),
            self.original["DT_Test.uexp"],
        )
        result = self.run_cli("verify-install", "pipeline-test", *common)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Verified install pipeline-test", result.stdout)

        result = self.run_cli("uninstall", "pipeline-test", *common)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Dry run", result.stdout)
        self.assertTrue((self.state / "installs/pipeline-test.json").exists())

        result = self.run_cli("uninstall", "pipeline-test", *common, "--apply")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Uninstalled pipeline-test", result.stdout)
        for name, data in self.original.items():
            self.assertEqual((self.target_dir / name).read_bytes(), data)

    def test_cli_errors_are_terminal_escaped(self):
        bad_id = "\x1b[31m"
        result = self.run_cli(
            "verify-install",
            bad_id,
            "--game-root",
            str(self.root),
            "--state-dir",
            str(self.state),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertTrue(result.stderr.isascii())
        self.assertIn(r"\x1b", result.stderr)

    def test_cli_build_uses_record_profile_cache(self):
        fake_install = self.base / "fake-install"
        required = {
            "Record/Binaries/Win64/Record-Win64-Shipping.exe": b"exe",
            "Record/Content/Paks/Record-WindowsNoEditor.pak": b"pak",
            "Record/Content/Script.uep": b"uep",
        }
        for relative, data in required.items():
            path = fake_install / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        cache = self.base / "cache"
        catalog_path = self.base / "catalog.json"
        catalog = AssetCatalog([
            CatalogEntry(path=TARGET, size=len(self.original["DT_Test.uasset"])),
            CatalogEntry(path=UEXP_TARGET, size=len(self.original["DT_Test.uexp"])),
        ])
        catalog_path.write_text(catalog.to_json(), encoding="utf-8")
        profile = RecordProfile(
            fake_install,
            cache_root=cache,
            catalog=AssetCatalog.load(catalog_path),
        )
        source = profile.asset_source()
        entries = source._expected_entries(source.catalog, TARGET)
        fingerprint = source._bundle_fingerprint(
            entries, profile.installation_fingerprint()
        )
        source.cache.write_asset(TARGET, fixture_bundle(), fingerprint=fingerprint)
        manifest = write_mod(
            self.base / "cli-build-mod",
            [cell_operation("Alpha", "Level", 12)],
            mod_id="cli-build",
        )
        env = os.environ.copy()
        env.pop("MOONANCHOR_REPAK", None)
        env.pop("MOONANCHOR_RECORD_PAK_KEY", None)
        env.update({
            "MOONANCHOR_RECORD_DIR": str(fake_install),
            "MOONANCHOR_RECORD_CACHE": str(cache),
            "MOONANCHOR_RECORD_CATALOG": str(catalog_path),
        })
        output_stage = self.base / "cli-stage"
        result = self.run_cli(
            "build", str(manifest), "--stage", str(output_stage), env=env
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("MOON ANCHOR build report", result.stdout)
        self.assertIn("changed", result.stdout)
        staged = load_staged_build(output_stage)
        self.assertEqual(staged.mod_id, "cli-build")
        bundled = AssetBundle({
            Path(item.path).name: item.data for item in staged.files
        })
        decoded = DataTableCodec().decode(bundled)
        self.assertEqual(decoded.row("Alpha").get("Level").value, 12)
        for relative, data in required.items():
            self.assertEqual((fake_install / relative).read_bytes(), data)


if __name__ == "__main__":
    unittest.main()
