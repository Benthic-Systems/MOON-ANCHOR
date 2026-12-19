from dataclasses import replace
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import (
    API_VERSION,
    AdapterRegistry,
    AssetBundle,
    BuildError,
    BuildResult,
    ContractError,
    MemoryAssetSource,
    ModOperation,
    OperationDiagnostic,
    OperationDiagnosticHandler,
    OperationHandler,
    PreflightResult,
    build_mod,
    preflight_mod,
)
from moonanchor.adapters.record import (
    AssetCatalog,
    CatalogEntry,
    DataTable,
    DataTableCodec,
    DataTableSetCellHandler,
    LocResCodec,
    LocResReplaceStringHandler,
    OperationDiagnosticHandler as RecordOperationDiagnosticHandler,
    RecordProfile,
    record_registry,
)
from moonanchor.terminal import terminal_text
from tests.test_pipeline import TARGET, UEXP_TARGET, fixture_bundle, write_mod
from tests.test_record_codecs import build_locres

LOCRES_TARGET = "Record/Content/Localization/Game/en/Game.locres"


class ToyChangeHandler:
    """Synthetic handler that edits the Alpha/Level cell under its own op id."""

    op = "toy.change"
    codec_id = "record.datatable"
    api_version = API_VERSION

    def validate(self, operation):
        if not isinstance(operation, ModOperation) or operation.op != self.op:
            raise ContractError("toy.change requires its own operation")
        if set(operation.params) != {"value"}:
            raise ContractError("toy.change requires only a value parameter")
        if not isinstance(operation.params["value"], int):
            raise ContractError("toy.change requires an integer value")

    def apply(self, value, operation):
        if not isinstance(value, DataTable):
            raise ContractError("toy.change requires a decoded DataTable")
        row = value.row("Alpha")
        prop_item = None if row is None else row.get("Level")
        if row is None or prop_item is None:
            raise ContractError("toy.change requires the Alpha/Level cell")
        updated_prop = replace(prop_item, value=operation.params["value"])
        updated_row = replace(
            row,
            properties=tuple(
                updated_prop if item is prop_item else item
                for item in row.properties
            ),
        )
        return replace(
            value,
            rows=tuple(
                updated_row if item is row else item for item in value.rows
            ),
        )


class ConfigurableDiagnosticHandler(ToyChangeHandler):
    description = "toy change"
    error = None

    def __init__(self):
        self.calls = []

    def describe_change(self, operation, before, after):
        self.calls.append((operation, before, after))
        if self.error is not None:
            raise self.error
        return self.description


class NonCallableDiagnosticHandler(ToyChangeHandler):
    describe_change = 5


class RaisingAttributeDiagnosticHandler(ToyChangeHandler):
    @property
    def describe_change(self):
        raise RuntimeError("property boom")


class DiagnosticHandlerContractTests(unittest.TestCase):
    def test_builtin_handlers_implement_optional_diagnostic_protocol(self):
        self.assertIs(
            RecordOperationDiagnosticHandler, OperationDiagnosticHandler
        )
        for handler in (
            DataTableSetCellHandler(),
            LocResReplaceStringHandler(),
        ):
            with self.subTest(handler=type(handler).__name__):
                self.assertIsInstance(handler, OperationHandler)
                self.assertIsInstance(handler, OperationDiagnosticHandler)

    def test_datatable_description_uses_coerced_new_value(self):
        codec = DataTableCodec()
        table = codec.decode(fixture_bundle())
        handler = DataTableSetCellHandler()
        operation = ModOperation(
            "datatable.set_cell",
            TARGET,
            {"row": "Alpha", "property": "Rate", "value": 0.1},
        )
        updated = handler.apply(table, operation)
        expected = struct.unpack("<f", struct.pack("<f", 0.1))[0]
        self.assertEqual(
            handler.describe_change(operation, table, updated),
            f"row 'Alpha' property 'Rate' array_index 0: 1.5 -> {expected!r}",
        )

    def test_locres_description_reports_namespace_key_and_text(self):
        codec = LocResCodec()
        bundle = AssetBundle({"Game.locres": build_locres()})
        locres = codec.decode(bundle)
        handler = LocResReplaceStringHandler()
        operation = ModOperation(
            "locres.replace_string",
            LOCRES_TARGET,
            {"namespace": "NS", "key": "K3", "value": "Updated"},
        )
        updated = handler.apply(locres, operation)
        self.assertEqual(
            handler.describe_change(operation, locres, updated),
            "namespace 'NS' key 'K3': '\u30c6\u30b9\u30c8' -> 'Updated'",
        )


class BuildReportDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.bundle = fixture_bundle()
        self.source = MemoryAssetSource({TARGET: self.bundle})
        self.registry = record_registry()

    def cell(self, value=9, *, prop_name="Level", target=TARGET):
        return {
            "op": "datatable.set_cell",
            "target": target,
            "params": {
                "row": "Alpha",
                "property": prop_name,
                "value": value,
            },
        }

    def test_datatable_report_lists_resolved_changes_in_manifest_order(self):
        target2 = "Record/Content/Test/DT_Test2.uasset"
        bundle2 = AssetBundle({
            "DT_Test2.uasset": self.bundle.files["DT_Test.uasset"],
            "DT_Test2.uexp": self.bundle.files["DT_Test.uexp"],
        })
        source = MemoryAssetSource({TARGET: self.bundle, target2: bundle2})
        manifest = write_mod(
            self.base / "ordered",
            [
                self.cell(9),
                self.cell(10, target=target2),
                self.cell("Edited", prop_name="Title"),
            ],
            mod_id="ordered-mod",
        )
        result = build_mod(manifest, source, self.registry)
        self.assertEqual(
            [
                (item.index, item.op, item.target, item.changed)
                for item in result.diagnostics
            ],
            [
                (1, "datatable.set_cell", TARGET, True),
                (2, "datatable.set_cell", target2, True),
                (3, "datatable.set_cell", TARGET, True),
            ],
        )
        self.assertEqual(
            [item.description for item in result.diagnostics],
            [
                "row 'Alpha' property 'Level' array_index 0: 5 -> 9",
                "row 'Alpha' property 'Level' array_index 0: 5 -> 10",
                "row 'Alpha' property 'Title' array_index 0: 'Hello' -> 'Edited'",
            ],
        )
        report = result.report()
        self.assertIn(
            f"  1. datatable.set_cell -> {TARGET} [changed]\n"
            "     row 'Alpha' property 'Level' array_index 0: 5 -> 9\n"
            f"  2. datatable.set_cell -> {target2} [changed]\n"
            "     row 'Alpha' property 'Level' array_index 0: 5 -> 10\n"
            f"  3. datatable.set_cell -> {TARGET} [changed]\n"
            "     row 'Alpha' property 'Title' array_index 0: 'Hello' -> 'Edited'\n",
            report,
        )

    def test_noop_operation_is_marked_unchanged_with_old_and_new_pair(self):
        manifest = write_mod(
            self.base / "noop",
            [self.cell(5)],
            mod_id="noop-mod",
        )
        result = build_mod(manifest, self.source, self.registry)
        diagnostic = result.diagnostics[0]
        self.assertFalse(diagnostic.changed)
        self.assertEqual(
            diagnostic.description,
            "row 'Alpha' property 'Level' array_index 0: 5 -> 5",
        )
        report = result.report()
        self.assertIn(f"{TARGET} [unchanged]", report)
        self.assertIn("     row 'Alpha' property 'Level' array_index 0: 5 -> 5", report)

    def test_locres_report_lists_namespace_key_and_escaped_strings(self):
        raw = build_locres()
        target = LOCRES_TARGET
        source = MemoryAssetSource({target: AssetBundle({"Game.locres": raw})})
        manifest = write_mod(
            self.base / "locres-report",
            [
                {
                    "op": "locres.replace_string",
                    "target": target,
                    "params": {"key": "K1", "value": "Changed"},
                },
                {
                    "op": "locres.replace_string",
                    "target": target,
                    "params": {
                        "namespace": "NS",
                        "key": "K3",
                        "value": "Updated",
                    },
                },
            ],
            mod_id="locres-report",
        )
        result = build_mod(manifest, source, self.registry)
        descriptions = [item.description for item in result.diagnostics]
        self.assertEqual(
            descriptions,
            [
                "namespace '' key 'K1': 'Hello' -> 'Changed'",
                "namespace 'NS' key 'K3': '\u30c6\u30b9\u30c8' -> 'Updated'",
            ],
        )
        report = result.report()
        for description in descriptions:
            self.assertIn(f"     {terminal_text(description)}\n", report)
        self.assertIn(r"\u30c6\u30b9\u30c8", report)
        self.assertNotIn("\u30c6\u30b9\u30c8", report)

    def test_locres_noop_report_is_unchanged(self):
        raw = build_locres()
        source = MemoryAssetSource({
            LOCRES_TARGET: AssetBundle({"Game.locres": raw})
        })
        manifest = write_mod(
            self.base / "locres-noop",
            [
                {
                    "op": "locres.replace_string",
                    "target": LOCRES_TARGET,
                    "params": {"key": "K1", "value": "Hello"},
                }
            ],
            mod_id="locres-noop",
        )
        result = build_mod(manifest, source, self.registry)
        self.assertFalse(result.diagnostics[0].changed)
        self.assertEqual(
            result.diagnostics[0].description,
            "namespace '' key 'K1': 'Hello' -> 'Hello'",
        )
        self.assertIn(
            f"{LOCRES_TARGET} [unchanged]",
            result.report(),
        )

    def test_report_escapes_description_control_characters(self):
        handler = ConfigurableDiagnosticHandler()
        handler.description = "\x1b[31mred\u202e\nnext"
        registry = AdapterRegistry()
        registry.register_codec(DataTableCodec())
        registry.register_operation(handler)
        manifest = write_mod(
            self.base / "escaped-description",
            [
                {
                    "op": "toy.change",
                    "target": TARGET,
                    "params": {"value": 7},
                }
            ],
            mod_id="escaped-description",
        )
        result = build_mod(manifest, self.source, registry)
        report = result.report()
        self.assertNotIn("\x1b", report)
        self.assertNotIn("\u202e", report)
        self.assertNotIn("\nnext", report)
        self.assertIn(r"\x1b[31mred\u202e\nnext", report)
        self.assertIn(r"toy.change -> " + TARGET, report)

    def test_build_result_without_diagnostics_keeps_legacy_report_lines(self):
        operation = ModOperation("toy.noop", TARGET, {})
        result = BuildResult(
            format_version="1.1.0",
            mod_id="manual",
            operations=(operation,),
            outputs=(),
        )
        report = result.report()
        self.assertIn(f"  1. toy.noop -> {TARGET}\n", report)
        self.assertNotIn("[changed]", report)
        self.assertNotIn("[unchanged]", report)


class PreflightTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.source = MemoryAssetSource({TARGET: fixture_bundle()})
        self.registry = record_registry()

    def snapshot(self):
        return {
            path.relative_to(self.base).as_posix(): path.read_bytes()
            for path in sorted(self.base.rglob("*"))
            if path.is_file()
        }

    def test_preflight_reports_resolved_changes_without_writing_files(self):
        manifest = write_mod(
            self.base / "preflight-mod",
            [
                {
                    "op": "datatable.set_cell",
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Level",
                        "value": 12,
                    },
                }
            ],
            mod_id="preflight-mod",
        )
        before = self.snapshot()
        result = preflight_mod(manifest, self.source, self.registry)
        self.assertEqual(self.snapshot(), before)
        self.assertIsInstance(result, PreflightResult)
        self.assertEqual(result.mod_id, "preflight-mod")
        self.assertEqual(result.format_version, "1.1.0")
        self.assertEqual(len(result.operations), 1)
        self.assertEqual(len(result.diagnostics), 1)
        self.assertEqual(
            result.diagnostics[0],
            OperationDiagnostic(
                index=1,
                op="datatable.set_cell",
                target=TARGET,
                changed=True,
                description="row 'Alpha' property 'Level' array_index 0: 5 -> 12",
            ),
        )
        self.assertEqual(
            [(item.target, item.codec_id, item.changed) for item in result.targets],
            [(TARGET, "record.datatable", True)],
        )
        report = result.report()
        self.assertIn("MOON ANCHOR preflight report", report)
        self.assertIn(
            f"  1. datatable.set_cell -> {TARGET} [changed]\n"
            "     row 'Alpha' property 'Level' array_index 0: 5 -> 12\n",
            report,
        )
        self.assertIn(f"Target: {TARGET} [changed, codec=record.datatable]", report)

    def test_preflight_noop_marks_target_unchanged(self):
        manifest = write_mod(
            self.base / "preflight-noop",
            [
                {
                    "op": "datatable.set_cell",
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Level",
                        "value": 5,
                    },
                }
            ],
            mod_id="preflight-noop",
        )
        result = preflight_mod(manifest, self.source, self.registry)
        self.assertFalse(result.diagnostics[0].changed)
        self.assertFalse(result.targets[0].changed)
        report = result.report()
        self.assertIn("[unchanged]", report)
        self.assertIn(
            f"Target: {TARGET} [unchanged, codec=record.datatable]",
            report,
        )

    def test_preflight_surfaces_conflicts_and_missing_cells_or_keys(self):
        locres_source = MemoryAssetSource({
            LOCRES_TARGET: AssetBundle({"Game.locres": build_locres()})
        })
        cases = [
            (
                "conflict",
                [
                    {
                        "op": "datatable.set_cell",
                        "target": TARGET,
                        "params": {
                            "row": "Alpha",
                            "property": "Level",
                            "value": 9,
                        },
                    },
                    {
                        "op": "datatable.set_cell",
                        "target": TARGET,
                        "params": {
                            "row": "Alpha",
                            "property": "Level",
                            "value": 10,
                        },
                    },
                ],
                self.source,
                "conflicting operations 1 and 2",
            ),
            (
                "missing-row",
                [
                    {
                        "op": "datatable.set_cell",
                        "target": TARGET,
                        "params": {
                            "row": "MissingRow",
                            "property": "Level",
                            "value": 9,
                        },
                    }
                ],
                self.source,
                "operation 1 ('datatable.set_cell') failed on target "
                f"{TARGET!r}: DataTable has no row named 'MissingRow'",
            ),
            (
                "missing-cell",
                [
                    {
                        "op": "datatable.set_cell",
                        "target": TARGET,
                        "params": {
                            "row": "Alpha",
                            "property": "MissingProperty",
                            "value": 9,
                        },
                    }
                ],
                self.source,
                "operation 1 ('datatable.set_cell') failed on target "
                f"{TARGET!r}: DataTable row 'Alpha' has no property "
                "'MissingProperty' at array index 0",
            ),
            (
                "missing-key",
                [
                    {
                        "op": "locres.replace_string",
                        "target": LOCRES_TARGET,
                        "params": {
                            "namespace": "NS",
                            "key": "MissingKey",
                            "value": "x",
                        },
                    }
                ],
                locres_source,
                "operation 1 ('locres.replace_string') failed on target "
                f"{LOCRES_TARGET!r}: locres namespace 'NS' has no key named "
                "'MissingKey'",
            ),
            (
                "missing-namespace",
                [
                    {
                        "op": "locres.replace_string",
                        "target": LOCRES_TARGET,
                        "params": {
                            "namespace": "MissingNS",
                            "key": "K1",
                            "value": "x",
                        },
                    }
                ],
                locres_source,
                "operation 1 ('locres.replace_string') failed on target "
                f"{LOCRES_TARGET!r}: locres has no namespace named 'MissingNS'",
            ),
        ]
        for label, operations, source, expected in cases:
            with self.subTest(case=label):
                manifest = write_mod(
                    self.base / f"preflight-{label}",
                    operations,
                    mod_id=f"preflight-{label}",
                )
                with self.assertRaises(BuildError) as ctx:
                    preflight_mod(manifest, source, self.registry)
                self.assertIn(expected, str(ctx.exception))


class CustomDiagnosticHookTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.source = MemoryAssetSource({TARGET: fixture_bundle()})

    def registry(self, handler):
        registry = AdapterRegistry()
        registry.register_codec(DataTableCodec())
        registry.register_operation(handler)
        return registry

    def manifest(self, name):
        return write_mod(
            self.base / name,
            [
                {
                    "op": "toy.change",
                    "target": TARGET,
                    "params": {"value": 12},
                }
            ],
            mod_id=name,
        )

    def test_handler_without_describe_change_remains_buildable(self):
        handler = ToyChangeHandler()
        self.assertNotIsInstance(handler, OperationDiagnosticHandler)
        registry = self.registry(handler)
        manifest = self.manifest("undescribed")
        result = build_mod(manifest, self.source, registry)
        self.assertTrue(result.diagnostics[0].changed)
        self.assertIsNone(result.diagnostics[0].description)
        report = result.report()
        self.assertIn(
            f"  1. toy.change -> {TARGET} [changed]\n",
            report,
        )
        preflight = preflight_mod(manifest, self.source, registry)
        self.assertIsNone(preflight.diagnostics[0].description)
        self.assertTrue(preflight.targets[0].changed)

    def test_handler_describe_change_populates_build_and_preflight_reports(self):
        handler = ConfigurableDiagnosticHandler()
        handler.description = "toy changed Alpha/Level: 5 -> 12"
        registry = self.registry(handler)
        manifest = self.manifest("described")
        result = build_mod(manifest, self.source, registry)
        self.assertEqual(result.diagnostics[0].description, handler.description)
        self.assertTrue(result.diagnostics[0].changed)
        self.assertEqual(len(handler.calls), 1)
        operation, before, after = handler.calls[0]
        self.assertEqual(operation.op, "toy.change")
        self.assertEqual(before.row("Alpha").get("Level").value, 5)
        self.assertEqual(after.row("Alpha").get("Level").value, 12)
        self.assertIn(
            "     toy changed Alpha/Level: 5 -> 12\n",
            result.report(),
        )
        handler.calls.clear()
        preflight = preflight_mod(manifest, self.source, registry)
        self.assertEqual(preflight.diagnostics[0].description, handler.description)
        self.assertEqual(len(handler.calls), 1)
        self.assertIn(
            "     toy changed Alpha/Level: 5 -> 12\n",
            preflight.report(),
        )

    def test_invalid_describe_change_hooks_are_reported_as_build_errors(self):
        cases = [
            ("non-callable", NonCallableDiagnosticHandler(), None, "must be callable"),
            ("empty", ConfigurableDiagnosticHandler(), "", "non-empty string"),
            ("none", ConfigurableDiagnosticHandler(), None, "non-empty string"),
            ("non-string", ConfigurableDiagnosticHandler(), 5, "non-empty string"),
            ("bytes", ConfigurableDiagnosticHandler(), b"text", "non-empty string"),
        ]
        for label, handler, description, needle in cases:
            with self.subTest(case=label):
                if isinstance(handler, ConfigurableDiagnosticHandler):
                    handler.description = description
                manifest = self.manifest(f"bad-description-{label}")
                with self.assertRaises(BuildError) as ctx:
                    build_mod(manifest, self.source, self.registry(handler))
                message = str(ctx.exception)
                self.assertIn("operation 1", message)
                self.assertIn("describe_change", message)
                self.assertIn(needle, message)
                self.assertIn(TARGET, message)

    def test_describe_change_attribute_lookup_errors_are_build_errors(self):
        handler = RaisingAttributeDiagnosticHandler()
        manifest = self.manifest("raising-description-attribute")
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry(handler))
        message = str(ctx.exception)
        self.assertIn("operation 1", message)
        self.assertIn("cannot inspect its describe_change hook", message)
        self.assertIn(TARGET, message)
        self.assertIn("property boom", message)

    def test_describe_change_exceptions_are_reported_as_build_errors(self):
        errors = [
            ValueError("bad value"),
            ContractError("bad contract"),
            TypeError("bad type"),
            RuntimeError("boom"),
        ]
        for index, error in enumerate(errors):
            with self.subTest(error=type(error).__name__):
                handler = ConfigurableDiagnosticHandler()
                handler.error = error
                manifest = self.manifest(f"raising-description-{index}")
                with self.assertRaises(BuildError) as ctx:
                    build_mod(manifest, self.source, self.registry(handler))
                message = str(ctx.exception)
                self.assertIn("operation 1", message)
                self.assertIn("cannot describe its change on target", message)
                self.assertIn(TARGET, message)
                self.assertIn(str(error), message)


class CliPreflightTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.fake_install = self.base / "fake-install"
        self.required = {
            "Record/Binaries/Win64/Record-Win64-Shipping.exe": b"exe",
            "Record/Content/Paks/Record-WindowsNoEditor.pak": b"pak",
            "Record/Content/Script.uep": b"uep",
        }
        for relative, data in self.required.items():
            path = self.fake_install / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.cache = self.base / "cache"
        catalog_path = self.base / "catalog.json"
        bundle = fixture_bundle()
        catalog = AssetCatalog([
            CatalogEntry(path=TARGET, size=len(bundle.files["DT_Test.uasset"])),
            CatalogEntry(path=UEXP_TARGET, size=len(bundle.files["DT_Test.uexp"])),
        ])
        catalog_path.write_text(catalog.to_json(), encoding="utf-8")
        profile = RecordProfile(
            self.fake_install,
            cache_root=self.cache,
            catalog=AssetCatalog.load(catalog_path),
        )
        source = profile.asset_source()
        entries = source._expected_entries(source.catalog, TARGET)
        fingerprint = source._bundle_fingerprint(
            entries, profile.installation_fingerprint()
        )
        source.cache.write_asset(TARGET, bundle, fingerprint=fingerprint)
        self.env = os.environ.copy()
        self.env.pop("MOONANCHOR_REPAK", None)
        self.env.pop("MOONANCHOR_RECORD_PAK_KEY", None)
        self.env.update({
            "MOONANCHOR_RECORD_DIR": str(self.fake_install),
            "MOONANCHOR_RECORD_CACHE": str(self.cache),
            "MOONANCHOR_RECORD_CATALOG": str(catalog_path),
        })

    def run_cli(self, *arguments):
        return subprocess.run(
            [sys.executable, "-B", "-m", "moonanchor", *arguments],
            cwd=ROOT,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )

    def test_cli_preflight_reports_changes_without_build_artifacts(self):
        manifest = write_mod(
            self.base / "cli-preflight",
            [
                {
                    "op": "datatable.set_cell",
                    "target": TARGET,
                    "params": {
                        "row": "Alpha",
                        "property": "Level",
                        "value": 12,
                    },
                }
            ],
            mod_id="cli-preflight",
        )
        result = self.run_cli("preflight", str(manifest))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("MOON ANCHOR preflight report", result.stdout)
        self.assertIn(
            "     row 'Alpha' property 'Level' array_index 0: 5 -> 12",
            result.stdout,
        )
        self.assertIn(f"Target: {TARGET} [changed, codec=record.datatable]", result.stdout)
        self.assertIn(
            "Preflight only: no build artifacts were written "
            "(local asset cache may be updated).",
            result.stdout,
        )
        self.assertFalse((self.base / "stage").exists())
        for relative, data in self.required.items():
            self.assertEqual(
                (self.fake_install / relative).read_bytes(),
                data,
            )

    def test_cli_preflight_reports_missing_cell_with_operation_context(self):
        manifest = write_mod(
            self.base / "cli-preflight-error",
            [
                {
                    "op": "datatable.set_cell",
                    "target": TARGET,
                    "params": {
                        "row": "MissingRow",
                        "property": "Level",
                        "value": 12,
                    },
                }
            ],
            mod_id="cli-preflight-error",
        )
        result = self.run_cli("preflight", str(manifest))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("operation 1 ('datatable.set_cell')", result.stderr)
        self.assertIn("DataTable has no row named 'MissingRow'", result.stderr)
        self.assertIn(TARGET, result.stderr)


if __name__ == "__main__":
    unittest.main()
