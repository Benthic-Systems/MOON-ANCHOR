from pathlib import Path
import struct
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import AssetBundle, check_codec_roundtrip
from moonanchor.adapters.record import (
    LocResCodec,
    LocResEntry,
    LocResError,
    LocResFile,
    LocResNamespace,
    LocResString,
    McpkArchive,
    McpkCodec,
    McpkDirectory,
    McpkError,
    McpkFile,
)

LOCRES_MAGIC = bytes.fromhex("0e147475674a03fc4a15909dc3377f1b")


def fstring(value):
    if isinstance(value, tuple):
        text, form = value
    else:
        text, form = value, None
    if form == "empty":
        assert text == ""
        return struct.pack("<i", 0)
    if form == "wide":
        data = text.encode("utf-16-le") + b"\x00\x00"
        return struct.pack("<i", -(len(data) // 2)) + data
    if form == "narrow":
        data = text.encode("latin-1") + b"\x00"
        return struct.pack("<i", len(data)) + data
    if all(ord(char) < 0x80 for char in text):
        data = text.encode("ascii") + b"\x00"
        return struct.pack("<i", len(data)) + data
    data = text.encode("utf-16-le") + b"\x00\x00"
    return struct.pack("<i", -(len(data) // 2)) + data


def build_locres(
    *, version=3, total_entries=None, string_index=None, trailing=b"", zero_length=False
):
    if zero_length:
        strings = [
            (("", "empty"), 1),
            (("ASCII wide", "wide"), 1),
            (("caf\u00e9", "narrow"), 1),
        ]
        namespaces = [
            (
                0x11111111,
                ("", "empty"),
                [
                    (0x22222222, ("K1", "narrow"), 0x33333333, 0 if string_index is None else string_index),
                    (0x44444444, ("", "empty"), 0x55555555, 1),
                ],
            ),
            (
                0x66666666,
                ("NS", "wide"),
                [(0x77777777, ("K3", "narrow"), 0x88888888, 2)],
            ),
        ]
    else:
        strings = [("Hello", 2), ("World", 1), ("\u30c6\u30b9\u30c8", 1)]
        namespaces = [
            (
                0x11111111,
                "",
                [
                    (0x22222222, "K1", 0x33333333, 0 if string_index is None else string_index),
                    (0x44444444, "K2", 0x55555555, 1),
                ],
            ),
            (
                0x66666666,
                "NS",
                [(0x77777777, "K3", 0x88888888, 2)],
            ),
        ]
    if total_entries is None:
        total_entries = sum(len(entries) for _, _, entries in namespaces)
    body = bytearray()
    body.extend(struct.pack("<q", 0))
    body.extend(struct.pack("<I", total_entries))
    body.extend(struct.pack("<I", len(namespaces)))
    for name_hash, name, entries in namespaces:
        body.extend(struct.pack("<I", name_hash))
        body.extend(fstring(name))
        body.extend(struct.pack("<I", len(entries)))
        for key_hash, key, source_hash, index in entries:
            body.extend(struct.pack("<I", key_hash))
            body.extend(fstring(key))
            body.extend(struct.pack("<I", source_hash))
            body.extend(struct.pack("<i", index))
    string_table_offset = 16 + 1 + len(body)
    body[0:8] = struct.pack("<q", string_table_offset)
    body.extend(struct.pack("<i", len(strings)))
    for text, ref_count in strings:
        body.extend(fstring(text))
        body.extend(struct.pack("<i", ref_count))
    body.extend(trailing)
    return LOCRES_MAGIC + bytes([version]) + bytes(body)


def build_mcpk(*, reordered=False):
    # Record order intentionally differs from data offset order.
    data_region = b"BBBB" + b"AAA" + b"CCCCC"
    file_records = [
        (0x101, 4, 3, 30),   # A
        (0x102, 0, 4, 40),   # B
        (0x201, 7, 5, 50),   # C
    ]
    directories = [
        (0x00000001, 0, 2),
        (0x00000002, 2 * 16, 1),
    ]
    if reordered:
        directories = [
            (0x00000001, 2 * 16, 1),
            (0x00000002, 0, 2),
        ]
    header_size = 24
    directory_offset = header_size
    file_offset = directory_offset + len(directories) * 12
    file_table_size = len(file_records) * 16
    data_start = file_offset + file_table_size
    header = struct.pack(
        "<4sIIIII", b"MCPK", 0x6F8CF000, 0x427A2103,
        directory_offset, file_offset, data_start,
    )
    directory_table = b"".join(struct.pack("<III", *item) for item in directories)
    file_table = b"".join(struct.pack("<IIII", *item) for item in file_records)
    return header + directory_table + file_table + data_region


class LocResCodecTests(unittest.TestCase):
    def setUp(self):
        self.raw = build_locres()
        self.bundle = AssetBundle({"Game.locres": self.raw})

    def test_decode_fields_and_roundtrip_bytes(self):
        codec = LocResCodec()
        value = check_codec_roundtrip(codec, self.bundle)
        self.assertIsInstance(value, LocResFile)
        self.assertEqual(value.version, 3)
        self.assertEqual(value.translation("", "K1"), "Hello")
        self.assertEqual(value.translation("NS", "K3"), "\u30c6\u30b9\u30c8")
        self.assertIsNone(value.translation("NS", "missing"))
        self.assertEqual(
            value.strings,
            (
                LocResString("Hello", 2),
                LocResString("World", 1),
                LocResString("\u30c6\u30b9\u30c8", 1),
            ),
        )
        self.assertEqual(value.namespaces[0].entries[0], LocResEntry(
            key_hash=0x22222222, key="K1", source_hash=0x33333333, string_index=0
        ))

    def test_encode_after_edit(self):
        codec = LocResCodec()
        value = codec.decode(self.bundle)
        edited = LocResFile(
            version=value.version,
            strings=tuple(
                LocResString("Changed", item.ref_count) if index == 0 else item
                for index, item in enumerate(value.strings)
            ),
            namespaces=value.namespaces,
        )
        rebuilt = codec.encode(edited, self.bundle)
        self.assertEqual(codec.decode(rebuilt).translation("", "K1"), "Changed")

    def test_preserves_zero_length_and_explicit_fstring_serialization(self):
        raw = build_locres(zero_length=True)
        value = check_codec_roundtrip(LocResCodec(), AssetBundle({"Game.locres": raw}))
        self.assertEqual(value.translation("", "K1"), "")
        self.assertEqual(value.translation("NS", "K3"), "caf\u00e9")
        self.assertEqual(value.translation("", ""), "ASCII wide")

    def test_invalid_fstring_encoding_metadata_is_rejected(self):
        codec = LocResCodec()
        value = codec.decode(self.bundle)
        broken = LocResFile(
            version=value.version,
            strings=(LocResString("x", 1, "bogus"),),
            namespaces=(),
        )
        with self.assertRaises(LocResError):
            codec.encode(broken, self.bundle)

    def test_version_2_is_supported(self):
        raw = build_locres(version=2)
        value = check_codec_roundtrip(LocResCodec(), AssetBundle({"Game.locres": raw}))
        self.assertEqual(value.version, 2)

    def test_malformed_files_raise_locres_error(self):
        cases = {
            "bad magic": b"\x00" * 16 + self.raw[16:],
            "bad version": build_locres(version=1),
            "truncated": self.raw[:30],
            "count mismatch": build_locres(total_entries=99),
            "bad index": build_locres(string_index=99),
            "trailing bytes": build_locres(trailing=b"\x00"),
        }
        for label, raw in cases.items():
            with self.subTest(case=label):
                with self.assertRaises(LocResError):
                    LocResCodec().decode(AssetBundle({"Game.locres": raw}))

    def test_bundle_and_value_contracts(self):
        with self.assertRaises(LocResError):
            LocResCodec().decode(AssetBundle({"a": b"x", "b": b"y"}))
        with self.assertRaises(LocResError):
            LocResCodec().encode(object(), self.bundle)
        with self.assertRaises(LocResError):
            LocResCodec().decode(AssetBundle({"Game.locres": b"not locres"}))


class McpkCodecTests(unittest.TestCase):
    def setUp(self):
        self.raw = build_mcpk()
        self.bundle = AssetBundle({"Script.uep": self.raw})

    def test_decode_structure_and_roundtrip_bytes(self):
        codec = McpkCodec()
        value = check_codec_roundtrip(codec, self.bundle)
        self.assertIsInstance(value, McpkArchive)
        self.assertEqual(value.tag_a, 0x6F8CF000)
        self.assertEqual(value.tag_b, 0x427A2103)
        self.assertEqual(value.file_count, 3)
        self.assertEqual([item.dir_hash for item in value.directories], [1, 2])
        self.assertEqual(value.directories[0].files[0].data, b"AAA")
        self.assertEqual(value.directories[0].files[0].data_offset, 4)
        self.assertEqual(value.directories[0].files[1].data, b"BBBB")
        self.assertEqual(value.get_file(2, 0x201).data, b"CCCCC")
        self.assertIsNone(value.get_file(9, 9))

    def test_reordered_directory_references_roundtrip_bytes(self):
        raw = build_mcpk(reordered=True)
        codec = McpkCodec()
        value = check_codec_roundtrip(codec, AssetBundle({"Script.uep": raw}))
        self.assertEqual([item.dir_hash for item in value.directories], [1, 2])
        self.assertEqual(
            [[item.name_hash for item in directory.files] for directory in value.directories],
            [[0x201], [0x101, 0x102]],
        )
        self.assertEqual([item.data for item in value.directories[0].files], [b"CCCCC"])
        self.assertEqual(
            [item.data for item in value.directories[1].files],
            [b"AAA", b"BBBB"],
        )

    def test_encode_after_edit_preserves_layout(self):
        codec = McpkCodec()
        value = codec.decode(self.bundle)
        directories = (
            McpkDirectory(
                dir_hash=value.directories[0].dir_hash,
                files=(
                    McpkFile(0x101, 4, 30, b"XYZ"),
                    value.directories[0].files[1],
                ),
            ),
            value.directories[1],
        )
        edited = McpkArchive(value.tag_a, value.tag_b, directories)
        rebuilt = codec.encode(edited, self.bundle)
        self.assertEqual(codec.decode(rebuilt).directories[0].files[0].data, b"XYZ")

    def test_malformed_archives_raise_mcpk_error(self):
        bad_magic = b"XXXX" + self.raw[4:]
        truncated = self.raw[:20]
        # Change file data offset so the payloads leave an uncovered gap.
        gap = bytearray(self.raw)
        # file table starts at 0x18 + 2*12 = 0x30; second file record starts 0x40.
        struct.pack_into("<I", gap, 0x40 + 4, 100)
        bad_table = bytearray(self.raw)
        struct.pack_into("<I", bad_table, 0x18 + 4, 10_000)
        cases = {
            "bad magic": bad_magic,
            "truncated": truncated,
            "gap": bytes(gap),
            "bad table": bytes(bad_table),
        }
        for label, raw in cases.items():
            with self.subTest(case=label):
                with self.assertRaises(McpkError):
                    McpkCodec().decode(AssetBundle({"Script.uep": raw}))

    def test_encode_rejects_overlapping_payloads(self):
        archive = McpkArchive(
            tag_a=1,
            tag_b=2,
            directories=(
                McpkDirectory(
                    dir_hash=1,
                    files=(
                        McpkFile(1, 0, 4, b"AAAA"),
                        McpkFile(2, 2, 4, b"BBBB"),
                    ),
                ),
            ),
        )
        with self.assertRaises(McpkError):
            McpkCodec().encode(archive, self.bundle)


if __name__ == "__main__":
    unittest.main()
