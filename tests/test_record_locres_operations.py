from dataclasses import replace
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import (
    AssetBundle,
    BuildError,
    MemoryAssetSource,
    ModOperation,
    build_mod,
)
from moonanchor.adapters.record import (
    LocResCodec,
    LocResOperationError,
    LocResReplaceStringHandler,
    record_registry,
)
from tests.test_record_codecs import build_locres
from tests.test_pipeline import write_mod

TARGET = "Record/Content/Localization/Game/en/Game.locres"


def operation(params, *, op="locres.replace_string", target=TARGET):
    return ModOperation(op, target, params)


def locres_source():
    raw = build_locres()
    return MemoryAssetSource({TARGET: AssetBundle({"Game.locres": raw})}), raw


class LocResReplaceStringHandlerTests(unittest.TestCase):
    def setUp(self):
        self.raw = build_locres()
        self.bundle = AssetBundle({"Game.locres": self.raw})
        self.codec = LocResCodec()
        self.locres = self.codec.decode(self.bundle)
        self.handler = LocResReplaceStringHandler()

    def apply_and_roundtrip(self, params):
        op = operation(params)
        self.handler.validate(op)
        updated = self.handler.apply(self.locres, op)
        rebuilt = self.codec.encode(updated, self.bundle)
        return updated, self.codec.decode(rebuilt)

    def test_replaces_global_and_named_namespace_strings(self):
        cases = [
            ({"key": "K1", "value": "Changed"}, "", "K1", "Changed"),
            ({"namespace": "", "key": "K2", "value": "\u65b0\u3057\u3044"}, "", "K2", "\u65b0\u3057\u3044"),
            ({"namespace": "NS", "key": "K3", "value": "Replaced"}, "NS", "K3", "Replaced"),
            ({"key": "K2", "value": ""}, "", "K2", ""),
        ]
        originals = {
            ("", "K1"): "Hello",
            ("", "K2"): "World",
            ("NS", "K3"): "\u30c6\u30b9\u30c8",
        }
        for params, namespace, key, expected in cases:
            with self.subTest(params=params):
                updated, decoded = self.apply_and_roundtrip(params)
                self.assertEqual(decoded.translation(namespace, key), expected)
                # The original decoded model stays intact.
                self.assertEqual(
                    self.locres.translation(namespace, key),
                    originals[(namespace, key)],
                )
                # Untouched entries keep their original text.
                for other_ns, other_key in (("", "K1"), ("", "K2"), ("NS", "K3")):
                    if (other_ns, other_key) == (namespace, key):
                        continue
                    self.assertEqual(
                        decoded.translation(other_ns, other_key),
                        originals[(other_ns, other_key)],
                    )
                self.assertEqual(len(updated.strings), len(self.locres.strings))
                self.assertEqual(len(updated.namespaces), len(self.locres.namespaces))

    def test_shared_string_index_is_cloned_for_only_the_edited_entry(self):
        namespace = self.locres.namespaces[0]
        shared_namespace = replace(
            namespace,
            entries=(
                namespace.entries[0],
                replace(namespace.entries[1], string_index=0),
            ),
        )
        shared_strings = (
            replace(self.locres.strings[0], ref_count=2),
        ) + self.locres.strings[1:]
        shared = replace(
            self.locres,
            strings=shared_strings,
            namespaces=(shared_namespace,) + self.locres.namespaces[1:],
        )
        updated = self.handler.apply(
            shared, operation({"key": "K1", "value": "Only K1"})
        )
        decoded = self.codec.decode(self.codec.encode(updated, self.bundle))
        self.assertEqual(decoded.translation("", "K1"), "Only K1")
        self.assertEqual(decoded.translation("", "K2"), "Hello")
        self.assertEqual(decoded.translation("NS", "K3"), "\u30c6\u30b9\u30c8")
        self.assertEqual(len(decoded.strings), len(self.locres.strings) + 1)
        self.assertEqual(decoded.strings[0].text, "Hello")
        self.assertEqual(decoded.strings[0].ref_count, 1)
        self.assertEqual(decoded.strings[-1].text, "Only K1")
        self.assertEqual(decoded.strings[-1].ref_count, 1)
        # The original decoded model remains untouched.
        self.assertEqual(shared.translation("", "K1"), "Hello")

    def test_shared_index_with_inconsistent_ref_count_preserves_metadata(self):
        namespace = self.locres.namespaces[0]
        shared_namespace = replace(
            namespace,
            entries=(
                namespace.entries[0],
                replace(namespace.entries[1], string_index=0),
            ),
        )
        shared_strings = (
            replace(self.locres.strings[0], ref_count=5),
        ) + self.locres.strings[1:]
        shared = replace(
            self.locres,
            strings=shared_strings,
            namespaces=(shared_namespace,) + self.locres.namespaces[1:],
        )
        updated = self.handler.apply(
            shared, operation({"key": "K1", "value": "Only K1"})
        )
        decoded = self.codec.decode(self.codec.encode(updated, self.bundle))
        self.assertEqual(decoded.translation("", "K1"), "Only K1")
        self.assertEqual(decoded.translation("", "K2"), "Hello")
        self.assertEqual(len(decoded.strings), len(self.locres.strings) + 1)
        self.assertEqual(decoded.strings[0].text, "Hello")
        self.assertEqual(decoded.strings[0].ref_count, 5)
        self.assertEqual(decoded.strings[-1].text, "Only K1")
        self.assertEqual(decoded.strings[-1].ref_count, 1)

    def test_shared_index_can_edit_entry_in_another_namespace(self):
        namespace = self.locres.namespaces[0]
        other_namespace = self.locres.namespaces[1]
        shared_other = replace(
            other_namespace,
            entries=(
                replace(other_namespace.entries[0], string_index=0),
            ),
        )
        shared_strings = (
            replace(self.locres.strings[0], ref_count=2),
        ) + self.locres.strings[1:]
        shared = replace(
            self.locres,
            strings=shared_strings,
            namespaces=(namespace, shared_other),
        )
        updated = self.handler.apply(
            shared, operation({"namespace": "NS", "key": "K3", "value": "NS updated"})
        )
        decoded = self.codec.decode(self.codec.encode(updated, self.bundle))
        self.assertEqual(decoded.translation("NS", "K3"), "NS updated")
        self.assertEqual(decoded.translation("", "K1"), "Hello")
        self.assertEqual(decoded.translation("", "K2"), "World")
        self.assertEqual(len(decoded.strings), len(self.locres.strings) + 1)
        self.assertEqual(decoded.strings[0].ref_count, 1)
        self.assertEqual(decoded.strings[-1].text, "NS updated")

    def test_noop_replacement_returns_the_original_model(self):
        before = self.codec.encode(self.locres, self.bundle)
        updated = self.handler.apply(
            self.locres, operation({"key": "K1", "value": "Hello"})
        )
        self.assertIs(updated, self.locres)
        self.assertEqual(self.codec.encode(updated, self.bundle), before)

    def test_sequential_edits_preserve_earlier_changes(self):
        registry = record_registry()
        first = operation({"key": "K1", "value": "First"})
        second = operation({"namespace": "NS", "key": "K3", "value": "Second"})
        value = registry.apply_operation(self.locres, first)
        value = registry.apply_operation(value, second)
        decoded = self.codec.decode(self.codec.encode(value, self.bundle))
        self.assertEqual(decoded.translation("", "K1"), "First")
        self.assertEqual(decoded.translation("NS", "K3"), "Second")
        self.assertEqual(decoded.translation("", "K2"), "World")

    def test_validate_rejects_bad_schema_and_params(self):
        invalid = [
            object(),
            operation({"key": "K1", "value": "x"}, op="other.operation"),
            operation({"key": "K1"}),
            operation({"value": "x"}),
            operation({"key": "K1", "value": "x", "extra": 1}),
            operation({"key": "K1", "value": "x", "namespace": 5}),
            operation({"key": "K1", "value": "x", "namespace": "bad\x00ns"}),
            operation({"key": "", "value": "x"}),
            operation({"key": 5, "value": "x"}),
            operation({"key": "bad\x00key", "value": "x"}),
            operation({"key": "K1", "value": 5}),
            operation({"key": "K1", "value": "bad\x00text"}),
        ]
        for item in invalid:
            with self.subTest(operation=getattr(item, "params", item)):
                with self.assertRaises(LocResOperationError):
                    self.handler.validate(item)

    def test_apply_rejects_missing_or_ambiguous_entries(self):
        invalid = [
            {"namespace": "Missing", "key": "K1", "value": "x"},
            {"key": "Missing", "value": "x"},
            {"namespace": "NS", "key": "K1", "value": "x"},
        ]
        for params in invalid:
            with self.subTest(params=params):
                with self.assertRaises(LocResOperationError):
                    self.handler.apply(self.locres, operation(params))

        namespace = self.locres.namespaces[0]
        duplicate = replace(
            namespace, entries=namespace.entries + (namespace.entries[0],)
        )
        ambiguous = replace(
            self.locres, namespaces=(duplicate,) + self.locres.namespaces[1:]
        )
        with self.assertRaises(LocResOperationError) as ctx:
            self.handler.apply(
                ambiguous, operation({"key": "K1", "value": "x"})
            )
        self.assertIn("ambiguous", str(ctx.exception))

        broken_namespace = replace(
            self.locres.namespaces[0],
            entries=(
                replace(self.locres.namespaces[0].entries[0], string_index=99),
            ),
        )
        broken = replace(
            self.locres, namespaces=(broken_namespace,) + self.locres.namespaces[1:]
        )
        with self.assertRaises(LocResOperationError) as ctx:
            self.handler.apply(broken, operation({"key": "K1", "value": "x"}))
        self.assertIn("out-of-range", str(ctx.exception))

    def test_apply_rejects_invalid_model_or_value(self):
        good = operation({"key": "K1", "value": "x"})
        for value in (None, {}, self.raw):
            with self.subTest(value=type(value).__name__):
                with self.assertRaises(LocResOperationError):
                    self.handler.apply(value, good)
        for broken in (
            replace(self.locres, strings=[]),
            replace(self.locres, namespaces=[]),
            replace(
                self.locres,
                strings=(object(),) + self.locres.strings[1:],
            ),
            replace(
                self.locres,
                strings=(replace(self.locres.strings[0], text=5),)
                + self.locres.strings[1:],
            ),
            replace(
                self.locres,
                strings=(replace(self.locres.strings[0], ref_count=True),)
                + self.locres.strings[1:],
            ),
            replace(self.locres, namespaces=(object(),) + self.locres.namespaces[1:]),
            replace(
                self.locres,
                namespaces=(
                    replace(self.locres.namespaces[0], name=5),
                ) + self.locres.namespaces[1:],
            ),
            replace(
                self.locres,
                namespaces=(
                    replace(self.locres.namespaces[0], entries=(object(),)),
                ) + self.locres.namespaces[1:],
            ),
            replace(
                self.locres,
                namespaces=(
                    replace(
                        self.locres.namespaces[0],
                        entries=(
                            replace(self.locres.namespaces[0].entries[0], key=5),
                        ),
                    ),
                ) + self.locres.namespaces[1:],
            ),
            replace(
                self.locres,
                namespaces=(
                    replace(
                        self.locres.namespaces[0],
                        entries=(
                            replace(
                                self.locres.namespaces[0].entries[0],
                                string_index=True,
                            ),
                        ),
                    ),
                ) + self.locres.namespaces[1:],
            ),
        ):
            with self.subTest(broken=repr(broken)[:80]):
                with self.assertRaises(LocResOperationError):
                    self.handler.apply(broken, good)

    def test_conflict_key_identifies_namespace_and_key(self):
        self.assertEqual(
            self.handler.conflict_key(operation({"key": "K1", "value": "x"})),
            "namespace '' key 'K1'",
        )
        self.assertNotEqual(
            self.handler.conflict_key(operation({"namespace": "NS", "key": "K1", "value": "x"})),
            self.handler.conflict_key(operation({"key": "K1", "value": "y"})),
        )

    def test_registry_includes_handler_and_codec(self):
        registry = record_registry()
        self.assertIn("locres.replace_string", registry.operation_ids)
        self.assertIn("record.locres", registry.codec_ids)
        self.assertEqual(
            registry.operation("locres.replace_string").codec_id, "record.locres"
        )


class LocResBuildPipelineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.source, self.raw = locres_source()
        self.codec = LocResCodec()

    def manifest(self, operations, mod_id="locres-mod"):
        return write_mod(self.base / mod_id, operations, mod_id=mod_id)

    def op_doc(self, params):
        return {
            "op": "locres.replace_string",
            "target": TARGET,
            "params": params,
        }

    def test_build_applies_locres_operation_and_reencodes(self):
        manifest = self.manifest(
            [self.op_doc({"namespace": "NS", "key": "K3", "value": "Updated"})]
        )
        result = build_mod(manifest, self.source, record_registry())
        self.assertEqual(len(result.outputs), 1)
        output = result.outputs[0]
        self.assertTrue(output.changed)
        rebuilt = AssetBundle({Path(item.path).name: item.data for item in output.files})
        decoded = self.codec.decode(rebuilt)
        self.assertEqual(decoded.translation("NS", "K3"), "Updated")
        self.assertEqual(decoded.translation("", "K1"), "Hello")
        # Source bundle stays pristine.
        self.assertEqual(self.source.read_asset(TARGET).files["Game.locres"], self.raw)

    def _shared_fixture_source(self):
        raw = build_locres()
        value = self.codec.decode(AssetBundle({"Game.locres": raw}))
        namespace = value.namespaces[0]
        shared_namespace = replace(
            namespace,
            entries=(
                namespace.entries[0],
                replace(namespace.entries[1], string_index=0),
            ),
        )
        shared_strings = (
            replace(value.strings[0], ref_count=2),
        ) + value.strings[1:]
        shared = replace(
            value,
            strings=shared_strings,
            namespaces=(shared_namespace,) + value.namespaces[1:],
        )
        shipped = self.codec.encode(shared, AssetBundle({"Game.locres": raw}))
        return MemoryAssetSource({TARGET: shipped})

    def test_build_clones_shared_string_indices_for_distinct_keys(self):
        manifest = self.manifest(
            [
                self.op_doc({"key": "K1", "value": "First"}),
                self.op_doc({"key": "K2", "value": "Second"}),
            ],
            mod_id="shared-mod",
        )
        result = build_mod(manifest, self._shared_fixture_source(), record_registry())
        output = result.outputs[0]
        self.assertTrue(output.changed)
        rebuilt = AssetBundle({Path(item.path).name: item.data for item in output.files})
        decoded = self.codec.decode(rebuilt)
        self.assertEqual(decoded.translation("", "K1"), "First")
        self.assertEqual(decoded.translation("", "K2"), "Second")
        self.assertEqual(decoded.translation("NS", "K3"), "\u30c6\u30b9\u30c8")
        self.assertEqual(len(decoded.strings), 4)
        self.assertEqual(decoded.strings[0].ref_count, 1)

    def test_build_marks_noop_replacement_unchanged(self):
        manifest = self.manifest([self.op_doc({"key": "K1", "value": "Hello"})])
        result = build_mod(manifest, self.source, record_registry())
        self.assertFalse(result.outputs[0].changed)

    def test_build_rejects_conflicting_locres_replacements(self):
        manifest = self.manifest(
            [
                self.op_doc({"key": "K1", "value": "First"}),
                self.op_doc(
                    {"namespace": "", "key": "K1", "value": "Second"}
                ),
            ],
            mod_id="conflict-mod",
        )
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, self.source, record_registry())
        message = str(ctx.exception)
        self.assertIn("conflicting operations 1 and 2", message)
        self.assertIn("namespace '' key 'K1'", message)
        self.assertIn(TARGET, message)


if __name__ == "__main__":
    unittest.main()
