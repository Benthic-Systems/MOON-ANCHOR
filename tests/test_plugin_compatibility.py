import importlib.util
from pathlib import Path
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
    build_mod,
    check_codec_roundtrip,
    preflight_mod,
)
from moonanchor import registry as registry_module
from tests.test_pipeline import write_mod

EXAMPLE = ROOT / "examples" / "sample-plugin" / "sample_plugin.py"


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


class FakeEntryPoint:
    def __init__(self, name, target):
        self.name = name
        self._target = target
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


if __name__ == "__main__":
    unittest.main()
