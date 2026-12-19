"""Unreal Engine 4 ``.locres`` localization table codec (versions 2 and 3)."""
from __future__ import annotations

from dataclasses import dataclass, field
import struct

from ...contracts import API_VERSION, AssetBundle, ContractError

_MAGIC = bytes.fromhex("0e147475674a03fc4a15909dc3377f1b")
_ENCODINGS = frozenset({"empty", "narrow", "wide"})


class LocResError(ContractError):
    """Raised when a ``.locres`` file is malformed or unsupported."""


def _check_u32(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0xFFFFFFFF:
        raise LocResError(f"{name} must be an unsigned 32-bit integer")
    return value


def _check_i32(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not -(2**31) <= value < 2**31:
        raise LocResError(f"{name} must be a signed 32-bit integer")
    return value


def _check_text(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise LocResError(f"{name} must be a string")
    if "\x00" in value:
        raise LocResError(f"{name} must not contain NUL characters")
    return value


def _check_fstring_encoding(value: object, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in _ENCODINGS:
        raise LocResError(f"{name} encoding must be 'empty', 'narrow', 'wide', or None")
    return value


@dataclass(frozen=True)
class LocResString:
    text: str
    ref_count: int = 0
    # Wire encoding retained from decode so no-op round trips are byte-exact.
    encoding: str | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class LocResEntry:
    key_hash: int
    key: str
    source_hash: int
    string_index: int
    key_encoding: str | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class LocResNamespace:
    name_hash: int
    name: str
    entries: tuple[LocResEntry, ...]
    name_encoding: str | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class LocResFile:
    version: int
    strings: tuple[LocResString, ...]
    namespaces: tuple[LocResNamespace, ...]

    def translation(self, namespace: str, key: str) -> str | None:
        """Return the localized string for ``namespace``/``key``, if present."""
        for item in self.namespaces:
            if item.name != namespace:
                continue
            for entry in item.entries:
                if entry.key == key:
                    if not 0 <= entry.string_index < len(self.strings):
                        raise LocResError("entry references an out-of-range string index")
                    return self.strings[entry.string_index].text
            return None
        return None


class _Reader:
    def __init__(self, data: bytes, position: int = 0) -> None:
        self.data = data
        self.position = position

    def take(self, size: int) -> bytes:
        if size < 0 or self.position + size > len(self.data):
            raise LocResError("unexpected end of locres file")
        chunk = self.data[self.position : self.position + size]
        self.position += size
        return chunk

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def i32(self) -> int:
        return struct.unpack("<i", self.take(4))[0]

    def i64(self) -> int:
        return struct.unpack("<q", self.take(8))[0]

    def fstring(self) -> tuple[str, str]:
        length = self.i32()
        if length == 0:
            return "", "empty"
        if length > 0:
            raw = self.take(length)
            if not raw or raw[-1] != 0:
                raise LocResError("FString is missing its terminating NUL")
            return raw[:-1].decode("latin-1"), "narrow"
        code_units = -length
        raw = self.take(code_units * 2)
        if len(raw) < 2 or raw[-2:] != b"\x00\x00":
            raise LocResError("UTF-16 FString is missing its terminating NUL")
        try:
            return raw[:-2].decode("utf-16-le"), "wide"
        except UnicodeDecodeError as exc:
            raise LocResError(f"invalid UTF-16 FString: {exc}") from exc


def _pack_fstring(text: str, encoding: str | None = None) -> bytes:
    _check_text(text, "locres string")
    _check_fstring_encoding(encoding, "locres string")
    if encoding == "empty" and text == "":
        return struct.pack("<i", 0)
    if encoding == "wide":
        encoded = text.encode("utf-16-le") + b"\x00\x00"
        return struct.pack("<i", -(len(encoded) // 2)) + encoded
    if encoding == "narrow" and all(ord(char) <= 0xFF for char in text):
        encoded = text.encode("latin-1") + b"\x00"
        return struct.pack("<i", len(encoded)) + encoded
    # New or edited values use UE's canonical heuristic: ASCII narrow, else
    # UTF-16.
    if all(ord(char) < 0x80 for char in text):
        encoded = text.encode("ascii") + b"\x00"
        return struct.pack("<i", len(encoded)) + encoded
    encoded = text.encode("utf-16-le") + b"\x00\x00"
    return struct.pack("<i", -(len(encoded) // 2)) + encoded


def _decode_locres(data: bytes) -> LocResFile:
    if len(data) < 17 or data[:16] != _MAGIC:
        raise LocResError("not a version 2/3 locres file (bad magic)")
    version = data[16]
    if version not in (2, 3):
        raise LocResError(f"unsupported locres version {version}; expected 2 or 3")
    reader = _Reader(data, 17)
    string_table_offset = reader.i64()
    total_entries = reader.u32()
    namespace_count = reader.u32()
    if string_table_offset < 0 or string_table_offset > len(data):
        raise LocResError("locres string table offset is out of range")

    namespaces: list[LocResNamespace] = []
    calculated_entries = 0
    for _ in range(namespace_count):
        name_hash = reader.u32()
        name, name_encoding = reader.fstring()
        key_count = reader.u32()
        entries: list[LocResEntry] = []
        for _ in range(key_count):
            key_hash = reader.u32()
            key, key_encoding = reader.fstring()
            source_hash = reader.u32()
            string_index = reader.i32()
            if string_index < 0:
                raise LocResError("locres string index must be nonnegative")
            entries.append(
                LocResEntry(
                    key_hash=key_hash,
                    key=key,
                    source_hash=source_hash,
                    string_index=string_index,
                    key_encoding=key_encoding,
                )
            )
        calculated_entries += key_count
        namespaces.append(
            LocResNamespace(
                name_hash=name_hash,
                name=name,
                entries=tuple(entries),
                name_encoding=name_encoding,
            )
        )
    if calculated_entries != total_entries:
        raise LocResError(
            f"locres entry count mismatch: header says {total_entries}, found {calculated_entries}"
        )
    if reader.position != string_table_offset:
        raise LocResError("locres string table offset does not match the end of the key table")

    table_reader = _Reader(data, string_table_offset)
    string_count = table_reader.i32()
    if string_count < 0:
        raise LocResError("locres string count must be nonnegative")
    strings: list[LocResString] = []
    for _ in range(string_count):
        text, text_encoding = table_reader.fstring()
        ref_count = table_reader.i32()
        strings.append(
            LocResString(text=text, ref_count=ref_count, encoding=text_encoding)
        )
    if table_reader.position != len(data):
        raise LocResError("locres file has trailing bytes after the string table")
    for namespace in namespaces:
        for entry in namespace.entries:
            if entry.string_index >= len(strings):
                raise LocResError(
                    f"locres entry {namespace.name!r}/{entry.key!r} references "
                    f"out-of-range string index {entry.string_index}"
                )
    return LocResFile(version=version, strings=tuple(strings), namespaces=tuple(namespaces))


def _encode_locres(value: LocResFile) -> bytes:
    if not isinstance(value, LocResFile):
        raise LocResError("locres encoder expects a LocResFile")
    if value.version not in (2, 3):
        raise LocResError(f"unsupported locres version {value.version}; expected 2 or 3")
    if not isinstance(value.strings, tuple):
        raise LocResError("locres strings must be a tuple")
    if not isinstance(value.namespaces, tuple):
        raise LocResError("locres namespaces must be a tuple")

    total_entries = 0
    for namespace in value.namespaces:
        if not isinstance(namespace, LocResNamespace):
            raise LocResError("locres namespaces must contain LocResNamespace values")
        _check_u32(namespace.name_hash, "namespace name_hash")
        _check_text(namespace.name, "namespace name")
        _check_fstring_encoding(namespace.name_encoding, "namespace name")
        if not isinstance(namespace.entries, tuple):
            raise LocResError("namespace entries must be a tuple")
        for entry in namespace.entries:
            if not isinstance(entry, LocResEntry):
                raise LocResError("namespace entries must contain LocResEntry values")
            _check_u32(entry.key_hash, "entry key_hash")
            _check_text(entry.key, "entry key")
            _check_fstring_encoding(entry.key_encoding, "entry key")
            _check_u32(entry.source_hash, "entry source_hash")
            _check_i32(entry.string_index, "entry string_index")
            if entry.string_index < 0 or entry.string_index >= len(value.strings):
                raise LocResError("entry string_index is out of range")
            total_entries += 1
        if len(namespace.entries) > 0xFFFFFFFF:
            raise LocResError("namespace has too many entries")
    if total_entries > 0xFFFFFFFF:
        raise LocResError("locres file has too many entries")

    buffer = bytearray(_MAGIC)
    buffer.append(value.version)
    offset_position = len(buffer)
    buffer.extend(b"\x00" * 8)
    buffer.extend(struct.pack("<I", total_entries))
    buffer.extend(struct.pack("<I", len(value.namespaces)))
    for namespace in value.namespaces:
        buffer.extend(struct.pack("<I", namespace.name_hash))
        buffer.extend(_pack_fstring(namespace.name, namespace.name_encoding))
        buffer.extend(struct.pack("<I", len(namespace.entries)))
        for entry in namespace.entries:
            buffer.extend(struct.pack("<I", entry.key_hash))
            buffer.extend(_pack_fstring(entry.key, entry.key_encoding))
            buffer.extend(struct.pack("<I", entry.source_hash))
            buffer.extend(struct.pack("<i", entry.string_index))

    string_table_offset = len(buffer)
    struct.pack_into("<q", buffer, offset_position, string_table_offset)
    buffer.extend(struct.pack("<i", len(value.strings)))
    for string in value.strings:
        if not isinstance(string, LocResString):
            raise LocResError("locres strings must contain LocResString values")
        _check_text(string.text, "localized string")
        _check_fstring_encoding(string.encoding, "localized string")
        _check_i32(string.ref_count, "string ref_count")
        buffer.extend(_pack_fstring(string.text, string.encoding))
        buffer.extend(struct.pack("<i", string.ref_count))
    return bytes(buffer)


def _single_file(bundle: AssetBundle) -> tuple[str, bytes]:
    if not isinstance(bundle, AssetBundle):
        raise ContractError("bundle must be an AssetBundle")
    paths = bundle.paths
    if len(paths) != 1:
        raise LocResError("a locres bundle must contain exactly one file")
    return paths[0], bundle.files[paths[0]]


class LocResCodec:
    """Decode and re-encode ``.locres`` resources losslessly."""

    codec_id = "record.locres"
    api_version = API_VERSION

    def decode(self, bundle: AssetBundle) -> LocResFile:
        _, data = _single_file(bundle)
        return _decode_locres(data)

    def encode(self, value: LocResFile, original: AssetBundle) -> AssetBundle:
        path, _ = _single_file(original)
        return AssetBundle({path: _encode_locres(value)})


__all__ = [
    "LocResCodec",
    "LocResEntry",
    "LocResError",
    "LocResFile",
    "LocResNamespace",
    "LocResString",
]
