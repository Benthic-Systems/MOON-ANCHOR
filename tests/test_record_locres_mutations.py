from dataclasses import replace
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import (
    API_VERSION,
    AssetBundle,
    BuildError,
    MemoryAssetSource,
    ModOperation,
    OperationConflictHandler,
    OperationDiagnosticHandler,
    OperationHandler,
    build_mod,
    preflight_mod,
)
from moonanchor.adapters.record import (
    LocResAddStringHandler,
    LocResCodec,
    LocResEntry,
    LocResNamespace,
    LocResOperationError,
    LocResRemoveStringHandler,
    LocResReplaceStringHandler,
    LocResString,
    record_registry,
)
from tests.test_pipeline import write_mod
from tests.test_record_codecs import build_locres

TARGET = "Record/Content/Localization/Game/en/Game.locres"
ADD_OP = "locres.add_string"
REMOVE_OP = "locres.remove_string"
REPLACE_OP = "locres.replace_string"


def operation(params, *, op=ADD_OP, target=TARGET):
    return ModOperation(op, target, params)


def locres_source(raw=None):
    data = build_locres() if raw is None else raw
    return MemoryAssetSource({TARGET: AssetBundle({"Game.locres": data})}), data


class LocResAddStringHandlerTests(unittest.TestCase):
    def setUp(self):
        self.raw = build_locres()
        self.bundle = AssetBundle({"Game.locres": self.raw})
        self.codec = LocResCodec()
        self.locres = self.codec.decode(self.bundle)
        self.handler = LocResAddStringHandler()

    def apply_and_roundtrip(self, params, *, model=None, bundle=None):
        op = operation(params)
        self.handler.validate(op)
        updated = self.handler.apply(
            self.locres if model is None else model, op
        )
        rebuilt = self.codec.encode(
            updated, self.bundle if bundle is None else bundle
        )
        return updated, self.codec.decode(rebuilt)

    def test_add_to_existing_namespace_appends_string_and_roundtrips(self):
        updated, decoded = self.apply_and_roundtrip(
            {
                "key": "List",
                "value": "Added value",
                "source": "Test crc",
            }
        )
        original_strings = self.locres.strings
        for item in (updated, decoded):
            self.assertEqual(item.translation("", "List"), "Added value")
            self.assertEqual(item.translation("", "K1"), "Hello")
            self.assertEqual(item.translation("", "K2"), "World")
            self.assertEqual(item.translation("NS", "K3"), "\u30c6\u30b9\u30c8")
            self.assertEqual(len(item.strings), len(original_strings) + 1)
            self.assertEqual(item.strings[:-1], original_strings)
            self.assertEqual(
                item.strings[-1],
                LocResString("Added value", 1),
            )
            namespace = next(ns for ns in item.namespaces if ns.name == "")
            entry = next(
                entry
                for entry in namespace.entries
                if entry.key == "List"
            )
            self.assertEqual(entry.key_hash, 2316514818)
            self.assertEqual(entry.source_hash, 2908429949)
            self.assertEqual(entry.string_index, len(original_strings))
            self.assertEqual(namespace.name_hash, 0x11111111)
        self.assertEqual(len(self.locres.strings), len(original_strings))
        self.assertIsNone(self.locres.translation("", "List"))

    def test_add_new_namespace_uses_cityhash_and_explicit_source_hash(self):
        updated, decoded = self.apply_and_roundtrip(
            {
                "namespace": "HI",
                "key": "I",
                "value": "New namespace",
                "source_hash": 0x12345678,
            }
        )
        for item in (updated, decoded):
            self.assertEqual(
                item.translation("HI", "I"), "New namespace"
            )
            self.assertEqual(len(item.namespaces), len(self.locres.namespaces) + 1)
            namespace = item.namespaces[-1]
            self.assertEqual(namespace.name, "HI")
            self.assertEqual(namespace.name_hash, 4113122066)
            self.assertEqual(
                namespace.entries,
                (
                    LocResEntry(
                        key_hash=366061642,
                        key="I",
                        source_hash=0x12345678,
                        string_index=len(self.locres.strings),
                    ),
                ),
            )
        self.assertEqual(
            self.locres.namespaces[0].entries,
            updated.namespaces[0].entries,
        )
        self.assertEqual(
            updated.namespaces[:-1], self.locres.namespaces
        )

    def test_add_creates_default_namespace_when_absent(self):
        model = replace(
            self.locres, namespaces=self.locres.namespaces[1:]
        )
        updated, decoded = self.apply_and_roundtrip(
            {"key": "I", "value": "Created"}, model=model
        )
        for item in (updated, decoded):
            self.assertEqual(item.translation("", "I"), "Created")
            namespace = item.namespaces[-1]
            self.assertEqual(namespace.name, "")
            self.assertEqual(namespace.name_hash, 0)
            self.assertEqual(namespace.entries[0].key_hash, 366061642)
        self.assertEqual(
            updated.namespaces[:-1], self.locres.namespaces[1:]
        )

    def test_version_2_uses_crc32_hashes(self):
        raw = build_locres(version=2)
        bundle = AssetBundle({"Game.locres": raw})
        locres = self.codec.decode(bundle)
        updated, decoded = self.apply_and_roundtrip(
            {
                "namespace": "Locres",
                "key": "Test crc",
                "value": "v2",
                "source": "Test crc",
            },
            model=locres,
            bundle=bundle,
        )
        for item in (updated, decoded):
            namespace = next(
                ns for ns in item.namespaces if ns.name == "Locres"
            )
            self.assertEqual(namespace.name_hash, 1425315323)
            entry = namespace.entries[0]
            self.assertEqual(entry.key_hash, 2908429949)
            self.assertEqual(entry.source_hash, 2908429949)
            self.assertEqual(item.translation("Locres", "Test crc"), "v2")

    def test_long_and_non_ascii_locres_key_hashes(self):
        updated, decoded = self.apply_and_roundtrip(
            {
                "key": "Test" * 20,
                "value": "long key",
            }
        )
        for item in (updated, decoded):
            namespace = next(
                ns for ns in item.namespaces if ns.name == ""
            )
            entry = next(
                entry
                for entry in namespace.entries
                if entry.key == "Test" * 20
            )
            self.assertEqual(entry.key_hash, 3317857492)
            self.assertEqual(
                item.translation("", "Test" * 20), "long key"
            )
        updated2, decoded2 = self.apply_and_roundtrip(
            {
                "namespace": "\u65e5\u672c\u8a9e",
                "key": "\u30ad\u30fc",
                "value": "\u5024",
            }
        )
        for item in (updated2, decoded2):
            self.assertEqual(
                item.translation("\u65e5\u672c\u8a9e", "\u30ad\u30fc"),
                "\u5024",
            )
            namespace = next(
                ns
                for ns in item.namespaces
                if ns.name == "\u65e5\u672c\u8a9e"
            )
            self.assertEqual(namespace.entries[0].key, "\u30ad\u30fc")
            self.assertNotEqual(namespace.name_hash, 0)
            self.assertNotEqual(namespace.entries[0].key_hash, 0)

    def test_version_2_crc32_hash_vector(self):
        raw = build_locres(version=2)
        bundle = AssetBundle({"Game.locres": raw})
        locres = self.codec.decode(bundle)
        updated, decoded = self.apply_and_roundtrip(
            {
                "key": "God Dammit!",
                "value": "crc",
            },
            model=locres,
            bundle=bundle,
        )
        for item in (updated, decoded):
            namespace = next(
                ns for ns in item.namespaces if ns.name == ""
            )
            entry = next(
                entry
                for entry in namespace.entries
                if entry.key == "God Dammit!"
            )
            self.assertEqual(entry.key_hash, 0x3E93A807)
            self.assertEqual(item.translation("", "God Dammit!"), "crc")

    def test_rejects_duplicate_keys_and_ambiguous_namespaces(self):
        for params, needle in (
            (
                {"key": "K1", "value": "x"},
                "already has key 'K1'",
            ),
            (
                {"namespace": "NS", "key": "K3", "value": "x"},
                "already has key 'K3'",
            ),
        ):
            with self.subTest(params=params):
                op = operation(params)
                self.handler.validate(op)
                with self.assertRaises(LocResOperationError) as ctx:
                    self.handler.apply(self.locres, op)
                self.assertIn(needle, str(ctx.exception))

        duplicate_namespace = replace(
            self.locres,
            namespaces=self.locres.namespaces
            + (self.locres.namespaces[1],),
        )
        with self.assertRaises(LocResOperationError) as ctx:
            self.handler.apply(
                duplicate_namespace,
                operation({"namespace": "NS", "key": "K9", "value": "x"}),
            )
        self.assertIn("ambiguous insertion", str(ctx.exception))

    def test_apply_rejects_invalid_models(self):
        good = operation({"key": "NewKey", "value": "x"})
        invalid_models = [
            None,
            {},
            self.raw,
            replace(self.locres, version=1),
            replace(self.locres, strings=[]),
            replace(self.locres, strings=[], namespaces=[]),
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
                strings=(
                    replace(self.locres.strings[0], ref_count=True),
                )
                + self.locres.strings[1:],
            ),
            replace(
                self.locres,
                namespaces=(object(),) + self.locres.namespaces[1:],
            ),
            replace(
                self.locres,
                namespaces=(
                    replace(self.locres.namespaces[0], name=5),
                )
                + self.locres.namespaces[1:],
            ),
            replace(
                self.locres,
                namespaces=(
                    replace(
                        self.locres.namespaces[0], entries=(object(),)
                    ),
                )
                + self.locres.namespaces[1:],
            ),
            replace(
                self.locres,
                namespaces=(
                    replace(
                        self.locres.namespaces[0],
                        entries=(
                            replace(
                                self.locres.namespaces[0].entries[0],
                                key=5,
                            ),
                        ),
                    ),
                )
                + self.locres.namespaces[1:],
            ),
            replace(
                self.locres,
                namespaces=(
                    replace(
                        self.locres.namespaces[0],
                        entries=(
                            replace(
                                self.locres.namespaces[0].entries[0],
                                string_index=99,
                            ),
                        ),
                    ),
                )
                + self.locres.namespaces[1:],
            ),
        ]
        for model in invalid_models:
            with self.subTest(model=repr(model)[:80]):
                with self.assertRaises(LocResOperationError):
                    self.handler.apply(model, good)

    def test_validate_rejects_bad_schema_and_params(self):
        invalid = [
            object(),
            operation({"key": "K4", "value": "x"}, op="other.operation"),
            operation({"key": "K4"}),
            operation({"value": "x"}),
            operation({"key": "K4", "value": "x", "extra": 1}),
            operation({"key": "K4", "value": "x", "namespace": 5}),
            operation({"key": "K4", "value": "x", "namespace": "bad\x00"}),
            operation({"key": "", "value": "x"}),
            operation({"key": 5, "value": "x"}),
            operation({"key": "bad\x00key", "value": "x"}),
            operation({"key": "K4", "value": 5}),
            operation({"key": "K4", "value": "bad\x00"}),
            operation(
                {"key": "K4", "value": "x", "source": 5}
            ),
            operation(
                {"key": "K4", "value": "x", "source": "bad\x00"}
            ),
            operation(
                {"key": "K4", "value": "x", "source": "\ud800"}
            ),
            operation(
                {"key": "\ud800", "value": "x"}
            ),
            operation(
                {"namespace": "\ud800", "key": "K4", "value": "x"}
            ),
            operation(
                {"key": "K4", "value": "\ud800"}
            ),
            operation(
                {"key": "K4", "value": "x", "source": "s", "source_hash": 1}
            ),
            operation(
                {"key": "K4", "value": "x", "source_hash": True}
            ),
            operation(
                {"key": "K4", "value": "x", "source_hash": "1"}
            ),
            operation(
                {"key": "K4", "value": "x", "source_hash": -1}
            ),
            operation(
                {"key": "K4", "value": "x", "source_hash": 2**32}
            ),
        ]
        for item in invalid:
            with self.subTest(operation=getattr(item, "params", item)):
                with self.assertRaises(LocResOperationError):
                    self.handler.validate(item)

        for params in (
            {"key": "K4", "value": ""},
            {"key": "K4", "value": "x", "namespace": ""},
            {"key": "K4", "value": "x", "source": ""},
            {"key": "K4", "value": "x", "source_hash": 0},
            {"key": "K4", "value": "x", "source_hash": 0xFFFFFFFF},
        ):
            with self.subTest(valid=params):
                self.handler.validate(operation(params))


class LocResRemoveStringHandlerTests(unittest.TestCase):
    def setUp(self):
        self.raw = build_locres()
        self.bundle = AssetBundle({"Game.locres": self.raw})
        self.codec = LocResCodec()
        self.locres = self.codec.decode(self.bundle)
        self.handler = LocResRemoveStringHandler()

    def apply_and_roundtrip(self, params, *, model=None, bundle=None):
        op = operation(params, op=REMOVE_OP)
        self.handler.validate(op)
        updated = self.handler.apply(
            self.locres if model is None else model, op
        )
        rebuilt = self.codec.encode(
            updated, self.bundle if bundle is None else bundle
        )
        return updated, self.codec.decode(rebuilt)

    def test_removes_entry_and_preserves_unrelated_entries(self):
        updated, decoded = self.apply_and_roundtrip({"key": "K1"})
        for item in (updated, decoded):
            self.assertIsNone(item.translation("", "K1"))
            self.assertEqual(item.translation("", "K2"), "World")
            self.assertEqual(item.translation("NS", "K3"), "\u30c6\u30b9\u30c8")
            self.assertEqual(item.strings, self.locres.strings)
            default_namespace = next(
                ns for ns in item.namespaces if ns.name == ""
            )
            self.assertEqual(
                [entry.key for entry in default_namespace.entries], ["K2"]
            )
            self.assertEqual(len(item.namespaces), 2)
        self.assertEqual(self.locres.translation("", "K1"), "Hello")
        self.assertEqual(len(self.locres.namespaces[0].entries), 2)

    def test_ref_count_is_decremented_only_when_consistent(self):
        consistent = replace(
            self.locres,
            strings=(
                replace(self.locres.strings[0], ref_count=1),
            )
            + self.locres.strings[1:],
        )
        updated, decoded = self.apply_and_roundtrip(
            {"key": "K1"}, model=consistent
        )
        self.assertEqual(decoded.strings[0].ref_count, 0)
        self.assertEqual(decoded.strings[0].text, "Hello")
        self.assertEqual(decoded.strings[1:], self.locres.strings[1:])
        self.assertEqual(updated.strings[0].ref_count, 0)

        inconsistent = replace(
            self.locres,
            strings=(
                replace(self.locres.strings[0], ref_count=5),
            )
            + self.locres.strings[1:],
        )
        updated2, decoded2 = self.apply_and_roundtrip(
            {"key": "K1"}, model=inconsistent
        )
        self.assertEqual(decoded2.strings[0].ref_count, 5)
        self.assertEqual(decoded2.strings[0].text, "Hello")

    def test_shared_string_index_keeps_other_entry_and_string(self):
        namespace = self.locres.namespaces[0]
        shared_namespace = replace(
            namespace,
            entries=(
                namespace.entries[0],
                replace(namespace.entries[1], string_index=0),
            ),
        )
        shared = replace(
            self.locres,
            strings=(
                replace(self.locres.strings[0], ref_count=2),
            )
            + self.locres.strings[1:],
            namespaces=(shared_namespace,)
            + self.locres.namespaces[1:],
        )
        updated, decoded = self.apply_and_roundtrip(
            {"key": "K1"}, model=shared
        )
        for item in (updated, decoded):
            self.assertIsNone(item.translation("", "K1"))
            self.assertEqual(item.translation("", "K2"), "Hello")
            self.assertEqual(item.strings[0].text, "Hello")
            self.assertEqual(item.strings[0].ref_count, 1)
            self.assertEqual(len(item.strings), len(shared.strings))

    def test_removing_last_entry_keeps_empty_namespace(self):
        updated, decoded = self.apply_and_roundtrip(
            {"namespace": "NS", "key": "K3"}
        )
        for item in (updated, decoded):
            self.assertIsNone(item.translation("NS", "K3"))
            self.assertEqual(item.translation("", "K1"), "Hello")
            namespace = next(
                ns for ns in item.namespaces if ns.name == "NS"
            )
            self.assertEqual(namespace.entries, ())
        self.assertEqual(
            next(ns for ns in updated.namespaces if ns.name == "NS").name_encoding,
            self.locres.namespaces[1].name_encoding,
        )

    def test_removes_from_version_2_file(self):
        raw = build_locres(version=2)
        bundle = AssetBundle({"Game.locres": raw})
        locres = self.codec.decode(bundle)
        updated, decoded = self.apply_and_roundtrip(
            {"key": "K2"}, model=locres, bundle=bundle
        )
        self.assertIsNone(decoded.translation("", "K2"))
        self.assertEqual(decoded.translation("", "K1"), "Hello")
        self.assertEqual(updated.version, 2)

    def test_rejects_missing_or_ambiguous_entries(self):
        invalid = [
            ({"namespace": "Missing", "key": "K1"}, "no namespace"),
            ({"key": "Missing"}, "no key named 'Missing'"),
            ({"namespace": "NS", "key": "K1"}, "no key named 'K1'"),
        ]
        for params, needle in invalid:
            with self.subTest(params=params):
                op = operation(params, op=REMOVE_OP)
                self.handler.validate(op)
                with self.assertRaises(LocResOperationError) as ctx:
                    self.handler.apply(self.locres, op)
                self.assertIn(needle, str(ctx.exception))

        namespace = self.locres.namespaces[0]
        duplicate = replace(
            namespace,
            entries=namespace.entries + (namespace.entries[0],),
        )
        ambiguous = replace(
            self.locres,
            namespaces=(duplicate,) + self.locres.namespaces[1:],
        )
        with self.assertRaises(LocResOperationError) as ctx:
            self.handler.apply(
                ambiguous, operation({"key": "K1"}, op=REMOVE_OP)
            )
        self.assertIn("ambiguous removal", str(ctx.exception))

        broken_namespace = replace(
            namespace,
            entries=(
                replace(namespace.entries[0], string_index=99),
            ),
        )
        broken = replace(
            self.locres,
            namespaces=(broken_namespace,) + self.locres.namespaces[1:],
        )
        with self.assertRaises(LocResOperationError) as ctx:
            self.handler.apply(
                broken, operation({"key": "K1"}, op=REMOVE_OP)
            )
        self.assertIn("out-of-range", str(ctx.exception))

    def test_rejects_malformed_non_target_indices(self):
        bad_namespace = replace(
            self.locres.namespaces[1],
            entries=(
                replace(
                    self.locres.namespaces[1].entries[0],
                    string_index=99,
                ),
            ),
        )
        model = replace(
            self.locres,
            namespaces=(self.locres.namespaces[0], bad_namespace),
        )
        with self.assertRaises(LocResOperationError) as ctx:
            self.handler.apply(
                model, operation({"key": "K1"}, op=REMOVE_OP)
            )
        self.assertIn("out-of-range", str(ctx.exception))
        with self.assertRaises(LocResOperationError):
            LocResReplaceStringHandler().apply(
                model,
                operation(
                    {"key": "K1", "value": "x"}, op=REPLACE_OP
                ),
            )

    def test_apply_rejects_invalid_models(self):
        good = operation({"key": "K1"}, op=REMOVE_OP)
        for model in (
            None,
            {},
            self.raw,
            replace(self.locres, version=1),
            replace(self.locres, strings=[]),
            replace(self.locres, strings=[], namespaces=[]),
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
                strings=(
                    replace(self.locres.strings[0], ref_count=True),
                )
                + self.locres.strings[1:],
            ),
            replace(
                self.locres,
                namespaces=(object(),) + self.locres.namespaces[1:],
            ),
            replace(
                self.locres,
                namespaces=(
                    replace(self.locres.namespaces[0], name=5),
                )
                + self.locres.namespaces[1:],
            ),
            replace(
                self.locres,
                namespaces=(
                    replace(
                        self.locres.namespaces[0], entries=(object(),)
                    ),
                )
                + self.locres.namespaces[1:],
            ),
            replace(
                self.locres,
                namespaces=(
                    replace(
                        self.locres.namespaces[0],
                        entries=(
                            replace(
                                self.locres.namespaces[0].entries[0],
                                key=5,
                            ),
                        ),
                    ),
                )
                + self.locres.namespaces[1:],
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
                )
                + self.locres.namespaces[1:],
            ),
        ):
            with self.subTest(model=repr(model)[:80]):
                with self.assertRaises(LocResOperationError):
                    self.handler.apply(model, good)

    def test_validate_rejects_bad_schema_and_params(self):
        invalid = [
            object(),
            operation({"key": "K1"}, op="other.operation", ),
            operation({}, op=REMOVE_OP),
            operation({"key": "K1", "extra": 1}, op=REMOVE_OP),
            operation(
                {"key": "K1", "value": "x"}, op=REMOVE_OP
            ),
            operation(
                {"key": "K1", "namespace": 5}, op=REMOVE_OP
            ),
            operation(
                {"key": "K1", "namespace": "bad\x00"}, op=REMOVE_OP
            ),
            operation({"key": ""}, op=REMOVE_OP),
            operation({"key": 5}, op=REMOVE_OP),
            operation({"key": "bad\x00key"}, op=REMOVE_OP),
            operation({"key": "\ud800"}, op=REMOVE_OP),
            operation(
                {"key": "K1", "namespace": "\ud800"}, op=REMOVE_OP
            ),
        ]
        for item in invalid:
            with self.subTest(operation=getattr(item, "params", item)):
                with self.assertRaises(LocResOperationError):
                    self.handler.validate(item)


class LocResMutationBuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.source, self.raw = locres_source()
        self.registry = record_registry()
        self.codec = LocResCodec()

    def manifest(self, operations, mod_id="locres-mutation-mod"):
        return write_mod(self.base / mod_id, operations, mod_id=mod_id)

    def test_registry_exposes_handlers_and_protocols(self):
        for handler_cls, op_name in (
            (LocResAddStringHandler, ADD_OP),
            (LocResRemoveStringHandler, REMOVE_OP),
        ):
            with self.subTest(op=op_name):
                handler = handler_cls()
                self.assertIsInstance(handler, OperationHandler)
                self.assertIsInstance(handler, OperationConflictHandler)
                self.assertIsInstance(handler, OperationDiagnosticHandler)
                self.assertEqual(handler.api_version, API_VERSION)
                self.assertEqual(handler.codec_id, "record.locres")
                registered = self.registry.operation(op_name)
                self.assertIsInstance(registered, handler_cls)
                self.assertIn(op_name, self.registry.operation_ids)

    def test_conflict_keys_are_shared_with_replace(self):
        add = LocResAddStringHandler()
        remove = LocResRemoveStringHandler()
        replace_handler = LocResReplaceStringHandler()
        add_op = ModOperation(
            ADD_OP,
            TARGET,
            {"key": "K4", "value": "x"},
        )
        remove_op = ModOperation(
            REMOVE_OP,
            TARGET,
            {"key": "K4"},
        )
        replace_op = ModOperation(
            REPLACE_OP,
            TARGET,
            {"key": "K4", "value": "y"},
        )
        namespaced_add = ModOperation(
            ADD_OP,
            TARGET,
            {"namespace": "NS", "key": "K4", "value": "x"},
        )
        self.assertEqual(add.conflict_key(add_op), "namespace '' key 'K4'")
        self.assertEqual(add.conflict_key(add_op), remove.conflict_key(remove_op))
        self.assertEqual(
            add.conflict_key(add_op),
            replace_handler.conflict_key(replace_op),
        )
        self.assertNotEqual(
            add.conflict_key(add_op),
            add.conflict_key(namespaced_add),
        )
        self.assertEqual(
            add.describe_change(
                add_op,
                self.codec.decode(AssetBundle({"Game.locres": self.raw})),
                add.apply(
                    self.codec.decode(
                        AssetBundle({"Game.locres": self.raw})
                    ),
                    add_op,
                ),
            ),
            "namespace '' key 'K4': None -> 'x'",
        )
        remove_op_existing = ModOperation(
            REMOVE_OP, TARGET, {"key": "K1"}
        )
        before = self.codec.decode(AssetBundle({"Game.locres": self.raw}))
        self.assertEqual(
            remove.describe_change(
                remove_op_existing,
                before,
                remove.apply(before, remove_op_existing),
            ),
            "namespace '' key 'K1': 'Hello' -> None",
        )

    def test_build_and_preflight_add_and_replace_different_keys(self):
        manifest = self.manifest(
            [
                {
                    "op": ADD_OP,
                    "target": TARGET,
                    "params": {
                        "key": "NewKey",
                        "value": "Added",
                    },
                },
                {
                    "op": REPLACE_OP,
                    "target": TARGET,
                    "params": {
                        "key": "K1",
                        "value": "Changed",
                    },
                },
            ]
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertEqual(len(result.outputs), 1)
        self.assertTrue(result.outputs[0].changed)
        rebuilt = AssetBundle(
            {Path(item.path).name: item.data for item in result.outputs[0].files}
        )
        decoded = self.codec.decode(rebuilt)
        self.assertEqual(decoded.translation("", "NewKey"), "Added")
        self.assertEqual(decoded.translation("", "K1"), "Changed")
        self.assertEqual(decoded.translation("", "K2"), "World")
        self.assertEqual(
            [(item.index, item.op, item.changed) for item in result.diagnostics],
            [(1, ADD_OP, True), (2, REPLACE_OP, True)],
        )
        self.assertEqual(
            result.diagnostics[0].description,
            "namespace '' key 'NewKey': None -> 'Added'",
        )
        self.assertEqual(
            result.diagnostics[1].description,
            "namespace '' key 'K1': 'Hello' -> 'Changed'",
        )
        report = result.report()
        self.assertIn(
            "1. locres.add_string -> " + TARGET + " [changed]", report
        )
        self.assertIn(
            "namespace '' key 'NewKey': None -> 'Added'", report
        )
        self.assertIn(
            "namespace '' key 'K1': 'Hello' -> 'Changed'", report
        )
        preflight = preflight_mod(manifest, self.source, self.registry)
        self.assertEqual(len(preflight.targets), 1)
        self.assertTrue(preflight.targets[0].changed)
        self.assertEqual(
            [(item.index, item.changed) for item in preflight.diagnostics],
            [(1, True), (2, True)],
        )
        self.assertIn("namespace '' key 'NewKey': None -> 'Added'", preflight.report())
        self.assertEqual(
            self.source.read_asset(TARGET).files["Game.locres"], self.raw
        )

    def test_build_and_preflight_remove_string(self):
        manifest = self.manifest(
            [
                {
                    "op": REMOVE_OP,
                    "target": TARGET,
                    "params": {"namespace": "NS", "key": "K3"},
                }
            ],
            mod_id="locres-remove-mod",
        )
        result = build_mod(manifest, self.source, self.registry)
        self.assertEqual(len(result.outputs), 1)
        self.assertTrue(result.outputs[0].changed)
        rebuilt = AssetBundle(
            {Path(item.path).name: item.data for item in result.outputs[0].files}
        )
        decoded = self.codec.decode(rebuilt)
        self.assertIsNone(decoded.translation("NS", "K3"))
        self.assertEqual(decoded.translation("", "K1"), "Hello")
        self.assertEqual(
            result.diagnostics[0].description,
            "namespace 'NS' key 'K3': '\u30c6\u30b9\u30c8' -> None",
        )
        self.assertIn(
            "namespace 'NS' key 'K3':", result.report()
        )
        self.assertIn("-> None\n", result.report())
        preflight = preflight_mod(manifest, self.source, self.registry)
        self.assertEqual(
            preflight.diagnostics[0].description,
            "namespace 'NS' key 'K3': '\u30c6\u30b9\u30c8' -> None",
        )

    def test_surrogate_manifest_fails_as_build_error(self):
        manifest = self.manifest(
            [
                {
                    "op": ADD_OP,
                    "target": TARGET,
                    "params": {
                        "key": "NewKey",
                        "value": "x",
                        "source": "\ud800",
                    },
                }
            ],
            mod_id="locres-surrogate-mod",
        )
        with self.assertRaises(BuildError):
            preflight_mod(manifest, self.source, self.registry)
        with self.assertRaises(BuildError):
            build_mod(manifest, self.source, self.registry)

    def test_conflicts_between_add_replace_and_remove_are_rejected(self):
        conflict_pairs = [
            (
                {
                    "op": ADD_OP,
                    "target": TARGET,
                    "params": {"key": "K1", "value": "x"},
                },
                {
                    "op": REPLACE_OP,
                    "target": TARGET,
                    "params": {"key": "K1", "value": "y"},
                },
            ),
            (
                {
                    "op": REPLACE_OP,
                    "target": TARGET,
                    "params": {"key": "K1", "value": "y"},
                },
                {
                    "op": REMOVE_OP,
                    "target": TARGET,
                    "params": {"key": "K1"},
                },
            ),
            (
                {
                    "op": ADD_OP,
                    "target": TARGET,
                    "params": {"key": "NewKey", "value": "x"},
                },
                {
                    "op": REMOVE_OP,
                    "target": TARGET,
                    "params": {"key": "NewKey"},
                },
            ),
        ]
        for index, (first, second) in enumerate(conflict_pairs):
            with self.subTest(pair=index):
                manifest = self.manifest(
                    [first, second], mod_id=f"locres-conflict-{index}"
                )
                with self.assertRaises(BuildError) as ctx:
                    build_mod(manifest, self.source, self.registry)
                message = str(ctx.exception)
                self.assertIn("conflicting operations 1 and 2", message)
                self.assertIn("namespace '' key", message)


if __name__ == "__main__":
    unittest.main()
