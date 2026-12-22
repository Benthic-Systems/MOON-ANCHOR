import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import AssetBundle, AssetCache, MemoryAssetSource, build_mod
from moonanchor import cli as cli_module
from moonanchor.adapters.record import load_mod_bundle, record_registry
from moonanchor.creator import CreatorError, ModCreatorSession
from moonanchor.workbench import (
    EDIT_ACTIVE,
    EDIT_MISSING_ASSET,
    EDIT_STALE,
    PROJECT_FORMAT_VERSION,
    ProjectError,
    WorkbenchProject,
)
from tests.test_mod_creator import (
    DA_TARGET,
    DT_TARGET,
    FakeRepak,
    write_assets,
)
from tests.test_record_codecs import build_locres

LOCRES_TARGET = "Record/Content/Localization/Game/en/Game.locres"


class WorkbenchProjectTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        (
            self.dt_path,
            self.da_path,
            self.datatable_bundle,
            self.dataasset_bundle,
        ) = write_assets(self.base)
        self.project_path = self.base / "demo.moonproject"

    def new_project(self, **kwargs) -> WorkbenchProject:
        return WorkbenchProject.create(
            mod_id="creator-demo",
            title="Creator Demo",
            description="Synthetic Workbench project.",
            **kwargs,
        )

    def load_both(self, project: WorkbenchProject) -> None:
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        project.add_asset_file(self.da_path, target=DA_TARGET)

    def field(self, project: WorkbenchProject, display: str):
        return next(
            field
            for field in project.session.fields()
            if field.display_path == display and field.editable
        )

    def test_project_round_trip_preserves_assets_edits_and_metadata(self):
        project = self.new_project()
        self.load_both(project)
        level = self.field(project, "Alpha.Level")
        nested = self.field(
            project, "InFieldUse.InFieldEffects[0].NumericValues[0]"
        )
        project.set_field_text(level.field_id, "9")
        project.set_field_text(nested.field_id, "50")
        saved = project.save(self.project_path)
        document = json.loads(saved.read_text(encoding="utf-8"))
        self.assertEqual(
            document["format_version"], PROJECT_FORMAT_VERSION
        )
        self.assertEqual(document["profile"], "record.pc")
        self.assertEqual(document["mod"]["id"], "creator-demo")
        self.assertEqual(len(document["assets"]), 2)
        self.assertEqual(len(document["edits"]), 2)
        source = document["assets"][0]["source"]
        self.assertEqual(source["type"], "file")
        self.assertFalse(Path(source["path"]).is_absolute())
        self.assertIn("/", source["path"])

        loaded = WorkbenchProject.load(saved)
        self.assertFalse(loaded.dirty)
        self.assertEqual(
            [edit.display_path for edit in loaded.edits()],
            [
                "Alpha.Level",
                "InFieldUse.InFieldEffects[0].NumericValues[0]",
            ],
        )
        self.assertTrue(
            all(edit.status == EDIT_ACTIVE for edit in loaded.edits())
        )
        self.assertEqual(
            loaded.session.operations(), project.session.operations()
        )

    def _write_document(self, document, path=None) -> Path:
        path = path or self.project_path
        path.write_text(
            json.dumps(document, indent=2) + "\n", encoding="utf-8"
        )
        return path

    def _saved_document(self) -> dict:
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        field = self.field(project, "Alpha.Level")
        project.set_field_text(field.field_id, "9")
        project.save(self.project_path)
        return json.loads(self.project_path.read_text(encoding="utf-8"))

    def test_version_and_schema_validation(self):
        document = self._saved_document()
        bad = dict(document)
        bad["format_version"] = "2.0.0"
        path = self._write_document(bad, self.base / "bad-version.moonproject")
        with self.assertRaisesRegex(
            ProjectError, "Unsupported project format version"
        ):
            WorkbenchProject.load(path)

        broken = self.base / "broken.moonproject"
        broken.write_text("{not json", encoding="utf-8")
        with self.assertRaisesRegex(ProjectError, "Invalid project JSON"):
            WorkbenchProject.load(broken)

        duplicate = self.base / "duplicate.moonproject"
        duplicate.write_text(
            '{"format_version":"1.0.0","profile":"record.pc",'
            '"mod":{"id":"a","title":"b","description":"c"},'
            '"assets":[],"edits":[],"presets":[],"presets":[]}',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ProjectError, "duplicate project JSON key"):
            WorkbenchProject.load(duplicate)

        unknown = dict(document)
        unknown["mystery"] = True
        path = self._write_document(unknown, self.base / "unknown.moonproject")
        with self.assertRaisesRegex(ProjectError, "unknown field"):
            WorkbenchProject.load(path)

        bad_hash = json.loads(json.dumps(document))
        bad_hash["assets"][0]["files"]["DT_Test.uasset"] = "not-a-hash"
        path = self._write_document(bad_hash, self.base / "bad-hash.moonproject")
        with self.assertRaisesRegex(ProjectError, "lowercase SHA-256"):
            WorkbenchProject.load(path)

        bad_asset = json.loads(json.dumps(document))
        bad_asset["edits"][0]["asset"] = "Record/Content/Missing.uasset"
        path = self._write_document(
            bad_asset, self.base / "bad-asset.moonproject"
        )
        with self.assertRaisesRegex(ProjectError, "unknown asset target"):
            WorkbenchProject.load(path)

    def test_missing_and_changed_asset_references(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        field = self.field(project, "Alpha.Level")
        project.set_field_text(field.field_id, "9")
        project.save(self.project_path)
        uexp_path = self.dt_path.with_suffix(".uexp")
        uexp_data = uexp_path.read_bytes()
        uexp_path.unlink()

        loaded = WorkbenchProject.load(self.project_path)
        state, _detail = loaded.asset_status(DT_TARGET)
        self.assertEqual(state, "missing")
        self.assertEqual(loaded.edits()[0].status, EDIT_MISSING_ASSET)
        self.assertTrue(loaded.issues())
        with self.assertRaisesRegex(ProjectError, "Resolve project issues"):
            loaded.export_bundle(self.base / "missing.moonmod")

        uexp_path.write_bytes(uexp_data)
        document = json.loads(
            self.project_path.read_text(encoding="utf-8")
        )
        document["assets"][0]["files"]["DT_Test.uexp"] = "0" * 64
        self._write_document(document)
        changed = WorkbenchProject.load(self.project_path)
        state, detail = changed.asset_status(DT_TARGET)
        self.assertEqual(state, "changed")
        self.assertIn("differ", detail)
        self.assertEqual(changed.edits()[0].status, EDIT_STALE)
        level = next(
            field
            for field in changed.session.fields()
            if field.display_path == "Alpha.Level" and field.editable
        )
        changed.set_field_text(level.field_id, "11")
        self.assertEqual(changed.edits()[0].status, EDIT_STALE)
        with self.assertRaisesRegex(ProjectError, "Resolve project issues"):
            changed.preflight()
        with self.assertRaisesRegex(ProjectError, "Resolve project issues"):
            changed.export_bundle(self.base / "changed.moonmod")

    def test_readding_a_missing_asset_replaces_its_target(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        self.dt_path.unlink()
        loaded = WorkbenchProject.load(self.project_path)
        self.assertEqual(loaded.asset_status(DT_TARGET)[0], "missing")

        new_dir = (
            self.base / "new-location" / "Record" / "Content" / "Test"
        )
        new_dir.mkdir(parents=True)
        new_dt = new_dir / "DT_Test.uasset"
        new_dt.write_bytes(self.datatable_bundle.files["DT_Test.uasset"])
        (new_dir / "DT_Test.uexp").write_bytes(
            self.datatable_bundle.files["DT_Test.uexp"]
        )
        loaded.add_asset_file(new_dt, target=DT_TARGET)
        self.assertEqual(
            [asset.target for asset in loaded.assets()], [DT_TARGET]
        )
        self.assertEqual(loaded.edits()[0].status, EDIT_ACTIVE)
        reopened_path = self.base / "reopened.moonproject"
        loaded.save(reopened_path)
        reopened = WorkbenchProject.load(reopened_path)
        self.assertEqual(reopened.edits()[0].status, EDIT_ACTIVE)
        self.assertEqual(reopened.asset_status(DT_TARGET)[0], "loaded")

    def _variant_datatable_files(self) -> dict[str, bytes]:
        variant = ModCreatorSession()
        variant.load_asset_file(self.dt_path, target=DT_TARGET)
        field = next(
            item
            for item in variant.fields()
            if item.editable
            and item.control == "int"
            and item.display_path != "Alpha.Level"
        )
        variant.set_field_text(
            field.field_id, str(int(field.original) + 1)
        )
        variant.set_metadata(
            mod_id="variant",
            title="Variant",
            description="Synthetic variant asset.",
        )
        manifest = variant.write_project(self.base / "variant-project")
        built = build_mod(
            manifest,
            MemoryAssetSource({DT_TARGET: self.datatable_bundle}),
            record_registry(),
        )
        return {Path(item.path).name: item.data for item in built.files}

    def test_replacing_a_loaded_asset_with_new_bytes_keeps_edits_stale(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)

        variant = self._variant_datatable_files()
        self.dt_path.write_bytes(variant["DT_Test.uasset"])
        self.dt_path.with_suffix(".uexp").write_bytes(
            variant["DT_Test.uexp"]
        )
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        self.assertEqual(
            [asset.target for asset in project.assets()], [DT_TARGET]
        )
        self.assertEqual(project.edits()[0].status, EDIT_STALE)
        with self.assertRaisesRegex(ProjectError, "Resolve project issues"):
            project.preflight()

        original_dir = self.base / "original"
        original_dir.mkdir()
        original_dt = original_dir / "DT_Test.uasset"
        original_dt.write_bytes(
            self.datatable_bundle.files["DT_Test.uasset"]
        )
        (original_dir / "DT_Test.uexp").write_bytes(
            self.datatable_bundle.files["DT_Test.uexp"]
        )
        project.add_asset_file(original_dt, target=DT_TARGET)
        self.assertEqual(project.edits()[0].status, EDIT_ACTIVE)
        self.assertEqual(project.edits()[0].value, 9)

    def test_failed_asset_replacement_keeps_the_existing_session_asset(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")

        bad_dir = self.base / "bad" / "Record" / "Content" / "Test"
        bad_dir.mkdir(parents=True)
        bad = bad_dir / "DT_Test.uasset"
        bad.write_bytes(b"not a package")
        (bad_dir / "DT_Test.uexp").write_bytes(b"not a package")
        with self.assertRaises(CreatorError):
            project.add_asset_file(bad, target=DT_TARGET)

        self.assertEqual(
            [asset.target for asset in project.assets()], [DT_TARGET]
        )
        self.assertEqual(
            [asset.target for asset in project.session.assets()],
            [DT_TARGET],
        )
        self.assertEqual(project.session.modified_count, 1)
        self.assertEqual(project.edits()[0].status, EDIT_ACTIVE)
        self.assertIn(
            "datatable.set_cell", json.dumps(project.session.operations())
        )

    def test_bundle_add_validates_cache_root_before_replacing(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        with self.assertRaisesRegex(ProjectError, "cache root"):
            project.add_asset_bundle(
                DT_TARGET, self.datatable_bundle, cache_root=None
            )
        bogus = self.base / "not-a-cache"
        bogus.write_bytes(b"regular file")
        with self.assertRaisesRegex(ProjectError, "existing directory"):
            project.add_asset_bundle(
                DT_TARGET, self.datatable_bundle, cache_root=bogus
            )
        with self.assertRaisesRegex(ProjectError, "valid directory"):
            project.add_asset_bundle(
                DT_TARGET, self.datatable_bundle, cache_root=object()
            )
        with self.assertRaisesRegex(ProjectError, "existing directory"):
            project.add_asset_bundle(
                DT_TARGET,
                self.datatable_bundle,
                cache_root=self.base / "missing-cache",
            )
        with self.assertRaisesRegex(ProjectError, "NUL"):
            project.add_asset_bundle(
                DT_TARGET,
                self.datatable_bundle,
                cache_root=f"{self.base / 'bad'}\x00path",
            )
        cache = AssetCache(self.base / "validation-cache")
        cache.root.mkdir(parents=True)
        with self.assertRaisesRegex(ProjectError, "does not contain"):
            project.add_asset_bundle(
                DT_TARGET, self.datatable_bundle, cache_root=cache.root
            )
        cache.write_asset(
            DT_TARGET,
            AssetBundle(
                {
                    "DT_Test.uasset": b"wrong",
                    "DT_Test.uexp": b"wrong",
                }
            ),
        )
        with self.assertRaisesRegex(ProjectError, "does not match"):
            project.add_asset_bundle(
                DT_TARGET, self.datatable_bundle, cache_root=cache.root
            )
        self.assertEqual(project.session.modified_count, 1)
        self.assertEqual(project.edits()[0].status, EDIT_ACTIVE)
        self.assertIn(
            "datatable.set_cell",
            json.dumps(project.session.operations()),
        )

    def test_bundle_cache_key_keeps_incoming_target_case(self):
        project = self.new_project()
        project.add_asset_file(
            self.dt_path, target="Record/Content/Test/DT_TEST.uasset"
        )
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        self.dt_path.unlink()
        loaded = WorkbenchProject.load(self.project_path)
        self.assertEqual(
            loaded.asset_status(
                "Record/Content/Test/DT_TEST.uasset"
            )[0],
            "missing",
        )
        cache = AssetCache(self.base / "cache")
        cache.write_asset(
            "Record/Content/Test/DT_Test.uasset", self.datatable_bundle
        )
        loaded.add_asset_bundle(
            "Record/Content/Test/DT_Test.uasset",
            self.datatable_bundle,
            cache_root=cache.root,
        )
        self.assertEqual(
            [asset.target for asset in loaded.assets()],
            ["Record/Content/Test/DT_TEST.uasset"],
        )
        self.assertEqual(loaded.edits()[0].status, EDIT_ACTIVE)
        path = self.base / "cache-project.moonproject"
        loaded.save(path)
        reopened = WorkbenchProject.load(path)
        self.assertEqual(
            reopened.asset_status(
                "Record/Content/Test/DT_TEST.uasset"
            )[0],
            "loaded",
        )
        self.assertEqual(reopened.edits()[0].status, EDIT_ACTIVE)

    def test_missing_asset_digest_stays_stale_after_reopen(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        document = json.loads(
            self.project_path.read_text(encoding="utf-8")
        )
        document["edits"][0]["provenance"].pop("asset_digest")
        self._write_document(document)

        loaded = WorkbenchProject.load(self.project_path)
        self.assertEqual(loaded.edits()[0].status, EDIT_STALE)
        second = self.base / "second.moonproject"
        loaded.save(second)
        reopened = WorkbenchProject.load(second)
        self.assertEqual(reopened.edits()[0].status, EDIT_STALE)
        with self.assertRaisesRegex(ProjectError, "Resolve project issues"):
            reopened.preflight()

    def test_readding_with_different_target_capitalization_stays_unique(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        self.dt_path.unlink()
        loaded = WorkbenchProject.load(self.project_path)
        self.assertEqual(loaded.asset_status(DT_TARGET)[0], "missing")

        new_dir = self.base / "case" / "Record" / "Content" / "Test"
        new_dir.mkdir(parents=True)
        new_dt = new_dir / "DT_Test.uasset"
        new_dt.write_bytes(self.datatable_bundle.files["DT_Test.uasset"])
        (new_dir / "DT_Test.uexp").write_bytes(
            self.datatable_bundle.files["DT_Test.uexp"]
        )
        loaded.add_asset_file(
            new_dt, target="Record/Content/Test/DT_TEST.uasset"
        )
        self.assertEqual(
            [asset.target for asset in loaded.assets()], [DT_TARGET]
        )
        path = self.base / "case.moonproject"
        loaded.save(path)
        reopened = WorkbenchProject.load(path)
        self.assertEqual(
            [asset.target for asset in reopened.assets()], [DT_TARGET]
        )

    def test_multi_asset_edits_and_conflict_surfacing(self):
        project = self.new_project()
        self.load_both(project)
        level = self.field(project, "Alpha.Level")
        nested = self.field(
            project, "InFieldUse.InFieldEffects[0].NumericValues[0]"
        )
        project.set_field_text(level.field_id, "9")
        project.set_field_text(nested.field_id, "50")
        self.assertEqual(len(project.session.operations()), 2)
        self.assertEqual(project.conflicts(), ())

        operations = project.session.operations()
        with mock.patch.object(
            project.session,
            "operations",
            return_value=[operations[0], operations[0]],
        ):
            conflicts = project.conflicts()
            self.assertIn("duplicates", conflicts[0])
            with self.assertRaisesRegex(
                ProjectError, "conflicting operations"
            ):
                project.export_bundle(self.base / "conflict.moonmod")

        cell = {
            "op": "datatable.set_cell",
            "target": DT_TARGET,
            "params": {
                "row": "Alpha",
                "property": "Level",
                "value": 9,
            },
        }
        array = {
            "op": "datatable.set_array",
            "target": DT_TARGET,
            "params": {
                "row": "Alpha",
                "property": "Level",
                "value": [9],
            },
        }
        with mock.patch.object(
            project.session, "operations", return_value=[cell, array]
        ):
            conflicts = project.conflicts()
        self.assertTrue(conflicts)
        self.assertIn("conflict at", conflicts[0])

    def test_undo_redo_presets_reset_and_remove(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.add_preset("Nine", level.field_id)
        self.assertEqual([preset.name for preset in project.presets()], ["Nine"])
        self.assertTrue(project.undo())
        self.assertEqual(project.presets(), ())
        self.assertTrue(project.redo())
        self.assertEqual(len(project.presets()), 1)

        project.apply_preset("Nine", level.field_id)
        self.assertEqual(project.edits()[0].value, 9)
        project.reset_field(level.field_id)
        self.assertEqual(project.edits(), ())
        self.assertFalse(project.can_redo)

        project.set_field_text(level.field_id, "11")
        key = project.edits()[0].key
        project.remove_edit(key)
        self.assertEqual(project.edits(), ())
        self.assertEqual(project.session.operations(), [])

    def test_manifest_generation_and_bundle_export(self):
        repak = FakeRepak({})
        project = self.new_project(repak=repak)
        self.load_both(project)
        level = self.field(project, "Alpha.Level")
        nested = self.field(
            project, "InFieldUse.InFieldEffects[0].NumericValues[0]"
        )
        project.set_field_text(level.field_id, "9")
        project.set_field_text(nested.field_id, "50")
        manifest = project.generate_manifest()
        self.assertEqual(manifest["format_version"], "1.1.0")
        self.assertEqual(len(manifest["operations"]), 2)

        source = MemoryAssetSource(
            {
                DT_TARGET: self.datatable_bundle,
                DA_TARGET: self.dataasset_bundle,
            }
        )
        expected_manifest = project.session.write_project(
            self.base / "expected"
        )
        expected = build_mod(
            expected_manifest, source, record_registry()
        )
        repak.hashes = {
            item.path: item.sha256 for item in expected.files
        }
        output = self.base / "dist" / "creator-demo.moonmod"
        result = project.export_bundle(
            output, project_dir=self.base / "exported"
        )
        self.assertEqual(result.mod_id, "creator-demo")
        self.assertEqual(result.path, output)
        self.assertEqual(result.manifest, manifest)
        bundle = load_mod_bundle(output)
        self.assertEqual(bundle.mod_id, "creator-demo")
        self.assertIn("preflight", result.preflight_report.lower())
        self.assertIn("25.0 -> 50.0", result.build_report)
        with self.assertRaisesRegex(CreatorError, "already exist"):
            project.export_bundle(
                self.base / "dist" / "second.moonmod",
                project_dir=self.base / "exported",
            )
        with self.assertRaisesRegex(CreatorError, "already exists"):
            project.export_bundle(output)
        again = project.export_bundle(output, overwrite=True)
        self.assertEqual(again.path, output)
        self.assertEqual(load_mod_bundle(output).mod_id, "creator-demo")

    def test_existing_mod_creator_compatibility(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")

        session = ModCreatorSession()
        session.load_asset_file(self.dt_path, target=DT_TARGET)
        direct = next(
            field
            for field in session.fields()
            if field.display_path == "Alpha.Level"
        )
        session.set_field_text(direct.field_id, "9")
        self.assertEqual(
            project.session.operations(), session.operations()
        )

    def test_localization_project_editing(self):
        locres_path = (
            self.base
            / "local-assets"
            / "Record"
            / "Content"
            / "Localization"
            / "Game"
            / "en"
            / "Game.locres"
        )
        locres_path.parent.mkdir(parents=True)
        locres_path.write_bytes(build_locres())
        project = self.new_project()
        project.add_asset_file(locres_path, target=LOCRES_TARGET)
        field = next(
            field for field in project.session.fields() if field.editable
        )
        project.set_field_text(field.field_id, "Changed localization")
        operations = project.session.operations()
        self.assertEqual(operations[0]["op"], "locres.replace_string")
        project.save(self.project_path)
        loaded = WorkbenchProject.load(self.project_path)
        self.assertEqual(loaded.edits()[0].status, EDIT_ACTIVE)
        preflight = loaded.preflight()
        self.assertEqual(len(preflight.operations), 1)

    def test_save_rejects_existing_destination_without_overwrite(self):
        project = self.new_project()
        project.save(self.project_path)
        other = self.base / "other.moonproject"
        other.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ProjectError, "already exists"):
            project.save(other)
        self.assertTrue(project.save(other, overwrite=True).is_file())

    def test_project_cli_export_passes_overwrite(self):
        project = mock.Mock()
        result = mock.Mock()
        result.mod_id = "creator-demo"
        result.path = self.base / "out.moonmod"
        result.size = 1
        result.sha256 = "a" * 64
        project.export_bundle.return_value = result
        with mock.patch.object(
            WorkbenchProject, "load", return_value=project
        ) as load, redirect_stdout(io.StringIO()):
            code = cli_module.main(
                [
                    "project",
                    "export",
                    "demo.moonproject",
                    "--output",
                    str(self.base / "out.moonmod"),
                    "--overwrite",
                ]
            )
        self.assertEqual(code, 0)
        load.assert_called_once()
        project.export_bundle.assert_called_once_with(
            self.base / "out.moonmod", overwrite=True
        )

    def test_project_cli_validate_and_assets(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        field = self.field(project, "Alpha.Level")
        project.set_field_text(field.field_id, "9")
        project.save(self.project_path)
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = cli_module.main(
                ["project", "validate", str(self.project_path)]
            )
        self.assertEqual(code, 0)
        self.assertIn("Project is valid.", stdout.getvalue())

        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = cli_module.main(
                ["project", "assets", str(self.project_path)]
            )
        self.assertEqual(code, 0)
        self.assertIn(DT_TARGET, stdout.getvalue())
        self.assertIn("datatable", stdout.getvalue())

        self.dt_path.unlink()
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = cli_module.main(
                ["project", "validate", str(self.project_path)]
            )
        self.assertEqual(code, 1)
        self.assertIn("unresolved issues", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
