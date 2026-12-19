import ctypes
import json
from pathlib import Path
import sys
from types import MappingProxyType
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import (
    API_VERSION,
    AdapterRegistry,
    AssetBundle,
    AssetInfo,
    ConformanceError,
    ContractError,
    MemoryAssetSource,
    ModOperation,
    check_codec_roundtrip,
)
from moonanchor.contracts import validate_asset_path


class ToyPairCodec:
    """Synthetic two-file codec used to test the adapter contracts."""

    codec_id = "toy.pair"
    api_version = API_VERSION

    def decode(self, bundle):
        header = json.loads(bundle.read("toy.meta").decode("utf-8"))
        return {"meta": header, "body": bundle.read("toy.body").decode("utf-8")}

    def encode(self, value, original):
        return AssetBundle({
            "toy.meta": json.dumps(value["meta"], separators=(",", ":")).encode("utf-8"),
            "toy.body": value["body"].encode("utf-8"),
        })


class BrokenCodec(ToyPairCodec):
    codec_id = "toy.broken"

    def encode(self, value, original):
        return original.with_file("toy.body", value["body"].encode("utf-8") + b"!")


class NormalizingCodec(ToyPairCodec):
    codec_id = "toy.normalizing"

    def encode(self, value, original):
        return original.with_file(
            "toy.meta",
            json.dumps(value["meta"], indent=2).encode("utf-8"),
        )


class MutatingCodec(ToyPairCodec):
    """Mutates the decoded value in place while encoding it."""

    codec_id = "toy.mutating"

    def encode(self, value, original):
        value["meta"]["mutated"] = True
        value["body"] += "!"
        return AssetBundle({
            "toy.meta": json.dumps(value["meta"], separators=(",", ":")).encode("utf-8"),
            "toy.body": value["body"].encode("utf-8"),
        })


class CachingMutatingCodec(MutatingCodec):
    """Caches and returns one decoded object, then mutates it during encoding."""

    codec_id = "toy.caching_mutating"

    def __init__(self):
        self._cached = None

    def decode(self, bundle):
        if self._cached is None:
            self._cached = super().decode(bundle)
        return self._cached


class ProxyMemoryCodec:
    """Valid codec decoding to MappingProxyType and memoryview values."""

    codec_id = "toy.proxy_memory"
    api_version = API_VERSION

    def decode(self, bundle):
        return {
            "meta": MappingProxyType(json.loads(bundle.read("toy.meta").decode("utf-8"))),
            "body": memoryview(bundle.read("toy.body")),
        }

    def encode(self, value, original):
        return AssetBundle({
            "toy.meta": json.dumps(dict(value["meta"]), indent=2).encode("utf-8"),
            "toy.body": bytes(value["body"]),
        })


class StructuredMemoryCodec:
    """Codec decoding to a writable, shaped, non-byte memoryview."""

    codec_id = "toy.structured_memory"
    api_version = API_VERSION

    def decode(self, bundle):
        return {"body": memoryview(bytearray(16)).cast("i", shape=(2, 2))}

    def encode(self, value, original):
        return original


class CtypesMemoryCodec:
    """Codec decoding to a standard ctypes memoryview with a '<l' format."""

    codec_id = "toy.ctypes_memory"
    api_version = API_VERSION

    def decode(self, bundle):
        values = (ctypes.c_int * 4)(1, 2, 3, 4)
        return {"body": memoryview(values)}

    def encode(self, value, original):
        return original


class StridedMemoryCodec:
    """Codec decoding to a non-contiguous memoryview slice."""

    codec_id = "toy.strided_memory"
    api_version = API_VERSION

    def decode(self, bundle):
        return {"body": memoryview(bytearray(range(8)))[::2]}

    def encode(self, value, original):
        return original


class UncopyableValue:
    def __init__(self, text):
        self.text = text

    def __deepcopy__(self, memo):
        raise TypeError("deepcopy intentionally unsupported")

    def __eq__(self, other):
        return isinstance(other, UncopyableValue) and self.text == other.text


class SnapshotCodec:
    """Codec providing its own snapshot for otherwise uncopyable values."""

    codec_id = "toy.snapshot"
    api_version = API_VERSION

    def __init__(self):
        self.snapshot_calls = 0

    def decode(self, bundle):
        return {"value": UncopyableValue(bundle.read("toy.body").decode("utf-8"))}

    def snapshot(self, value):
        self.snapshot_calls += 1
        return {"value": UncopyableValue(value["value"].text)}

    def encode(self, value, original):
        return original.with_file("toy.body", value["value"].text.encode("utf-8"))


class SetTagOperation:
    op = "toy.set_tag"
    api_version = API_VERSION

    def validate(self, operation):
        if not isinstance(operation.params.get("tag"), str):
            raise ContractError("toy.set_tag requires a string tag")

    def apply(self, value, operation):
        updated = dict(value)
        updated["meta"] = dict(value["meta"], tag=operation.params["tag"])
        return updated


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.fixture = AssetBundle({
            "toy.meta": b'{"kind":"pair","version":1}',
            "toy.body": b"synthetic payload",
        })

    def test_asset_bundle_is_validated_immutable_and_ordered(self):
        self.assertEqual(self.fixture.paths, ("toy.body", "toy.meta"))
        with self.assertRaises(TypeError):
            self.fixture.files["toy.body"] = b"changed"
        updated = self.fixture.with_file("toy.body", b"new")
        self.assertEqual(self.fixture.read("toy.body"), b"synthetic payload")
        self.assertEqual(updated.read("toy.body"), b"new")
        self.assertEqual(self.fixture.digest, AssetBundle({
            "toy.meta": b'{"kind":"pair","version":1}',
            "toy.body": b"synthetic payload",
        }).digest)

    def test_asset_paths_and_bundles_reject_unsafe_values(self):
        for path in ("", "/abs", "../up", "a/../b", "a\\b", "C:/x", "con.txt", "a//b", "a/", "a:b"):
            with self.subTest(path=path):
                with self.assertRaises(ContractError):
                    validate_asset_path(path)
        with self.assertRaises(ContractError):
            AssetBundle({})
        with self.assertRaises(ContractError):
            AssetBundle({"safe.txt": "not bytes"})
        with self.assertRaises(ContractError):
            self.fixture.read("missing.txt")

    def test_asset_info_validation(self):
        info = AssetInfo(path="a/b.uasset", size=10, stored_size=5, compression="zlib", encrypted=True)
        self.assertEqual(info.path, "a/b.uasset")
        for kwargs in (
            {"path": "bad path/../../x"},
            {"path": "ok", "size": -1},
            {"path": "ok", "size": True},
            {"path": "ok", "stored_size": -1},
            {"path": "ok", "encrypted": 1},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ContractError):
                    AssetInfo(**kwargs)

    def test_operation_validation_and_serialization(self):
        operation = ModOperation("toy.set_tag", "Data/Example", {"tag": "demo"})
        self.assertEqual(operation.to_dict(), {
            "op": "toy.set_tag",
            "target": "Data/Example",
            "params": {"tag": "demo"},
        })
        for op, target, params in (
            ("Bad Op", "Data/Example", {}),
            ("toy.set_tag", "../Example", {}),
            ("toy.set_tag", "Data/Example", []),
            ("toy.set_tag", "Data/Example", {"bad": object()}),
            ("toy.set_tag", "Data/Example", {"bad": float("nan")}),
        ):
            with self.subTest(op=op, target=target, params=params):
                with self.assertRaises(ContractError):
                    ModOperation(op, target, params)

    def test_operation_params_are_deeply_immutable_and_serialize_as_json(self):
        operation = ModOperation("toy.set_tag", "Data/Example", {
            "tag": "demo",
            "nested": {"enabled": True, "labels": ["a", "b"]},
            "matrix": [{"count": 1}, ["x"]],
        })
        with self.assertRaises(TypeError):
            operation.params["tag"] = "changed"
        with self.assertRaises(TypeError):
            operation.params["nested"]["enabled"] = False
        with self.assertRaises(TypeError):
            operation.params["nested"]["labels"] = []
        with self.assertRaises(TypeError):
            operation.params["nested"]["labels"][0] = "changed"
        with self.assertRaises(TypeError):
            operation.params["matrix"][1] = "changed"
        self.assertFalse(hasattr(operation.params["matrix"], "append"))
        with self.assertRaises(TypeError):
            operation.params["matrix"][0]["count"] = 2
        serialized = operation.to_dict()
        self.assertEqual(serialized, {
            "op": "toy.set_tag",
            "target": "Data/Example",
            "params": {
                "tag": "demo",
                "nested": {"enabled": True, "labels": ["a", "b"]},
                "matrix": [{"count": 1}, ["x"]],
            },
        })
        self.assertIsInstance(serialized["params"]["nested"]["labels"], list)
        self.assertEqual(
            json.loads(json.dumps(serialized)),
            serialized,
        )
        serialized["params"]["nested"]["labels"].append("c")
        self.assertEqual(operation.params["nested"]["labels"], ("a", "b"))

    def test_operation_rejects_non_string_keys_at_every_nesting_level(self):
        for params in (
            {1: "top"},
            {"nested": {1: "one"}},
            {"items": [{2: "two"}]},
            {"deep": {"more": [{"inner": {None: "none"}}]}},
            {"deep": {"more": [{False: "bool"}]}},
            {"nested": {("tuple",): "tuple"}},
        ):
            with self.subTest(params=params):
                with self.assertRaises(ContractError):
                    ModOperation("toy.set_tag", "Data/Example", params)
        nested = ModOperation("toy.set_tag", "Data/Example", {"nested": {"value": [1, 2]}})
        self.assertEqual(nested.to_dict()["params"], {"nested": {"value": [1, 2]}})

    def test_registry_registers_and_resolves_versioned_adapters(self):
        registry = AdapterRegistry()
        codec = ToyPairCodec()
        handler = SetTagOperation()
        fixture = self.fixture
        profile = type("ToyProfile", (), {
            "profile_id": "toy.profile",
            "api_version": API_VERSION,
            "asset_source": lambda profile_self: MemoryAssetSource({"Data/Example": fixture}),
        })()
        registry.register_profile(profile)
        registry.register_codec(codec)
        registry.register_operation(handler)
        self.assertEqual(registry.profile_ids, ("toy.profile",))
        self.assertEqual(registry.codec_ids, ("toy.pair",))
        self.assertEqual(registry.operation_ids, ("toy.set_tag",))
        self.assertIs(registry.codec("toy.pair"), codec)
        self.assertIs(registry.operation("toy.set_tag"), handler)
        self.assertIs(registry.profile("toy.profile"), profile)
        operation = ModOperation("toy.set_tag", "Data/Example", {"tag": "demo"})
        value = registry.apply_operation(codec.decode(self.fixture), operation)
        self.assertEqual(value["meta"]["tag"], "demo")
        with self.assertRaises(ContractError):
            registry.apply_operation(codec.decode(self.fixture), ModOperation("toy.set_tag", "Data/Example", {}))
        with self.assertRaises(ContractError):
            registry.register_codec(codec)
        with self.assertRaises(ContractError):
            registry.codec("missing")
        with self.assertRaises(ContractError):
            registry.operation("Bad Op")

    def test_registry_rejects_wrong_api_version_and_bad_plugins(self):
        registry = AdapterRegistry()
        old = ToyPairCodec()
        old.api_version = API_VERSION + 1
        with self.assertRaises(ContractError):
            registry.register_codec(old)
        missing_method = type("MissingMethod", (), {"codec_id": "toy.missing", "api_version": API_VERSION})()
        with self.assertRaises(ContractError):
            registry.register_codec(missing_method)
        bad_id = type("BadId", (), {"codec_id": "Bad Id", "api_version": API_VERSION, "decode": lambda s, b: b, "encode": lambda s, v, o: o})()
        with self.assertRaises(ContractError):
            registry.register_codec(bad_id)
        with self.assertRaises(ContractError):
            AdapterRegistry(0)

    def test_codec_roundtrip_conformance(self):
        codec = ToyPairCodec()
        value = check_codec_roundtrip(codec, self.fixture)
        self.assertEqual(value["meta"]["kind"], "pair")
        with self.assertRaises(ConformanceError):
            check_codec_roundtrip(BrokenCodec(), self.fixture)

        value = check_codec_roundtrip(
            NormalizingCodec(),
            self.fixture,
            semantic_compare=lambda left, right: left == right,
        )
        self.assertEqual(value["meta"]["kind"], "pair")
        with self.assertRaises(ConformanceError):
            check_codec_roundtrip(
                NormalizingCodec(),
                self.fixture,
                semantic_compare=lambda left, right: False,
            )

    def test_semantic_roundtrip_uses_independent_baseline(self):
        seen = []

        def compare(left, right):
            seen.append((left, right))
            return left == right

        with self.assertRaises(ConformanceError):
            check_codec_roundtrip(MutatingCodec(), self.fixture, semantic_compare=compare)
        self.assertEqual(len(seen), 1)
        baseline, rebuilt_value = seen[0]
        self.assertEqual(baseline["meta"], {"kind": "pair", "version": 1})
        self.assertEqual(baseline["body"], "synthetic payload")
        self.assertNotEqual(baseline, rebuilt_value)

    def test_semantic_roundtrip_baseline_survives_caching_mutating_codec(self):
        codec = CachingMutatingCodec()
        seen = []

        def compare(left, right):
            seen.append((left, right))
            return left == right

        with self.assertRaises(ConformanceError):
            check_codec_roundtrip(codec, self.fixture, semantic_compare=compare)
        self.assertEqual(len(seen), 1)
        baseline, rebuilt_value = seen[0]
        self.assertEqual(baseline["meta"], {"kind": "pair", "version": 1})
        self.assertEqual(baseline["body"], "synthetic payload")
        self.assertNotEqual(baseline, rebuilt_value)
        # The codec really did cache and mutate a single decoded object.
        self.assertIs(codec.decode(self.fixture), codec.decode(self.fixture))
        self.assertTrue(codec.decode(self.fixture)["meta"]["mutated"])

    def test_default_snapshot_supports_mappingproxy_and_memoryview(self):
        value = check_codec_roundtrip(
            ProxyMemoryCodec(),
            self.fixture,
            semantic_compare=lambda left, right: left == right,
        )
        self.assertIsInstance(value["meta"], MappingProxyType)
        self.assertIsInstance(value["body"], memoryview)
        self.assertEqual(bytes(value["body"]), b"synthetic payload")
        self.assertEqual(value["body"].format, "B")
        self.assertEqual(value["body"].shape, (len(b"synthetic payload"),))
        self.assertTrue(value["body"].readonly)

    def test_memoryview_snapshot_preserves_format_shape_and_writability(self):
        value = check_codec_roundtrip(
            StructuredMemoryCodec(),
            self.fixture,
            semantic_compare=lambda left, right: left == right,
        )
        body = value["body"]
        self.assertEqual(body.format, "i")
        self.assertEqual(body.shape, (2, 2))
        self.assertEqual(body.strides, (8, 4))
        self.assertFalse(body.readonly)

    def test_memoryview_snapshot_raises_when_properties_cannot_be_preserved(self):
        for codec in (CtypesMemoryCodec(), StridedMemoryCodec()):
            with self.subTest(codec=codec.codec_id):
                with self.assertRaises(ConformanceError) as ctx:
                    check_codec_roundtrip(
                        codec,
                        self.fixture,
                        semantic_compare=lambda left, right: left == right,
                    )
                self.assertIn("memoryview", str(ctx.exception))

    def test_codec_snapshot_hook_used_for_semantic_comparison(self):
        codec = SnapshotCodec()
        value = check_codec_roundtrip(
            codec,
            self.fixture,
            semantic_compare=lambda left, right: left == right,
        )
        self.assertEqual(codec.snapshot_calls, 1)
        self.assertEqual(value["value"].text, "synthetic payload")

    def test_memory_asset_source_lists_and_reads_synthetic_assets(self):
        source = MemoryAssetSource({"Data/Example": self.fixture})
        infos = list(source.list_assets())
        self.assertEqual(len(infos), 1)
        self.assertEqual(infos[0].path, "Data/Example")
        self.assertEqual(infos[0].size, len(self.fixture.read("toy.meta")) + len(self.fixture.read("toy.body")))
        self.assertIs(source.read_asset("Data/Example"), self.fixture)
        with self.assertRaises(ContractError):
            source.read_asset("Data/Missing")
        with self.assertRaises(ContractError):
            MemoryAssetSource({})


class PlatformPathLinkTests(unittest.TestCase):
    def test_macos_root_system_links_only(self):
        from moonanchor import contracts

        with mock.patch.object(contracts.sys, "platform", "darwin"):
            for value in ("/var", "/tmp", "/etc"):
                with self.subTest(value=value):
                    self.assertTrue(
                        contracts.is_platform_root_system_link(Path(value))
                    )
            for value in ("/private/var", "/var/folders", "/var/tmp"):
                with self.subTest(value=value):
                    self.assertFalse(
                        contracts.is_platform_root_system_link(Path(value))
                    )
        with mock.patch.object(contracts.sys, "platform", "linux"):
            self.assertFalse(
                contracts.is_platform_root_system_link(Path("/var"))
            )


if __name__ == "__main__":
    unittest.main()