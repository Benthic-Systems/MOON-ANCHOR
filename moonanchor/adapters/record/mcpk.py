"""MCPK script archive (``Script.uep``) container codec and handler.

The codec preserves the opaque stored payloads byte-for-byte and rebuilds the
header, directory table, file table, and data region. Payload encryption/
compression is intentionally outside this container codec. The typed
``mcpk.replace_entry`` handler replaces one entry's opaque stored bytes from a
manifest-verified payload without parsing or executing script content.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
import hashlib
import re
import struct

from ...contracts import (
    API_VERSION,
    AssetBundle,
    ContractError,
    ModOperation,
    validate_asset_path,
)
from ...manifest import MAX_PAYLOAD_BYTES
from .source import SCRIPT_ARCHIVE_TARGET

_MAGIC = b"MCPK"
_HEADER = struct.Struct("<4sIIIII")
_DIRECTORY = struct.Struct("<III")
_FILE = struct.Struct("<IIII")

_MCPK_BUNDLE_FILE = "Script.uep"
_MAX_MCPK_PAYLOAD_BYTES = MAX_PAYLOAD_BYTES
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")

MAX_MCPK_ARCHIVE_BYTES = 256 * 1024 * 1024
MAX_MCPK_DIRECTORIES = 4096
MAX_MCPK_FILES = 65536


class McpkError(ContractError):
    """Raised when an MCPK archive is malformed or unsupported."""


class McpkOperationError(McpkError):
    """Raised when an MCPK operation is malformed or unsupported."""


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


def _typed_decode_mcpk(data: bytes) -> McpkArchive:
    """Decode an MCPK archive under strict typed-operation limits."""
    if not isinstance(data, bytes):
        raise McpkError("MCPK archive must be bytes")
    if len(data) > MAX_MCPK_ARCHIVE_BYTES:
        raise McpkError(
            f"MCPK archive exceeds the {MAX_MCPK_ARCHIVE_BYTES}-byte limit"
        )
    if len(data) >= _HEADER.size:
        magic, _tag_a, _tag_b, dir_offset, file_offset, data_start = (
            _HEADER.unpack_from(data, 0)
        )
        if magic == _MAGIC and dir_offset == _HEADER.size:
            if (
                file_offset >= dir_offset
                and (file_offset - dir_offset) % _DIRECTORY.size == 0
                and (file_offset - dir_offset) // _DIRECTORY.size
                > MAX_MCPK_DIRECTORIES
            ):
                raise McpkError(
                    "MCPK archive exceeds the "
                    f"{MAX_MCPK_DIRECTORIES}-directory typed-operation limit"
                )
            if (
                data_start >= file_offset
                and (data_start - file_offset) % _FILE.size == 0
                and (data_start - file_offset) // _FILE.size > MAX_MCPK_FILES
            ):
                raise McpkError(
                    "MCPK archive exceeds the "
                    f"{MAX_MCPK_FILES}-file typed-operation limit"
                )
    archive = _decode_mcpk(data)
    if len(archive.directories) > MAX_MCPK_DIRECTORIES:
        raise McpkError(
            "MCPK archive exceeds the "
            f"{MAX_MCPK_DIRECTORIES}-directory typed-operation limit"
        )
    if archive.file_count > MAX_MCPK_FILES:
        raise McpkError(
            "MCPK archive exceeds the "
            f"{MAX_MCPK_FILES}-file typed-operation limit"
        )
    seen_directories: set[int] = set()
    for directory in archive.directories:
        if directory.dir_hash in seen_directories:
            raise McpkError(
                "MCPK archive has ambiguous duplicate directory dir_hash "
                f"{directory.dir_hash}"
            )
        seen_directories.add(directory.dir_hash)
        seen_names: set[int] = set()
        for item in directory.files:
            if item.name_hash in seen_names:
                raise McpkError(
                    "MCPK archive directory dir_hash "
                    f"{directory.dir_hash} has ambiguous duplicate file "
                    f"name_hash {item.name_hash}"
                )
            seen_names.add(item.name_hash)
    return archive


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
    if paths[0] != _MCPK_BUNDLE_FILE:
        raise McpkError(
            f"an MCPK bundle file must be named {_MCPK_BUNDLE_FILE!r}"
        )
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


@dataclass(frozen=True)
class _ReplaceEntryParams:
    dir_hash: int
    name_hash: int
    payload: str
    expected_stored_size: int
    expected_sha256: str | None
    raw_size: int | None


def _replace_same_size_entry(
    archive: McpkArchive,
    dir_hash: int,
    name_hash: int,
    data: bytes,
    raw_size: int,
) -> McpkArchive:
    directories: list[McpkDirectory] = []
    for directory in archive.directories:
        if directory.dir_hash != dir_hash:
            directories.append(directory)
            continue
        files: list[McpkFile] = []
        for item in directory.files:
            if item.name_hash == name_hash:
                files.append(replace(item, raw_size=raw_size, data=data))
            else:
                files.append(item)
        directories.append(replace(directory, files=tuple(files)))
    return McpkArchive(
        tag_a=archive.tag_a,
        tag_b=archive.tag_b,
        directories=tuple(directories),
    )


def _replace_resized_entry(
    archive: McpkArchive,
    dir_hash: int,
    name_hash: int,
    data: bytes,
    raw_size: int,
) -> McpkArchive:
    ordered: list[tuple[int, int, int]] = []
    for directory_index, directory in enumerate(archive.directories):
        for file_index, item in enumerate(directory.files):
            ordered.append((item.data_offset, directory_index, file_index))
    ordered.sort()
    offsets: dict[tuple[int, int], int] = {}
    cursor = 0
    for _, directory_index, file_index in ordered:
        directory = archive.directories[directory_index]
        item = directory.files[file_index]
        offsets[(directory_index, file_index)] = cursor
        if directory.dir_hash == dir_hash and item.name_hash == name_hash:
            cursor += len(data)
        else:
            cursor += len(item.data)
    directories: list[McpkDirectory] = []
    for directory_index, directory in enumerate(archive.directories):
        files: list[McpkFile] = []
        for file_index, item in enumerate(directory.files):
            offset = offsets[(directory_index, file_index)]
            if directory.dir_hash == dir_hash and item.name_hash == name_hash:
                files.append(
                    McpkFile(item.name_hash, offset, raw_size, data)
                )
            else:
                files.append(
                    McpkFile(item.name_hash, offset, item.raw_size, item.data)
                )
        directories.append(
            McpkDirectory(
                dir_hash=directory.dir_hash,
                files=tuple(files),
                table_byte_offset=None,
            )
        )
    return McpkArchive(
        tag_a=archive.tag_a,
        tag_b=archive.tag_b,
        directories=tuple(directories),
    )


class McpkReplaceEntryHandler:
    """Replace one opaque stored MCPK entry from a verified payload.

    The target must be the single-bundle-file ``Script.uep`` asset and the
    selected entry is matched unambiguously by ``(dir_hash, name_hash)`` plus
    the expected stored size and optional expected stored payload SHA-256.
    Only the selected entry's stored bytes, stored size, and optional
    ``raw_size`` change; payloads are never parsed or executed.
    """

    op = "mcpk.replace_entry"
    codec_id = "record.mcpk"
    api_version = API_VERSION

    @staticmethod
    def _require_u32(value: object, label: str) -> int:
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 0 <= value <= 0xFFFFFFFF
        ):
            raise McpkOperationError(
                f"mcpk.replace_entry {label} must be an unsigned 32-bit integer"
            )
        return value

    @classmethod
    def _params(cls, operation: object) -> _ReplaceEntryParams:
        if not isinstance(operation, ModOperation):
            raise McpkOperationError("operation must be a ModOperation")
        if operation.op != cls.op:
            raise McpkOperationError(
                f"mcpk.replace_entry cannot apply operation {operation.op!r}"
            )
        if operation.target != SCRIPT_ARCHIVE_TARGET:
            raise McpkOperationError(
                "mcpk.replace_entry target must be "
                f"{SCRIPT_ARCHIVE_TARGET!r}: {operation.target!r}"
            )
        required = {
            "dir_hash",
            "name_hash",
            "payload",
            "expected_stored_size",
        }
        optional = {"expected_sha256", "raw_size"}
        keys = set(operation.params)
        missing = required - keys
        unknown = keys - required - optional
        if missing or unknown:
            parts = []
            if missing:
                parts.append(
                    "is missing parameter(s): " + ", ".join(sorted(missing))
                )
            if unknown:
                parts.append(
                    "has unknown parameter(s): " + ", ".join(sorted(unknown))
                )
            raise McpkOperationError("mcpk.replace_entry " + "; ".join(parts))
        dir_hash = cls._require_u32(operation.params["dir_hash"], "dir_hash")
        name_hash = cls._require_u32(
            operation.params["name_hash"], "name_hash"
        )
        expected_stored_size = cls._require_u32(
            operation.params["expected_stored_size"], "expected_stored_size"
        )
        payload_name = operation.params["payload"]
        if not isinstance(payload_name, str):
            raise McpkOperationError(
                "mcpk.replace_entry payload must be a manifest-declared "
                "path string"
            )
        try:
            payload = validate_asset_path(payload_name)
        except ContractError as exc:
            raise McpkOperationError(
                f"mcpk.replace_entry payload path is invalid: {exc}"
            ) from exc
        expected_sha256 = None
        if "expected_sha256" in operation.params:
            candidate = operation.params["expected_sha256"]
            if not isinstance(candidate, str) or not _SHA256_RE.fullmatch(
                candidate
            ):
                raise McpkOperationError(
                    "mcpk.replace_entry expected_sha256 must be a lowercase "
                    "64-character hex digest"
                )
            expected_sha256 = candidate
        raw_size = None
        if "raw_size" in operation.params:
            raw_size = cls._require_u32(
                operation.params["raw_size"], "raw_size"
            )
        return _ReplaceEntryParams(
            dir_hash=dir_hash,
            name_hash=name_hash,
            payload=payload,
            expected_stored_size=expected_stored_size,
            expected_sha256=expected_sha256,
            raw_size=raw_size,
        )

    @staticmethod
    def _archive(value: object, label: str) -> tuple[McpkArchive, int]:
        if not isinstance(value, McpkArchive):
            raise McpkOperationError(
                f"mcpk.replace_entry {label} must be an McpkArchive"
            )
        try:
            raw = _encode_mcpk(value)
        except McpkError as exc:
            raise McpkOperationError(
                f"mcpk.replace_entry {label} is malformed: {exc}"
            ) from exc
        try:
            archive = _typed_decode_mcpk(raw)
        except McpkError as exc:
            raise McpkOperationError(
                f"mcpk.replace_entry {label} is not valid for typed edits: "
                f"{exc}"
            ) from exc
        return archive, len(raw)

    @staticmethod
    def _select(
        archive: McpkArchive,
        params: _ReplaceEntryParams,
        label: str,
    ) -> McpkFile:
        matches = [
            item
            for directory in archive.directories
            if directory.dir_hash == params.dir_hash
            for item in directory.files
            if item.name_hash == params.name_hash
        ]
        if not matches:
            raise McpkOperationError(
                f"mcpk.replace_entry found no entry dir_hash "
                f"{params.dir_hash} name_hash {params.name_hash} in {label}"
            )
        if len(matches) != 1:
            raise McpkOperationError(
                f"mcpk.replace_entry selection dir_hash {params.dir_hash} "
                f"name_hash {params.name_hash} is ambiguous in {label}"
            )
        return matches[0]

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        params = self._params(operation)
        return f"mcpk entry {params.dir_hash}:{params.name_hash}"

    def apply(self, value: object, operation: ModOperation) -> McpkArchive:
        self._params(operation)
        raise McpkOperationError(
            "mcpk.replace_entry requires manifest-declared payloads; use the "
            "build or preflight pipeline"
        )

    def apply_with_payloads(
        self,
        value: object,
        operation: ModOperation,
        payloads: Mapping[str, bytes],
    ) -> McpkArchive:
        params = self._params(operation)
        archive, _ = self._archive(value, "value")
        entry = self._select(archive, params, "value")
        if not isinstance(payloads, Mapping):
            raise McpkOperationError(
                "mcpk.replace_entry payloads must be a mapping"
            )
        if params.payload not in payloads:
            raise McpkOperationError(
                f"mcpk.replace_entry payload {params.payload!r} is not "
                "declared in manifest payloads"
            )
        data = payloads[params.payload]
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise McpkOperationError(
                f"mcpk.replace_entry payload {params.payload!r} must contain "
                "bytes"
            )
        replacement = bytes(data)
        if len(replacement) > _MAX_MCPK_PAYLOAD_BYTES:
            raise McpkOperationError(
                "mcpk.replace_entry replacement payload exceeds "
                f"{_MAX_MCPK_PAYLOAD_BYTES} bytes"
            )
        if entry.stored_size != params.expected_stored_size:
            raise McpkOperationError(
                f"mcpk.replace_entry entry {params.dir_hash}:"
                f"{params.name_hash} stored size mismatch: expected "
                f"{params.expected_stored_size}, found {entry.stored_size}; "
                "selection may be stale"
            )
        if params.expected_sha256 is not None:
            actual = hashlib.sha256(entry.data).hexdigest()
            if actual != params.expected_sha256:
                raise McpkOperationError(
                    f"mcpk.replace_entry entry {params.dir_hash}:"
                    f"{params.name_hash} stored payload SHA-256 mismatch: "
                    f"expected {params.expected_sha256}, found {actual}; "
                    "selection may be stale"
                )
        new_raw_size = (
            entry.raw_size if params.raw_size is None else params.raw_size
        )
        if replacement == entry.data and new_raw_size == entry.raw_size:
            return value
        if len(replacement) == len(entry.data):
            updated = _replace_same_size_entry(
                archive,
                params.dir_hash,
                params.name_hash,
                replacement,
                new_raw_size,
            )
        else:
            updated = _replace_resized_entry(
                archive,
                params.dir_hash,
                params.name_hash,
                replacement,
                new_raw_size,
            )
        validated, _ = self._archive(updated, "updated archive")
        return validated

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        params = self._params(operation)
        old_archive, old_size = self._archive(before, "before value")
        new_archive, new_size = self._archive(after, "after value")
        old_entry = self._select(old_archive, params, "before value")
        new_entry = self._select(new_archive, params, "after value")
        raw_state = (
            "changed"
            if old_entry.raw_size != new_entry.raw_size
            else "unchanged"
        )
        delta = new_size - old_size
        return (
            f"mcpk entry {params.dir_hash}:{params.name_hash} (1 entry): "
            f"stored_size {old_entry.stored_size} -> "
            f"{new_entry.stored_size}; raw_size {old_entry.raw_size} -> "
            f"{new_entry.raw_size} ({raw_state}); archive bytes "
            f"{old_size} -> {new_size} ({delta:+d})"
        )


__all__ = [
    "MAX_MCPK_ARCHIVE_BYTES",
    "MAX_MCPK_DIRECTORIES",
    "MAX_MCPK_FILES",
    "McpkArchive",
    "McpkCodec",
    "McpkDirectory",
    "McpkError",
    "McpkFile",
    "McpkOperationError",
    "McpkReplaceEntryHandler",
]
