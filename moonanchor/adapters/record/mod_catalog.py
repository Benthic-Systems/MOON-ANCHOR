"""Static mod catalog for portable Record .moonmod bundles.

Catalogs are deterministic JSON metadata files that describe bundle artifacts
without granting trust or downloading content. Verifying a catalog checks the
referenced local bundle files, their checksums and sizes, and their internal
metadata against the catalog entries. Installation still performs the full
bundle validation and repak pak verification.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from urllib.parse import urlsplit

from ...contracts import is_platform_root_system_link, validate_mod_id
from ...manifest import SUPPORTED_FORMAT_VERSIONS
from .bundle import (
    BUNDLE_FORMAT_VERSION,
    BUNDLE_PROFILE,
    BUNDLE_SUFFIX,
    BundleError,
    ModBundle,
    load_mod_bundle,
)


class ModCatalogError(ValueError):
    """Raised when a mod catalog cannot be built, loaded, or verified."""


MOD_CATALOG_FORMAT_VERSION = 1
_MAX_CATALOG_BYTES = 4 * 1024 * 1024
_MAX_ENTRIES = 1000
_MAX_URL_LENGTH = 2048
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_RELATIVE_SEGMENT_RE = re.compile(r"[A-Za-z0-9._-]+\Z")
_RESERVED_NAME_RE = re.compile(
    r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])\Z",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ModCatalogEntry:
    """One catalogued bundle entry with integrity metadata."""

    mod_id: str
    profile: str
    bundle_format_version: int
    manifest_format_version: str
    url: str
    bundle_sha256: str
    bundle_size: int
    pak_sha256: str
    pak_size: int
    pak_version: str
    mount_point: str
    source_manifest_sha256: str
    source_manifest_size: int
    source_file_count: int

    @property
    def is_remote(self) -> bool:
        return self.url.startswith("https://")

    def to_json_object(self) -> dict[str, object]:
        return {
            "mod_id": self.mod_id,
            "profile": self.profile,
            "bundle_format_version": self.bundle_format_version,
            "manifest_format_version": self.manifest_format_version,
            "bundle": {
                "path": self.url,
                "sha256": self.bundle_sha256,
                "size": self.bundle_size,
            },
            "pak": {
                "sha256": self.pak_sha256,
                "size": self.pak_size,
                "version": self.pak_version,
                "mount_point": self.mount_point,
            },
            "source": {
                "manifest_sha256": self.source_manifest_sha256,
                "manifest_size": self.source_manifest_size,
                "file_count": self.source_file_count,
            },
        }


@dataclass(frozen=True)
class ModCatalog:
    """A loaded, schema-validated static mod catalog."""

    path: Path
    format_version: int
    profile: str
    entries: tuple[ModCatalogEntry, ...]

    def to_json_object(self) -> dict[str, object]:
        return {
            "catalog_format_version": self.format_version,
            "profile": self.profile,
            "entries": [entry.to_json_object() for entry in self.entries],
        }


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_link(path: Path) -> bool:
    try:
        return path.is_symlink() or path.is_junction()
    except OSError as exc:
        raise ModCatalogError(f"cannot inspect path {path}: {exc}") from exc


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
            raise ModCatalogError(f"{label} must not traverse or be a link: {path}")


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    try:
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                digest.update(chunk)
    except OSError as exc:
        raise ModCatalogError(f"cannot read bundle {path}: {exc}") from exc
    return digest.hexdigest(), size


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ModCatalogError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    raise ModCatalogError(f"unsupported JSON constant: {value}")


def _read_catalog_object(path: Path) -> dict[str, object]:
    _assert_no_link_components(path, "mod catalog")
    if _is_link(path):
        raise ModCatalogError(f"mod catalog must not be a link: {path}")
    try:
        info = path.stat()
    except OSError as exc:
        raise ModCatalogError(f"cannot inspect mod catalog {path}: {exc}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise ModCatalogError(f"mod catalog must be a regular file: {path}")
    if info.st_size > _MAX_CATALOG_BYTES:
        raise ModCatalogError("mod catalog JSON exceeds 4 MiB")
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise ModCatalogError(f"cannot open mod catalog {path}: {exc}") from exc
    try:
        with os.fdopen(descriptor, "rb") as handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode):
                raise ModCatalogError(
                    f"mod catalog must be a regular file: {path}"
                )
            if opened.st_size > _MAX_CATALOG_BYTES:
                raise ModCatalogError("mod catalog JSON exceeds 4 MiB")
            raw = handle.read(_MAX_CATALOG_BYTES + 1)
    except OSError as exc:
        raise ModCatalogError(f"cannot read mod catalog {path}: {exc}") from exc
    if len(raw) > _MAX_CATALOG_BYTES:
        raise ModCatalogError("mod catalog JSON exceeds 4 MiB")
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ModCatalogError("mod catalog JSON is not valid UTF-8") from exc
    try:
        value = json.loads(
            decoded,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except ModCatalogError:
        raise
    except RecursionError as exc:
        raise ModCatalogError("mod catalog JSON nesting is too deep") from exc
    except json.JSONDecodeError as exc:
        raise ModCatalogError(
            f"mod catalog JSON is malformed: {exc.msg}"
        ) from exc
    except ValueError as exc:
        raise ModCatalogError(f"mod catalog JSON is invalid: {exc}") from exc
    if not isinstance(value, dict):
        raise ModCatalogError("mod catalog JSON must be an object")
    return value


def _validate_sha256(value: object, label: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise ModCatalogError(f"{label} must be a lowercase SHA-256 hex digest")
    return value


def _validate_size(value: object, label: str, *, positive: bool = False) -> int:
    if not _is_int(value) or value < 0 or (positive and value == 0):
        raise ModCatalogError(f"{label} must be a non-negative integer")
    return value


def _validate_bundle_url(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > _MAX_URL_LENGTH:
        raise ModCatalogError("bundle path must be a non-empty string")
    if "\x00" in value or "\\" in value or value != value.strip():
        raise ModCatalogError("bundle path contains unsafe characters")
    if value.startswith("https://"):
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
        ):
            raise ModCatalogError("bundle URL must be a plain https URL")
        if not parsed.path.lower().endswith(BUNDLE_SUFFIX):
            raise ModCatalogError("bundle URL must end with .moonmod")
        return value
    if "://" in value or value.startswith("/") or ":" in value.split("/", 1)[0]:
        raise ModCatalogError("bundle path must be relative or https")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or any(part in ("", ".", "..") for part in path.parts)
        or not path.parts
    ):
        raise ModCatalogError("bundle path must not escape or use empty segments")
    for part in path.parts:
        if (
            _RELATIVE_SEGMENT_RE.fullmatch(part) is None
            or _RESERVED_NAME_RE.fullmatch(part.split(".", 1)[0])
        ):
            raise ModCatalogError("bundle path contains an unsafe segment")
    if not value.lower().endswith(BUNDLE_SUFFIX):
        raise ModCatalogError("bundle path must end with .moonmod")
    return value


def _require_exact_keys(
    value: object, expected: set[str], label: str
) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ModCatalogError(f"{label} must be an object")
    if set(value) != expected:
        raise ModCatalogError(
            f"{label} must contain exactly: {', '.join(sorted(expected))}"
        )
    return value


def _parse_entry(value: object, index: int) -> ModCatalogEntry:
    label = f"entry {index}"
    entry = _require_exact_keys(
        value,
        {
            "mod_id",
            "profile",
            "bundle_format_version",
            "manifest_format_version",
            "bundle",
            "pak",
            "source",
        },
        label,
    )
    mod_id = entry["mod_id"]
    if not isinstance(mod_id, str):
        raise ModCatalogError(f"{label} has an invalid mod_id")
    try:
        validate_mod_id(mod_id)
    except Exception as exc:
        raise ModCatalogError(f"{label} has an invalid mod_id") from exc
    profile = entry["profile"]
    if profile != BUNDLE_PROFILE:
        raise ModCatalogError(
            f"{label} profile must be {BUNDLE_PROFILE!r}"
        )
    bundle_version = entry["bundle_format_version"]
    if not _is_int(bundle_version) or bundle_version != BUNDLE_FORMAT_VERSION:
        raise ModCatalogError(
            f"{label} bundle_format_version must be {BUNDLE_FORMAT_VERSION}"
        )
    manifest_version = entry["manifest_format_version"]
    if manifest_version not in SUPPORTED_FORMAT_VERSIONS:
        raise ModCatalogError(
            f"{label} manifest_format_version is unsupported"
        )
    bundle = _require_exact_keys(
        entry["bundle"], {"path", "sha256", "size"}, f"{label} bundle"
    )
    url = _validate_bundle_url(bundle["path"])
    bundle_sha = _validate_sha256(
        bundle["sha256"], f"{label} bundle sha256"
    )
    bundle_size = _validate_size(
        bundle["size"], f"{label} bundle size", positive=True
    )
    pak = _require_exact_keys(
        entry["pak"],
        {"sha256", "size", "version", "mount_point"},
        f"{label} pak",
    )
    pak_sha = _validate_sha256(pak["sha256"], f"{label} pak sha256")
    pak_size = _validate_size(
        pak["size"], f"{label} pak size", positive=True
    )
    pak_version = pak["version"]
    mount_point = pak["mount_point"]
    if not isinstance(pak_version, str) or not pak_version.strip():
        raise ModCatalogError(f"{label} pak version must be a string")
    if (
        not isinstance(mount_point, str)
        or not mount_point
        or "\x00" in mount_point
    ):
        raise ModCatalogError(f"{label} pak mount_point must be a string")
    source = _require_exact_keys(
        entry["source"],
        {"manifest_sha256", "manifest_size", "file_count"},
        f"{label} source",
    )
    source_manifest_sha = _validate_sha256(
        source["manifest_sha256"], f"{label} source manifest sha256"
    )
    source_manifest_size = _validate_size(
        source["manifest_size"],
        f"{label} source manifest size",
        positive=True,
    )
    source_file_count = _validate_size(
        source["file_count"], f"{label} source file count"
    )
    if source_file_count < 1 or source_file_count > 100:
        raise ModCatalogError(
            f"{label} source file_count must be between 1 and 100"
        )
    return ModCatalogEntry(
        mod_id=mod_id,
        profile=profile,
        bundle_format_version=bundle_version,
        manifest_format_version=manifest_version,
        url=url,
        bundle_sha256=bundle_sha,
        bundle_size=bundle_size,
        pak_sha256=pak_sha,
        pak_size=pak_size,
        pak_version=pak_version,
        mount_point=mount_point,
        source_manifest_sha256=source_manifest_sha,
        source_manifest_size=source_manifest_size,
        source_file_count=source_file_count,
    )


def _parse_catalog_object(
    value: dict[str, object],
) -> tuple[int, str, tuple[ModCatalogEntry, ...]]:
    top = _require_exact_keys(
        value,
        {"catalog_format_version", "profile", "entries"},
        "mod catalog",
    )
    version = top["catalog_format_version"]
    if not _is_int(version) or version != MOD_CATALOG_FORMAT_VERSION:
        raise ModCatalogError(
            f"unsupported catalog_format_version: {version!r}"
        )
    profile = top["profile"]
    if profile != BUNDLE_PROFILE:
        raise ModCatalogError("mod catalog profile must be 'record.pc'")
    raw_entries = top["entries"]
    if (
        not isinstance(raw_entries, list)
        or not 1 <= len(raw_entries) <= _MAX_ENTRIES
    ):
        raise ModCatalogError(
            f"entries must contain 1 to {_MAX_ENTRIES} entries"
        )
    entries: list[ModCatalogEntry] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    for index, raw in enumerate(raw_entries, start=1):
        entry = _parse_entry(raw, index)
        if entry.mod_id in seen_ids:
            raise ModCatalogError(
                f"duplicate mod_id in catalog: {entry.mod_id!r}"
            )
        if entry.url in seen_urls:
            raise ModCatalogError(
                f"duplicate bundle path in catalog: {entry.url!r}"
            )
        seen_ids.add(entry.mod_id)
        seen_urls.add(entry.url)
        entries.append(entry)
    if tuple(sorted(entries, key=lambda item: item.mod_id)) != tuple(entries):
        raise ModCatalogError(
            "catalog entries must be sorted by mod_id"
        )
    return version, profile, tuple(entries)


def load_mod_catalog(path: str | os.PathLike[str]) -> ModCatalog:
    """Load and strictly validate a static mod catalog JSON file."""
    if not isinstance(path, (str, os.PathLike)):
        raise ModCatalogError("catalog path must be a path")
    catalog_path = Path(path)
    value = _read_catalog_object(catalog_path)
    version, profile, entries = _parse_catalog_object(value)
    return ModCatalog(
        path=catalog_path,
        format_version=version,
        profile=profile,
        entries=entries,
    )


def _entry_from_bundle(
    bundle: ModBundle, bundle_path: Path, output_parent: Path
) -> ModCatalogEntry:
    try:
        relative = bundle_path.resolve().relative_to(
            output_parent.resolve()
        ).as_posix()
    except ValueError as exc:
        raise ModCatalogError(
            f"bundle must live inside the catalog output directory: {bundle_path}"
        ) from exc
    url = _validate_bundle_url(relative)
    if bundle.profile != BUNDLE_PROFILE:
        raise ModCatalogError(
            f"unsupported bundle profile for catalog: {bundle.profile!r}"
        )
    return ModCatalogEntry(
        mod_id=bundle.mod_id,
        profile=bundle.profile,
        bundle_format_version=BUNDLE_FORMAT_VERSION,
        manifest_format_version=bundle.manifest_format_version,
        url=url,
        bundle_sha256=bundle.archive_sha256,
        bundle_size=bundle.archive_size,
        pak_sha256=bundle.pak_sha256,
        pak_size=bundle.pak_size,
        pak_version=bundle.pak_version,
        mount_point=bundle.mount_point,
        source_manifest_sha256=bundle.source_manifest_sha256,
        source_manifest_size=bundle.source_manifest_size,
        source_file_count=len(bundle.source_files),
    )


def _serialize_catalog(catalog: ModCatalog) -> bytes:
    data = (
        json.dumps(
            catalog.to_json_object(),
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
        )
        + "\n"
    ).encode("utf-8")
    if len(data) > _MAX_CATALOG_BYTES:
        raise ModCatalogError("mod catalog JSON exceeds 4 MiB")
    return data


def build_mod_catalog(
    bundle_paths: list[str | os.PathLike[str]]
    | tuple[str | os.PathLike[str], ...],
    output_path: str | os.PathLike[str],
) -> ModCatalog:
    """Build a deterministic catalog from local .moonmod bundles.

    Bundle paths are relative to the catalog output directory in the emitted
    catalog. Existing catalog outputs are never overwritten.
    """
    if not isinstance(bundle_paths, (list, tuple)) or not bundle_paths:
        raise ModCatalogError("at least one bundle path is required")
    if len(bundle_paths) > _MAX_ENTRIES:
        raise ModCatalogError(f"catalog supports at most {_MAX_ENTRIES} entries")
    if not isinstance(output_path, (str, os.PathLike)):
        raise ModCatalogError("catalog output must be a path")
    output = Path(output_path)
    _assert_no_link_components(output, "catalog output")
    try:
        if output.exists() or output.is_symlink():
            raise ModCatalogError(f"catalog output already exists: {output}")
        output_parent = output.parent
        if not output_parent.is_dir():
            raise ModCatalogError(
                f"catalog output directory does not exist: {output_parent}"
            )
    except OSError as exc:
        raise ModCatalogError(f"cannot inspect catalog output: {exc}") from exc
    entries: list[ModCatalogEntry] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    for raw_path in bundle_paths:
        if not isinstance(raw_path, (str, os.PathLike)):
            raise ModCatalogError("bundle paths must be path values")
        bundle_path = Path(raw_path)
        try:
            bundle = load_mod_bundle(bundle_path)
        except BundleError as exc:
            raise ModCatalogError(
                f"invalid bundle {bundle_path}: {exc}"
            ) from exc
        entry = _entry_from_bundle(bundle, bundle_path, output_parent)
        if entry.mod_id in seen_ids:
            raise ModCatalogError(
                f"duplicate mod_id in catalog input: {entry.mod_id!r}"
            )
        if entry.url in seen_urls:
            raise ModCatalogError(
                f"duplicate bundle path in catalog input: {entry.url!r}"
            )
        seen_ids.add(entry.mod_id)
        seen_urls.add(entry.url)
        entries.append(entry)
    entries.sort(key=lambda item: item.mod_id)
    catalog = ModCatalog(
        path=output,
        format_version=MOD_CATALOG_FORMAT_VERSION,
        profile=BUNDLE_PROFILE,
        entries=tuple(entries),
    )
    data = _serialize_catalog(catalog)
    try:
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_BINARY", 0)
        )
        descriptor = os.open(output, flags, 0o644)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            try:
                output.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    except FileExistsError as exc:
        raise ModCatalogError(
            f"catalog output already exists: {output}"
        ) from exc
    except OSError as exc:
        raise ModCatalogError(f"cannot write catalog output: {exc}") from exc
    return catalog


def _resolve_local_bundle(root: Path, entry: ModCatalogEntry) -> Path:
    if entry.is_remote:
        raise ModCatalogError(
            f"cannot verify remote catalog entry locally: {entry.url}"
        )
    relative = PurePosixPath(entry.url)
    candidate = root.joinpath(*relative.parts)
    _assert_no_link_components(candidate, "catalog bundle")
    try:
        resolved_root = root.resolve()
        resolved = candidate.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise ModCatalogError(f"cannot resolve bundle path: {exc}") from exc
    if not resolved.is_relative_to(resolved_root):
        raise ModCatalogError(
            f"catalog bundle escapes bundle directory: {entry.url}"
        )
    return resolved


def verify_mod_catalog(
    catalog: ModCatalog,
    bundle_dir: str | os.PathLike[str] | None = None,
) -> tuple[ModCatalogEntry, ...]:
    """Verify local catalog bundles, checksums, sizes and metadata."""
    if not isinstance(catalog, ModCatalog):
        raise ModCatalogError("catalog must be a ModCatalog")
    root = catalog.path.parent if bundle_dir is None else Path(bundle_dir)
    root = Path(root)
    verified: list[ModCatalogEntry] = []
    for entry in catalog.entries:
        bundle_path = _resolve_local_bundle(root, entry)
        try:
            info = bundle_path.stat()
        except OSError as exc:
            raise ModCatalogError(
                f"cannot inspect catalog bundle {entry.url}: {exc}"
            ) from exc
        if not stat.S_ISREG(info.st_mode):
            raise ModCatalogError(
                f"catalog bundle must be a regular file: {entry.url}"
            )
        if info.st_size != entry.bundle_size:
            raise ModCatalogError(
                f"bundle size mismatch for {entry.url}: "
                f"expected {entry.bundle_size}, got {info.st_size}"
            )
        digest, size = _sha256_file(bundle_path)
        if digest != entry.bundle_sha256 or size != entry.bundle_size:
            raise ModCatalogError(
                f"bundle checksum mismatch for {entry.url}: "
                f"expected {entry.bundle_sha256}, got {digest}"
            )
        try:
            bundle = load_mod_bundle(bundle_path)
        except BundleError as exc:
            raise ModCatalogError(
                f"catalog bundle {entry.url} failed validation: {exc}"
            ) from exc
        actual = _entry_from_bundle(bundle, bundle_path, root)
        if actual.mod_id != entry.mod_id:
            raise ModCatalogError(
                f"bundle mod_id mismatch for {entry.url}: "
                f"expected {entry.mod_id!r}, got {actual.mod_id!r}"
            )
        for field in (
            "profile",
            "bundle_format_version",
            "manifest_format_version",
            "bundle_sha256",
            "bundle_size",
            "pak_sha256",
            "pak_size",
            "pak_version",
            "mount_point",
            "source_manifest_sha256",
            "source_manifest_size",
            "source_file_count",
        ):
            if getattr(actual, field) != getattr(entry, field):
                raise ModCatalogError(
                    f"catalog metadata mismatch for {entry.url}: {field}"
                )
        verified.append(entry)
    return tuple(verified)


__all__ = [
    "MOD_CATALOG_FORMAT_VERSION",
    "ModCatalog",
    "ModCatalogEntry",
    "ModCatalogError",
    "build_mod_catalog",
    "load_mod_catalog",
    "verify_mod_catalog",
]
