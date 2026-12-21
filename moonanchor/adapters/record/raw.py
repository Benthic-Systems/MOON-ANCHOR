"""Opaque/raw asset replacement codec and operation handler.

Raw replacement treats a whole asset bundle as opaque bytes: the codec never
interprets file formats, and the handler requires replacement bytes for every
bundle file supplied through manifest-declared, hash-verified payloads.
"""
from __future__ import annotations

from collections.abc import Mapping
import io
import stat
import struct
import zipfile

from ...contracts import (
    API_VERSION,
    AssetBundle,
    ContractError,
    ModOperation,
    validate_asset_path,
)


class RawAssetError(ContractError):
    """Raised when opaque raw asset encoding or replacement is invalid."""


class RawAssetOperationError(RawAssetError):
    """Raised when a raw replacement operation is malformed or unsupported."""


_MAX_BUNDLE_FILES = 64


class RawAssetCodec:
    """Lossless opaque codec preserving every bundle file byte-for-byte."""

    codec_id = "record.raw"
    api_version = API_VERSION

    def decode(self, bundle: object) -> AssetBundle:
        if not isinstance(bundle, AssetBundle):
            raise RawAssetError("raw codec requires an AssetBundle")
        return bundle

    def encode(self, value: object, original: object) -> AssetBundle:
        if not isinstance(value, AssetBundle):
            raise RawAssetError("raw codec can only encode an AssetBundle")
        if not isinstance(original, AssetBundle):
            raise RawAssetError("raw codec requires the original AssetBundle")
        if set(value.files) != set(original.files):
            missing = sorted(set(original.files) - set(value.files))
            extra = sorted(set(value.files) - set(original.files))
            details = []
            if missing:
                details.append(
                    "missing " + ", ".join(repr(path) for path in missing)
                )
            if extra:
                details.append(
                    "unexpected " + ", ".join(repr(path) for path in extra)
                )
            raise RawAssetError(
                "raw codec cannot change the bundle file set: "
                + "; ".join(details)
            )
        return AssetBundle(dict(value.files))


class RawReplaceAssetHandler:
    """Replace a whole uninterpreted asset bundle from declared payloads.

    The operation supplies every file of the decoded target bundle and maps
    each bundle file to a manifest-declared payload path. The build pipeline
    verifies payload sizes and SHA-256 digests before calling
    ``apply_with_payloads()``. Raw bytes are opaque: the handler and codec
    preserve them exactly and do not parse or validate the asset format.
    """

    op = "raw.replace_asset"
    codec_id = "record.raw"
    api_version = API_VERSION

    @staticmethod
    def _params(operation: object) -> dict[str, str]:
        if not isinstance(operation, ModOperation):
            raise RawAssetOperationError("operation must be a ModOperation")
        if operation.op != RawReplaceAssetHandler.op:
            raise RawAssetOperationError(
                "raw.replace_asset cannot apply operation "
                f"{operation.op!r}"
            )
        keys = set(operation.params)
        if keys != {"files"}:
            missing = {"files"} - keys
            unknown = keys - {"files"}
            parts = []
            if missing:
                parts.append(
                    "is missing parameter(s): " + ", ".join(sorted(missing))
                )
            if unknown:
                parts.append(
                    "has unknown parameter(s): " + ", ".join(sorted(unknown))
                )
            raise RawAssetOperationError(
                "raw.replace_asset " + "; ".join(parts)
            )
        files = operation.params["files"]
        if (
            not isinstance(files, Mapping)
            or not 1 <= len(files) <= _MAX_BUNDLE_FILES
        ):
            raise RawAssetOperationError(
                "raw.replace_asset files must be an object with 1 to "
                f"{_MAX_BUNDLE_FILES} entries"
            )
        normalized: dict[str, str] = {}
        seen: set[str] = set()
        for bundle_path, payload_name in files.items():
            try:
                validated_bundle_path = validate_asset_path(bundle_path)
            except ContractError as exc:
                raise RawAssetOperationError(
                    "raw.replace_asset bundle file path is invalid: "
                    f"{exc}"
                ) from exc
            folded = validated_bundle_path.casefold()
            if folded in seen:
                raise RawAssetOperationError(
                    "raw.replace_asset has case-colliding bundle file "
                    f"{validated_bundle_path!r}"
                )
            seen.add(folded)
            if not isinstance(payload_name, str):
                raise RawAssetOperationError(
                    "raw.replace_asset payload for "
                    f"{validated_bundle_path!r} must be a path string"
                )
            try:
                validated_payload = validate_asset_path(payload_name)
            except ContractError as exc:
                raise RawAssetOperationError(
                    "raw.replace_asset payload path for "
                    f"{validated_bundle_path!r} is invalid: {exc}"
                ) from exc
            normalized[validated_bundle_path] = validated_payload
        return normalized

    def validate(self, operation: ModOperation) -> None:
        self._params(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        self._params(operation)
        return "raw asset bundle"

    @staticmethod
    def _bundle(value: object, label: str) -> AssetBundle:
        if not isinstance(value, AssetBundle):
            raise RawAssetOperationError(
                f"raw.replace_asset {label} must be an AssetBundle"
            )
        return value

    def apply(self, value: object, operation: ModOperation) -> AssetBundle:
        self._params(operation)
        raise RawAssetOperationError(
            "raw.replace_asset requires manifest-declared payloads; use the "
            "build or preflight pipeline"
        )

    def apply_with_payloads(
        self,
        value: object,
        operation: ModOperation,
        payloads: Mapping[str, bytes],
    ) -> AssetBundle:
        files = self._params(operation)
        original = self._bundle(value, "value")
        if not isinstance(payloads, Mapping):
            raise RawAssetOperationError(
                "raw.replace_asset payloads must be a mapping"
            )
        expected = set(original.files)
        supplied = set(files)
        if supplied != expected:
            missing = sorted(expected - supplied)
            extra = sorted(supplied - expected)
            parts = []
            if missing:
                parts.append(
                    "missing bundle file(s): "
                    + ", ".join(repr(path) for path in missing)
                )
            if extra:
                parts.append(
                    "unexpected bundle file(s): "
                    + ", ".join(repr(path) for path in extra)
                )
            raise RawAssetOperationError(
                "raw.replace_asset must supply every bundle file exactly; "
                + "; ".join(parts)
            )
        replacement: dict[str, bytes] = {}
        for bundle_path in original.files:
            payload_name = files[bundle_path]
            if payload_name not in payloads:
                raise RawAssetOperationError(
                    "raw.replace_asset payload "
                    f"{payload_name!r} for file {bundle_path!r} is not "
                    "declared in manifest payloads"
                )
            data = payloads[payload_name]
            if not isinstance(data, (bytes, bytearray, memoryview)):
                raise RawAssetOperationError(
                    "raw.replace_asset payload "
                    f"{payload_name!r} must contain bytes"
                )
            replacement[bundle_path] = bytes(data)
        if all(
            replacement[bundle_path] == original.files[bundle_path]
            for bundle_path in original.files
        ):
            return original
        return AssetBundle(replacement)

    def describe_change(
        self, operation: ModOperation, before: object, after: object
    ) -> str:
        self._params(operation)
        old_bundle = self._bundle(before, "before value")
        new_bundle = self._bundle(after, "after value")
        if set(old_bundle.files) != set(new_bundle.files):
            raise RawAssetOperationError(
                "raw.replace_asset cannot change the bundle file set"
            )
        names = sorted(old_bundle.files)
        old_total = sum(len(old_bundle.files[name]) for name in names)
        new_total = sum(len(new_bundle.files[name]) for name in names)
        return (
            f"asset bundle {len(names)} file(s) ({', '.join(names)}): "
            f"{old_total} -> {new_total} bytes"
        )


class RawAssetPackError(RawAssetOperationError):
    """Raised when an opaque asset pack payload is invalid or unsupported."""


MAX_ASSET_PACK_FILES = 4096
MAX_ASSET_PACK_FILE_BYTES = 64 * 1024 * 1024
MAX_ASSET_PACK_TOTAL_BYTES = 256 * 1024 * 1024
_ZIP_METHODS = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
_EOCD_SIGNATURE = b"PK\x05\x06"
_EOCD_SIZE = 22
_ZIP64_EOCD_SIGNATURE = b"PK\x06\x06"
_ZIP64_EOCD_SIZE = 56
_ZIP64_LOCATOR_SIGNATURE = b"PK\x06\x07"
_ZIP64_LOCATOR_SIZE = 20
_ZIP_MAX_COMMENT = 0xFFFF
_MAX_CENTRAL_DIRECTORY_BYTES = 8 * 1024 * 1024


def _check_archive_end(data: bytes) -> None:
    """Bound EOCD-declared entries and central-directory size before parsing.

    ``zipfile`` allocates one ``ZipInfo`` per central-directory entry before
    the entry-count limit can be applied, so inspect the end record first.
    Archives whose end record cannot be located are left for ``zipfile`` to
    accept or reject with its own error.
    """
    if len(data) < _EOCD_SIZE:
        return
    search_start = max(0, len(data) - (_ZIP_MAX_COMMENT + _EOCD_SIZE))
    position = data.rfind(_EOCD_SIGNATURE, search_start)
    if position < 0:
        return
    (
        _signature,
        disk,
        directory_disk,
        disk_entries,
        entries,
        directory_size,
        directory_offset,
        comment_size,
    ) = struct.unpack("<4sHHHHIIH", data[position : position + _EOCD_SIZE])
    if position + _EOCD_SIZE + comment_size != len(data):
        return
    if (
        0xFFFF in (disk, directory_disk, disk_entries, entries)
        or 0xFFFFFFFF in (directory_size, directory_offset)
    ):
        locator = position - _ZIP64_LOCATOR_SIZE
        if (
            locator < 0
            or data[locator : locator + 4] != _ZIP64_LOCATOR_SIGNATURE
        ):
            raise RawAssetPackError("asset pack ZIP64 end record is missing")
        zip64_offset = struct.unpack("<Q", data[locator + 8 : locator + 16])[0]
        # zipfile reads the record immediately before the locator and ignores
        # the locator's recorded offset, so bound the same bytes.
        expected_offset = locator - _ZIP64_EOCD_SIZE
        if zip64_offset > expected_offset:
            raise RawAssetPackError("asset pack ZIP64 end offset is invalid")
        record = data[expected_offset : expected_offset + _ZIP64_EOCD_SIZE]
        if not record.startswith(_ZIP64_EOCD_SIGNATURE):
            raise RawAssetPackError("asset pack ZIP64 end record is invalid")
        entries = struct.unpack("<Q", record[32:40])[0]
        directory_size = struct.unpack("<Q", record[40:48])[0]
    if entries > MAX_ASSET_PACK_FILES:
        raise RawAssetPackError(
            f"asset pack has too many entries (maximum {MAX_ASSET_PACK_FILES})"
        )
    if directory_size > _MAX_CENTRAL_DIRECTORY_BYTES:
        raise RawAssetPackError("asset pack central directory is too large")


def _read_asset_pack(data: bytes) -> dict[str, bytes]:
    _check_archive_end(data)
    try:
        archive = zipfile.ZipFile(io.BytesIO(data), "r")
    except (zipfile.BadZipFile, OSError, ValueError, EOFError) as exc:
        raise RawAssetPackError(
            f"asset pack payload is not a valid ZIP archive: {exc}"
        ) from exc
    with archive:
        try:
            infos = archive.infolist()
        except (zipfile.BadZipFile, OSError, ValueError, EOFError) as exc:
            raise RawAssetPackError(
                f"cannot list asset pack archive entries: {exc}"
            ) from exc
        if len(infos) > MAX_ASSET_PACK_FILES:
            raise RawAssetPackError(
                f"asset pack has too many entries (maximum {MAX_ASSET_PACK_FILES})"
            )
        files: dict[str, bytes] = {}
        seen: set[str] = set()
        declared_total = 0
        actual_total = 0
        for info in infos:
            filename = info.filename
            if info.is_dir():
                if filename.endswith("/") and filename[:-1]:
                    try:
                        validate_asset_path(filename[:-1])
                    except ContractError as exc:
                        raise RawAssetPackError(
                            f"asset pack has an unsafe directory entry "
                            f"{filename!r}: {exc}"
                        ) from exc
                continue
            try:
                relative = validate_asset_path(filename)
            except ContractError as exc:
                raise RawAssetPackError(
                    f"asset pack entry path {filename!r} is unsafe: {exc}"
                ) from exc
            if relative != filename:
                raise RawAssetPackError(
                    f"asset pack entry path {filename!r} is not canonical: "
                    f"{relative!r}"
                )
            if info.flag_bits & 0x1:
                raise RawAssetPackError(
                    f"asset pack entry {relative!r} is encrypted"
                )
            if info.compress_type not in _ZIP_METHODS:
                raise RawAssetPackError(
                    f"asset pack entry {relative!r} uses unsupported "
                    f"compression method {info.compress_type}"
                )
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise RawAssetPackError(
                    f"asset pack entry {relative!r} is a symbolic link"
                )
            folded = relative.casefold()
            if folded in seen:
                raise RawAssetPackError(
                    f"asset pack has duplicate or case-colliding entry "
                    f"{relative!r}"
                )
            seen.add(folded)
            if info.file_size > MAX_ASSET_PACK_FILE_BYTES:
                raise RawAssetPackError(
                    f"asset pack entry {relative!r} exceeds "
                    f"{MAX_ASSET_PACK_FILE_BYTES} bytes"
                )
            declared_total += info.file_size
            if declared_total > MAX_ASSET_PACK_TOTAL_BYTES:
                raise RawAssetPackError(
                    "asset pack uncompressed data exceeds "
                    f"{MAX_ASSET_PACK_TOTAL_BYTES} bytes"
                )
            try:
                with archive.open(info, "r") as stream:
                    chunks: list[bytes] = []
                    remaining = MAX_ASSET_PACK_FILE_BYTES + 1
                    while remaining > 0:
                        chunk = stream.read(min(1024 * 1024, remaining))
                        if not chunk:
                            break
                        chunks.append(chunk)
                        remaining -= len(chunk)
                content = b"".join(chunks)
            except (
                zipfile.BadZipFile,
                RuntimeError,
                OSError,
                ValueError,
                EOFError,
                NotImplementedError,
            ) as exc:
                raise RawAssetPackError(
                    f"cannot read asset pack entry {relative!r}: {exc}"
                ) from exc
            if len(content) != info.file_size:
                raise RawAssetPackError(
                    f"asset pack entry {relative!r} size mismatch: expected "
                    f"{info.file_size} bytes, read {len(content)}"
                )
            actual_total += len(content)
            if actual_total > MAX_ASSET_PACK_TOTAL_BYTES:
                raise RawAssetPackError(
                    "asset pack uncompressed data exceeds "
                    f"{MAX_ASSET_PACK_TOTAL_BYTES} bytes"
                )
            files[relative] = content
        if not files:
            raise RawAssetPackError(
                "asset pack archive contains no asset files"
            )
        return files


class RawAssetPackHandler:
    """Install opaque asset files beneath one target prefix.

    Entries in the manifest-declared ZIP payload are safe paths relative to the
    operation target prefix. This operation can add new asset packages as well
    as replace existing ones; bytes are never parsed or executed. Payload sizes
    and SHA-256 digests are verified by the build pipeline before this handler
    is called.
    """

    op = "raw.asset_pack"
    codec_id = "record.raw"
    api_version = API_VERSION

    @staticmethod
    def _payload_name(operation: object) -> str:
        if not isinstance(operation, ModOperation):
            raise RawAssetOperationError("operation must be a ModOperation")
        if operation.op != RawAssetPackHandler.op:
            raise RawAssetOperationError(
                "raw.asset_pack cannot apply operation "
                f"{operation.op!r}"
            )
        keys = set(operation.params)
        if keys != {"payload"}:
            missing = {"payload"} - keys
            unknown = keys - {"payload"}
            parts = []
            if missing:
                parts.append("is missing parameter(s): " + ", ".join(sorted(missing)))
            if unknown:
                parts.append("has unknown parameter(s): " + ", ".join(sorted(unknown)))
            raise RawAssetOperationError("raw.asset_pack " + "; ".join(parts))
        payload = operation.params["payload"]
        if not isinstance(payload, str):
            raise RawAssetOperationError(
                "raw.asset_pack payload must be a path string"
            )
        try:
            return validate_asset_path(payload)
        except ContractError as exc:
            raise RawAssetOperationError(
                "raw.asset_pack payload path is invalid: " + str(exc)
            ) from exc

    def validate(self, operation: ModOperation) -> None:
        self._payload_name(operation)

    def conflict_key(self, operation: ModOperation) -> str:
        self._payload_name(operation)
        return "asset pack"

    def apply(self, value: object, operation: ModOperation) -> object:
        self._payload_name(operation)
        raise RawAssetOperationError(
            "raw.asset_pack requires manifest-declared payloads; use the "
            "build or preflight pipeline"
        )

    def apply_asset_pack(
        self,
        operation: ModOperation,
        payloads: Mapping[str, bytes],
    ) -> Mapping[str, bytes]:
        payload_name = self._payload_name(operation)
        if not isinstance(payloads, Mapping):
            raise RawAssetOperationError("raw.asset_pack payloads must be a mapping")
        if payload_name not in payloads:
            raise RawAssetOperationError(
                f"raw.asset_pack payload {payload_name!r} is not declared in "
                "manifest payloads"
            )
        data = payloads[payload_name]
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise RawAssetOperationError(
                f"raw.asset_pack payload {payload_name!r} must contain bytes"
            )
        return _read_asset_pack(bytes(data))


__all__ = [
    "MAX_ASSET_PACK_FILES",
    "MAX_ASSET_PACK_FILE_BYTES",
    "MAX_ASSET_PACK_TOTAL_BYTES",
    "RawAssetCodec",
    "RawAssetError",
    "RawAssetOperationError",
    "RawAssetPackError",
    "RawAssetPackHandler",
    "RawReplaceAssetHandler",
]
