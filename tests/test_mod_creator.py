import io
import json
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import AssetBundle, MemoryAssetSource, build_mod, validate
from moonanchor import cli as cli_module
from moonanchor import creator as creator_module
from moonanchor.adapters.record import (
    BUNDLE_PROFILE,
    RECORD_PAK_MOUNT_POINT,
    RECORD_PAK_VERSION,
    PakInfo,
    RepakCli,
    RepakError,
    load_mod_bundle,
    record_registry,
)
from moonanchor.creator import (
    CREATOR_FORMAT_VERSION,
    CreatorError,
    ModCreatorSession,
    derive_target_path,
    format_field_value,
)
from tests.test_record_codecs import build_locres
from tests.test_record_data_asset import build_asset_fixture
from tests.test_record_datatable import build_fixture

DT_TARGET = "Record/Content/Test/DT_Test.uasset"
DA_TARGET = "Record/Content/Record/Data/Item/DA_ITEM_CON_0001.uasset"


def write_assets(base: Path):
    datatable = build_fixture()["bundle"]
    dataasset = build_asset_fixture()["bundle"]
    dt_dir = base / "local-assets" / "Record" / "Content" / "Test"
    dt_dir.mkdir(parents=True)
    dt_path = dt_dir / "DT_Test.uasset"
    dt_path.write_bytes(datatable.files["DT_Test.uasset"])
    (dt_dir / "DT_Test.uexp").write_bytes(datatable.files["DT_Test.uexp"])
    da_dir = (
        base
        / "local-assets"
        / "Record"
        / "Content"
        / "Record"
        / "Data"
        / "Item"
    )
    da_dir.mkdir(parents=True)
    da_path = da_dir / "DA_ITEM_CON_0001.uasset"
    da_path.write_bytes(dataasset.files["DA_ITEM_CON_0001.uasset"])
    (da_dir / "DA_ITEM_CON_0001.uexp").write_bytes(
        dataasset.files["DA_ITEM_CON_0001.uexp"]
    )
    return dt_path, da_path, datatable, dataasset


class FakeRepak(RepakCli):
    def __init__(self, hashes, pak_bytes=b"creator fake pak bytes"):
        super().__init__("fake-repak")
        self.hashes = dict(hashes)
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
        return PakInfo(
            RECORD_PAK_MOUNT_POINT,
            RECORD_PAK_VERSION,
            len(self.hashes),
        )

    def hash_list(self, pak_path):
        self.hash_calls += 1
        return dict(self.hashes)


class ModCreatorSessionTests(unittest.TestCase):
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
        self.session = ModCreatorSession()

    def load_both(self):
        self.session.load_asset_file(
            self.dt_path, target=DT_TARGET
        )
        self.session.load_asset_file(
            self.da_path, target=DA_TARGET
        )

    def field_by_path(self, path):
        return next(
            field
            for field in self.session.fields()
            if field.display_path == path
        )

    def set_good_metadata(self):
        self.session.set_metadata(
            mod_id="creator-demo",
            title="Creator Demo",
            description="Synthetic Mod Creator test mod.",
        )

    def test_derive_target_path_and_local_selection(self):
        self.assertEqual(
            derive_target_path(self.dt_path), DT_TARGET
        )
        self.assertEqual(
            derive_target_path(self.base / "elsewhere" / "Asset.uasset"),
            "Record/Content/Asset.uasset",
        )
        info = self.session.load_asset_file(self.dt_path)
        self.assertEqual(info.target, DT_TARGET)
        self.assertEqual(info.kind, "datatable")
        self.assertEqual(info.codec_id, "record.datatable")
        self.assertIn("2 row(s)", info.display_name)
        self.assertGreater(info.editable_count, 0)
        da_info = self.session.load_asset_file(self.da_path)
        self.assertEqual(da_info.target, DA_TARGET)
        self.assertEqual(da_info.kind, "dataasset")
        self.assertEqual(da_info.codec_id, "record.dataasset")
        self.assertIn("RecConsumableItemDataAsset", da_info.display_name)
        self.assertEqual(
            [asset.target for asset in self.session.assets()],
            [DT_TARGET, DA_TARGET],
        )

    def test_locres_asset_edit_and_preflight(self):
        target = "Record/Content/Localization/Game/en/Game.locres"
        path = self.base / "Localization" / "Local.locres"
        path.parent.mkdir(parents=True)
        path.write_bytes(build_locres())
        info = self.session.load_asset_file(path, target=target)
        self.assertEqual(info.kind, "locres")
        self.assertEqual(
            tuple(self.session.asset_bundle(info.target).files),
            ("Game.locres",),
        )
        self.assertEqual(info.codec_id, "record.locres")
        self.assertIn("LocRes", info.display_name)
        field = next(
            field for field in self.session.fields() if field.editable
        )
        self.assertEqual(field.control, "text")
        updated = self.session.set_field_text(
            field.field_id, "Changed localization"
        )
        self.assertTrue(updated.edited)
        self.assertEqual(
            self.session.operations(),
            [
                {
                    "op": "locres.replace_string",
                    "target": info.target,
                    "params": {
                        "key": field.path,
                        "value": "Changed localization",
                    },
                }
            ],
        )
        self.set_good_metadata()
        preflight = self.session.preflight()
        self.assertEqual(len(preflight.operations), 1)
        self.assertIn("locres.replace_string", preflight.report())
        manifest_path = self.session.write_project(
            self.base / "locres-project"
        )
        source = MemoryAssetSource(
            {info.target: self.session.asset_bundle(info.target)}
        )
        built = build_mod(manifest_path, source, record_registry())
        self.assertEqual([item.path for item in built.files], [target])

    def test_uasset_bundle_file_names_follow_target(self):
        target = "Record/Content/Test/DT_TEST.uasset"
        bundle = AssetBundle(
            {
                "DT_Test.uasset": self.datatable_bundle.files[
                    "DT_Test.uasset"
                ],
                "DT_Test.uexp": self.datatable_bundle.files["DT_Test.uexp"],
            }
        )
        info = self.session.load_asset_bundle(target, bundle)
        self.assertEqual(
            tuple(self.session.asset_bundle(info.target).files),
            ("DT_TEST.uasset", "DT_TEST.uexp"),
        )
        field = next(
            field
            for field in self.session.fields()
            if field.display_path == "Alpha.Level"
        )
        self.session.set_field_text(field.field_id, "9")
        self.set_good_metadata()
        manifest_path = self.session.write_project(
            self.base / "case-project"
        )
        source = MemoryAssetSource(
            {target: self.session.asset_bundle(target)}
        )
        built = build_mod(manifest_path, source, record_registry())
        self.assertEqual(
            sorted(item.path for item in built.files),
            [
                "Record/Content/Test/DT_TEST.uasset",
                "Record/Content/Test/DT_TEST.uexp",
            ],
        )

    def test_uasset_bundle_rejects_mismatched_companion(self):
        target = "Record/Content/Test/DT_Test.uasset"
        bundle = AssetBundle(
            {
                "DT_Test.uasset": self.datatable_bundle.files[
                    "DT_Test.uasset"
                ],
                "Other.uexp": self.datatable_bundle.files["DT_Test.uexp"],
            }
        )
        with self.assertRaisesRegex(CreatorError, "same base name"):
            self.session.load_asset_bundle(target, bundle)
        self.assertEqual(self.session.assets(), ())

    def test_datatable_scalar_edit_reset_and_unsupported_fields(self):
        self.session.load_asset_file(self.dt_path, target=DT_TARGET)
        fields = self.session.fields()
        level = next(
            field for field in fields if field.display_path == "Alpha.Level"
        )
        self.assertTrue(level.editable)
        self.assertEqual(level.control, "int")
        self.assertEqual(level.original, 5)
        self.assertEqual(level.value, 5)
        self.assertFalse(level.edited)
        self.assertEqual(format_field_value(level), "5")

        updated = self.session.set_field_text(level.field_id, "9")
        self.assertTrue(updated.edited)
        self.assertEqual(updated.value, 9)
        self.assertEqual(updated.original, 5)
        self.assertEqual(self.session.modified_count, 1)
        self.assertEqual(
            self.session.operations(),
            [
                {
                    "op": "datatable.set_cell",
                    "target": DT_TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Level",
                        "value": 9,
                    },
                }
            ],
        )

        reset = self.session.reset_field(level.field_id)
        self.assertFalse(reset.edited)
        self.assertEqual(reset.value, 5)
        self.assertEqual(self.session.operations(), [])
        self.assertEqual(self.session.modified_count, 0)

        # Setting a value equal to the original is treated as no edit.
        self.session.set_field_text(level.field_id, "9")
        self.session.set_field_text(level.field_id, "5")
        self.assertEqual(self.session.operations(), [])

        # Boolean and text controls parse clearly.
        enabled = next(
            field
            for field in fields
            if field.display_path == "Alpha.Enabled"
        )
        self.assertEqual(enabled.control, "bool")
        self.session.set_field_text(enabled.field_id, "false")
        self.assertFalse(self.session.field(enabled.field_id).value)
        title = next(
            field
            for field in fields
            if field.display_path == "Alpha.Title"
        )
        self.assertEqual(title.control, "text")
        self.session.set_field_text(title.field_id, "")
        self.assertEqual(self.session.field(title.field_id).value, "")

        # Unsupported cells stay visible with actionable reasons.
        unsupported = {
            field.display_path: field
            for field in fields
            if not field.editable
        }
        self.assertIn("Alpha.Caption", unsupported)
        self.assertIn("FText", unsupported["Alpha.Caption"].reason)
        self.assertIn("Alpha.Lookup", unsupported)
        self.assertIn("Map", unsupported["Alpha.Lookup"].reason)
        with self.assertRaisesRegex(
            CreatorError, "Unsupported field 'Alpha.Lookup'"
        ):
            self.session.set_field_value(
                unsupported["Alpha.Lookup"].field_id, "x"
            )
        with self.assertRaisesRegex(
            CreatorError, "Unsupported field 'Alpha.Caption'"
        ):
            self.session.set_field_value(
                unsupported["Alpha.Caption"].field_id, "x"
            )

    def test_dataasset_issue_94_nested_property_edit(self):
        self.session.load_asset_file(self.da_path, target=DA_TARGET)
        fields = self.session.fields()
        target_path = (
            "InFieldUse.InFieldEffects[0].NumericValues[0]"
        )
        numeric = next(
            field
            for field in fields
            if field.display_path == target_path
        )
        self.assertTrue(numeric.editable)
        self.assertEqual(numeric.control, "float")
        self.assertEqual(numeric.original, 25.0)
        self.assertEqual(numeric.op, "dataasset.set_property")

        updated = self.session.set_field_text(numeric.field_id, "50")
        self.assertTrue(updated.edited)
        self.assertEqual(updated.value, 50.0)
        self.assertEqual(
            self.session.operations(),
            [
                {
                    "op": "dataasset.set_property",
                    "target": DA_TARGET,
                    "params": {"path": target_path, "value": 50.0},
                }
            ],
        )

        action = self.field_by_path(
            "InFieldUse.InFieldEffects[0].ActionType"
        )
        self.assertTrue(action.editable)
        self.assertEqual(action.control, "text")
        self.assertEqual(
            action.original,
            "ERecInFieldItemActionType::IncreaseHPByPercentage",
        )
        self.session.set_field_value(
            action.field_id,
            "ERecInFieldItemActionType::RestoreHPByPercentage",
        )
        self.assertEqual(len(self.session.operations()), 2)

        # Nested scalars, root scalars, and arrays are all exposed.
        self.assertTrue(self.field_by_path("ScalarInt").editable)
        self.assertTrue(self.field_by_path("UseLocations[0]").editable)
        self.assertTrue(self.field_by_path("Rate").editable)
        self.assertTrue(self.field_by_path("Enabled").editable)
        self.assertTrue(self.field_by_path("Tint").editable)

        unsupported = {
            field.display_path: field
            for field in fields
            if not field.editable
        }
        self.assertIn("Lookup", unsupported)
        self.assertIn("MapProperty", unsupported["Lookup"].reason)
        self.assertIn("NativeOffset", unsupported)
        self.assertIn("Native struct", unsupported["NativeOffset"].reason)
        self.assertIn("Caption", unsupported)
        self.assertIn("FText", unsupported["Caption"].reason)
        self.assertIn(
            "InFieldUse.InFieldEffects[0].StringValues", unsupported
        )
        self.assertIn(
            "Empty arrays",
            unsupported[
                "InFieldUse.InFieldEffects[0].StringValues"
            ].reason,
        )
        self.assertIn("Nested", unsupported)
        self.assertIn(
            "Nested arrays", unsupported["Nested"].reason
        )

    def test_combined_manifest_project_preflight_and_reset_all(self):
        self.load_both()
        self.set_good_metadata()
        level = self.field_by_path("Alpha.Level")
        numeric = self.field_by_path(
            "InFieldUse.InFieldEffects[0].NumericValues[0]"
        )
        rate = self.field_by_path("Rate")
        self.session.set_field_text(level.field_id, "9")
        self.session.set_field_text(numeric.field_id, "50.0")
        self.session.set_field_text(rate.field_id, "2.5")

        manifest = self.session.generate_manifest()
        self.assertEqual(manifest["format_version"], CREATOR_FORMAT_VERSION)
        self.assertEqual(manifest["id"], "creator-demo")
        self.assertEqual(manifest["content"], ["content/notes.json"])
        self.assertEqual(len(manifest["operations"]), 3)
        self.assertIn(
            {
                "op": "dataasset.set_property",
                "target": DA_TARGET,
                "params": {
                    "path": (
                        "InFieldUse.InFieldEffects[0].NumericValues[0]"
                    ),
                    "value": 50.0,
                },
            },
            manifest["operations"],
        )
        self.assertIn(
            {
                "op": "datatable.set_cell",
                "target": DT_TARGET,
                "params": {
                    "row": "Alpha",
                    "property": "Level",
                    "value": 9,
                },
            },
            manifest["operations"],
        )
        # Deterministic manifest preview.
        self.assertEqual(
            json.loads(self.session.manifest_json()), manifest
        )

        project = self.base / "project"
        manifest_path = self.session.write_project(project)
        self.assertTrue(manifest_path.is_file())
        self.assertEqual(
            validate(manifest_path), ("1.1.0", 1)
        )
        with self.assertRaisesRegex(CreatorError, "already exist"):
            self.session.write_project(project)
        self.assertTrue(
            self.session.write_project(project, overwrite=True).is_file()
        )
        content = json.loads(
            (project / "content" / "notes.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            content,
            {
                "title": "Creator Demo",
                "description": "Synthetic Mod Creator test mod.",
            },
        )

        preflight = self.session.preflight()
        self.assertEqual(preflight.mod_id, "creator-demo")
        self.assertEqual(len(preflight.operations), 3)
        report = preflight.report()
        self.assertIn("[changed]", report)
        self.assertIn(
            "InFieldUse.InFieldEffects[0].NumericValues[0]",
            report,
        )

        # Reset one field and reset all edits.
        reset = self.session.reset_field(numeric.field_id)
        self.assertFalse(reset.edited)
        self.assertEqual(len(self.session.operations()), 2)
        self.assertEqual(self.session.reset_all(), 2)
        self.assertEqual(self.session.operations(), [])
        self.assertEqual(self.session.reset_all(), 0)
        self.assertTrue(
            all(not field.edited for field in self.session.fields())
        )
        # Input assets remain untouched.
        self.assertEqual(
            self.dt_path.read_bytes(),
            self.datatable_bundle.files["DT_Test.uasset"],
        )
        self.assertEqual(
            self.da_path.read_bytes(),
            self.dataasset_bundle.files[
                "DA_ITEM_CON_0001.uasset"
            ],
        )

    def test_manifest_metadata_and_input_validation_errors(self):
        self.load_both()
        with self.assertRaisesRegex(
            CreatorError, "at least one parameter change"
        ):
            self.session.generate_manifest()

        level = self.field_by_path("Alpha.Level")
        self.session.set_field_text(level.field_id, "9")
        # Missing parsed metadata fields.
        with self.assertRaisesRegex(CreatorError, "Invalid mod id"):
            self.session.generate_manifest()
        self.session.set_metadata(mod_id="Bad ID")
        with self.assertRaisesRegex(CreatorError, "Invalid mod id"):
            self.session.generate_manifest()
        self.session.set_metadata(
            mod_id="creator-demo", title="", description="Desc"
        )
        with self.assertRaisesRegex(CreatorError, "mod title"):
            self.session.generate_manifest()
        self.session.set_metadata(title="Title", description="  ")
        with self.assertRaisesRegex(CreatorError, "mod description"):
            self.session.generate_manifest()
        self.session.set_metadata(description="x" * 2001)
        with self.assertRaisesRegex(CreatorError, "mod description"):
            self.session.generate_manifest()
        self.set_good_metadata()
        self.assertEqual(
            self.session.generate_manifest()["id"], "creator-demo"
        )

        # Invalid typed field inputs are rejected with clear errors.
        enabled = self.field_by_path("Alpha.Enabled")
        with self.assertRaisesRegex(
            CreatorError, "true or false"
        ):
            self.session.set_field_text(enabled.field_id, "maybe")
        with self.assertRaisesRegex(CreatorError, "whole number"):
            self.session.set_field_text(level.field_id, "1.5")
        with self.assertRaisesRegex(CreatorError, "whole number"):
            self.session.set_field_text(level.field_id, "abc")
        with self.assertRaisesRegex(CreatorError, "Invalid value"):
            self.session.set_field_value(level.field_id, 2**31)
        title = self.field_by_path("Alpha.Title")
        with self.assertRaisesRegex(CreatorError, "Invalid value"):
            self.session.set_field_value(title.field_id, "bad\x00text")
        label = self.field_by_path("Alpha.Label")
        with self.assertRaisesRegex(CreatorError, "Invalid value"):
            self.session.set_field_value(label.field_id, "MissingName")
        # Failed edits do not leave pending changes behind.
        self.assertEqual(
            [op["params"]["value"] for op in self.session.operations()],
            [9],
        )

        numeric = self.field_by_path(
            "InFieldUse.InFieldEffects[0].NumericValues[0]"
        )
        for bad in ("nan", "inf", "not-a-number", ""):
            with self.subTest(bad=bad), self.assertRaises(CreatorError):
                self.session.set_field_text(numeric.field_id, bad)
        action = self.field_by_path(
            "InFieldUse.InFieldEffects[0].ActionType"
        )
        with self.assertRaisesRegex(CreatorError, "Invalid value"):
            self.session.set_field_value(action.field_id, "Missing::Enum")
        tint = self.field_by_path("Tint")
        with self.assertRaisesRegex(CreatorError, "Invalid value"):
            self.session.set_field_value(tint.field_id, 300)
        self.assertEqual(len(self.session.operations()), 1)

    def test_load_rejects_bad_assets_paths_and_duplicates(self):
        with self.assertRaisesRegex(CreatorError, "Choose a local"):
            self.session.load_asset_file("")
        with self.assertRaisesRegex(CreatorError, r"\.uasset"):
            self.session.load_asset_file(self.dt_path.with_suffix(".txt"))
        with self.assertRaisesRegex(CreatorError, "Invalid target"):
            self.session.load_asset_file(
                self.dt_path, target="../escape.uasset"
            )
        with self.assertRaisesRegex(CreatorError, "Record/"):
            self.session.load_asset_file(
                self.dt_path, target="Other/Content/DT_Test.uasset"
            )
        with self.assertRaisesRegex(CreatorError, r"\.uasset"):
            self.session.load_asset_file(
                self.dt_path, target="Record/Content/Test/DT_Test.bin"
            )
        missing_dir = self.base / "missing"
        missing_dir.mkdir()
        missing = missing_dir / "DT_Test.uasset"
        missing.write_bytes(self.datatable_bundle.files["DT_Test.uasset"])
        with self.assertRaisesRegex(CreatorError, "uexp companion file not found"):
            self.session.load_asset_file(missing, target=DT_TARGET)

        bad_dir = self.base / "bad"
        bad_dir.mkdir()
        bad = bad_dir / "Bad.uasset"
        bad.write_bytes(b"not a package")
        (bad_dir / "Bad.uexp").write_bytes(b"not a package")
        with self.assertRaisesRegex(CreatorError, "Unsupported asset"):
            self.session.load_asset_file(
                bad, target="Record/Content/Test/Bad.uasset"
            )

        self.session.load_asset_file(self.dt_path, target=DT_TARGET)
        with self.assertRaisesRegex(CreatorError, "already loaded"):
            self.session.load_asset_file(
                self.dt_path,
                target="Record/Content/test/dt_test.uasset",
            )

    def test_preflight_and_export_errors_are_actionable(self):
        self.set_good_metadata()
        with self.assertRaisesRegex(CreatorError, "at least one local"):
            self.session.preflight()
        self.load_both()
        self.set_good_metadata()
        level = self.field_by_path("Alpha.Level")
        self.session.set_field_text(level.field_id, "9")
        with self.assertRaisesRegex(CreatorError, "Choose an output"):
            self.session.export_bundle("")
        with self.assertRaisesRegex(CreatorError, r"\.moonmod"):
            self.session.export_bundle(self.base / "out.zip")
        existing = self.base / "existing.moonmod"
        existing.write_bytes(b"keep")
        with self.assertRaisesRegex(CreatorError, "already exists"):
            self.session.export_bundle(existing)
        self.assertEqual(existing.read_bytes(), b"keep")
        with mock.patch.object(
            creator_module,
            "find_repak_executable",
            side_effect=RepakError("repak executable is required"),
        ), self.assertRaisesRegex(
            CreatorError, "Cannot export .moonmod.*repak"
        ):
            self.session.export_bundle(self.base / "no-repak.moonmod")

    def test_export_bundle_verifies_with_existing_cli_workflow(self):
        repak = FakeRepak({})
        session = ModCreatorSession(repak=repak)
        session.load_asset_file(self.dt_path, target=DT_TARGET)
        session.load_asset_file(self.da_path, target=DA_TARGET)
        session.set_metadata(
            mod_id="creator-demo",
            title="Creator Demo",
            description="Synthetic Mod Creator test mod.",
        )
        fields = session.fields()
        level = next(
            field
            for field in fields
            if field.display_path == "Alpha.Level"
        )
        numeric = next(
            field
            for field in fields
            if field.display_path
            == "InFieldUse.InFieldEffects[0].NumericValues[0]"
        )
        session.set_field_text(level.field_id, "9")
        session.set_field_text(numeric.field_id, "50")
        project = self.base / "project"
        manifest_path = session.write_project(project)
        source = MemoryAssetSource(
            {
                DT_TARGET: self.datatable_bundle,
                DA_TARGET: self.dataasset_bundle,
            }
        )
        expected_build = build_mod(
            manifest_path, source, record_registry()
        )
        expected_hashes = {
            item.path: item.sha256 for item in expected_build.files
        }
        self.assertEqual(len(expected_hashes), 4)
        repak.hashes = dict(expected_hashes)
        output = self.base / "dist" / "creator-demo.moonmod"
        with self.assertRaisesRegex(CreatorError, "already exist"):
            session.export_bundle(output, project_dir=project)
        result = session.export_bundle(
            output, project_dir=project, overwrite=True
        )
        self.assertEqual(result.mod_id, "creator-demo")
        self.assertEqual(result.path, output)
        self.assertEqual(result.sha256, result.bundle.archive_sha256)
        self.assertEqual(result.size, output.stat().st_size)
        self.assertEqual(result.manifest, session.generate_manifest())
        self.assertIn("preflight", result.preflight_report.lower())
        self.assertIn("25.0 -> 50.0", result.build_report)
        self.assertEqual(result.project_dir, project)
        self.assertEqual(repak.pack_calls, 1)
        self.assertEqual(repak.info_calls, 1)
        self.assertEqual(repak.hash_calls, 1)

        bundle = load_mod_bundle(output)
        self.assertEqual(bundle.mod_id, "creator-demo")
        self.assertEqual(bundle.profile, BUNDLE_PROFILE)
        self.assertEqual(
            bundle.source_manifest_path, "source/manifest.json"
        )
        self.assertEqual(
            [item.path for item in bundle.source_files],
            ["source/files/content/notes.json"],
        )
        with zipfile.ZipFile(output) as archive:
            manifest = json.loads(
                archive.read("source/manifest.json")
            )
            content = json.loads(
                archive.read("source/files/content/notes.json")
            )
        self.assertEqual(manifest, session.generate_manifest())
        self.assertEqual(
            content,
            {
                "title": "Creator Demo",
                "description": "Synthetic Mod Creator test mod.",
            },
        )

        # Existing CLI validate accepts the generated project manifest.
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli_module.main(
                ["validate", str(manifest_path)]
            )
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertIn("Valid format 1.1.0", stdout.getvalue())

        # Existing CLI install dry-run verifies and plans the exported bundle
        # using the same mocked repak backend as the bundle tests.
        game_root = self.base / "game"
        (game_root / "Record" / "Content" / "Paks").mkdir(parents=True)
        (
            game_root
            / "Record"
            / "Content"
            / "Paks"
            / "Record-WindowsNoEditor.pak"
        ).write_bytes(b"base pak")
        executable = (
            game_root
            / "Record"
            / "Binaries"
            / "Win64"
            / "Record-Win64-Shipping.exe"
        )
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b"exe")
        (
            game_root / "Record" / "Content" / "Script.uep"
        ).write_bytes(b"uep")
        state = self.base / "state"
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(
            RepakCli, "pak_info", return_value=repak.pak_info("")
        ), mock.patch.object(
            RepakCli, "hash_list", return_value=dict(expected_hashes)
        ), redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli_module.main(
                [
                    "install",
                    str(output),
                    "--game-root",
                    str(game_root),
                    "--state-dir",
                    str(state),
                    "--repak",
                    "fake-repak.exe",
                ]
            )
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertIn("Install plan: creator-demo", stdout.getvalue())
        self.assertIn("Dry run", stdout.getvalue())
        self.assertFalse(state.exists())
        self.assertFalse(
            (
                game_root
                / "Record"
                / "Content"
                / "Paks"
                / "creator-demo_P.pak"
            ).exists()
        )
        # Input assets were never modified and no files were created beside
        # the selected local assets.
        self.assertEqual(
            sorted(path.name for path in self.dt_path.parent.iterdir()),
            ["DT_Test.uasset", "DT_Test.uexp"],
        )
        self.assertEqual(
            sorted(path.name for path in self.da_path.parent.iterdir()),
            ["DA_ITEM_CON_0001.uasset", "DA_ITEM_CON_0001.uexp"],
        )

    def test_cli_creator_command_dispatches_to_desktop_entry_point(self):
        parser = cli_module.build_parser()
        args = parser.parse_args(
            ["creator", "--repak", "fake-repak.exe"]
        )
        self.assertEqual(args.command, "creator")
        self.assertEqual(args.repak, Path("fake-repak.exe"))
        with mock.patch(
            "moonanchor.gui.run_creator", return_value=0
        ) as run:
            code = cli_module.main(
                ["creator", "--repak", "fake-repak.exe"]
            )
        self.assertEqual(code, 0)
        run.assert_called_once_with(
            repak_path=Path("fake-repak.exe"),
            hide_console_if_owned=False,
        )

    def test_export_failure_reports_build_error_and_leaves_no_bundle(self):
        # A repak backend that rejects packing surfaces as an export error.
        class BrokenRepak(RepakCli):
            def pack_directory(self, input_dir, output_pak, **kwargs):
                raise RepakError("repak refused to pack")

        session = ModCreatorSession(repak=BrokenRepak("broken"))
        session.load_asset_file(self.dt_path, target=DT_TARGET)
        level = next(
            field
            for field in session.fields()
            if field.display_path == "Alpha.Level"
        )
        session.set_field_text(level.field_id, "9")
        session.set_metadata(
            mod_id="creator-demo",
            title="Creator Demo",
            description="Synthetic error test.",
        )
        output = self.base / "dist" / "broken.moonmod"
        with self.assertRaisesRegex(CreatorError, "Export failed"):
            session.export_bundle(output)
        self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
