"""MCPK script archive (``Script.uep``) container codec.

The codec preserves the opaque stored payloads byte-for-byte and rebuilds the
header, directory table, file table, and data region. Payload encryption/
compression is intentionally outside this container codec.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import struct

from ...contracts import API_VERSION, AssetBundle, ContractError

_MAGIC = b"MCPK"
_HEADER = struct.Struct("<4sIIIII")
_DIRECTORY = struct.Struct("<III")
_FILE = struct.Struct("<IIII")


class McpkError(ContractError):
    """Raised when an MCPK archive is malformed or unsupported."""


@dataclass(frozen=True)
class McpkFile:
    name_hash: int
    data_offset: int
    raw_size: int
    data: bytes

    @property
    def stored_size(self) -> int:
        return len(self.data)


@dataclass(frozen=True)
class McpkDirectory:
    dir_hash: int
    files: tuple[McpkFile, ...]
    # Wire file-table byte offset retained from decode so reordered directory
    # references round-trip byte-for-byte.
    table_byte_offset: int | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class McpkArchive:
    tag_a: int
    tag_b: int
    directories: tuple[McpkDirectory, ...]

    @property
    def file_count(self) -> int:
        return sum(len(directory.files) for directory in self.directories)

    def get_file(self, dir_hash: int, name_hash: int) -> McpkFile | None:
        for directory in self.directories:
            if directory.dir_hash != dir_hash:
                continue
            for item in directory.files:
                if item.name_hash == name_hash:
                    return item
            return None
        return None


def _require_u32(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0xFFFFFFFF:
        raise McpkError(f"{name} must be an unsigned 32-bit integer")
    return value


def _tiles(intervals: list[tuple[int, int]], length: int, what: str) -> None:
    """Verify non-overlapping non-empty intervals cover ``[0, length)`` exactly."""
    ordered = sorted((start, end) for start, end in intervals if end > start)
    cursor = 0
    for start, end in ordered:
        if start < 0 or end > length:
            raise McpkError(f"{what} range is out of bounds")
        if start < cursor:
            raise McpkError(f"{what} ranges overlap")
        if start > cursor:
            raise McpkError(f"{what} has an uncovered gap")
        cursor = end
    if cursor != length:
        raise McpkError(f"{what} does not cover the archive region")


def _decode_mcpk(data: bytes) -> McpkArchive:
    if len(data) < _HEADER.size:
        raise McpkError("MCPK archive is truncated before its header")
    magic, tag_a, tag_b, dir_offset, file_offset, data_start = _HEADER.unpack_from(data, 0)
    if magic != _MAGIC:
        raise McpkError("not an MCPK archive (bad magic)")
    if dir_offset != _HEADER.size:
        raise McpkError("MCPK directory table offset is not the canonical 24-byte header")
    if file_offset < dir_offset or (file_offset - dir_offset) % _DIRECTORY.size:
        raise McpkError("MCPK directory table size is invalid")
    if data_start < file_offset or (data_start - file_offset) % _FILE.size:
        raise McpkError("MCPK file table size is invalid")
    if data_start > len(data):
        raise McpkError("MCPK data start is past the end of the file")

    directory_count = (file_offset - dir_offset) // _DIRECTORY.size
    file_table_size = data_start - file_offset
    raw_directories: list[tuple[int, int, int]] = []
    table_ranges: list[tuple[int, int]] = []
    for index in range(directory_count):
        offset = dir_offset + index * _DIRECTORY.size
        dir_hash, table_byte_offset, file_count = _DIRECTORY.unpack_from(data, offset)
        start = table_byte_offset
        end = table_byte_offset + file_count * _FILE.size
        if start % _FILE.size != 0:
            raise McpkError("MCPK directory file-table offset is not record-aligned")
        if end > file_table_size:
            raise McpkError("MCPK directory file records extend past the file table")
        table_ranges.append((start, end))
        raw_directories.append((dir_hash, table_byte_offset, file_count))
    if file_table_size:
        if not directory_count:
            raise McpkError("MCPK file table has data but no directory records")
        _tiles(table_ranges, file_table_size, "MCPK file table")
    elif directory_count:
        for _, _, file_count in raw_directories:
            if file_count:
                raise McpkError("MCPK directory references files in an empty file table")

    data_length = len(data) - data_start
    data_ranges: list[tuple[int, int]] = []
    directories: list[McpkDirectory] = []
    for dir_hash, table_byte_offset, file_count in raw_directories:
        files: list[McpkFile] = []
        for index in range(file_count):
            record_offset = file_offset + table_byte_offset + index * _FILE.size
            name_hash, data_offset, stored_size, raw_size = _FILE.unpack_from(
                data, record_offset
            )
            end = data_offset + stored_size
            if end > data_length:
                raise McpkError("MCPK file payload extends past the data region")
            start_abs = data_start + data_offset
            end_abs = start_abs + stored_size
            data_ranges.append((data_offset, end))
            files.append(
                McpkFile(
                    name_hash=name_hash,
                    data_offset=data_offset,
                    raw_size=raw_size,
                    data=data[start_abs:end_abs],
                )
            )
        directories.append(
            McpkDirectory(
                dir_hash=dir_hash,
                files=tuple(files),
                table_byte_offset=table_byte_offset,
            )
        )
    if data_length or data_ranges:
        _tiles(data_ranges, data_length, "MCPK file payloads")
    return McpkArchive(tag_a=tag_a, tag_b=tag_b, directories=tuple(directories))


def _encode_mcpk(value: McpkArchive) -> bytes:
    if not isinstance(value, McpkArchive):
        raise McpkError("MCPK encoder expects an McpkArchive")
    if not isinstance(value.directories, tuple):
        raise McpkError("MCPK directories must be a tuple")
    _require_u32(value.tag_a, "header tag_a")
    _require_u32(value.tag_b, "header tag_b")

    total_files = 0
    data_length = 0
    data_ranges: list[tuple[int, int]] = []
    for directory in value.directories:
        if not isinstance(directory, McpkDirectory):
            raise McpkError("MCPK directories must contain McpkDirectory values")
        _require_u32(directory.dir_hash, "directory dir_hash")
        if not isinstance(directory.files, tuple):
            raise McpkError("directory files must be a tuple")
        for item in directory.files:
            if not isinstance(item, McpkFile):
                raise McpkError("directory files must contain McpkFile values")
            _require_u32(item.name_hash, "file name_hash")
            _require_u32(item.data_offset, "file data_offset")
            _require_u32(item.raw_size, "file raw_size")
            if not isinstance(item.data, bytes):
                raise McpkError("file payloads must be bytes")
            if len(item.data) > 0xFFFFFFFF:
                raise McpkError("file payload is too large")
            end = item.data_offset + len(item.data)
            if end > 0xFFFFFFFF:
                raise McpkError("file data range overflows 32 bits")
            data_ranges.append((item.data_offset, end))
            if end > data_length:
                data_length = end
            total_files += 1
        if total_files > 0xFFFFFFFF:
            raise McpkError("archive has too many files")
    if data_length > 0 and value.file_count == 0:
        raise McpkError("cannot encode MCPK payloads without file records")
    _tiles(data_ranges, data_length, "MCPK file payloads")

    directory_offset = _HEADER.size
    file_offset = directory_offset + len(value.directories) * _DIRECTORY.size
    data_start = file_offset + total_files * _FILE.size

    if all(directory.table_byte_offset is None for directory in value.directories):
        placements: list[int] = []
        next_slot = 0
        for directory in value.directories:
            placements.append(next_slot)
            next_slot += len(directory.files)
    else:
        placements = [0] * len(value.directories)
        occupied = [False] * total_files
        for index, directory in enumerate(value.directories):
            offset = directory.table_byte_offset
            if offset is None:
                continue
            _require_u32(offset, "directory table_byte_offset")
            if offset % _FILE.size:
                raise McpkError("MCPK directory file-table offset is not record-aligned")
            start_slot = offset // _FILE.size
            end_slot = start_slot + len(directory.files)
            if end_slot > total_files:
                raise McpkError("MCPK directory file records extend past the file table")
            if any(occupied[start_slot:end_slot]):
                raise McpkError("MCPK directory file records overlap")
            for slot in range(start_slot, end_slot):
                occupied[slot] = True
            placements[index] = start_slot
        for index, directory in enumerate(value.directories):
            if directory.table_byte_offset is not None:
                continue
            count = len(directory.files)
            start_slot = 0
            while start_slot + count <= total_files and any(
                occupied[start_slot : start_slot + count]
            ):
                start_slot += 1
            if start_slot + count > total_files:
                raise McpkError("MCPK file table has no room for directory files")
            for slot in range(start_slot, start_slot + count):
                occupied[slot] = True
            placements[index] = start_slot

    payload = bytearray(data_length)
    directory_records = bytearray()
    file_records = bytearray(total_files * _FILE.size)
    for directory, start_slot in zip(value.directories, placements):
        directory_records.extend(
            _DIRECTORY.pack(
                directory.dir_hash,
                start_slot * _FILE.size,
                len(directory.files),
            )
        )
        for index, item in enumerate(directory.files):
            record_offset = (start_slot + index) * _FILE.size
            file_records[record_offset : record_offset + _FILE.size] = _FILE.pack(
                item.name_hash,
                item.data_offset,
                len(item.data),
                item.raw_size,
            )
            start = item.data_offset
            payload[start : start + len(item.data)] = item.data

    return b"".join(
        (
            _HEADER.pack(
                _MAGIC,
                value.tag_a,
                value.tag_b,
                directory_offset,
                file_offset,
                data_start,
            ),
            directory_records,
            file_records,
            payload,
        )
    )


def _single_file(bundle: AssetBundle) -> tuple[str, bytes]:
    if not isinstance(bundle, AssetBundle):
        raise ContractError("bundle must be an AssetBundle")
    paths = bundle.paths
    if len(paths) != 1:
        raise McpkError("an MCPK bundle must contain exactly one file")
    return paths[0], bundle.files[paths[0]]


class McpkCodec:
    """Decode and re-encode ``Script.uep`` MCPK archives losslessly."""

    codec_id = "record.mcpk"
    api_version = API_VERSION

    def decode(self, bundle: AssetBundle) -> McpkArchive:
        _, data = _single_file(bundle)
        return _decode_mcpk(data)

    def encode(self, value: McpkArchive, original: AssetBundle) -> AssetBundle:
        path, _ = _single_file(original)
        return AssetBundle({path: _encode_mcpk(value)})


__all__ = [
    "McpkArchive",
    "McpkCodec",
    "McpkDirectory",
    "McpkError",
    "McpkFile",
]
