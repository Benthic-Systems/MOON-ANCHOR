"""Deterministic robustness/fuzz tests and public API stability checks."""
import json
from pathlib import Path
import random
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    from tests.test_record_bundle import FakeRepak, write_manifest, write_stage
    from tests.test_record_codecs import build_locres, build_mcpk
    from tests.test_record_datatable import build_fixture
except ImportError:  # unittest discover -s tests imports test modules directly
    from test_record_bundle import FakeRepak, write_manifest, write_stage
    from test_record_codecs import build_locres, build_mcpk
    from test_record_datatable import build_fixture

import moonanchor
from moonanchor import API_VERSION
from moonanchor import adapters
from moonanchor.adapters import record as record_adapter
from moonanchor.adapters.record import (
    BundleError,
    DataTableCodec,
    DataTableError,
    LocResCodec,
    LocResError,
    McpkCodec,
    McpkError,
    ModBundle,
    build_mod_bundle,
    load_mod_bundle,
)
from moonanchor.contracts import AssetBundle


def _mutate_bytes(rng, data):
    value = bytearray(data)
    action = rng.randrange(5)
    if action == 0 and value:
        for _ in range(rng.randrange(1, 5)):
            index = rng.randrange(len(value))
            value[index] ^= 1 << rng.randrange(8)
    elif action == 1 and len(value) > 1:
        value = value[: rng.randrange(len(value))]
    elif action == 2 and value:
        index = rng.randrange(len(value))
        count = rng.randrange(1, 8)
        del value[index : index + count]
    elif action == 3:
        index = rng.randrange(len(value) + 1)
        value[index:index] = bytes(
            rng.randrange(256) for _ in range(rng.randrange(1, 8))
        )
    elif action == 4 and len(value) >= 4:
        index = rng.randrange(len(value) - 3)
        value[index : index + 4] = rng.randrange(2**32).to_bytes(
            4, "little"
        )
    return bytes(value)


class CodecRobustnessTests(unittest.TestCase):
    def assert_decode_only_raises_domain_error(self, decode, cases, error):
        rng = random.Random(20261219)
        for source in cases:
            for _ in range(160):
                mutated = _mutate_bytes(rng, source)
                try:
                    decode(mutated)
                except error:
                    pass
                except Exception as exc:  # noqa: BLE001 - fuzz harness assertion
                    self.fail(
                        f"unexpected {type(exc).__name__}: {exc}"
                    )

    def test_datatable_mutations_fail_as_datatable_errors(self):
        fixture = build_fixture()
        uasset = fixture["uasset"]
        uexp = fixture["uexp"]
        codec = DataTableCodec()

        def decode(payload):
            codec.decode(
                AssetBundle(
                    {"DT_Test.uasset": payload, "DT_Test.uexp": uexp}
                )
            )

        self.assert_decode_only_raises_domain_error(
            decode, (uasset,), DataTableError
        )

        def decode_uexp(payload):
            codec.decode(
                AssetBundle(
                    {"DT_Test.uasset": uasset, "DT_Test.uexp": payload}
                )
            )

        self.assert_decode_only_raises_domain_error(
            decode_uexp, (uexp,), DataTableError
        )

    def test_locres_and_mcpk_mutations_fail_as_domain_errors(self):
        def decode_locres(payload):
            LocResCodec().decode(AssetBundle({"Game.locres": payload}))

        self.assert_decode_only_raises_domain_error(
            decode_locres,
            (
                build_locres(),
                build_locres(version=2),
                build_locres(zero_length=True),
            ),
            LocResError,
        )

        def decode_mcpk(payload):
            McpkCodec().decode(AssetBundle({"Script.uep": payload}))

        self.assert_decode_only_raises_domain_error(
            decode_mcpk,
            (build_mcpk(), build_mcpk(reordered=True)),
            McpkError,
        )

    def test_random_codec_inputs_never_leak_unexpected_exceptions(self):
        rng = random.Random(424242)
        codecs = (
            (
                DataTableCodec(),
                DataTableError,
                lambda data: AssetBundle(
                    {"Test.uasset": data, "Test.uexp": data[::-1]}
                ),
            ),
            (
                LocResCodec(),
                LocResError,
                lambda data: AssetBundle({"Game.locres": data}),
            ),
            (
                McpkCodec(),
                McpkError,
                lambda data: AssetBundle({"Script.uep": data}),
            ),
        )
        for _ in range(120):
            data = bytes(rng.randrange(256) for _ in range(rng.randrange(160)))
            for codec, error, bundle in codecs:
                with self.subTest(codec=type(codec).__name__):
                    try:
                        codec.decode(bundle(data))
                    except error:
                        pass
                    except Exception as exc:  # noqa: BLE001
                        self.fail(
                            f"unexpected {type(exc).__name__}: {exc}"
                        )


class BundleRobustnessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        stage, staged, staged_path, staged_sha = write_stage(self.base)
        manifest = write_manifest(self.base)
        repak = FakeRepak(staged_path, staged_sha)
        self.bundle = self.base / "source.moonmod"
        build_mod_bundle(staged, manifest, self.bundle, repak)
        self.data = self.bundle.read_bytes()

    def test_mutated_bundle_archives_fail_cleanly(self):
        rng = random.Random(1337)
        target = self.base / "mutated.moonmod"
        for index in range(220):
            mutated = _mutate_bytes(rng, self.data)
            target.write_bytes(mutated)
            try:
                loaded = load_mod_bundle(target)
            except BundleError:
                pass
            except Exception as exc:  # noqa: BLE001
                self.fail(
                    f"case {index}: unexpected {type(exc).__name__}: {exc}"
                )
            else:
                self.assertIsInstance(loaded, ModBundle)

    def test_random_bytes_are_rejected_as_bundle_errors(self):
        rng = random.Random(99)
        target = self.base / "random.moonmod"
        for _ in range(120):
            target.write_bytes(
                bytes(rng.randrange(256) for _ in range(rng.randrange(256)))
            )
            with self.assertRaises(BundleError):
                load_mod_bundle(target)

    def test_manifest_container_fuzz_is_bounded(self):
        rng = random.Random(7)
        target = self.base / "manifest-fuzz.json"
        for _ in range(120):
            value = {
                "format_version": rng.choice(
                    ("1.0.0", "1.1.0", "2.0.0", "bad")
                ),
                "id": rng.choice(("fuzz", "../bad", "", "fuzz-mod")),
                "content": rng.choice(
                    (["content/notes.json"], [], "bad", [1, 2])
                ),
            }
            target.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaises((ValueError, OSError)):
                # The fuzz manifest has no matching content file yet; the
                # validator must reject it without executing or leaking.
                moonanchor.validate(target)


class PublicApiStabilityTests(unittest.TestCase):
    def test_top_level_exports_resolve_and_api_version_is_stable(self):
        self.assertEqual(API_VERSION, 1)
        for name in moonanchor.__all__:
            with self.subTest(name=name):
                self.assertTrue(hasattr(moonanchor, name))
        self.assertIsNotNone(adapters)

    def test_record_adapter_star_exports_resolve(self):
        namespace = {}
        exec("from moonanchor.adapters.record import *", namespace)
        for name in record_adapter.__all__:
            with self.subTest(name=name):
                self.assertIn(name, namespace)

    def test_loaded_wheel_style_docs_match_runtime_version(self):
        self.assertRegex(moonanchor.__version__, r"^[0-9]+\.[0-9]+\.[0-9]+$")
        from moonanchor.adapters.record import record_registry

        registry = record_registry()
        self.assertEqual(registry.api_version, API_VERSION)


if __name__ == "__main__":
    unittest.main()
