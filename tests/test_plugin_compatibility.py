from contextlib import redirect_stderr, redirect_stdout
import dataclasses
import importlib.util
import inspect
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import moonanchor
from moonanchor import (
    API_VERSION,
    AdapterRegistry,
    AssetSource,
    AssetBundle,
    BuildError,
    Codec,
    ContractError,
    GameProfile,
    MemoryAssetSource,
    ModOperation,
    OperationConflictHandler,
    OperationDiagnosticHandler,
    OperationHandler,
    PLUGIN_ENTRY_POINT_GROUP,
    PluginEntryPoint,
    build_mod,
    check_codec_roundtrip,
    discover_plugin_entry_points,
    load_staged_build,
    preflight_mod,
)
from moonanchor import cli as cli_module
from moonanchor import registry as registry_module
from moonanchor.adapters.record import RecordProfile
from tests.test_pipeline import write_mod

EXAMPLE_DIR = ROOT / "examples" / "sample-plugin"
EXAMPLE = EXAMPLE_DIR / "sample_plugin.py"
EXAMPLE_PYPROJECT = EXAMPLE_DIR / "pyproject.toml"


def load_example():
    spec = importlib.util.spec_from_file_location(
        "moonanchor_sample_plugin_example", EXAMPLE
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load sample plugin at {EXAMPLE}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MinimalTitleHandler:
    op = "sample.set_title"
    codec_id = "sample.pair"
    api_version = API_VERSION

    def validate(self, operation):
        if not isinstance(operation, ModOperation) or operation.op != self.op:
            raise ContractError("sample.set_title requires its own operation")
        if set(operation.params) != {"title"}:
            raise ContractError("sample.set_title requires exactly title")
        title = operation.params["title"]
        if not isinstance(title, str) or not title:
            raise ContractError("title must be a non-empty string")

    def apply(self, value, operation):
        self.validate(operation)
        if not isinstance(value, dict) or not isinstance(value.get("meta"), dict):
            raise ContractError("sample.set_title requires decoded sample data")
        meta = dict(value["meta"])
        meta["title"] = operation.params["title"]
        return {"meta": meta, "body": value["body"]}


class ConflictOnlyTitleHandler(MinimalTitleHandler):
    def conflict_key(self, operation):
        self.validate(operation)
        return "meta.title"


class DiagnosticOnlyTitleHandler(MinimalTitleHandler):
    def describe_change(self, operation, before, after):
        return (
            f"title {before['meta']['title']!r} -> "
            f"{after['meta']['title']!r}"
        )


class SamplePluginContractTests(unittest.TestCase):
    def setUp(self):
        self.example = load_example()

    def test_example_adapters_satisfy_public_runtime_protocols(self):
        self.assertIsInstance(self.example.SampleProfile(), GameProfile)
        self.assertIsInstance(self.example.SampleCodec(), Codec)
        profile_source = self.example.SampleProfile().asset_source()
        self.assertIsInstance(profile_source, AssetSource)
        handler = self.example.SampleSetTitleHandler()
        self.assertIsInstance(handler, OperationHandler)
        self.assertIsInstance(handler, OperationConflictHandler)
        self.assertIsInstance(handler, OperationDiagnosticHandler)

    def test_example_codec_passes_conformance(self):
        codec = self.example.SampleCodec()
        bundle = self.example.sample_bundle()
        value = check_codec_roundtrip(codec, bundle)
        self.assertEqual(value, {"meta": {"title": "Original title", "count": 1}, "body": "sample payload"})
        rebuilt = codec.encode(value, bundle)
        self.assertEqual(set(rebuilt.files), set(bundle.files))
        self.assertEqual(rebuilt.files, bundle.files)

    def test_example_codec_rejects_bad_bundles(self):
        codec = self.example.SampleCodec()
        bundle = self.example.sample_bundle()
        with self.assertRaises(ContractError):
            codec.decode(AssetBundle({"only.txt": b"x"}))
        with self.assertRaises(ContractError):
            codec.decode(AssetBundle({"sample.meta": b"[]", "sample.body": b""}))
        for meta in (
            b'{"title": "Noncanonical", "count": 2}',
            b'{"count":2,"title":NaN}',
            b'{"count":2,"title":"x"} trailing',
        ):
            with self.subTest(meta=meta):
                with self.assertRaises(ContractError):
                    codec.decode(
                        AssetBundle(
                            {"sample.meta": meta, "sample.body": b"payload"}
                        )
                    )
        for value in (
            {"meta": {"bad": float("nan")}, "body": "payload"},
            {"meta": {"bad": object()}, "body": "payload"},
        ):
            with self.subTest(value=value):
                with self.assertRaises(ContractError):
                    codec.encode(value, bundle)
        with self.assertRaises(ContractError):
            codec.encode({"meta": {}, "body": 5}, bundle)

    def test_example_registry_registers_all_adapter_kinds(self):
        registry = self.example.build_registry()
        self.assertEqual(registry.profile_ids, ("sample.profile",))
        self.assertEqual(registry.codec_ids, ("sample.pair",))
        self.assertEqual(registry.operation_ids, ("sample.set_title",))
        self.assertIsInstance(registry.profile("sample.profile"), GameProfile)
        self.assertIsInstance(registry.codec("sample.pair"), Codec)
        self.assertIsInstance(
            registry.operation("sample.set_title"), OperationHandler
        )

    def test_demo_runs_as_a_script(self):
        completed = subprocess.run(
            [sys.executable, "-B", str(EXAMPLE)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("MOON ANCHOR preflight report", completed.stdout)
        self.assertIn("MOON ANCHOR build report", completed.stdout)
        self.assertIn("title 'Original title' -> 'Demo title'", completed.stdout)
        self.assertIn("[changed, codec=sample.pair]", completed.stdout)


class SamplePluginPipelineTests(unittest.TestCase):
    def setUp(self):
        self.example = load_example()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.registry = self.example.build_registry()
        self.profile = self.example.SampleProfile()
        self.source = self.profile.asset_source()
        self.bundle = self.example.sample_bundle()

    def test_sample_plugin_builds_and_preflights_through_public_pipeline(self):
        manifest = self.example.write_sample_manifest(
            self.base / "mod", title="Updated title"
        )
        preflight = preflight_mod(manifest, self.source, self.registry)
        self.assertEqual(len(preflight.targets), 1)
        self.assertTrue(preflight.targets[0].changed)
        self.assertEqual(
            preflight.diagnostics[0].description,
            "title 'Original title' -> 'Updated title'",
        )
        self.assertIn(
            "1. sample.set_title -> Sample/Example.sample [changed]",
            preflight.report(),
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertTrue(result.outputs[0].changed)
        self.assertEqual(
            result.diagnostics[0].description,
            "title 'Original title' -> 'Updated title'",
        )
        self.assertEqual(
            sorted(item.path for item in result.outputs[0].files),
            ["Sample/sample.body", "Sample/sample.meta"],
        )
        self.assertIn(
            "     title 'Original title' -> 'Updated title'",
            result.report(),
        )
        self.assertEqual(self.source.read_asset(self.example.TARGET), self.bundle)

    def test_sample_plugin_noop_reports_unchanged(self):
        manifest = self.example.write_sample_manifest(
            self.base / "noop", title="Original title"
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertFalse(result.outputs[0].changed)
        self.assertFalse(result.diagnostics[0].changed)
        self.assertEqual(
            result.diagnostics[0].description,
            "title 'Original title' -> 'Original title'",
        )
        self.assertIn("[unchanged]", result.report())

    def test_sample_plugin_conflict_key_rejects_duplicate_location(self):
        manifest = write_mod(
            self.base / "conflict",
            [
                {
                    "op": "sample.set_title",
                    "target": self.example.TARGET,
                    "params": {"title": "First"},
                },
                {
                    "op": "sample.set_title",
                    "target": self.example.TARGET,
                    "params": {"title": "Second"},
                },
            ],
            mod_id="sample-conflict",
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, self.registry)
        message = str(ctx.exception)
        self.assertIn("conflicting operations 1 and 2", message)
        self.assertIn("meta.title", message)


class SamplePluginPackagingTests(unittest.TestCase):
    def setUp(self):
        self.project = tomllib.loads(
            EXAMPLE_PYPROJECT.read_text(encoding="utf-8")
        )
        self.example = load_example()

    def write_installed_distribution(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        site = Path(temp.name)
        project = self.project["project"]
        name = project["name"]
        version = project["version"]
        dist_info = site / f"{name.replace('-', '_')}-{version}.dist-info"
        dist_info.mkdir()
        (dist_info / "METADATA").write_text(
            "Metadata-Version: 2.1\n"
            f"Name: {name}\n"
            f"Version: {version}\n",
            encoding="utf-8",
        )
        entry_points = project["entry-points"]
        lines = []
        for group, entries in entry_points.items():
            lines.append(f"[{group}]")
            lines.extend(
                f"{entry_name} = {target}"
                for entry_name, target in sorted(entries.items())
            )
        (dist_info / "entry_points.txt").write_text(
            "\n".join(lines) + "\n", encoding="utf-8"
        )
        return site

    def run_with_site(self, site, script):
        env = os.environ.copy()
        path_entries = [str(site), str(EXAMPLE_DIR)]
        if env.get("PYTHONPATH"):
            path_entries.append(env["PYTHONPATH"])
        env["PYTHONPATH"] = os.pathsep.join(path_entries)
        return subprocess.run(
            [sys.executable, "-B", "-c", script],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )

    def test_pyproject_declares_installable_plugin_package(self):
        self.assertEqual(
            self.project["build-system"]["build-backend"],
            "setuptools.build_meta",
        )
        self.assertIn(
            "setuptools>=77", self.project["build-system"]["requires"]
        )
        project = self.project["project"]
        self.assertEqual(project["name"], "moonanchor-sample-plugin")
        self.assertEqual(project["version"], "0.1.0")
        self.assertEqual(project["readme"], "README.md")
        self.assertEqual(project["requires-python"], ">=3.12")
        self.assertEqual(project["dependencies"], ["moonanchor>=1.4.0,<2"])
        self.assertEqual(
            project["entry-points"][PLUGIN_ENTRY_POINT_GROUP],
            {"sample": "sample_plugin:register"},
        )
        self.assertEqual(
            self.project["tool"]["setuptools"]["py-modules"],
            ["sample_plugin"],
        )
        self.assertTrue(EXAMPLE.is_file())
        module_name, _, attribute = "sample_plugin:register".partition(":")
        self.assertEqual(module_name, EXAMPLE.stem)
        self.assertTrue(callable(getattr(self.example, attribute)))

    def test_installed_example_metadata_lists_without_importing_plugin(self):
        site = self.write_installed_distribution()
        script = (
            "import io, json, sys\n"
            "from contextlib import redirect_stdout\n"
            "from moonanchor import cli, discover_plugin_entry_points\n"
            "entries = [entry.to_dict() for entry in discover_plugin_entry_points()]\n"
            "stdout = io.StringIO()\n"
            "with redirect_stdout(stdout):\n"
            "    code = cli.main(['plugins', 'list'])\n"
            "print(json.dumps({\n"
            "    'code': code,\n"
            "    'entries': entries,\n"
            "    'output': stdout.getvalue(),\n"
            "    'imported': 'sample_plugin' in sys.modules,\n"
            "}))\n"
        )
        completed = self.run_with_site(site, script)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        document = json.loads(completed.stdout)
        self.assertEqual(document["code"], 0)
        self.assertFalse(document["imported"])
        self.assertEqual(
            document["entries"],
            [
                {
                    "name": "sample",
                    "group": PLUGIN_ENTRY_POINT_GROUP,
                    "value": "sample_plugin:register",
                    "distribution_name": "moonanchor-sample-plugin",
                    "distribution_version": "0.1.0",
                }
            ],
        )
        self.assertEqual(
            document["output"].splitlines(),
            [
                "Plugin group: moonanchor.plugins",
                "Installed entry points: 1",
                "  sample: sample_plugin:register (moonanchor-sample-plugin 0.1.0)",
            ],
        )

    def test_installed_example_entry_point_loads_explicitly(self):
        site = self.write_installed_distribution()
        script = (
            "import json, sys\n"
            "from moonanchor import AdapterRegistry\n"
            "registry = AdapterRegistry()\n"
            "loaded = registry.load_plugin_entry_points()\n"
            "print(json.dumps({\n"
            "    'loaded': list(loaded),\n"
            "    'profiles': list(registry.profile_ids),\n"
            "    'codecs': list(registry.codec_ids),\n"
            "    'operations': list(registry.operation_ids),\n"
            "    'imported': 'sample_plugin' in sys.modules,\n"
            "}))\n"
        )
        completed = self.run_with_site(site, script)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(
            json.loads(completed.stdout),
            {
                "loaded": ["sample"],
                "profiles": ["sample.profile"],
                "codecs": ["sample.pair"],
                "operations": ["sample.set_title"],
                "imported": True,
            },
        )


    def test_cli_build_with_explicit_plugins_uses_installed_sample_plugin(self):
        site = self.write_installed_distribution()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        manifest = write_mod(
            base / "mod",
            [
                {
                    "op": self.example.SAMPLE_OPERATION,
                    "target": self.example.TARGET,
                    "params": {"title": "Plugin CLI title"},
                }
            ],
            mod_id="plugin-cli-build",
        )

        target = self.example.TARGET
        bundle = self.example.sample_bundle()

        class FakeProfile:
            def asset_source(self):
                return MemoryAssetSource({target: bundle})

        stage = base / "stage"
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.object(
                sys, "path", [str(site), str(EXAMPLE_DIR), *sys.path]
            ),
            mock.patch.object(
                RecordProfile,
                "from_environment",
                return_value=FakeProfile(),
            ),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = cli_module.main(
                [
                    "build",
                    str(manifest),
                    "--stage",
                    str(stage),
                    "--plugins",
                ]
            )
        self.assertEqual(code, 0, stderr.getvalue())
        output = stdout.getvalue()
        self.assertIn(
            "sample.set_title -> Sample/Example.sample [changed]", output
        )
        self.assertIn(
            "title 'Original title' -> 'Plugin CLI title'", output
        )
        staged = load_staged_build(stage)
        decoded = self.example.SampleCodec().decode(
            AssetBundle(
                {
                    item.path.rsplit("/", 1)[-1]: item.data
                    for item in staged.files
                }
            )
        )
        self.assertEqual(decoded["meta"]["title"], "Plugin CLI title")

        no_plugin_stage = base / "stage-no-plugins"
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.object(
                sys, "path", [str(site), str(EXAMPLE_DIR), *sys.path]
            ),
            mock.patch.object(
                RecordProfile,
                "from_environment",
                return_value=FakeProfile(),
            ),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = cli_module.main(
                [
                    "build",
                    str(manifest),
                    "--stage",
                    str(no_plugin_stage),
                ]
            )
        self.assertEqual(code, 1)
        self.assertIn("unknown operation", stderr.getvalue())
        self.assertFalse(no_plugin_stage.exists())

class OptionalCapabilityMatrixTests(unittest.TestCase):
    def setUp(self):
        self.example = load_example()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.source = MemoryAssetSource(
            {self.example.TARGET: self.example.sample_bundle()}
        )

    def registry_with(self, handler):
        registry = AdapterRegistry()
        registry.register_codec(self.example.SampleCodec())
        registry.register_operation(handler)
        return registry

    def operation(self, title):
        return {
            "op": "sample.set_title",
            "target": self.example.TARGET,
            "params": {"title": title},
        }

    def test_minimal_handler_without_optional_capabilities_remains_valid(self):
        handler = MinimalTitleHandler()
        self.assertIsInstance(handler, OperationHandler)
        self.assertNotIsInstance(handler, OperationConflictHandler)
        self.assertNotIsInstance(handler, OperationDiagnosticHandler)
        registry = self.registry_with(handler)
        manifest = write_mod(
            self.base / "minimal", [self.operation("Minimal")], mod_id="minimal"
        )
        result = build_mod(manifest, self.source, registry)
        self.assertTrue(result.outputs[0].changed)
        self.assertTrue(result.diagnostics[0].changed)
        self.assertIsNone(result.diagnostics[0].description)
        self.assertNotIn("-> 'Minimal'", result.report())

    def test_conflict_only_handler_rejects_conflicts_without_descriptions(self):
        handler = ConflictOnlyTitleHandler()
        self.assertIsInstance(handler, OperationConflictHandler)
        self.assertNotIsInstance(handler, OperationDiagnosticHandler)
        registry = self.registry_with(handler)
        manifest = write_mod(
            self.base / "conflict-only",
            [self.operation("First"), self.operation("Second")],
            mod_id="conflict-only",
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, registry)
        self.assertIn("conflicting operations 1 and 2", str(ctx.exception))
        single = write_mod(
            self.base / "conflict-only-single",
            [self.operation("First")],
            mod_id="conflict-only-single",
        )
        result = build_mod(single, self.source, registry)
        self.assertIsNone(result.diagnostics[0].description)
        self.assertTrue(result.diagnostics[0].changed)

    def test_diagnostic_only_handler_reports_sequential_changes(self):
        handler = DiagnosticOnlyTitleHandler()
        self.assertNotIsInstance(handler, OperationConflictHandler)
        self.assertIsInstance(handler, OperationDiagnosticHandler)
        registry = self.registry_with(handler)
        manifest = write_mod(
            self.base / "diagnostic-only",
            [self.operation("First"), self.operation("Second")],
            mod_id="diagnostic-only",
        )
        result = build_mod(manifest, self.source, registry)
        self.assertEqual(
            [item.description for item in result.diagnostics],
            [
                "title 'Original title' -> 'First'",
                "title 'First' -> 'Second'",
            ],
        )
        output = result.outputs[0]
        files = {
            item.path.rsplit("/", 1)[-1]: item.data for item in output.files
        }
        decoded = self.example.SampleCodec().decode(AssetBundle(files))
        self.assertEqual(decoded["meta"]["title"], "Second")

    def test_registry_rejects_version_mismatch_for_every_adapter_kind(self):
        for kind, make, register in (
            ("profile", self.example.SampleProfile, "register_profile"),
            ("codec", self.example.SampleCodec, "register_codec"),
            (
                "operation",
                self.example.SampleSetTitleHandler,
                "register_operation",
            ),
        ):
            with self.subTest(kind=kind):
                plugin = make()
                plugin.api_version = API_VERSION + 1
                registry = AdapterRegistry()
                with self.assertRaises(ContractError) as ctx:
                    getattr(registry, register)(plugin)
                self.assertIn("API version", str(ctx.exception))

    def test_registry_rejects_non_integer_api_version_for_every_adapter_kind(self):
        for kind, make, register in (
            ("profile", self.example.SampleProfile, "register_profile"),
            ("codec", self.example.SampleCodec, "register_codec"),
            (
                "operation",
                self.example.SampleSetTitleHandler,
                "register_operation",
            ),
        ):
            for version in (True, False, 1.0, "1", None):
                with self.subTest(kind=kind, version=version):
                    plugin = make()
                    plugin.api_version = version
                    registry = AdapterRegistry()
                    with self.assertRaises(ContractError) as ctx:
                        getattr(registry, register)(plugin)
                    self.assertIn("integer api_version", str(ctx.exception))
                    self.assertEqual(registry.profile_ids, ())
                    self.assertEqual(registry.codec_ids, ())
                    self.assertEqual(registry.operation_ids, ())

    def test_registry_rejects_incomplete_and_non_callable_adapters(self):
        class MissingAssetSource:
            profile_id = "sample.profile"
            api_version = API_VERSION

        class NonCallableAssetSource:
            profile_id = "sample.profile"
            api_version = API_VERSION
            asset_source = 5

        class MissingEncode:
            codec_id = "sample.pair"
            api_version = API_VERSION

            def decode(self, bundle):
                return bundle

        class NonCallableDecode:
            codec_id = "sample.pair"
            api_version = API_VERSION

            decode = 5

            def encode(self, value, original):
                return original

        class MissingApply:
            op = "sample.set_title"
            codec_id = "sample.pair"
            api_version = API_VERSION

            def validate(self, operation):
                return None

        class NonCallableValidate:
            op = "sample.set_title"
            codec_id = "sample.pair"
            api_version = API_VERSION

            def validate(self, operation):
                return None

            validate = 5

        for register, plugin, needle in (
            ("register_profile", MissingAssetSource(), "asset_source"),
            ("register_profile", NonCallableAssetSource(), "asset_source"),
            ("register_codec", MissingEncode(), "encode"),
            ("register_codec", NonCallableDecode(), "decode"),
            ("register_operation", MissingApply(), "apply"),
            ("register_operation", NonCallableValidate(), "validate"),
        ):
            with self.subTest(register=register, plugin=type(plugin).__name__):
                registry = AdapterRegistry()
                with self.assertRaises(ContractError) as ctx:
                    getattr(registry, register)(plugin)
                self.assertIn(needle, str(ctx.exception))

    def test_registry_rejects_invalid_ids_and_duplicates_for_every_kind(self):
        registry = self.example.build_registry()
        with self.assertRaises(ContractError):
            registry.register_profile(self.example.SampleProfile())
        with self.assertRaises(ContractError):
            registry.register_codec(self.example.SampleCodec())
        with self.assertRaises(ContractError):
            registry.register_operation(self.example.SampleSetTitleHandler())
        for version in (0, -1, True, "1"):
            with self.subTest(registry_version=version):
                with self.assertRaises(ContractError):
                    AdapterRegistry(version)
        bad_profile = self.example.SampleProfile()
        bad_profile.profile_id = "Bad Id"
        with self.assertRaises(ContractError):
            AdapterRegistry().register_profile(bad_profile)
        bad_codec = self.example.SampleCodec()
        bad_codec.codec_id = "Bad Id"
        with self.assertRaises(ContractError):
            AdapterRegistry().register_codec(bad_codec)
        bad_handler = self.example.SampleSetTitleHandler()
        bad_handler.op = "Bad Op"
        with self.assertRaises(ContractError):
            AdapterRegistry().register_operation(bad_handler)


class FakeDistribution:
    def __init__(self, name, version):
        self.name = name
        self.version = version


class FakeEntryPoint:
    def __init__(
        self,
        name,
        target,
        *,
        value=None,
        dist=None,
        group=PLUGIN_ENTRY_POINT_GROUP,
    ):
        self.name = name
        self.group = group
        self._target = target
        self.value = value if value is not None else f"fake:{name}"
        self.dist = dist
        self.load_calls = 0

    def load(self):
        self.load_calls += 1
        if isinstance(self._target, BaseException):
            raise self._target
        return self._target


class PluginEntryPointTests(unittest.TestCase):
    def setUp(self):
        self.example = load_example()

    def discover(self, entry_points):
        return mock.patch.object(
            registry_module.importlib_metadata,
            "entry_points",
            return_value=entry_points,
        )

    def test_entry_points_load_in_sorted_order_and_register_adapters(self):
        order = []

        def register_alpha(registry):
            order.append("alpha")
            registry.register_codec(self.example.SampleCodec())

        def register_zeta(registry):
            order.append("zeta")
            registry.register_profile(self.example.SampleProfile())

        entry_points = [
            FakeEntryPoint("zeta", register_zeta),
            FakeEntryPoint("alpha", register_alpha),
        ]
        registry = AdapterRegistry()
        with self.discover(entry_points) as discover:
            loaded = registry.load_plugin_entry_points()
        discover.assert_called_once_with(group=PLUGIN_ENTRY_POINT_GROUP)
        self.assertEqual(loaded, ("alpha", "zeta"))
        self.assertEqual(order, ["alpha", "zeta"])
        self.assertEqual(registry.codec_ids, ("sample.pair",))
        self.assertEqual(registry.profile_ids, ("sample.profile",))
        self.assertEqual(registry.operation_ids, ())
        self.assertTrue(all(ep.load_calls == 1 for ep in entry_points))

        sample_ep = FakeEntryPoint("sample", self.example.register)
        registry = AdapterRegistry()
        with self.discover([sample_ep]):
            loaded = registry.load_plugin_entry_points()
        self.assertEqual(loaded, ("sample",))
        self.assertEqual(registry.profile_ids, ("sample.profile",))
        self.assertEqual(registry.codec_ids, ("sample.pair",))
        self.assertEqual(registry.operation_ids, ("sample.set_title",))

        registry = AdapterRegistry()
        with self.discover([]) as discover:
            loaded = registry.load_plugin_entry_points("Custom.Group-1")
        discover.assert_called_once_with(group="Custom.Group-1")
        self.assertEqual(loaded, ())
        self.assertEqual(
            AdapterRegistry().load_plugin_entry_points(
                "moonanchor.plugins.test-nonexistent-9f3a"
            ),
            (),
        )

    def test_entry_points_roll_back_all_registrations_on_failure(self):
        example = self.example
        existing = example.SampleCodec()
        existing.codec_id = "toy.existing"
        registry = AdapterRegistry()
        registry.register_codec(existing)

        def register_first(target):
            target.register_profile(example.SampleProfile())
            target.register_codec(example.SampleCodec())

        def register_duplicate(target):
            target.register_operation(example.SampleSetTitleHandler())
            target.register_codec(example.SampleCodec())

        entry_points = [
            FakeEntryPoint("first", register_first),
            FakeEntryPoint("second", register_duplicate),
        ]
        with self.discover(entry_points):
            with self.assertRaisesRegex(
                ContractError, "plugin entry point 'second' failed to register"
            ) as caught:
                registry.load_plugin_entry_points()
        self.assertIn("already registered", str(caught.exception))
        self.assertIs(registry.codec("toy.existing"), existing)
        self.assertEqual(registry.codec_ids, ("toy.existing",))
        self.assertEqual(registry.profile_ids, ())
        self.assertEqual(registry.operation_ids, ())
        self.assertEqual(entry_points[1].load_calls, 1)

        def register_then_raise(target):
            target.register_operation(example.SampleSetTitleHandler())
            raise RuntimeError("registration exploded")

        registry = AdapterRegistry()
        entry_points = [
            FakeEntryPoint("a", register_first),
            FakeEntryPoint("b", register_then_raise),
        ]
        with self.discover(entry_points):
            with self.assertRaisesRegex(
                ContractError, "plugin entry point 'b' failed to register"
            ) as caught:
                registry.load_plugin_entry_points()
        self.assertIn("registration exploded", str(caught.exception))
        self.assertEqual(registry.profile_ids, ())
        self.assertEqual(registry.codec_ids, ())
        self.assertEqual(registry.operation_ids, ())

        registry = AdapterRegistry()
        entry_points = [
            FakeEntryPoint("good", register_first),
            FakeEntryPoint("broken", RuntimeError("import failed")),
        ]
        with self.discover(entry_points):
            with self.assertRaisesRegex(
                ContractError, "plugin entry point 'broken' failed to load"
            ) as caught:
                registry.load_plugin_entry_points()
        self.assertIn("import failed", str(caught.exception))
        self.assertEqual(registry.profile_ids, ())
        self.assertEqual(registry.codec_ids, ())
        self.assertEqual(registry.operation_ids, ())

        registry = AdapterRegistry()
        entry_points = [
            FakeEntryPoint("good", register_first),
            FakeEntryPoint("not-callable", 42),
        ]
        with self.discover(entry_points):
            with self.assertRaisesRegex(
                ContractError, "must load a callable register"
            ):
                registry.load_plugin_entry_points()
        self.assertEqual(registry.profile_ids, ())
        self.assertEqual(registry.codec_ids, ())
        self.assertEqual(registry.operation_ids, ())

    def test_entry_points_roll_back_when_registration_is_interrupted(self):
        example = self.example

        def register_then_interrupt(target):
            target.register_codec(example.SampleCodec())
            raise KeyboardInterrupt()

        registry = AdapterRegistry()
        entry_points = [FakeEntryPoint("interrupt", register_then_interrupt)]
        with self.discover(entry_points):
            with self.assertRaises(KeyboardInterrupt):
                registry.load_plugin_entry_points()
        self.assertEqual(registry.profile_ids, ())
        self.assertEqual(registry.codec_ids, ())
        self.assertEqual(registry.operation_ids, ())

    def test_entry_points_reject_entries_from_another_group(self):
        entry_point = FakeEntryPoint(
            "wrong", self.example.register, group="moonanchor.other"
        )
        with self.discover([entry_point]):
            with self.assertRaisesRegex(
                ContractError, "belongs to group 'moonanchor.other'"
            ):
                AdapterRegistry().load_plugin_entry_points()
        self.assertEqual(entry_point.load_calls, 0)

        with self.discover([entry_point]):
            with self.assertRaisesRegex(ContractError, "belongs to group"):
                discover_plugin_entry_points()

    def test_entry_points_validate_group_discovery_and_names(self):
        for bad_group in ("", "has space", "bad/group", "x" * 129, 5, None, b"x"):
            with self.subTest(group=bad_group):
                with self.discover([]) as discover:
                    with self.assertRaisesRegex(
                        ContractError, "entry point group"
                    ):
                        AdapterRegistry().load_plugin_entry_points(bad_group)
                discover.assert_not_called()

        with mock.patch.object(
            registry_module.importlib_metadata,
            "entry_points",
            side_effect=RuntimeError("metadata broken"),
        ):
            with self.assertRaisesRegex(
                ContractError, "cannot discover plugin entry points"
            ) as caught:
                AdapterRegistry().load_plugin_entry_points()
        self.assertIn("metadata broken", str(caught.exception))

        invalid_names = ("", " leading", "trailing ", "bad\x07name", "x" * 201, None, 5)
        for bad_name in invalid_names:
            with self.subTest(name=bad_name):
                entry_point = FakeEntryPoint(bad_name, self.example.register)
                with self.discover([entry_point]):
                    with self.assertRaisesRegex(
                        ContractError, "invalid plugin entry point name"
                    ):
                        AdapterRegistry().load_plugin_entry_points()
                self.assertEqual(entry_point.load_calls, 0)

        first = FakeEntryPoint("dup", self.example.register)
        second = FakeEntryPoint("dup", self.example.register)
        with self.discover([first, second]):
            with self.assertRaisesRegex(
                ContractError, "duplicate plugin entry point name"
            ):
                AdapterRegistry().load_plugin_entry_points()
        self.assertEqual(first.load_calls, 0)
        self.assertEqual(second.load_calls, 0)

    def test_sample_plugin_register_entry_point_callable(self):
        registry = AdapterRegistry()
        self.example.register(registry)
        self.assertEqual(registry.profile_ids, ("sample.profile",))
        self.assertEqual(registry.codec_ids, ("sample.pair",))
        self.assertEqual(registry.operation_ids, ("sample.set_title",))
        with self.assertRaises(ContractError):
            self.example.register(object())


class PluginDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.example = load_example()

    def discover(self, entry_points):
        return mock.patch.object(
            registry_module.importlib_metadata,
            "entry_points",
            return_value=entry_points,
        )

    def test_discover_entry_points_returns_sorted_metadata_without_loading(self):
        alpha = FakeEntryPoint(
            "alpha",
            None,
            value="alpha_pkg:register",
            dist=FakeDistribution("alpha-pkg", "1.0.0"),
        )
        zeta = FakeEntryPoint(
            "zeta",
            None,
            value="zeta_pkg:register",
        )
        with self.discover([zeta, alpha]) as discover:
            entries = discover_plugin_entry_points()
        discover.assert_called_once_with(group=PLUGIN_ENTRY_POINT_GROUP)
        self.assertEqual(tuple(entry.name for entry in entries), ("alpha", "zeta"))
        self.assertEqual(entries[0], PluginEntryPoint(
            "alpha",
            PLUGIN_ENTRY_POINT_GROUP,
            "alpha_pkg:register",
            "alpha-pkg",
            "1.0.0",
        ))
        self.assertEqual(entries[0].to_dict(), {
            "distribution_name": "alpha-pkg",
            "distribution_version": "1.0.0",
            "group": PLUGIN_ENTRY_POINT_GROUP,
            "name": "alpha",
            "value": "alpha_pkg:register",
        })
        self.assertIsNone(entries[1].distribution_name)
        self.assertIsNone(entries[1].distribution_version)
        self.assertEqual(alpha.load_calls, 0)
        self.assertEqual(zeta.load_calls, 0)

        with self.discover([]) as discover:
            self.assertEqual(
                discover_plugin_entry_points("Custom.Group-1"), ()
            )
        discover.assert_called_once_with(group="Custom.Group-1")
        self.assertEqual(
            discover_plugin_entry_points("moonanchor.plugins.test-none-42"),
            (),
        )

    def test_discover_entry_points_rejects_invalid_metadata(self):
        for bad_group in ("", "bad group", "x" * 129, None, 5):
            with self.subTest(group=bad_group):
                with self.discover([FakeEntryPoint("a", None)]) as discover:
                    with self.assertRaisesRegex(
                        ContractError, "entry point group"
                    ):
                        discover_plugin_entry_points(bad_group)
                discover.assert_not_called()

        with mock.patch.object(
            registry_module.importlib_metadata,
            "entry_points",
            side_effect=RuntimeError("metadata broken"),
        ):
            with self.assertRaisesRegex(
                ContractError, "cannot discover plugin entry points"
            ):
                discover_plugin_entry_points()

        bad_values = (None, "", "has\x1bcontrol")
        for bad_value in bad_values:
            with self.subTest(value=bad_value):
                entry_point = FakeEntryPoint("alpha", None)
                entry_point.value = bad_value
                with self.discover([entry_point]):
                    with self.assertRaisesRegex(
                        ContractError, "invalid value metadata"
                    ):
                        discover_plugin_entry_points()

        dirty_dist = FakeEntryPoint(
            "alpha",
            None,
            dist=FakeDistribution("bad\x1bname", "1.0.0"),
        )
        with self.discover([dirty_dist]):
            entries = discover_plugin_entry_points()
        self.assertIsNone(entries[0].distribution_name)
        self.assertEqual(entries[0].distribution_version, "1.0.0")

        with self.discover([
            FakeEntryPoint("dup", None),
            FakeEntryPoint("dup", None),
        ]):
            with self.assertRaisesRegex(
                ContractError, "duplicate plugin entry point name"
            ):
                discover_plugin_entry_points()

        with self.discover([FakeEntryPoint("bad\x07name", None)]):
            with self.assertRaisesRegex(
                ContractError, "invalid plugin entry point name"
            ):
                discover_plugin_entry_points()

        for bad in (
            dict(name="", group=PLUGIN_ENTRY_POINT_GROUP, value="pkg:register"),
            dict(name="a", group="bad group", value="pkg:register"),
            dict(name="a", group=PLUGIN_ENTRY_POINT_GROUP, value=""),
            dict(name="a", group=PLUGIN_ENTRY_POINT_GROUP, value="pkg:reg\n"),
            dict(
                name="a",
                group=PLUGIN_ENTRY_POINT_GROUP,
                value="pkg:register",
                distribution_name="pkg\x7f",
            ),
        ):
            with self.subTest(plugin_entry_point=bad):
                with self.assertRaises(ContractError):
                    PluginEntryPoint(**bad)

    def test_discover_entry_points_reads_real_distribution_metadata(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        site = Path(temp.name)
        dist_info = site / "sample_plugin-0.1.0.dist-info"
        dist_info.mkdir()
        (dist_info / "METADATA").write_text(
            "Metadata-Version: 2.1\n"
            "Name: sample-plugin\n"
            "Version: 0.1.0\n",
            encoding="utf-8",
        )
        (dist_info / "entry_points.txt").write_text(
            "[moonanchor.plugins]\n"
            "sample = sample_plugin:register\n",
            encoding="utf-8",
        )
        with mock.patch.object(
            sys, "path", [str(site), *sys.path]
        ):
            entries = discover_plugin_entry_points()
        self.assertEqual(
            [(entry.name, entry.value) for entry in entries],
            [("sample", "sample_plugin:register")],
        )
        self.assertEqual(entries[0].distribution_name, "sample-plugin")
        self.assertEqual(entries[0].distribution_version, "0.1.0")

        env = os.environ.copy()
        env["PYTHONPATH"] = str(site) + (
            os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
        )
        completed = subprocess.run(
            [sys.executable, "-B", "-m", "moonanchor", "plugins", "list"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("Plugin group: moonanchor.plugins", completed.stdout)
        self.assertIn("Installed entry points: 1", completed.stdout)
        self.assertIn(
            "  sample: sample_plugin:register (sample-plugin 0.1.0)",
            completed.stdout,
        )


class PluginCliTests(unittest.TestCase):
    def setUp(self):
        self.example = load_example()

    def test_cli_build_and_preflight_accept_explicit_plugins_flag(self):
        parser = cli_module.build_parser()
        self.assertFalse(
            parser.parse_args(["preflight", "manifest.json"]).plugins
        )
        self.assertTrue(
            parser.parse_args(
                ["preflight", "manifest.json", "--plugins"]
            ).plugins
        )
        self.assertFalse(
            parser.parse_args(
                ["build", "manifest.json", "--stage", "stage"]
            ).plugins
        )
        self.assertTrue(
            parser.parse_args(
                ["build", "manifest.json", "--stage", "stage", "--plugins"]
            ).plugins
        )

    def discover(self, entry_points):
        return mock.patch.object(
            registry_module.importlib_metadata,
            "entry_points",
            return_value=entry_points,
        )

    def run_cli(self, argv):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli_module.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_cli_plugins_list_text_json_and_custom_group(self):
        alpha = FakeEntryPoint(
            "alpha",
            None,
            value="alpha_pkg:register\u00e9",
            dist=FakeDistribution("alpha-pkg", "1.2.3"),
        )
        zeta = FakeEntryPoint("zeta", None, value="zeta_pkg:register")
        with self.discover([zeta, alpha]):
            code, stdout, stderr = self.run_cli(["plugins", "list"])
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stderr, "")
        self.assertEqual(
            stdout.splitlines(),
            [
                "Plugin group: moonanchor.plugins",
                "Installed entry points: 2",
                "  alpha: alpha_pkg:register\\xe9 (alpha-pkg 1.2.3)",
                "  zeta: zeta_pkg:register",
            ],
        )
        self.assertEqual(alpha.load_calls, 0)
        self.assertEqual(zeta.load_calls, 0)

        with self.discover([zeta, alpha]):
            code, stdout, stderr = self.run_cli(
                ["plugins", "list", "--json"]
            )
        self.assertEqual(code, 0, stderr)
        document = json.loads(stdout)
        self.assertEqual(document["group"], PLUGIN_ENTRY_POINT_GROUP)
        self.assertEqual(
            [entry["name"] for entry in document["entry_points"]],
            ["alpha", "zeta"],
        )
        self.assertEqual(
            document["entry_points"][0]["distribution_name"], "alpha-pkg"
        )
        self.assertEqual(
            document["entry_points"][0]["distribution_version"], "1.2.3"
        )
        self.assertEqual(
            document["entry_points"][0]["value"],
            "alpha_pkg:register\u00e9",
        )

        with self.discover([]) as discover:
            code, stdout, stderr = self.run_cli(
                ["plugins", "list", "--group", "Custom.Group-1"]
            )
        self.assertEqual(code, 0, stderr)
        discover.assert_called_once_with(group="Custom.Group-1")
        self.assertIn("Plugin group: Custom.Group-1", stdout)
        self.assertIn("Installed entry points: 0", stdout)

    def test_cli_plugins_list_reports_discovery_errors(self):
        with self.discover([]):
            code, stdout, stderr = self.run_cli(
                ["plugins", "list", "--group", "bad group"]
            )
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("Invalid:", stderr)
        self.assertIn("entry point group", stderr)

        with mock.patch.object(
            registry_module.importlib_metadata,
            "entry_points",
            side_effect=RuntimeError("metadata broken"),
        ):
            code, stdout, stderr = self.run_cli(["plugins", "list"])
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("cannot discover plugin entry points", stderr)

    def write_plugin_site(self, register_source, module_name="cli_plugin"):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        site = Path(temp.name)
        (site / f"{module_name}.py").write_text(
            "def register(registry):\n"
            f"    {register_source}\n",
            encoding="utf-8",
        )
        dist_info = site / f"{module_name}-0.1.0.dist-info"
        dist_info.mkdir()
        (dist_info / "METADATA").write_text(
            "Metadata-Version: 2.1\n"
            f"Name: {module_name.replace('_', '-')}\n"
            "Version: 0.1.0\n",
            encoding="utf-8",
        )
        (dist_info / "entry_points.txt").write_text(
            "[moonanchor.plugins]\n"
            f"cli = {module_name}:register\n",
            encoding="utf-8",
        )
        return site

    def test_cli_build_registry_loads_plugins_only_when_requested(self):
        site = self.write_plugin_site(
            "registry.register_operation("
            "type('Handler', (), {"
            "'op': 'cli.extra', 'codec_id': 'cli.codec', "
            "'api_version': 1, "
            "'validate': lambda self, operation: None, "
            "'apply': lambda self, value, operation: value"
            "})())"
        )
        with mock.patch.object(sys, "path", [str(site), *sys.path]):
            registry = cli_module._build_registry(
                types.SimpleNamespace(plugins=False)
            )
            self.assertNotIn("cli.extra", registry.operation_ids)
            registry = cli_module._build_registry(
                types.SimpleNamespace(plugins=True)
            )
        self.assertIn("cli.extra", registry.operation_ids)
        self.assertIn("record.datatable", registry.codec_ids)

    def test_cli_preflight_plugins_flag_is_explicit_and_reports_load_errors(self):
        site = self.write_plugin_site(
            "registry.register_codec(type('Codec', (), {"
            "'codec_id': 'cli.duplicate', 'api_version': 1, "
            "'decode': lambda self, bundle: None, "
            "'encode': lambda self, value, original: original"
            "})())",
            module_name="cli_plugin_unique",
        )
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        manifest = write_mod(
            Path(temp.name),
            [
                {
                    "op": "datatable.set_cell",
                    "target": "Record/Content/Test/DT_Test.uasset",
                    "params": {"row": "Alpha", "property": "Level", "value": 7},
                }
            ],
            mod_id="cli-plugin-test",
        )
        # The plugin module is discovered only through sys.path and its
        # register callable is only loaded with --plugins.
        with mock.patch.object(sys, "path", [str(site), *sys.path]):
            registry = cli_module._build_registry(
                types.SimpleNamespace(plugins=True)
            )
        self.assertIn("cli.duplicate", registry.codec_ids)

        duplicate_site = self.write_plugin_site(
            "registry.register_codec(type('Codec', (), {"
            "'codec_id': 'record.datatable', 'api_version': 1, "
            "'decode': lambda self, bundle: None, "
            "'encode': lambda self, value, original: original"
            "})())",
            module_name="cli_plugin_duplicate",
        )

        class FakeProfile:
            def asset_source(self):
                return None

        with (
            mock.patch.object(sys, "path", [str(duplicate_site), *sys.path]),
            mock.patch.object(
                RecordProfile,
                "from_environment",
                return_value=FakeProfile(),
            ),
        ):
            code, stdout, stderr = self.run_cli(
                ["preflight", str(manifest), "--plugins"]
            )
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("Invalid:", stderr)
        self.assertIn("plugin entry point 'cli' failed to register", stderr)
        self.assertIn("already registered", stderr)

        with (
            mock.patch.object(sys, "path", [str(duplicate_site), *sys.path]),
            mock.patch.object(
                RecordProfile,
                "from_environment",
                return_value=FakeProfile(),
            ),
            mock.patch.object(
                cli_module,
                "preflight_mod",
                return_value=types.SimpleNamespace(
                    report=lambda: "MOON ANCHOR preflight report\n"
                ),
            ) as preflight,
        ):
            code, stdout, stderr = self.run_cli(
                ["preflight", str(manifest)]
            )
        self.assertEqual(code, 0, stderr)
        preflight.assert_called_once()
        self.assertIn("MOON ANCHOR preflight report", stdout)
        self.assertIn("Preflight only", stdout)


class PluginAuthorTemplateTests(unittest.TestCase):
    def run_template(self, *, site=None, extra_env=None):
        env = os.environ.copy()
        if site is not None:
            env["PYTHONPATH"] = str(site)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [
                sys.executable,
                "-S",
                "-B",
                str(EXAMPLE_DIR / "tests" / "test_plugin_compatibility.py"),
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )

    def write_template_distribution(self, entry_value, *, provide_module=True):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        site = Path(temp.name)
        if provide_module:
            (site / "sample_plugin.py").write_bytes(
                (EXAMPLE_DIR / "sample_plugin.py").read_bytes()
            )
        dist_info = site / "moonanchor_sample_plugin-0.1.0.dist-info"
        dist_info.mkdir()
        (dist_info / "METADATA").write_text(
            "Metadata-Version: 2.1\n"
            "Name: moonanchor-sample-plugin\n"
            "Version: 0.1.0\n",
            encoding="utf-8",
        )
        (dist_info / "entry_points.txt").write_text(
            "[moonanchor.plugins]\n"
            f"sample = {entry_value}\n",
            encoding="utf-8",
        )
        return site

    def test_sample_plugin_compatibility_template_runs(self):
        completed = subprocess.run(
            [
                sys.executable,
                "-B",
                str(EXAMPLE_DIR / "tests" / "test_plugin_compatibility.py"),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_template_fails_when_installed_entry_point_targets_another_module(self):
        site = self.write_template_distribution("sample_plugin_typo:register")
        completed = self.run_template(site=site)
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn(
            "declares no moonanchor.plugins entry point for 'sample_plugin'",
            completed.stderr,
        )

    def test_template_verifies_matching_installed_entry_point(self):
        site = self.write_template_distribution("sample_plugin:register")
        completed = self.run_template(site=site)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("OK", completed.stderr)
        self.assertNotIn("skipped", completed.stderr)

    def test_template_allows_plugin_output_during_import_and_registration(self):
        site = self.write_template_distribution("sample_plugin:register")
        module = site / "sample_plugin.py"
        module.write_text(
            module.read_text(encoding="utf-8")
            + "\nprint('import noise')\n"
            "_original_register = register\n"
            "def register(registry):\n"
            "    print('registration noise')\n"
            "    _original_register(registry)\n",
            encoding="utf-8",
        )
        completed = self.run_template(site=site)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("OK", completed.stderr)
        self.assertNotIn("skipped", completed.stderr)

    def test_template_tolerates_non_utf8_plugin_output(self):
        site = self.write_template_distribution("sample_plugin:register")
        module = site / "sample_plugin.py"
        module.write_text(
            module.read_text(encoding="utf-8") + "\nprint('caf\u00e9')\n",
            encoding="utf-8",
        )
        completed = self.run_template(
            site=site, extra_env={"PYTHONIOENCODING": "cp1252"}
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertNotIn("UnicodeDecodeError", completed.stderr)

    def test_template_fails_when_installed_distribution_omits_plugin_module(self):
        site = self.write_template_distribution(
            "sample_plugin:register", provide_module=False
        )
        completed = self.run_template(site=site)
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("No module named 'sample_plugin'", completed.stderr)


class PluginApiStabilityContractTests(unittest.TestCase):
    def test_documented_plugin_exports_are_public(self):
        for name in (
            "API_VERSION",
            "AdapterRegistry",
            "Codec",
            "ContractError",
            "GameProfile",
            "OperationConflictHandler",
            "OperationDiagnosticHandler",
            "OperationHandler",
            "OperationPayloadHandler",
            "PLUGIN_ENTRY_POINT_GROUP",
            "PluginEntryPoint",
            "check_codec_roundtrip",
            "discover_plugin_entry_points",
        ):
            with self.subTest(name=name):
                self.assertIn(name, moonanchor.__all__)
                self.assertTrue(hasattr(moonanchor, name))
        self.assertEqual(PLUGIN_ENTRY_POINT_GROUP, "moonanchor.plugins")

    def test_plugin_entry_point_api_signatures_and_fields_are_stable(self):
        registry_params = list(
            inspect.signature(AdapterRegistry).parameters.values()
        )
        self.assertEqual([item.name for item in registry_params], ["api_version"])
        self.assertEqual(registry_params[0].default, API_VERSION)
        self.assertEqual(
            registry_params[0].kind, inspect.Parameter.POSITIONAL_OR_KEYWORD
        )

        for function in (
            AdapterRegistry.load_plugin_entry_points,
            discover_plugin_entry_points,
        ):
            with self.subTest(function=function.__qualname__):
                params = list(inspect.signature(function).parameters.values())
                expected = (
                    ["self", "group"]
                    if function is AdapterRegistry.load_plugin_entry_points
                    else ["group"]
                )
                self.assertEqual([item.name for item in params], expected)
                self.assertEqual(params[-1].default, PLUGIN_ENTRY_POINT_GROUP)
                self.assertEqual(
                    params[-1].kind, inspect.Parameter.POSITIONAL_OR_KEYWORD
                )

        self.assertEqual(
            [field.name for field in dataclasses.fields(PluginEntryPoint)],
            [
                "name",
                "group",
                "value",
                "distribution_name",
                "distribution_version",
            ],
        )
        self.assertTrue(dataclasses.is_dataclass(PluginEntryPoint))
        self.assertEqual(
            list(inspect.signature(PluginEntryPoint.to_dict).parameters),
            ["self"],
        )


if __name__ == "__main__":
    unittest.main()
