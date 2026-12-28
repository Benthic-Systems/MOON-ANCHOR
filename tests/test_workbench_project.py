import hashlib
import io
import json
import os
import sys
import time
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
    EDIT_INVALID,
    EDIT_MISSING_ASSET,
    EDIT_ORPHANED,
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
        project.add_asset_file(
            self.dt_path, target=DT_TARGET, accept_changed=True
        )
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
        project.add_asset_file(
            original_dt, target=DT_TARGET, accept_changed=True
        )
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
        with self.assertRaises((CreatorError, ProjectError)):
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

    def test_studio_preview_leaves_export_unchanged(self):
        from moonanchor.studio_preview import PreviewSession, read_selection
        from tests.test_studio_preview import synthetic_files

        repak = FakeRepak({})
        project = self.new_project(repak=repak)
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        field = self.field(project, "Alpha.Level")
        project.set_field_text(field.field_id, "9")
        manifest = project.session.write_project(self.base / "expected-studio")
        expected = build_mod(manifest, MemoryAssetSource({DT_TARGET: self.datatable_bundle}), record_registry())
        repak.hashes = {item.path: item.sha256 for item in expected.files}
        before = project.to_dict()
        first = project.export_bundle(self.base / "before.moonmod", project_dir=self.base / "export-before")
        fixture = self.base / "studio"
        fixture.mkdir()
        paths = synthetic_files(fixture)
        selected = read_selection(paths)
        preview = PreviewSession(selected)
        try:
            self.assertEqual(project.to_dict(), before)
        finally:
            preview.close()
        second = project.export_bundle(self.base / "after.moonmod", project_dir=self.base / "export-after")
        self.assertEqual(first.path.read_bytes(), second.path.read_bytes())
        self.assertEqual(project.to_dict(), before)
        self.assertEqual(tuple(path.read_bytes() for path in paths), tuple(item.data for item in selected))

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

    def _write_datatable(
        self, directory: Path, files: dict[str, bytes]
    ) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "DT_Test.uasset"
        path.write_bytes(files["DT_Test.uasset"])
        path.with_suffix(".uexp").write_bytes(files["DT_Test.uexp"])
        return path

    def test_asset_history_covers_add_remove_and_replace(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        saved_asset = project.assets()[0]
        saved_edit = project.edits()[0]

        project.add_asset_file(self.da_path, target=DA_TARGET)
        self.assertEqual(len(project.assets()), 2)
        self.assertTrue(project.undo())
        self.assertEqual(
            [asset.target for asset in project.assets()], [DT_TARGET]
        )
        self.assertEqual(project.assets()[0].files, saved_asset.files)
        self.assertEqual(project.edits()[0].provenance, saved_edit.provenance)
        self.assertEqual(project.edits()[0].value, 9)
        self.assertTrue(project.redo())
        self.assertEqual(len(project.assets()), 2)

        project.remove_asset(DT_TARGET)
        self.assertEqual(
            [asset.target for asset in project.assets()], [DA_TARGET]
        )
        self.assertEqual(project.edits(), ())
        self.assertTrue(project.undo())
        self.assertEqual(len(project.assets()), 2)
        self.assertEqual(project.edits()[0].value, 9)
        self.assertEqual(project.edits()[0].status, EDIT_ACTIVE)
        self.assertEqual(project.asset_status(DT_TARGET)[0], "loaded")

        other = self._write_datatable(
            self.base / "other-source", self.datatable_bundle.files
        )
        project.add_asset_file(other, target=DT_TARGET)
        self.assertEqual(project.assets()[0].source_path, str(other))
        self.assertTrue(project.undo())
        self.assertEqual(project.assets()[0].source_path, str(self.dt_path))
        self.assertEqual(project.assets()[0].files, saved_asset.files)

    def test_asset_history_is_bounded_and_new_changes_clear_redo(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        with mock.patch(
            "moonanchor.workbench.MAX_PROJECT_HISTORY", 3
        ):
            for value in ("1", "2", "3", "4"):
                project.set_field_text(level.field_id, value)
            self.assertEqual(len(project._history), 3)
        self.assertTrue(project.undo())
        self.assertTrue(project.can_redo)
        project.set_field_text(level.field_id, "5")
        self.assertFalse(project.can_redo)

    def test_relinking_verifies_hashes_before_accepting(self):
        variant_files = self._variant_datatable_files()
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        self.dt_path.unlink()

        loaded = WorkbenchProject.load(self.project_path)
        self.assertEqual(loaded.asset_status(DT_TARGET)[0], "missing")
        self.assertEqual(loaded.edits()[0].status, EDIT_MISSING_ASSET)

        restored = self._write_datatable(
            self.base / "restored", self.datatable_bundle.files
        )
        preview = loaded.preview_relink_file(DT_TARGET, restored)
        self.assertTrue(preview.loadable)
        self.assertTrue(preview.exact_match)
        loaded.relink_asset_file(DT_TARGET, restored)
        self.assertEqual(loaded.asset_status(DT_TARGET)[0], "loaded")
        self.assertEqual(loaded.edits()[0].status, EDIT_ACTIVE)

        variant = self._write_datatable(self.base / "variant", variant_files)
        before = variant.read_bytes()
        preview = loaded.preview_relink_file(DT_TARGET, variant)
        self.assertTrue(preview.loadable)
        self.assertFalse(preview.exact_match)
        self.assertTrue(preview.changed_files)
        with self.assertRaisesRegex(ProjectError, "differs"):
            loaded.relink_asset_file(DT_TARGET, variant)
        self.assertEqual(variant.read_bytes(), before)
        self.assertEqual(loaded.asset_status(DT_TARGET)[0], "loaded")
        self.assertEqual(loaded.edits()[0].status, EDIT_ACTIVE)

        old_pins = dict(loaded.assets()[0].files)
        loaded.relink_asset_file(
            DT_TARGET, variant, accept_changed=True
        )
        expected_pins = {
            name: hashlib.sha256(data).hexdigest()
            for name, data in variant_files.items()
        }
        self.assertEqual(dict(loaded.assets()[0].files), expected_pins)
        self.assertNotEqual(dict(loaded.assets()[0].files), old_pins)
        self.assertEqual(loaded.edits()[0].status, EDIT_STALE)

    def test_relinking_missing_companion_file_is_rejected(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        project.save(self.project_path)
        self.dt_path.unlink()
        loaded = WorkbenchProject.load(self.project_path)
        incomplete = self.base / "incomplete" / "DT_Test.uasset"
        incomplete.parent.mkdir()
        incomplete.write_bytes(self.datatable_bundle.files["DT_Test.uasset"])
        preview = loaded.preview_relink_file(DT_TARGET, incomplete)
        self.assertFalse(preview.loadable)
        self.assertIn("uexp", preview.error)
        with self.assertRaises(ProjectError):
            loaded.relink_asset_file(DT_TARGET, incomplete)
        self.assertEqual(loaded.asset_status(DT_TARGET)[0], "missing")

    def test_stale_edit_review_reapply_and_remove(self):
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
        loaded = WorkbenchProject.load(self.project_path)
        self.assertEqual(loaded.asset_status(DT_TARGET)[0], "changed")
        self.assertEqual(loaded.edits()[0].status, EDIT_STALE)

        review = loaded.review_edit(loaded.edits()[0].key)
        self.assertEqual(review.status, EDIT_STALE)
        self.assertEqual(review.saved_original, 5)
        self.assertIsNotNone(review.current_source)
        self.assertEqual(review.proposed_value, 9)
        self.assertTrue(review.can_reapply)

        loaded.relink_asset_file(
            DT_TARGET, self.dt_path, accept_changed=True
        )
        old_digest = loaded.edits()[0].provenance["asset_digest"]
        reapplied = loaded.reapply_edit(review.key)
        self.assertIsNotNone(reapplied)
        self.assertEqual(reapplied.status, EDIT_ACTIVE)
        self.assertEqual(reapplied.value, 9)
        self.assertEqual(reapplied.original, review.current_source)
        self.assertNotEqual(
            reapplied.provenance["asset_digest"], old_digest
        )
        self.assertTrue(loaded.preflight())

        loaded.remove_edit(reapplied.key)
        self.assertEqual(loaded.edits(), ())

    def test_orphaned_and_invalid_edits_stay_visible(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        document = json.loads(
            self.project_path.read_text(encoding="utf-8")
        )
        orphan = json.loads(json.dumps(document))
        orphan["edits"][0]["path"] = "NoSuchProperty"
        orphan_path = self.base / "orphan.moonproject"
        self._write_document(orphan, orphan_path)
        loaded = WorkbenchProject.load(orphan_path)
        self.assertEqual(loaded.edits()[0].status, EDIT_ORPHANED)
        review = loaded.review_edit(loaded.edits()[0].key)
        self.assertIsNone(review.current_source)
        self.assertFalse(review.can_reapply)
        self.assertTrue(
            any("orphaned" in issue for issue in loaded.issues())
        )
        with self.assertRaisesRegex(ProjectError, "Resolve project issues"):
            loaded.preflight()

        invalid = json.loads(json.dumps(document))
        invalid["edits"][0]["value"] = "not-an-integer"
        invalid_path = self.base / "invalid.moonproject"
        self._write_document(invalid, invalid_path)
        loaded = WorkbenchProject.load(invalid_path)
        self.assertEqual(loaded.edits()[0].status, EDIT_INVALID)
        review = loaded.review_edit(loaded.edits()[0].key)
        self.assertEqual(review.status, EDIT_INVALID)
        with self.assertRaises(ProjectError):
            loaded.reapply_edit(review.key)
        self.assertTrue(
            any("invalid" in issue for issue in loaded.issues())
        )

    def test_recovery_snapshot_round_trip_preserves_saved_project(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        saved_bytes = self.project_path.read_bytes()

        project.set_field_text(level.field_id, "11")
        recovery_path = project.write_recovery()
        self.assertIsNotNone(recovery_path)
        self.assertEqual(self.project_path.read_bytes(), saved_bytes)
        recovery_text = recovery_path.read_text(encoding="utf-8")
        document = json.loads(recovery_text)
        asset_entry = document["project"]["assets"][0]
        self.assertEqual(asset_entry["source"]["type"], "file")
        self.assertEqual(
            set(asset_entry),
            {
                "target",
                "kind",
                "codec_id",
                "display_name",
                "source",
                "files",
            },
        )
        for digest in asset_entry["files"].values():
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertLess(len(recovery_text.encode("utf-8")), 64 * 1024)

        reopened = WorkbenchProject.load(self.project_path)
        self.assertIsNotNone(reopened.recovery)
        self.assertTrue(reopened.recovery.available)
        self.assertEqual(self.project_path.read_bytes(), saved_bytes)
        recovered = reopened.recover()
        self.assertTrue(recovered.dirty)
        self.assertEqual(recovered.path, self.project_path)
        self.assertEqual(recovered.edits()[0].value, 11)
        self.assertEqual(self.project_path.read_bytes(), saved_bytes)
        recovered.save()
        self.assertFalse(recovery_path.exists())
        self.assertEqual(recovered.edits()[0].value, 11)

    def test_recovery_is_not_written_when_clean_and_can_be_dismissed(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        project.save(self.project_path)
        self.assertIsNone(project.write_recovery())
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        path = project.write_recovery()
        self.assertTrue(path.is_file())
        reopened = WorkbenchProject.load(self.project_path)
        self.assertTrue(reopened.dismiss_recovery())
        self.assertFalse(path.exists())
        self.assertFalse(reopened.dismiss_recovery())

    def test_corrupt_obsolete_and_unsupported_recovery_snapshots(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        recovery_path = project.recovery_path()

        recovery_path.write_text("{not json", encoding="utf-8")
        loaded = WorkbenchProject.load(self.project_path)
        self.assertEqual(loaded.recovery.status, "corrupt")
        with self.assertRaisesRegex(ProjectError, "No recovery"):
            loaded.recover()
        self.assertTrue(loaded.dismiss_recovery())

        project.set_field_text(level.field_id, "11")
        project.write_recovery()
        saved = json.loads(
            self.project_path.read_text(encoding="utf-8")
        )
        saved["mod"]["title"] = "Changed after recovery"
        self.project_path.write_text(
            json.dumps(saved), encoding="utf-8"
        )
        loaded = WorkbenchProject.load(self.project_path)
        self.assertEqual(loaded.recovery.status, "obsolete")
        with self.assertRaisesRegex(ProjectError, "No recovery"):
            loaded.recover()
        loaded.dismiss_recovery()

        project.set_field_text(level.field_id, "12")
        project.write_recovery()
        document = json.loads(recovery_path.read_text(encoding="utf-8"))
        document["recovery_format"] = "9.0.0"
        recovery_path.write_text(
            json.dumps(document), encoding="utf-8"
        )
        loaded = WorkbenchProject.load(self.project_path)
        self.assertEqual(loaded.recovery.status, "unsupported")
        loaded.dismiss_recovery()

        saved_document = json.loads(
            self.project_path.read_text(encoding="utf-8")
        )
        digest = hashlib.sha256(
            json.dumps(
                saved_document,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("utf-8")
        ).hexdigest()
        recovery_path.write_text(
            json.dumps(
                {
                    "recovery_format": "1.0.0",
                    "project_format": "1.0.0",
                    "saved_at": "2026-01-01T00:00:00Z",
                    "base_digest": digest,
                    "project": saved_document,
                }
            ),
            encoding="utf-8",
        )
        loaded = WorkbenchProject.load(self.project_path)
        self.assertEqual(loaded.recovery.status, "obsolete")
        loaded.dismiss_recovery()

    def test_health_reporting_covers_assets_edits_conflicts_and_export(self):
        project = self.new_project()
        initial = project.health()
        self.assertFalse(initial.ok)
        self.assertIn(
            "Add at least one edit",
            initial.export[0].message,
        )

        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        health = project.health()
        self.assertTrue(health.ok)
        self.assertTrue(health.can_export)
        self.assertIn("0 missing asset(s)", health.summary())

        self.dt_path.unlink()
        project.save(self.project_path)
        loaded = WorkbenchProject.load(self.project_path)
        health = loaded.health()
        self.assertFalse(health.ok)
        self.assertFalse(health.can_export)
        missing = next(
            issue for issue in health.assets
            if issue.code == "asset-missing"
        )
        self.assertEqual(missing.action, "relink")
        self.assertEqual(missing.asset, DT_TARGET)
        edit_issue = next(
            issue for issue in health.edits
            if issue.code == "edit-missing-asset"
        )
        self.assertTrue(edit_issue.edit_key)
        self.assertTrue(
            any(issue.code == "no-edits" for issue in health.export)
        )

    def test_health_reports_stale_edits_and_conflicts(self):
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
        loaded = WorkbenchProject.load(self.project_path)
        health = loaded.health()
        self.assertTrue(
            any(issue.code == "edit-stale" for issue in health.edits)
        )
        self.assertFalse(health.can_export)

        cell = {
            "op": "datatable.set_cell",
            "target": DT_TARGET,
            "params": {
                "row": "Alpha",
                "property": "Level",
                "value": 9,
            },
        }
        with mock.patch.object(
            loaded.session,
            "operations",
            return_value=[cell, cell],
        ):
            health = loaded.health()
        self.assertTrue(health.conflicts)
        self.assertEqual(
            health.conflicts[0].action, "resolve"
        )

    def test_relinking_rejects_a_different_asset_kind(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        project.save(self.project_path)
        preview = project.preview_relink_file(DT_TARGET, self.da_path)
        self.assertFalse(preview.loadable)
        self.assertIn("kind", preview.error)
        with self.assertRaises(ProjectError):
            project.relink_asset_file(DT_TARGET, self.da_path)
        self.assertEqual(
            project.assets()[0].source_path, str(self.dt_path)
        )
        self.assertEqual(project.asset_status(DT_TARGET)[0], "loaded")

    def test_relinking_a_cache_bundle(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        self.dt_path.unlink()
        loaded = WorkbenchProject.load(self.project_path)
        self.assertEqual(loaded.asset_status(DT_TARGET)[0], "missing")
        cache = AssetCache(self.base / "relink-cache")
        cache.write_asset(DT_TARGET, self.datatable_bundle)
        preview = loaded.preview_relink_bundle(
            DT_TARGET,
            self.datatable_bundle,
            cache_root=cache.root,
        )
        self.assertTrue(preview.exact_match)
        loaded.relink_asset_bundle(
            DT_TARGET,
            self.datatable_bundle,
            cache_root=cache.root,
        )
        self.assertEqual(loaded.assets()[0].source_type, "cache")
        self.assertEqual(loaded.asset_status(DT_TARGET)[0], "loaded")
        self.assertEqual(loaded.edits()[0].status, EDIT_ACTIVE)
        reopened = self.base / "cache-relinked.moonproject"
        loaded.save(reopened)
        self.assertEqual(
            WorkbenchProject.load(reopened).edits()[0].status,
            EDIT_ACTIVE,
        )

    def test_recovery_with_an_invalid_project_document_is_not_applied(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        saved_bytes = self.project_path.read_bytes()
        project.set_field_text(level.field_id, "11")
        recovery_path = project.write_recovery()
        document = json.loads(recovery_path.read_text(encoding="utf-8"))
        document["project"]["mystery"] = True
        recovery_path.write_text(json.dumps(document), encoding="utf-8")
        loaded = WorkbenchProject.load(self.project_path)
        self.assertTrue(loaded.recovery.available)
        with self.assertRaisesRegex(ProjectError, "unknown field"):
            loaded.recover()
        self.assertEqual(loaded.recovery.status, "corrupt")
        self.assertEqual(self.project_path.read_bytes(), saved_bytes)
        self.assertTrue(loaded.dismiss_recovery())
    def test_readding_an_asset_requires_confirmation_and_kind_match(self):
        variant_files = self._variant_datatable_files()
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        original_pins = dict(project.assets()[0].files)
        original_source = project.assets()[0].source_path

        variant = self._write_datatable(
            self.base / "readd-variant", variant_files
        )
        with self.assertRaisesRegex(ProjectError, "differs"):
            project.add_asset_file(variant, target=DT_TARGET)
        self.assertEqual(dict(project.assets()[0].files), original_pins)
        self.assertEqual(project.assets()[0].source_path, original_source)
        self.assertEqual(project.edits()[0].status, EDIT_ACTIVE)

        # The rejected replacement must leave a project that still reopens.
        check_path = self.base / "after-reject.moonproject"
        project.save(check_path)
        self.assertEqual(
            WorkbenchProject.load(check_path).edits()[0].status,
            EDIT_ACTIVE,
        )

        with self.assertRaisesRegex(ProjectError, "kind"):
            project.add_asset_file(
                self.da_path, target=DT_TARGET, accept_changed=True
            )
        self.assertEqual(
            [asset.target for asset in project.assets()], [DT_TARGET]
        )
        self.assertEqual(project.assets()[0].kind, "datatable")

        project.add_asset_file(
            variant, target=DT_TARGET, accept_changed=True
        )
        self.assertNotEqual(dict(project.assets()[0].files), original_pins)
        self.assertEqual(project.edits()[0].status, EDIT_STALE)

    def test_reviewing_a_missing_asset_edit_does_not_raise(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        self.dt_path.unlink()
        loaded = WorkbenchProject.load(self.project_path)
        self.assertEqual(loaded.asset_status(DT_TARGET)[0], "missing")
        review = loaded.review_edit(loaded.edits()[0].key)
        self.assertEqual(review.status, EDIT_MISSING_ASSET)
        self.assertIsNone(review.current_source)
        self.assertFalse(review.can_reapply)
        self.assertEqual(len(loaded.reviews()), 1)

    def test_undo_to_saved_state_discards_an_available_recovery(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        project.set_field_text(level.field_id, "11")
        recovery_path = project.write_recovery()
        self.assertTrue(recovery_path.is_file())
        self.assertEqual(project.recovery.status, "available")
        self.assertTrue(project.undo())
        self.assertFalse(project.dirty)
        self.assertTrue(project.discard_recovery_if_clean())
        self.assertFalse(recovery_path.exists())
        self.assertIsNone(WorkbenchProject.load(self.project_path).recovery)

        # A corrupt snapshot is never deleted automatically.
        recovery_path.write_text("{broken", encoding="utf-8")
        loaded = WorkbenchProject.load(self.project_path)
        self.assertEqual(loaded.recovery.status, "corrupt")
        self.assertFalse(loaded.discard_recovery_if_clean())
        self.assertTrue(recovery_path.is_file())
        loaded.dismiss_recovery()
    def test_autosave_does_not_overwrite_an_unowned_recovery(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        project.set_field_text(level.field_id, "11")
        recovery_path = project.write_recovery()
        self.assertTrue(recovery_path.is_file())
        saved = json.loads(self.project_path.read_text(encoding="utf-8"))
        saved["mod"]["title"] = "Changed after recovery"
        self.project_path.write_text(json.dumps(saved), encoding="utf-8")

        loaded = WorkbenchProject.load(self.project_path)
        self.assertEqual(loaded.recovery.status, "obsolete")
        self.assertFalse(loaded.discard_recovery_if_clean())
        original = recovery_path.read_bytes()
        current = self.field(loaded, "Alpha.Level")
        loaded.set_field_text(current.field_id, "12")
        with self.assertRaisesRegex(ProjectError, "already exists"):
            loaded.write_recovery()
        self.assertEqual(recovery_path.read_bytes(), original)
        loaded.dismiss_recovery()
        self.assertIsNotNone(loaded.write_recovery())
    def test_save_keeps_an_unowned_recovery_snapshot(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        project.set_field_text(level.field_id, "11")
        recovery = project.write_recovery()
        loaded = WorkbenchProject.load(self.project_path)
        self.assertEqual(loaded.recovery.status, "available")
        loaded.set_metadata(title="Saved without recovering")
        loaded.save()
        self.assertTrue(recovery.is_file())
        loaded.dismiss_recovery()
        self.assertFalse(recovery.exists())

    def test_foreign_recovery_snapshot_is_not_deleted(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        project.set_field_text(level.field_id, "11")
        recovery = project.write_recovery()
        document = json.loads(recovery.read_text(encoding="utf-8"))
        document["saved_at"] = "2030-01-01T00:00:00Z"
        recovery.write_text(json.dumps(document), encoding="utf-8")
        newer = recovery.read_bytes()

        self.assertFalse(project.discard_owned_recovery())
        self.assertEqual(recovery.read_bytes(), newer)
        with self.assertRaisesRegex(ProjectError, "changed since it was read"):
            project.dismiss_recovery()
        self.assertEqual(recovery.read_bytes(), newer)
    def test_recovery_ownership_survives_a_concurrent_writer(self):
        import moonanchor.workbench as workbench_module

        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        project.set_field_text(level.field_id, "11")
        real_write = workbench_module._atomic_write

        def racing_write(path, data, **kwargs):
            real_write(path, data, **kwargs)
            if str(path).endswith(workbench_module.RECOVERY_SUFFIX):
                document = json.loads(path.read_text(encoding="utf-8"))
                document["saved_at"] = "2030-01-01T00:00:00Z"
                path.write_text(json.dumps(document), encoding="utf-8")

        with mock.patch.object(
            workbench_module, "_atomic_write", side_effect=racing_write
        ):
            recovery = project.write_recovery()
        self.assertIsNotNone(recovery)
        foreign = recovery.read_bytes()
        self.assertFalse(project.discard_owned_recovery())
        self.assertEqual(recovery.read_bytes(), foreign)

    def test_save_succeeds_when_recovery_cleanup_fails(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        project.set_field_text(level.field_id, "11")
        recovery = project.write_recovery()
        real_unlink = Path.unlink

        def failing_unlink(path, *args, **kwargs):
            if str(path).endswith(".recovery"):
                raise OSError("recovery file is locked")
            return real_unlink(path, *args, **kwargs)

        with mock.patch.object(Path, "unlink", failing_unlink):
            saved = project.save()
        self.assertEqual(saved, self.project_path)
        self.assertTrue(self.project_path.is_file())
        self.assertTrue(recovery.is_file())
        self.assertTrue(project.discard_owned_recovery())
    def test_recovery_lock_serializes_cross_session_mutations(self):
        from moonanchor.workbench import _recovery_lock

        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        project.set_field_text(level.field_id, "11")
        recovery = project.write_recovery()
        with _recovery_lock(recovery):
            self.assertFalse(project.discard_owned_recovery())
            with self.assertRaisesRegex(ProjectError, "Another session"):
                project.write_recovery()
        self.assertTrue(project.discard_owned_recovery())
        self.assertFalse(recovery.exists())

    def test_save_succeeds_while_recovery_is_locked(self):
        from moonanchor.workbench import _recovery_lock

        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        project.set_field_text(level.field_id, "11")
        recovery = project.write_recovery()
        with _recovery_lock(recovery):
            saved = project.save()
        self.assertEqual(saved, self.project_path)
        self.assertTrue(self.project_path.is_file())
        self.assertTrue(recovery.is_file())

    def test_stale_recovery_lock_file_does_not_block(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        level = self.field(project, "Alpha.Level")
        project.set_field_text(level.field_id, "9")
        project.save(self.project_path)
        project.set_field_text(level.field_id, "11")
        recovery = project.write_recovery()
        lock = recovery.with_name(recovery.name + ".lock")
        lock.write_text("stale-token", encoding="ascii")
        old = time.time() - 120
        os.utime(lock, (old, old))
        self.assertTrue(project.discard_owned_recovery())
        self.assertFalse(recovery.exists())
    def test_project_cli_health(self):
        project = self.new_project()
        project.add_asset_file(self.dt_path, target=DT_TARGET)
        field = self.field(project, "Alpha.Level")
        project.set_field_text(field.field_id, "9")
        project.save(self.project_path)
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = cli_module.main(
                ["project", "health", str(self.project_path)]
            )
        self.assertEqual(code, 0)
        self.assertIn("Project is healthy.", stdout.getvalue())
        self.dt_path.unlink()
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = cli_module.main(
                ["project", "health", str(self.project_path)]
            )
        self.assertEqual(code, 1)
        self.assertIn("unresolved issues", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
