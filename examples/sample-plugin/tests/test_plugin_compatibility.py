"""Copyable compatibility tests for a third-party MOON ANCHOR plugin.

This template imports only the documented public API. Copy the pattern into
your plugin repository, replace the sample plugin import and synthetic
target/bundle with your own adapters, and run it against each MOON ANCHOR
release in your CI.
"""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

EXAMPLE_DIR = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
for _entry in (str(EXAMPLE_DIR), str(REPOSITORY_ROOT)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import sample_plugin as plugin
from moonanchor import (
    API_VERSION,
    AdapterRegistry,
    Codec,
    GameProfile,
    OperationConflictHandler,
    OperationDiagnosticHandler,
    OperationHandler,
    build_mod,
    check_codec_roundtrip,
    preflight_mod,
)


class SamplePluginCompatibilityTests(unittest.TestCase):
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
