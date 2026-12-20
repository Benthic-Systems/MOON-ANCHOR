"""Portable ``.moonmod`` bundles: verified patch pak plus source provenance.

A bundle is a deterministic ZIP archive (stored entries, fixed timestamps)
containing:

- ``bundle.json`` - strict metadata with sizes and SHA-256 checksums;
- ``payload/<mod_id>.pak`` - a verified Record patch pak;
- ``source/manifest.json`` - the declarative mod manifest;
- ``source/files/<content path>`` - the manifest's validated content JSON;
- ``source/payloads/<payload path>`` - manifest 1.2.0 raw payload files.

Loading validates archive structure, paths, sizes, duplicate entries, hashes,
manifest/content consistency, and supported profile/pak metadata. Installing
re-verifies the contained patch pak with ``repak`` before reusing the normal
no-overwrite installer payload. Archive members are never extracted to
caller-controlled paths.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import tempfile
import zipfile

from ...build import StagedBuild
from ...contracts import (
    ContractError,
    ModOperation,
    is_platform_root_system_link,
    strip_extended_path_prefix,
    validate_mod_id,
)
from ...install import InstallPayload
from ...manifest import (
    MAX_PAYLOAD_BYTES,
    MAX_PAYLOAD_FILES,
    MAX_TOTAL_PAYLOAD_BYTES,
    PAYLOADS_FORMAT_VERSION,
    SUPPORTED_FORMAT_VERSIONS,
    content_path,
    parse_payloads,
    payload_path,
    validate_payload_name,
)
from .patch_pak import (
    PatchPakError,
    RECORD_PAK_MOUNT_POINT,
    RECORD_PAK_VERSION,
    build_patch_pak,
    patch_pak_install_payload,
    verify_patch_pak,
)
from .repak import RepakCli


class BundleError(ValueError):
    """Raised when a mod bundle cannot be built, loaded, or verified."""


BUNDLE_FORMAT_VERSION = 1
BUNDLE_SUFFIX = ".moonmod"
BUNDLE_PROFILE = "record.pc"

_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_CONTENT_PATH_RE = re.compile(r"(?:[a-z0-9_-]+/)*[a-z0-9_-]+\.json\Z")
_RESERVED_NAME_RE = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])\Z")

_MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
_MAX_BUNDLE_JSON_BYTES = 4 * 1024 * 1024
_MAX_PAK_BYTES = 128 * 1024 * 1024
_MAX_CONTENT_BYTES = 64 * 1024
_MAX_SOURCE_FILES = 100
_MAX_ARCHIVE_MEMBERS = 160
_MAX_CENTRAL_DIRECTORY_BYTES = 1024 * 1024

_EOCD_SIGNATURE = b"PK\x05\x06"
_EOCD_SIZE = 22
_ZIP64_LOCATOR_SIGNATURE = b"PK\x06\x07"
_ZIP64_LOCATOR_SIZE = 20
_ZIP64_EOCD_SIGNATURE = b"PK\x06\x06"
_ZIP64_EOCD_SIZE = 56
_ZIP_MAX_COMMENT = 65535


@dataclass(frozen=True)
class BundleSourceFile:
    """One archived source content or payload file and its checksum."""

    path: str
    sha256: str
    size: int


@dataclass(frozen=True)
class ModBundle:
    """A loaded and fully integrity-checked ``.moonmod`` bundle."""

    path: Path
    mod_id: str
    manifest_format_version: str
    profile: str
    pak_path: str
    pak_sha256: str
    pak_size: int
    pak_version: str
    mount_point: str
    archive_sha256: str
    archive_size: int
    source_manifest_path: str
    source_manifest_sha256: str
    source_manifest_size: int
    source_files: tuple[BundleSourceFile, ...]
    pak_data: bytes = field(repr=False)
    source_payloads: tuple[BundleSourceFile, ...] = ()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_link(path: Path) -> bool:
    try:
        return path.is_symlink() or path.is_junction()
    except OSError as exc:
        raise BundleError(f"cannot inspect path {path}: {exc}") from exc


def _assert_no_link_components(path: Path, label: str) -> None:
    candidate = Path(os.fspath(path))
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    parts = candidate.parts
    if not parts:
        return
    current = Path(parts[0])
    for part in parts[1:]:
        if part in ("", "."):
            continue
        if part == "..":
            current = current.parent
            continue
        current = current / part
        if _is_link(current):
            if is_platform_root_system_link(current):
                continue
            raise BundleError(f"{label} must not traverse or be a link: {path}")


def _is_within(candidate: Path, root: Path) -> bool:
    try:
        strip_extended_path_prefix(candidate).relative_to(
            strip_extended_path_prefix(root)
        )
    except ValueError:
        return False
    return True


def _publish_no_overwrite(source: Path, destination: Path) -> None:
    if destination.exists() or destination.is_symlink():
        raise BundleError(f"bundle output already exists: {destination}")
    try:
        if os.name == "nt":
            os.rename(source, destination)
            return
        try:
            os.link(source, destination)
        except FileExistsError:
            raise
        except OSError as exc:
            if exc.errno not in (
                errno.EPERM,
                errno.EOPNOTSUPP,
                getattr(errno, "ENOTSUP", errno.EOPNOTSUPP),
                errno.ENOSYS,
            ):
                raise
            data = source.read_bytes()
            flags = (
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | getattr(os, "O_BINARY", 0)
            )
            descriptor = os.open(destination, flags, 0o600)
            try:
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
            except BaseException:
                try:
                    destination.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
    except FileExistsError as exc:
        raise BundleError(f"bundle output already exists: {destination}") from exc
    except OSError as exc:
        raise BundleError(f"cannot publish bundle: {exc}") from exc
    try:
        source.unlink()
    except OSError:
        pass


def _read_bounded_regular(path: Path, max_bytes: int, label: str) -> bytes:
    if _is_link(path):
        raise BundleError(f"{label} must not be a link: {path}")
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise BundleError(f"{label} must be a regular file: {path}")
        if info.st_size > max_bytes:
            raise BundleError(f"{label} is too large: {path}")
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_BINARY", 0)
        )
        descriptor = os.open(path, flags)
        try:
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode):
                raise BundleError(f"{label} must be a regular file: {path}")
            with os.fdopen(descriptor, "rb", closefd=False) as handle:
                data = handle.read(max_bytes + 1)
        finally:
            try:
                os.close(descriptor)
            except OSError:
                pass
    except BundleError:
        raise
    except OSError as exc:
        raise BundleError(f"cannot read {label} {path}: {exc}") from exc
    if len(data) > max_bytes:
        raise BundleError(f"{label} is too large: {path}")
    return data


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise BundleError(f"duplicate key in JSON: {key!r}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> object:
    raise BundleError(f"invalid JSON constant: {value}")


def _parse_json_object(data: bytes, label: str) -> dict[str, object]:
    try:
        value = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_json_constant,
        )
    except BundleError:
        raise
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        ValueError,
        RecursionError,
    ) as exc:
        raise BundleError(f"invalid {label} JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise BundleError(f"{label} must be a JSON object")
    return value


def _validate_content_data(data: bytes, label: str) -> None:
    value = _parse_json_object(data, label)
    if set(value) != {"title", "description"} or any(
        not isinstance(item, str)
        or not item.strip()
        or len(item) > 2000
        for item in value.values()
    ):
        raise BundleError(
            f"{label} must contain only title and description text"
        )


def _validate_content_name(name: object, label: str) -> str:
    if not isinstance(name, str) or not _CONTENT_PATH_RE.fullmatch(name):
        raise BundleError(f"invalid {label} content path: {name!r}")
    parts = name.split("/")
    if any(_RESERVED_NAME_RE.fullmatch(part.split(".")[0]) for part in parts):
        raise BundleError(f"reserved {label} content path: {name!r}")
    return name


def _validate_mod_id(value: object) -> str:
    try:
        return validate_mod_id(value)
    except ContractError as exc:
        raise BundleError(f"invalid bundle mod id: {exc}") from exc


def _require_sha256(value: object, label: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise BundleError(f"bundle metadata has invalid {label} sha256")
    return value


def _require_size(
    value: object,
    label: str,
    *,
    maximum: int,
    minimum: int = 0,
) -> int:
    if not _is_int(value) or not minimum <= value <= maximum:
        raise BundleError(f"bundle metadata has invalid {label} size")
    return value


def _parse_bundle_metadata(data: bytes) -> dict[str, object]:
    document = _parse_json_object(data, "bundle metadata")
    if set(document) != {
        "bundle_version",
        "mod_id",
        "profile",
        "manifest_format_version",
        "pak",
        "source",
    }:
        raise BundleError("bundle metadata has unexpected fields")
    if (
        not _is_int(document["bundle_version"])
        or document["bundle_version"] != BUNDLE_FORMAT_VERSION
    ):
        raise BundleError("unsupported bundle format version")
    mod_id = _validate_mod_id(document["mod_id"])
    if document["profile"] != BUNDLE_PROFILE:
        raise BundleError(
            f"unsupported bundle profile: {document['profile']!r}"
        )
    format_version = document["manifest_format_version"]
    if format_version not in SUPPORTED_FORMAT_VERSIONS:
        raise BundleError(
            "unsupported bundle manifest format version: "
            f"{format_version!r}"
        )
    pak = document["pak"]
    if not isinstance(pak, dict) or set(pak) != {
        "path",
        "sha256",
        "size",
        "version",
        "mount_point",
    }:
        raise BundleError("bundle pak metadata has unexpected fields")
    expected_pak_path = f"payload/{mod_id}.pak"
    if pak["path"] != expected_pak_path:
        raise BundleError("bundle pak path does not match the mod id")
    pak_sha256 = _require_sha256(pak["sha256"], "pak")
    pak_size = _require_size(pak["size"], "pak", maximum=_MAX_PAK_BYTES)
    if pak["version"] != RECORD_PAK_VERSION:
        raise BundleError(
            f"unsupported bundle pak version: {pak['version']!r}"
        )
    if pak["mount_point"] != RECORD_PAK_MOUNT_POINT:
        raise BundleError(
            f"unsupported bundle pak mount point: {pak['mount_point']!r}"
        )
    source = document["source"]
    source_keys = {"manifest", "files"}
    if format_version == PAYLOADS_FORMAT_VERSION:
        source_keys.add("payloads")
    if not isinstance(source, dict) or set(source) != source_keys:
        raise BundleError("bundle source metadata has unexpected fields")
    manifest = source["manifest"]
    if not isinstance(manifest, dict) or set(manifest) != {
        "path",
        "sha256",
        "size",
    }:
        raise BundleError("bundle source manifest metadata is malformed")
    if manifest["path"] != "source/manifest.json":
        raise BundleError("bundle source manifest path is invalid")
    manifest_sha256 = _require_sha256(manifest["sha256"], "manifest")
    manifest_size = _require_size(
        manifest["size"], "manifest", maximum=_MAX_CONTENT_BYTES
    )
    raw_files = source["files"]
    if (
        not isinstance(raw_files, list)
        or not 1 <= len(raw_files) <= _MAX_SOURCE_FILES
    ):
        raise BundleError("bundle source file list is invalid")
    files: list[BundleSourceFile] = []
    seen: set[str] = set()
    for index, item in enumerate(raw_files, start=1):
        if not isinstance(item, dict) or set(item) != {
            "path",
            "sha256",
            "size",
        }:
            raise BundleError(f"bundle source file {index} is malformed")
        path = item["path"]
        if not isinstance(path, str) or not path.startswith("source/files/"):
            raise BundleError(f"bundle source file {index} path is invalid")
        _validate_content_name(path[len("source/files/") :], f"source file {index}")
        key = path.casefold()
        if key in seen:
            raise BundleError(f"duplicate bundle source file: {path!r}")
        seen.add(key)
        files.append(
            BundleSourceFile(
                path=path,
                sha256=_require_sha256(item["sha256"], f"source file {index}"),
                size=_require_size(
                    item["size"],
                    f"source file {index}",
                    maximum=_MAX_CONTENT_BYTES,
                ),
            )
        )
    payloads: list[BundleSourceFile] = []
    if format_version == PAYLOADS_FORMAT_VERSION:
        raw_payloads = source["payloads"]
        if (
            not isinstance(raw_payloads, list)
            or not 1 <= len(raw_payloads) <= MAX_PAYLOAD_FILES
        ):
            raise BundleError("bundle source payload list is invalid")
        seen_payloads: set[str] = set()
        total_payload_size = 0
        for index, item in enumerate(raw_payloads, start=1):
            if not isinstance(item, dict) or set(item) != {
                "path",
                "sha256",
                "size",
            }:
                raise BundleError(
                    f"bundle source payload {index} is malformed"
                )
            path = item["path"]
            if not isinstance(path, str) or not path.startswith(
                "source/payloads/"
            ):
                raise BundleError(
                    f"bundle source payload {index} path is invalid"
                )
            try:
                validate_payload_name(path[len("source/payloads/") :])
            except ValueError as exc:
                raise BundleError(
                    f"bundle source payload {index} path is invalid: {exc}"
                ) from exc
            key = path.casefold()
            if key in seen_payloads:
                raise BundleError(
                    f"duplicate bundle source payload: {path!r}"
                )
            seen_payloads.add(key)
            size = _require_size(
                item["size"],
                f"source payload {index}",
                maximum=MAX_PAYLOAD_BYTES,
            )
            total_payload_size += size
            if total_payload_size > MAX_TOTAL_PAYLOAD_BYTES:
                raise BundleError(
                    "bundle source payloads exceed the total size limit"
                )
            payloads.append(
                BundleSourceFile(
                    path=path,
                    sha256=_require_sha256(
                        item["sha256"], f"source payload {index}"
                    ),
                    size=size,
                )
            )
    return {
        "mod_id": mod_id,
        "manifest_format_version": format_version,
        "pak_path": expected_pak_path,
        "pak_sha256": pak_sha256,
        "pak_size": pak_size,
        "manifest_sha256": manifest_sha256,
        "manifest_size": manifest_size,
        "source_files": tuple(files),
        "source_payloads": tuple(payloads),
    }


def _zip_read(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    max_bytes: int,
    label: str,
) -> bytes:
    if info.flag_bits & 0x1:
        raise BundleError(f"bundle {label} is encrypted")
    if info.is_dir():
        raise BundleError(f"bundle {label} must be a file")
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise BundleError(
            f"bundle {label} uses unsupported compression method "
            f"{info.compress_type}"
        )
    if info.file_size > max_bytes:
        raise BundleError(f"bundle {label} is too large")
    try:
        with archive.open(info, "r") as handle:
            data = handle.read(max_bytes + 1)
    except BundleError:
        raise
    except Exception as exc:  # decompressor-specific errors stay domain errors
        raise BundleError(f"cannot read bundle {label}: {exc}") from exc
    if len(data) > max_bytes:
        raise BundleError(f"bundle {label} is too large")
    return data


def _read_zip_at(stream, offset: int, size: int, label: str) -> bytes:
    if offset < 0:
        raise BundleError(f"cannot read mod bundle: invalid {label} offset")
    stream.seek(offset)
    data = stream.read(size)
    if len(data) != size:
        raise BundleError(f"cannot read mod bundle: incomplete {label}")
    return data


def _inspect_archive_end(stream) -> tuple[int, int]:
    """Read EOCD/ZIP64 counts before ZipFile builds central-directory data."""
    stream.seek(0, os.SEEK_END)
    file_size = stream.tell()
    if file_size < _EOCD_SIZE:
        raise BundleError(
            "cannot read mod bundle: missing end of central directory"
        )
    tail_size = min(
        file_size,
        _ZIP_MAX_COMMENT + _EOCD_SIZE + _ZIP64_LOCATOR_SIZE,
    )
    tail_offset = file_size - tail_size
    tail = _read_zip_at(stream, tail_offset, tail_size, "archive tail")
    search_start = max(0, tail_size - (_ZIP_MAX_COMMENT + _EOCD_SIZE))
    position = tail.rfind(_EOCD_SIGNATURE, search_start)
    if position < 0 or position + _EOCD_SIZE > tail_size:
        raise BundleError(
            "cannot read mod bundle: missing end of central directory"
        )
    (
        _signature,
        _disk_number,
        _directory_disk,
        _disk_entries,
        entries,
        directory_size,
        _directory_offset,
        _comment_size,
    ) = struct.unpack(
        "<4sHHHHIIH", tail[position : position + _EOCD_SIZE]
    )
    locator_position = position - _ZIP64_LOCATOR_SIZE
    if (
        locator_position >= 0
        and tail[locator_position : locator_position + 4]
        == _ZIP64_LOCATOR_SIGNATURE
    ):
        (
            _locator_signature,
            locator_disk,
            zip64_offset,
            total_disks,
        ) = struct.unpack(
            "<4sIQI",
            tail[locator_position : position],
        )
        if locator_disk != 0 or total_disks > 1:
            raise BundleError(
                "cannot read mod bundle: multi-disk archives are unsupported"
            )
        expected_offset = tail_offset + locator_position - _ZIP64_EOCD_SIZE
        if zip64_offset > expected_offset:
            raise BundleError(
                "cannot read mod bundle: invalid ZIP64 end offset"
            )
        extras = expected_offset - zip64_offset
        record = _read_zip_at(
            stream, zip64_offset, _ZIP64_EOCD_SIZE, "ZIP64 end record"
        )
        if (
            not record.startswith(_ZIP64_EOCD_SIGNATURE)
            and zip64_offset != expected_offset
        ):
            extras = 0
            record = _read_zip_at(
                stream,
                expected_offset,
                _ZIP64_EOCD_SIZE,
                "ZIP64 end record",
            )
        if not record.startswith(_ZIP64_EOCD_SIGNATURE):
            raise BundleError(
                "cannot read mod bundle: missing ZIP64 end record"
            )
        (
            _zip64_signature,
            record_size,
            _create_version,
            _read_version,
            _zip64_disk,
            _zip64_directory_disk,
            _zip64_disk_entries,
            entries,
            directory_size,
            directory_offset,
        ) = struct.unpack("<4sQ2H2I4Q", record)
        if (
            directory_offset + directory_size != zip64_offset
            or record_size + 12 != _ZIP64_EOCD_SIZE + extras
        ):
            raise BundleError(
                "cannot read mod bundle: corrupt ZIP64 end record"
            )
    if entries > _MAX_ARCHIVE_MEMBERS:
        raise BundleError("bundle has too many archive members")
    if directory_size > _MAX_CENTRAL_DIRECTORY_BYTES:
        raise BundleError("bundle central directory is too large")
    return entries, directory_size


def _read_archive(stream) -> tuple[dict[str, object], bytes]:
    try:
        _inspect_archive_end(stream)
        stream.seek(0)
        with zipfile.ZipFile(stream, "r") as archive:
            infos = archive.infolist()
            if len(infos) > _MAX_ARCHIVE_MEMBERS:
                raise BundleError("bundle has too many archive members")
            names = [info.filename for info in infos]
            if len(names) != len(set(names)):
                raise BundleError("bundle has duplicate archive members")
            by_name = {info.filename: info for info in infos}
            metadata_info = by_name.get("bundle.json")
            if metadata_info is None:
                raise BundleError("bundle is missing bundle.json")
            metadata_bytes = _zip_read(
                archive,
                metadata_info,
                _MAX_BUNDLE_JSON_BYTES,
                "bundle.json",
            )
            metadata = _parse_bundle_metadata(metadata_bytes)
            expected = {
                "bundle.json",
                metadata["pak_path"],
                "source/manifest.json",
                *(item.path for item in metadata["source_files"]),
                *(item.path for item in metadata["source_payloads"]),
            }
            if set(names) != expected:
                extra = sorted(set(names) - expected)
                missing = sorted(expected - set(names))
                if extra:
                    raise BundleError(
                        f"bundle has unexpected archive member: {extra[0]!r}"
                    )
                raise BundleError(
                    f"bundle is missing archive member: {missing[0]!r}"
                )
            for name in names:
                if name.endswith("/") or "\\" in name or "\x00" in name:
                    raise BundleError(
                        f"bundle has an invalid archive member: {name!r}"
                    )
            _validate_source_manifest(
                metadata,
                _zip_read(
                    archive,
                    by_name["source/manifest.json"],
                    _MAX_CONTENT_BYTES,
                    "source manifest",
                ),
                archive,
                by_name,
            )
            pak_data = _zip_read(
                archive,
                by_name[metadata["pak_path"]],
                _MAX_PAK_BYTES,
                "pak payload",
            )
            if len(pak_data) != metadata["pak_size"] or _sha256(
                pak_data
            ) != metadata["pak_sha256"]:
                raise BundleError("bundle pak payload failed integrity check")
            return metadata, pak_data
    except BundleError:
        raise
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError) as exc:
        raise BundleError(f"cannot read mod bundle: {exc}") from exc


def _validate_manifest_and_content(
    manifest_bytes: bytes,
    load_content: Callable[[str], bytes],
    load_payload: Callable[[str], bytes],
) -> tuple[
    str,
    str,
    tuple[tuple[str, bytes], ...],
    tuple[tuple[str, bytes], ...],
]:
    document = _parse_json_object(manifest_bytes, "source manifest")
    format_version = document.get("format_version")
    if format_version not in SUPPORTED_FORMAT_VERSIONS:
        raise BundleError(
            "unsupported source manifest format version: "
            f"{format_version!r}"
        )
    expected_fields = {"format_version", "id", "content"}
    if format_version == "1.1.0":
        expected_fields.add("operations")
    elif format_version == PAYLOADS_FORMAT_VERSION:
        expected_fields.update({"operations", "payloads"})
    if set(document) != expected_fields:
        raise BundleError("source manifest has unexpected fields")
    try:
        mod_id = validate_mod_id(document["id"])
    except ContractError as exc:
        raise BundleError(f"invalid source manifest mod id: {exc}") from exc
    entries = document["content"]
    if (
        not isinstance(entries, list)
        or not 1 <= len(entries) <= _MAX_SOURCE_FILES
    ):
        raise BundleError("source manifest content list is invalid")
    loaded: list[tuple[str, bytes]] = []
    seen: set[str] = set()
    for name in entries:
        validated_name = _validate_content_name(name, "source manifest")
        if validated_name in seen:
            raise BundleError("duplicate path in source manifest")
        seen.add(validated_name)
        data = load_content(validated_name)
        if not isinstance(data, bytes):
            raise BundleError("source content must be bytes")
        _validate_content_data(
            data, f"source content {validated_name!r}"
        )
        loaded.append((validated_name, data))
    payload_entries: tuple[dict[str, object], ...] = ()
    if format_version == PAYLOADS_FORMAT_VERSION:
        try:
            payload_entries = parse_payloads(document["payloads"])
        except ValueError as exc:
            raise BundleError(
                f"source manifest payloads are invalid: {exc}"
            ) from exc
        content_keys = {name.casefold() for name in seen}
        for payload in payload_entries:
            if str(payload["path"]).casefold() in content_keys:
                raise BundleError(
                    "source manifest payload path collides with content path: "
                    f"{payload['path']!r}"
                )
    operations_version = format_version in (
        "1.1.0",
        PAYLOADS_FORMAT_VERSION,
    )
    if operations_version:
        operations = document["operations"]
        if (
            not isinstance(operations, list)
            or not 1 <= len(operations) <= 100
        ):
            raise BundleError("source manifest operations are invalid")
        for index, entry in enumerate(operations, start=1):
            if not isinstance(entry, dict) or set(entry) != {
                "op",
                "target",
                "params",
            }:
                raise BundleError(
                    f"source manifest operation {index} is malformed"
                )
            try:
                ModOperation(entry["op"], entry["target"], entry["params"])
            except (ContractError, RecursionError) as exc:
                raise BundleError(
                    f"invalid source manifest operation {index}: {exc}"
                ) from exc
    loaded_payloads: list[tuple[str, bytes]] = []
    for payload in payload_entries:
        payload_name = str(payload["path"])
        data = load_payload(payload_name)
        if not isinstance(data, bytes):
            raise BundleError("source payload must be bytes")
        if (
            len(data) != payload["size"]
            or _sha256(data) != payload["sha256"]
        ):
            raise BundleError(
                f"source payload {payload_name!r} failed manifest integrity check"
            )
        loaded_payloads.append((payload_name, data))
    return format_version, mod_id, tuple(loaded), tuple(loaded_payloads)


def _validate_source_manifest(
    metadata: dict[str, object],
    manifest_bytes: bytes,
    archive: zipfile.ZipFile,
    by_name: dict[str, zipfile.ZipInfo],
) -> None:
    if len(manifest_bytes) != metadata["manifest_size"] or _sha256(
        manifest_bytes
    ) != metadata["manifest_sha256"]:
        raise BundleError("bundle source manifest failed integrity check")
    source_by_path = {item.path: item for item in metadata["source_files"]}
    payload_by_path = {
        item.path: item for item in metadata["source_payloads"]
    }

    def load_content(name: str) -> bytes:
        archive_path = f"source/files/{name}"
        item = source_by_path.get(archive_path)
        if item is None or archive_path not in by_name:
            raise BundleError(
                "bundle source files do not match the source manifest"
            )
        data = _zip_read(
            archive,
            by_name[archive_path],
            _MAX_CONTENT_BYTES,
            f"source file {archive_path}",
        )
        if len(data) != item.size or _sha256(data) != item.sha256:
            raise BundleError(
                f"bundle source file failed integrity check: {item.path!r}"
            )
        return data

    def load_payload(name: str) -> bytes:
        archive_path = f"source/payloads/{name}"
        item = payload_by_path.get(archive_path)
        if item is None or archive_path not in by_name:
            raise BundleError(
                "bundle source payloads do not match the source manifest"
            )
        data = _zip_read(
            archive,
            by_name[archive_path],
            item.size,
            f"source payload {archive_path}",
        )
        if len(data) != item.size or _sha256(data) != item.sha256:
            raise BundleError(
                f"bundle source payload failed integrity check: {item.path!r}"
            )
        return data

    format_version, mod_id, loaded, loaded_payloads = (
        _validate_manifest_and_content(
            manifest_bytes, load_content, load_payload
        )
    )
    if (
        format_version != metadata["manifest_format_version"]
        or mod_id != metadata["mod_id"]
    ):
        raise BundleError(
            "bundle source manifest does not match bundle metadata"
        )
    expected_files = {
        f"source/files/{name}" for name, _data in loaded
    }
    if expected_files != set(source_by_path) or len(loaded) != len(
        source_by_path
    ):
        raise BundleError(
            "bundle source files do not match the source manifest"
        )
    expected_payloads = {
        f"source/payloads/{name}" for name, _data in loaded_payloads
    }
    if expected_payloads != set(payload_by_path) or len(
        loaded_payloads
    ) != len(payload_by_path):
        raise BundleError(
            "bundle source payloads do not match the source manifest"
        )


def load_mod_bundle(path: str | os.PathLike[str]) -> ModBundle:
    """Load and fully validate a ``.moonmod`` bundle without extracting it."""
    if not isinstance(path, (str, os.PathLike)):
        raise BundleError("mod bundle path must be a non-empty path")
    text = os.fspath(path)
    if not isinstance(text, str) or not text or "\x00" in text:
        raise BundleError("mod bundle path must be a non-empty path")
    bundle_path = Path(text)
    if _is_link(bundle_path):
        raise BundleError(f"mod bundle must not be a link: {bundle_path}")
    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    descriptor: int | None = None
    stream = None
    try:
        try:
            descriptor = os.open(bundle_path, flags)
        except OSError as exc:
            raise BundleError(
                f"cannot open mod bundle {bundle_path}: {exc}"
            ) from exc
        try:
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode):
                raise BundleError(
                    f"mod bundle must be a regular file: {bundle_path}"
                )
            try:
                current = os.stat(bundle_path, follow_symlinks=False)
            except OSError as exc:
                raise BundleError(
                    f"cannot inspect mod bundle {bundle_path}: {exc}"
                ) from exc
            if (opened.st_dev, opened.st_ino) != (
                current.st_dev,
                current.st_ino,
            ):
                raise BundleError(
                    f"mod bundle changed while opening: {bundle_path}"
                )
            if opened.st_size > _MAX_ARCHIVE_BYTES:
                raise BundleError("mod bundle is too large")
            stream = os.fdopen(descriptor, "rb")
            descriptor = None
        finally:
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
        with stream:
            try:
                hasher = hashlib.sha256()
                archive_size = 0
                while True:
                    chunk = stream.read(1024 * 1024)
                    if not chunk:
                        break
                    archive_size += len(chunk)
                    if archive_size > _MAX_ARCHIVE_BYTES:
                        raise BundleError("mod bundle is too large")
                    hasher.update(chunk)
                archive_sha256 = hasher.hexdigest()
                stream.seek(0)
                metadata, pak_data = _read_archive(stream)
            except BundleError:
                raise
            except (OSError, ValueError, RecursionError) as exc:
                raise BundleError(
                    f"cannot read mod bundle {bundle_path}: {exc}"
                ) from exc
    except BundleError:
        raise
    except (OSError, ValueError, RecursionError) as exc:
        raise BundleError(
            f"cannot read mod bundle {bundle_path}: {exc}"
        ) from exc
    return ModBundle(
        path=bundle_path,
        mod_id=metadata["mod_id"],
        manifest_format_version=metadata["manifest_format_version"],
        profile=BUNDLE_PROFILE,
        pak_path=metadata["pak_path"],
        pak_sha256=metadata["pak_sha256"],
        pak_size=metadata["pak_size"],
        pak_version=RECORD_PAK_VERSION,
        mount_point=RECORD_PAK_MOUNT_POINT,
        archive_sha256=archive_sha256,
        archive_size=archive_size,
        source_manifest_path="source/manifest.json",
        source_manifest_sha256=metadata["manifest_sha256"],
        source_manifest_size=metadata["manifest_size"],
        source_files=metadata["source_files"],
        source_payloads=metadata["source_payloads"],
        pak_data=pak_data,
    )


def _validate_bundle_output(staged: StagedBuild, output_path: object) -> Path:
    if not isinstance(output_path, (str, os.PathLike)):
        raise BundleError("bundle output must be a non-empty path")
    text = os.fspath(output_path)
    if not isinstance(text, str) or not text or "\x00" in text:
        raise BundleError("bundle output must be a non-empty path")
    output = Path(text)
    if output.suffix.casefold() != BUNDLE_SUFFIX:
        raise BundleError("bundle output must use a .moonmod extension")
    _assert_no_link_components(output, "bundle output")
    if output.exists() or output.is_symlink():
        raise BundleError(f"bundle output already exists: {output}")
    try:
        resolved_output = output.resolve(strict=False)
        resolved_parent = output.parent.resolve(strict=False)
        stage_root = staged.root.resolve(strict=False)
    except (OSError, RuntimeError, ValueError) as exc:
        raise BundleError(f"cannot resolve bundle output path: {exc}") from exc
    if _is_within(resolved_output, stage_root):
        raise BundleError("bundle output must be outside the stage directory")
    if resolved_parent.exists() and not resolved_parent.is_dir():
        raise BundleError(
            f"bundle output parent is not a directory: {resolved_parent}"
        )
    return output


def _write_archive(target: Path, members: Mapping[str, bytes]) -> None:
    with zipfile.ZipFile(target, "w") as archive:
        for name in sorted(members):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_STORED
            info.create_system = 3
            info.external_attr = 0o644 << 16
            archive.writestr(info, members[name])


def _read_manifest_source(manifest_path: object):
    if not isinstance(manifest_path, (str, os.PathLike)):
        raise BundleError("source manifest must be a non-empty path")
    text = os.fspath(manifest_path)
    if not isinstance(text, str) or not text or "\x00" in text:
        raise BundleError("source manifest must be a non-empty path")
    manifest = Path(text)
    try:
        resolved = manifest.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise BundleError(f"invalid source manifest: {exc}") from exc
    raw = _read_bounded_regular(
        resolved, _MAX_CONTENT_BYTES, "source manifest"
    )

    def load_content(name: str) -> bytes:
        try:
            content_file = content_path(resolved.parent, name)
        except ValueError as exc:
            raise BundleError(f"invalid source content path: {exc}") from exc
        return _read_bounded_regular(
            content_file, _MAX_CONTENT_BYTES, f"source content {name!r}"
        )

    def load_payload(name: str) -> bytes:
        try:
            payload_file = payload_path(resolved.parent, name)
        except (ValueError, OSError, RuntimeError) as exc:
            raise BundleError(
                f"invalid source payload path: {exc}"
            ) from exc
        try:
            if payload_file.resolve() == resolved:
                raise BundleError(
                    "source payload must not reference the manifest"
                )
        except BundleError:
            raise
        except (OSError, RuntimeError, ValueError) as exc:
            raise BundleError(
                f"cannot resolve source payload {name!r}: {exc}"
            ) from exc
        return _read_bounded_regular(
            payload_file, MAX_PAYLOAD_BYTES, f"source payload {name!r}"
        )

    format_version, mod_id, loaded, loaded_payloads = (
        _validate_manifest_and_content(raw, load_content, load_payload)
    )
    return format_version, mod_id, raw, loaded, loaded_payloads


def build_mod_bundle(
    staged: StagedBuild,
    manifest_path: str | os.PathLike[str],
    output_path: str | os.PathLike[str],
    repak: RepakCli,
) -> ModBundle:
    """Package a staged build and its source manifest into a .moonmod bundle."""
    if not isinstance(staged, StagedBuild):
        raise BundleError("staged build must be a StagedBuild")
    if not isinstance(repak, RepakCli):
        raise BundleError("repak backend must be a RepakCli")
    output = _validate_bundle_output(staged, output_path)
    format_version, mod_id, manifest_raw, source_files, source_payloads = (
        _read_manifest_source(manifest_path)
    )
    if mod_id != staged.mod_id:
        raise BundleError(
            "source manifest mod id does not match the staged build"
        )
    if format_version != staged.format_version:
        raise BundleError(
            "source manifest format version does not match the staged build"
        )
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BundleError(
            f"cannot create bundle output directory: {exc}"
        ) from exc
    _assert_no_link_components(output, "bundle output")
    if output.exists() or output.is_symlink():
        raise BundleError(f"bundle output already exists: {output}")
    with tempfile.TemporaryDirectory(prefix="moonanchor-bundle-") as temp:
        temp_pak = Path(temp) / "package.pak"
        try:
            patch_pak = build_patch_pak(staged, temp_pak, repak)
        except PatchPakError as exc:
            raise BundleError(f"cannot package bundle patch pak: {exc}") from exc
        try:
            pak_data = temp_pak.read_bytes()
        except OSError as exc:
            raise BundleError(
                f"cannot read built patch pak: {exc}"
            ) from exc
        if len(pak_data) != patch_pak.size or _sha256(pak_data) != patch_pak.sha256:
            raise BundleError("built patch pak failed bundle integrity check")
        if len(pak_data) > _MAX_PAK_BYTES:
            raise BundleError(
                "built patch pak is too large for a mod bundle"
            )
        source_metadata = []
        source_payload_metadata = []
        source_members: dict[str, bytes] = {}
        for name, data in source_files:
            archive_path = f"source/files/{name}"
            source_members[archive_path] = data
            source_metadata.append(
                {
                    "path": archive_path,
                    "sha256": _sha256(data),
                    "size": len(data),
                }
            )
        for name, data in source_payloads:
            archive_path = f"source/payloads/{name}"
            source_members[archive_path] = data
            source_payload_metadata.append(
                {
                    "path": archive_path,
                    "sha256": _sha256(data),
                    "size": len(data),
                }
            )
        source_document: dict[str, object] = {
            "manifest": {
                "path": "source/manifest.json",
                "sha256": _sha256(manifest_raw),
                "size": len(manifest_raw),
            },
            "files": source_metadata,
        }
        if format_version == PAYLOADS_FORMAT_VERSION:
            source_document["payloads"] = source_payload_metadata
        metadata = {
            "bundle_version": BUNDLE_FORMAT_VERSION,
            "mod_id": staged.mod_id,
            "profile": BUNDLE_PROFILE,
            "manifest_format_version": staged.format_version,
            "pak": {
                "path": f"payload/{staged.mod_id}.pak",
                "sha256": patch_pak.sha256,
                "size": len(pak_data),
                "version": patch_pak.pak_version,
                "mount_point": patch_pak.mount_point,
            },
            "source": source_document,
        }
        metadata_bytes = (
            json.dumps(metadata, indent=2, sort_keys=True, ensure_ascii=False)
            + "\n"
        ).encode("utf-8")
        if len(metadata_bytes) > _MAX_BUNDLE_JSON_BYTES:
            raise BundleError("bundle metadata is too large")
        members: dict[str, bytes] = {
            "bundle.json": metadata_bytes,
            f"payload/{staged.mod_id}.pak": pak_data,
            "source/manifest.json": manifest_raw,
            **source_members,
        }
        try:
            staging = tempfile.TemporaryDirectory(
                prefix=".moonanchor-bundle-", dir=output.parent
            )
        except OSError as exc:
            raise BundleError(
                f"cannot create temporary bundle directory: {exc}"
            ) from exc
        with staging as staging_dir:
            temp_path = Path(staging_dir) / "bundle.tmp"
            try:
                try:
                    _write_archive(temp_path, members)
                    archive_hasher = hashlib.sha256()
                    archive_size = 0
                    with temp_path.open("rb") as handle:
                        while True:
                            chunk = handle.read(1024 * 1024)
                            if not chunk:
                                break
                            archive_size += len(chunk)
                            archive_hasher.update(chunk)
                    archive_sha256 = archive_hasher.hexdigest()
                except (OSError, ValueError, RuntimeError, RecursionError) as exc:
                    raise BundleError(
                        f"cannot write mod bundle: {exc}"
                    ) from exc
                if archive_size > _MAX_ARCHIVE_BYTES:
                    raise BundleError("mod bundle is too large")
                _publish_no_overwrite(temp_path, output)
            except BundleError:
                raise
            except OSError as exc:
                raise BundleError(f"cannot write mod bundle: {exc}") from exc
    return ModBundle(
        path=output,
        mod_id=staged.mod_id,
        manifest_format_version=staged.format_version,
        profile=BUNDLE_PROFILE,
        pak_path=f"payload/{staged.mod_id}.pak",
        pak_sha256=patch_pak.sha256,
        pak_size=len(pak_data),
        pak_version=patch_pak.pak_version,
        mount_point=patch_pak.mount_point,
        archive_sha256=archive_sha256,
        archive_size=archive_size,
        source_manifest_path="source/manifest.json",
        source_manifest_sha256=_sha256(manifest_raw),
        source_manifest_size=len(manifest_raw),
        source_files=tuple(
            BundleSourceFile(
                path=item["path"],
                sha256=item["sha256"],
                size=item["size"],
            )
            for item in source_metadata
        ),
        source_payloads=tuple(
            BundleSourceFile(
                path=item["path"],
                sha256=item["sha256"],
                size=item["size"],
            )
            for item in source_payload_metadata
        ),
        pak_data=pak_data,
    )


def verify_mod_bundle(bundle: ModBundle, repak: RepakCli) -> InstallPayload:
    """Re-verify a loaded bundle's pak with ``repak`` and build a payload."""
    if not isinstance(bundle, ModBundle):
        raise BundleError("bundle must be a ModBundle")
    if not isinstance(repak, RepakCli):
        raise BundleError("repak backend must be a RepakCli")
    if not isinstance(bundle.pak_data, bytes):
        raise BundleError("bundle pak payload is invalid")
    if (
        not _SHA256_RE.fullmatch(bundle.pak_sha256)
        or not _is_int(bundle.pak_size)
        or bundle.pak_size < 0
        or len(bundle.pak_data) != bundle.pak_size
        or _sha256(bundle.pak_data) != bundle.pak_sha256
    ):
        raise BundleError("bundle pak payload failed integrity check")
    with tempfile.TemporaryDirectory(prefix="moonanchor-bundle-verify-") as temp:
        pak_path = Path(temp) / "package.pak"
        try:
            pak_path.write_bytes(bundle.pak_data)
        except OSError as exc:
            raise BundleError(f"cannot prepare bundle pak verification: {exc}") from exc
        try:
            patch_pak = verify_patch_pak(
                pak_path,
                repak,
                mod_id=bundle.mod_id,
                version=bundle.pak_version,
                mount_point=bundle.mount_point,
            )
        except PatchPakError as exc:
            raise BundleError(f"bundle pak verification failed: {exc}") from exc
        if (
            patch_pak.mod_id != bundle.mod_id
            or patch_pak.sha256 != bundle.pak_sha256
            or patch_pak.size != bundle.pak_size
        ):
            raise BundleError("bundle pak metadata changed after verification")
        try:
            return patch_pak_install_payload(patch_pak)
        except PatchPakError as exc:
            raise BundleError(f"cannot prepare bundle install payload: {exc}") from exc


__all__ = [
    "BUNDLE_FORMAT_VERSION",
    "BUNDLE_PROFILE",
    "BUNDLE_SUFFIX",
    "BundleError",
    "BundleSourceFile",
    "ModBundle",
    "build_mod_bundle",
    "load_mod_bundle",
    "verify_mod_bundle",
]
