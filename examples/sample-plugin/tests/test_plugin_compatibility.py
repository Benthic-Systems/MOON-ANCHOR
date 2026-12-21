"""Copyable compatibility tests for a third-party MOON ANCHOR plugin.

This template imports only the documented public API. Copy the pattern into
your plugin repository, replace the sample plugin import,
`DISTRIBUTION_NAME`, and the synthetic target/bundle with your own adapters,
and run it against each MOON ANCHOR release in your CI.
"""
from __future__ import annotations

import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

EXAMPLE_DIR = Path(__file__).resolve().parents[1]
# Running from a MOON ANCHOR checkout: add the repository root so the local
# package is imported. Copied templates find no checkout and use the installed
# moonanchor dependency instead.
for _parent in EXAMPLE_DIR.parents:
    if (_parent / "moonanchor" / "__init__.py").is_file():
        if str(_parent) not in sys.path:
            sys.path.insert(0, str(_parent))
        break
if str(EXAMPLE_DIR) not in sys.path:
    sys.path.insert(0, str(EXAMPLE_DIR))

import moonanchor
import sample_plugin as plugin
from moonanchor import (
    API_VERSION,
    AdapterRegistry,
    Codec,
    ContractError,
    GameProfile,
    OperationConflictHandler,
    OperationDiagnosticHandler,
    OperationHandler,
    PLUGIN_ENTRY_POINT_GROUP,
    build_mod,
    check_codec_roundtrip,
    preflight_mod,
)

# Update only after reviewing MOON ANCHOR's migration notes and adapting the
# plugin to a new adapter API version.
SUPPORTED_API_VERSION = 1
# Replace with the distribution name from your pyproject.toml [project] name.
DISTRIBUTION_NAME = "moonanchor-sample-plugin"


class SamplePluginCompatibilityTests(unittest.TestCase):
    def test_framework_adapter_api_version_is_supported(self):
        self.assertEqual(
            API_VERSION,
            SUPPORTED_API_VERSION,
            "MOON ANCHOR changed its adapter API version; review "
            "docs/compatibility.md before updating SUPPORTED_API_VERSION",
        )

    def test_register_entry_point_contract(self):
        registry = AdapterRegistry()
        plugin.register(registry)
        self.assertEqual(registry.profile_ids, ("sample.profile",))
        self.assertEqual(registry.codec_ids, (plugin.SAMPLE_CODEC_ID,))
        self.assertEqual(registry.operation_ids, (plugin.SAMPLE_OPERATION,))

    def test_adapters_satisfy_public_runtime_protocols(self):
        profile = plugin.SampleProfile()
        codec = plugin.SampleCodec()
        handler = plugin.SampleSetTitleHandler()
        for adapter in (profile, codec, handler):
            with self.subTest(adapter=type(adapter).__name__):
                self.assertEqual(adapter.api_version, API_VERSION)
        self.assertIsInstance(profile, GameProfile)
        self.assertIsInstance(codec, Codec)
        self.assertIsInstance(handler, OperationHandler)
        self.assertIsInstance(handler, OperationConflictHandler)
        self.assertIsInstance(handler, OperationDiagnosticHandler)
        # Optional capabilities are detected through the public
        # runtime-checkable protocols, for example:
        #   self.assertIsInstance(handler, OperationPayloadHandler)
        # Import only the protocols your plugin targets and raise the
        # moonanchor lower bound in pyproject.toml when you use a newer one.

    def test_registry_rejects_unsupported_api_version(self):
        codec = plugin.SampleCodec()
        codec.api_version = API_VERSION + 1
        with self.assertRaises(ContractError):
            AdapterRegistry().register_codec(codec)

    def test_installed_entry_point_registers_the_same_adapters(self):
        try:
            distribution = importlib.metadata.distribution(DISTRIBUTION_NAME)
        except importlib.metadata.PackageNotFoundError:
            self.skipTest(f"{DISTRIBUTION_NAME} is not installed")
        entries = tuple(
            entry
            for entry in distribution.entry_points
            if entry.group == PLUGIN_ENTRY_POINT_GROUP
        )
        expected = tuple(
            entry
            for entry in entries
            if entry.value.partition(":")[0].strip() == plugin.__name__
        )
        self.assertTrue(
            expected,
            f"{DISTRIBUTION_NAME} declares no {PLUGIN_ENTRY_POINT_GROUP} "
            f"entry point for {plugin.__name__!r}: "
            f"{[entry.value for entry in entries]!r}",
        )
        self.assertEqual(len(expected), 1)
        # Load in a clean interpreter without the source directory on
        # sys.path, so a wheel that omits the plugin module cannot pass by
        # importing the checkout instead.
        framework_root = Path(moonanchor.__file__).resolve().parent.parent
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            (str(framework_root), str(distribution.locate_file("")))
        )
        with tempfile.TemporaryDirectory() as working_directory:
            # Plugin output during import/registration must not corrupt the
            # result, so the subprocess writes JSON to a file instead of stdout.
            result_path = Path(working_directory) / "result.json"
            script = (
                "import importlib.metadata, json\n"
                "from moonanchor import AdapterRegistry\n"
                f"distribution = importlib.metadata.distribution({DISTRIBUTION_NAME!r})\n"
                f"entry = next(entry for entry in distribution.entry_points "
                f"if entry.group == {PLUGIN_ENTRY_POINT_GROUP!r} "
                f"and entry.value == {expected[0].value!r})\n"
                "loaded = entry.load()\n"
                "registry = AdapterRegistry()\n"
                "loaded(registry)\n"
                f"with open({str(result_path)!r}, 'w', encoding='utf-8') as stream:\n"
                "    json.dump([list(registry.profile_ids), "
                "list(registry.codec_ids), list(registry.operation_ids)], stream)\n"
            )
            completed = subprocess.run(
                [sys.executable, "-B", "-c", script],
                cwd=working_directory,
                env=env,
                capture_output=True,
                timeout=60,
            )
            # Capture bytes: plugin output may use any encoding, and it is
            # diagnostic only. Decode leniently so it can never mask the result.
            self.assertEqual(
                completed.returncode,
                0,
                completed.stderr.decode("utf-8", errors="replace"),
            )
            installed_ids = tuple(
                tuple(item)
                for item in json.loads(
                    result_path.read_text(encoding="utf-8")
                )
            )
        direct = AdapterRegistry()
        plugin.register(direct)
        self.assertEqual(
            installed_ids,
            (
                tuple(direct.profile_ids),
                tuple(direct.codec_ids),
                tuple(direct.operation_ids),
            ),
        )

    def test_codec_lossless_roundtrip_conformance(self):
        codec = plugin.SampleCodec()
        bundle = plugin.sample_bundle()
        value = check_codec_roundtrip(codec, bundle)
        self.assertEqual(value["meta"]["title"], "Original title")
        rebuilt = codec.encode(value, bundle)
        self.assertEqual(rebuilt.files, bundle.files)

    def test_synthetic_manifest_preflights_and_builds(self):
        source = plugin.SampleProfile().asset_source()
        registry = AdapterRegistry()
        plugin.register(registry)
        with tempfile.TemporaryDirectory() as temporary:
            manifest = plugin.write_sample_manifest(
                Path(temporary), title="Compatibility title"
            )
            preflight = preflight_mod(manifest, source, registry)
            result = build_mod(manifest, source, registry)
        self.assertIn("MOON ANCHOR preflight report", preflight.report())
        self.assertIn(
            "sample.set_title -> Sample/Example.sample [changed]",
            preflight.report(),
        )
        self.assertIn(
            "title 'Original title' -> 'Compatibility title'",
            result.report(),
        )
        decoded = plugin.SampleCodec().decode(
            source.read_asset(plugin.TARGET)
        )
        self.assertEqual(decoded["meta"]["title"], "Original title")


if __name__ == "__main__":
    unittest.main()
