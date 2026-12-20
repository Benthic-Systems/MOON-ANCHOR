"""Static mod catalog for portable Record .moonmod bundles.

Catalogs are deterministic JSON metadata files that describe bundle artifacts
without granting trust or downloading content. Verifying a catalog checks the
referenced local bundle files, their checksums and sizes, and their internal
metadata against the catalog entries. Installation still performs the full
bundle validation and repak pak verification.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
from html import escape as _escape_html
import http.client
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import ssl
import stat
import tempfile
import unicodedata
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import urljoin, urlsplit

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


MOD_CATALOG_FORMAT_VERSION = 2
_SUPPORTED_CATALOG_FORMAT_VERSIONS = (1, 2)
_MAX_CATALOG_BYTES = 4 * 1024 * 1024
_MAX_ENTRIES = 1000
_MAX_URL_LENGTH = 2048
_MAX_BUNDLE_BYTES = 256 * 1024 * 1024
_DOWNLOAD_TIMEOUT = 60.0
_DOWNLOAD_CHUNK_SIZE = 64 * 1024
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_RELATIVE_SEGMENT_RE = re.compile(r"[A-Za-z0-9._-]+\Z")
_RESERVED_NAME_RE = re.compile(
    r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])\Z",
    re.IGNORECASE,
)


_MAX_DISPLAY_NAME = 120
_MAX_DISPLAY_DESCRIPTION = 500
_MAX_DISPLAY_AUTHOR = 100
_MAX_DISPLAY_VERSION = 32
_MAX_DISPLAY_HOMEPAGE = 2048
_MAX_DISPLAY_TAGS = 10
_MAX_DISPLAY_TAG = 32
_MAX_PAGE_TITLE = 200
_MAX_CATALOG_PAGE_BYTES = 8 * 1024 * 1024
_DISPLAY_FIELDS = frozenset(
    {"name", "description", "author", "version", "homepage", "tags"}
)


def _validate_display_text(value: object, label: str, max_length: int) -> str:
    if not isinstance(value, str):
        raise ModCatalogError(f"{label} must be a string")
    if not value or value != value.strip():
        raise ModCatalogError(
            f"{label} must be non-empty without outer whitespace"
        )
    if len(value) > max_length:
        raise ModCatalogError(f"{label} exceeds {max_length} characters")
    if any(
        unicodedata.category(char) in ("Cc", "Cf", "Cs", "Zl", "Zp")
        for char in value
    ):
        raise ModCatalogError(f"{label} contains control characters")
    return value


def _validate_display_homepage(value: object) -> str:
    if not isinstance(value, str):
        raise ModCatalogError("display homepage must be a string")
    if (
        not value
        or value != value.strip()
        or len(value) > _MAX_DISPLAY_HOMEPAGE
    ):
        raise ModCatalogError(
            "display homepage must be a non-empty URL of at most "
            f"{_MAX_DISPLAY_HOMEPAGE} characters"
        )
    if any(ord(char) <= 0x20 or ord(char) == 0x7F for char in value):
        raise ModCatalogError("display homepage contains unsafe characters")
    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        raise ModCatalogError("display homepage is not a valid URL") from exc
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise ModCatalogError(
            "display homepage must be a plain https URL without credentials "
            "or a fragment"
        )
    return value


@dataclass(frozen=True)
class ModCatalogDisplay:
    """Optional human-readable metadata for a catalog entry."""

    name: str
    description: str | None = None
    author: str | None = None
    version: str | None = None
    homepage: str | None = None
    tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _validate_display_text(self.name, "display name", _MAX_DISPLAY_NAME)
        if self.description is not None:
            _validate_display_text(
                self.description,
                "display description",
                _MAX_DISPLAY_DESCRIPTION,
            )
        if self.author is not None:
            _validate_display_text(
                self.author, "display author", _MAX_DISPLAY_AUTHOR
            )
        if self.version is not None:
            _validate_display_text(
                self.version, "display version", _MAX_DISPLAY_VERSION
            )
        if self.homepage is not None:
            _validate_display_homepage(self.homepage)
        if not isinstance(self.tags, (list, tuple)):
            raise ModCatalogError("display tags must be a list of strings")
        tags = tuple(self.tags)
        if len(tags) > _MAX_DISPLAY_TAGS:
            raise ModCatalogError(
                f"display tags must contain at most {_MAX_DISPLAY_TAGS} items"
            )
        seen_tags: set[str] = set()
        for tag in tags:
            _validate_display_text(tag, "display tag", _MAX_DISPLAY_TAG)
            folded = tag.casefold()
            if folded in seen_tags:
                raise ModCatalogError(f"duplicate display tag: {tag!r}")
            seen_tags.add(folded)
        object.__setattr__(self, "tags", tags)

    def to_json_object(self) -> dict[str, object]:
        result: dict[str, object] = {"name": self.name}
        if self.description is not None:
            result["description"] = self.description
        if self.author is not None:
            result["author"] = self.author
        if self.version is not None:
            result["version"] = self.version
        if self.homepage is not None:
            result["homepage"] = self.homepage
        if self.tags:
            result["tags"] = list(self.tags)
        return result


def _parse_display(value: object, label: str) -> ModCatalogDisplay:
    if not isinstance(value, dict):
        raise ModCatalogError(f"{label} must be an object")
    unknown = set(value) - _DISPLAY_FIELDS
    if unknown:
        raise ModCatalogError(
            f"{label} has unknown field(s): {', '.join(sorted(unknown))}"
        )
    if "name" not in value:
        raise ModCatalogError(f"{label} is missing 'name'")
    for field in ("description", "author", "version", "homepage"):
        if field in value and value[field] is None:
            raise ModCatalogError(f"{label} {field} must be a string")
    if "tags" in value:
        tags_raw = value["tags"]
        if (
            not isinstance(tags_raw, list)
            or not 1 <= len(tags_raw) <= _MAX_DISPLAY_TAGS
        ):
            raise ModCatalogError(
                f"{label} tags must contain 1 to {_MAX_DISPLAY_TAGS} items"
            )
        tags = tuple(tags_raw)
    else:
        tags = ()
    return ModCatalogDisplay(
        name=value["name"],
        description=value["description"] if "description" in value else None,
        author=value["author"] if "author" in value else None,
        version=value["version"] if "version" in value else None,
        homepage=value["homepage"] if "homepage" in value else None,
        tags=tags,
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
    display: ModCatalogDisplay | None = None

    def __post_init__(self) -> None:
        if self.display is not None and not isinstance(
            self.display, ModCatalogDisplay
        ):
            raise ModCatalogError(
                "catalog entry display must be a ModCatalogDisplay"
            )

    @property
    def is_remote(self) -> bool:
        return self.url.startswith("https://")

    def to_json_object(self) -> dict[str, object]:
        result: dict[str, object] = {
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
        if self.display is not None:
            result["display"] = self.display.to_json_object()
        return result


@dataclass(frozen=True)
class ModCatalog:
    """A loaded, schema-validated static mod catalog.

    `path` is set for a local catalog file; `source_url` is set when the
    catalog itself was loaded from an https URL. Relative entry paths in a
    remote catalog resolve against `source_url`.
    """

    path: Path | None
    format_version: int
    profile: str
    entries: tuple[ModCatalogEntry, ...]
    source_url: str | None = None

    @property
    def location(self) -> str:
        """Display the catalog path or source URL."""
        if self.source_url is not None:
            return self.source_url
        if self.path is None:
            return "(unknown)"
        return str(self.path)

    @property
    def is_remote(self) -> bool:
        return self.source_url is not None

    def to_json_object(self) -> dict[str, object]:
        return {
            "catalog_format_version": self.format_version,
            "profile": self.profile,
            "entries": [entry.to_json_object() for entry in self.entries],
        }

    def entry(self, mod_id: str) -> ModCatalogEntry:
        """Return the catalog entry for *mod_id* or raise ModCatalogError."""
        if not isinstance(mod_id, str):
            raise ModCatalogError("mod_id must be a string")
        for entry in self.entries:
            if entry.mod_id == mod_id:
                return entry
        raise ModCatalogError(f"mod id not found in catalog: {mod_id!r}")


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


def _decode_json_object(raw: bytes, label: str) -> dict[str, object]:
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ModCatalogError(f"{label} JSON is not valid UTF-8") from exc
    try:
        value = json.loads(
            decoded,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except ModCatalogError:
        raise
    except RecursionError as exc:
        raise ModCatalogError(f"{label} JSON nesting is too deep") from exc
    except json.JSONDecodeError as exc:
        raise ModCatalogError(
            f"{label} JSON is malformed: {exc.msg}"
        ) from exc
    except ValueError as exc:
        raise ModCatalogError(f"{label} JSON is invalid: {exc}") from exc
    if not isinstance(value, dict):
        raise ModCatalogError(f"{label} JSON must be an object")
    return value


def _read_json_object(path: Path, label: str) -> dict[str, object]:
    _assert_no_link_components(path, label)
    if _is_link(path):
        raise ModCatalogError(f"{label} must not be a link: {path}")
    try:
        info = path.stat()
    except OSError as exc:
        raise ModCatalogError(f"cannot inspect {label} {path}: {exc}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise ModCatalogError(f"{label} must be a regular file: {path}")
    if info.st_size > _MAX_CATALOG_BYTES:
        raise ModCatalogError(f"{label} JSON exceeds 4 MiB")
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise ModCatalogError(f"cannot open {label} {path}: {exc}") from exc
    try:
        with os.fdopen(descriptor, "rb") as handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode):
                raise ModCatalogError(
                    f"{label} must be a regular file: {path}"
                )
            if opened.st_size > _MAX_CATALOG_BYTES:
                raise ModCatalogError(f"{label} JSON exceeds 4 MiB")
            raw = handle.read(_MAX_CATALOG_BYTES + 1)
    except OSError as exc:
        raise ModCatalogError(f"cannot read {label} {path}: {exc}") from exc
    if len(raw) > _MAX_CATALOG_BYTES:
        raise ModCatalogError(f"{label} JSON exceeds 4 MiB")
    return _decode_json_object(raw, label)


def _validate_sha256(value: object, label: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise ModCatalogError(f"{label} must be a lowercase SHA-256 hex digest")
    return value


def _validate_size(value: object, label: str, *, positive: bool = False) -> int:
    if not _is_int(value) or value < 0 or (positive and value == 0):
        raise ModCatalogError(f"{label} must be a non-negative integer")
    return value


def _validate_https_url(
    value: object, label: str, *, suffix: str | None = None
) -> str:
    if not isinstance(value, str) or not value or len(value) > _MAX_URL_LENGTH:
        raise ModCatalogError(
            f"{label} must be a non-empty https URL"
        )
    if (
        value != value.strip()
        or "\\" in value
        or any(
            ord(char) <= 0x20
            or ord(char) == 0x7F
            or char in "\"<>^`{|}"
            for char in value
        )
    ):
        raise ModCatalogError(f"{label} contains unsafe characters")
    try:
        parsed = urlsplit(value)
        parsed.port
    except ValueError as exc:
        raise ModCatalogError(f"{label} is not a valid https URL") from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise ModCatalogError(
            f"{label} must be a plain https URL without credentials or a "
            "fragment"
        )
    if suffix is not None and not parsed.path.lower().endswith(suffix):
        raise ModCatalogError(f"{label} must end with {suffix}")
    return value


def _validate_catalog_url(value: object) -> str:
    return _validate_https_url(
        value, "catalog URL", suffix=".json"
    )


def _validate_bundle_url(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > _MAX_URL_LENGTH:
        raise ModCatalogError("bundle path must be a non-empty string")
    if "\x00" in value or "\\" in value or value != value.strip():
        raise ModCatalogError("bundle path contains unsafe characters")
    if value.startswith("https://"):
        return _validate_https_url(
            value, "bundle URL", suffix=BUNDLE_SUFFIX
        )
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


_ENTRY_FIELDS = frozenset(
    {
        "mod_id",
        "profile",
        "bundle_format_version",
        "manifest_format_version",
        "bundle",
        "pak",
        "source",
    }
)


def _parse_entry(
    value: object, index: int, *, allow_display: bool
) -> ModCatalogEntry:
    label = f"entry {index}"
    if not isinstance(value, dict):
        raise ModCatalogError(f"{label} must be an object")
    allowed = _ENTRY_FIELDS | ({"display"} if allow_display else set())
    keys = set(value)
    missing = _ENTRY_FIELDS - keys
    unknown = keys - allowed
    if missing or unknown:
        details: list[str] = []
        if missing:
            details.append("missing " + ", ".join(sorted(missing)))
        if unknown:
            details.append("unknown " + ", ".join(sorted(unknown)))
        raise ModCatalogError(f"{label} has " + "; ".join(details))
    entry = value
    display = (
        _parse_display(entry["display"], f"{label} display")
        if "display" in entry
        else None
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
    if bundle_size > _MAX_BUNDLE_BYTES:
        raise ModCatalogError(
            f"{label} bundle size exceeds {_MAX_BUNDLE_BYTES} bytes"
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
        display=display,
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
    if (
        not _is_int(version)
        or version not in _SUPPORTED_CATALOG_FORMAT_VERSIONS
    ):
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
        entry = _parse_entry(raw, index, allow_display=version >= 2)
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
    value = _read_json_object(catalog_path, "mod catalog")
    version, profile, entries = _parse_catalog_object(value)
    return ModCatalog(
        path=catalog_path,
        format_version=version,
        profile=profile,
        entries=entries,
    )


class _HttpsOnlyRedirectHandler(urlrequest.HTTPRedirectHandler):
    """Reject redirects that leave plain https URLs."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            target = urljoin(req.full_url, newurl)
        except ValueError as exc:
            raise ModCatalogError(
                "download redirect URL is invalid"
            ) from exc
        target = _validate_https_url(target, "download redirect URL")
        return super().redirect_request(
            req, fp, code, msg, headers, target
        )


def _build_https_opener() -> urlrequest.OpenerDirector:
    return urlrequest.build_opener(
        _HttpsOnlyRedirectHandler(),
        urlrequest.HTTPSHandler(context=ssl.create_default_context()),
    )


def _open_https(url: str, timeout: float):
    request = urlrequest.Request(
        url,
        headers={
            "Accept": "*/*",
            "Accept-Encoding": "identity",
            "User-Agent": "moonanchor-catalog",
        },
        method="GET",
    )
    return _build_https_opener().open(request, timeout=timeout)


def _response_header(response, name: str) -> str | None:
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return None
    value = getter(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ModCatalogError(f"download response has invalid {name}")
    return value


def _download_stream(
    url: str,
    handle,
    *,
    maximum: int,
    expected_size: int | None,
    label: str,
) -> tuple[str, int]:
    """Stream *url* into *handle* with strict HTTP, size, and hash checks."""
    digest = hashlib.sha256()
    total = 0
    declared_size: int | None = None
    response = None
    try:
        response = _open_https(url, _DOWNLOAD_TIMEOUT)
        status = getattr(response, "status", None)
        if status is None:
            getcode = getattr(response, "getcode", None)
            status = getcode() if callable(getcode) else None
        if status != 200:
            raise ModCatalogError(
                f"{label} download failed with HTTP status {status}: {url}"
            )
        final_url = url
        geturl = getattr(response, "geturl", None)
        if callable(geturl):
            final_url = geturl()
        if final_url != url:
            _validate_https_url(final_url, f"{label} download URL")
        encoding = _response_header(response, "Content-Encoding")
        if encoding is not None and encoding.strip().lower() not in (
            "",
            "identity",
        ):
            raise ModCatalogError(
                f"{label} download uses unsupported Content-Encoding: {url}"
            )
        declared_raw = _response_header(response, "Content-Length")
        if declared_raw is not None:
            text = declared_raw.strip()
            if not text.isdigit():
                raise ModCatalogError(
                    f"{label} download has invalid Content-Length: {url}"
                )
            declared_size = int(text)
            if declared_size > maximum:
                if expected_size is not None:
                    raise ModCatalogError(
                        f"{label} download size mismatch for {url}: "
                        f"expected {expected_size} bytes, server declared "
                        f"{declared_size}"
                    )
                raise ModCatalogError(
                    f"{label} download exceeds {maximum} bytes: {url}"
                )
            if (
                expected_size is not None
                and declared_size != expected_size
            ):
                raise ModCatalogError(
                    f"{label} download size mismatch for {url}: "
                    f"expected {expected_size} bytes, server declared "
                    f"{declared_size}"
                )
        while True:
            chunk = response.read(_DOWNLOAD_CHUNK_SIZE)
            if not chunk:
                break
            if not isinstance(chunk, (bytes, bytearray)):
                raise ModCatalogError(
                    f"{label} download returned invalid data: {url}"
                )
            total += len(chunk)
            if total > maximum:
                if expected_size is not None:
                    raise ModCatalogError(
                        f"{label} download size mismatch for {url}: "
                        f"expected {expected_size} bytes, server sent more"
                    )
                raise ModCatalogError(
                    f"{label} download exceeds {maximum} bytes: {url}"
                )
            digest.update(chunk)
            try:
                handle.write(chunk)
            except OSError as exc:
                raise ModCatalogError(
                    f"cannot write {label} download: {exc}"
                ) from exc
    except ModCatalogError:
        raise
    except urlerror.HTTPError as exc:
        try:
            exc.close()
        except OSError:
            pass
        raise ModCatalogError(
            f"failed to download {label} {url}: HTTP {exc.code}"
        ) from exc
    except (
        urlerror.URLError,
        OSError,
        TimeoutError,
        http.client.HTTPException,
        ValueError,
    ) as exc:
        raise ModCatalogError(
            f"failed to download {label} {url}: {exc}"
        ) from exc
    finally:
        if response is not None:
            close = getattr(response, "close", None)
            if callable(close):
                try:
                    close()
                except OSError:
                    pass
    if expected_size is not None and total != expected_size:
        raise ModCatalogError(
            f"{label} download size mismatch for {url}: "
            f"expected {expected_size} bytes, got {total}"
        )
    if declared_size is not None and total != declared_size:
        raise ModCatalogError(
            f"{label} download was truncated or changed: {url} "
            f"declared {declared_size} bytes, got {total}"
        )
    return digest.hexdigest(), total


def load_mod_catalog_url(url: str) -> ModCatalog:
    """Fetch and strictly validate a static catalog from an https URL."""
    catalog_url = _validate_catalog_url(url)
    buffer = io.BytesIO()
    _download_stream(
        catalog_url,
        buffer,
        maximum=_MAX_CATALOG_BYTES,
        expected_size=None,
        label="catalog",
    )
    value = _decode_json_object(buffer.getvalue(), "mod catalog")
    version, profile, entries = _parse_catalog_object(value)
    return ModCatalog(
        path=None,
        format_version=version,
        profile=profile,
        entries=entries,
        source_url=catalog_url,
    )


def _parse_metadata_object(
    value: dict[str, object],
) -> dict[str, ModCatalogDisplay]:
    if not value:
        raise ModCatalogError(
            "catalog metadata must contain at least one mod_id entry"
        )
    metadata: dict[str, ModCatalogDisplay] = {}
    for mod_id, raw_display in value.items():
        if not isinstance(mod_id, str):
            raise ModCatalogError(
                "catalog metadata keys must be mod_id strings"
            )
        try:
            validate_mod_id(mod_id)
        except Exception as exc:
            raise ModCatalogError(
                f"invalid mod_id in catalog metadata: {mod_id!r}"
            ) from exc
        metadata[mod_id] = _parse_display(
            raw_display, f"catalog metadata {mod_id!r}"
        )
    return metadata


def load_catalog_metadata(
    path: str | os.PathLike[str],
) -> dict[str, ModCatalogDisplay]:
    """Load strict sidecar display metadata keyed by mod_id."""
    if not isinstance(path, (str, os.PathLike)):
        raise ModCatalogError("catalog metadata path must be a path")
    value = _read_json_object(Path(path), "catalog metadata")
    return _parse_metadata_object(value)


def _entry_from_bundle(
    bundle: ModBundle,
    bundle_path: Path,
    output_parent: Path,
    *,
    display: ModCatalogDisplay | None = None,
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
        display=display,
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
    metadata: Mapping[str, ModCatalogDisplay] | None = None,
) -> ModCatalog:
    """Build a deterministic v2 catalog from local .moonmod bundles.

    Bundle paths are relative to the catalog output directory in the emitted
    catalog. Optional display metadata is keyed by mod_id and, when supplied,
    must cover every bundle and reference no unknown mod ids. Existing catalog
    outputs are never overwritten.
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
    display_metadata: dict[str, ModCatalogDisplay] | None = None
    if metadata is not None:
        if not isinstance(metadata, Mapping) or not metadata:
            raise ModCatalogError(
                "catalog metadata must be a non-empty mapping of mod_id to "
                "ModCatalogDisplay"
            )
        display_metadata = {}
        for mod_id, display in metadata.items():
            if not isinstance(mod_id, str):
                raise ModCatalogError(
                    "catalog metadata keys must be mod_id strings"
                )
            try:
                validate_mod_id(mod_id)
            except Exception as exc:
                raise ModCatalogError(
                    f"invalid mod_id in catalog metadata: {mod_id!r}"
                ) from exc
            if not isinstance(display, ModCatalogDisplay):
                raise ModCatalogError(
                    f"catalog metadata for {mod_id!r} must be a "
                    "ModCatalogDisplay"
                )
            display_metadata[mod_id] = display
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
        display = (
            display_metadata.get(bundle.mod_id)
            if display_metadata is not None
            else None
        )
        entry = _entry_from_bundle(
            bundle, bundle_path, output_parent, display=display
        )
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
    if display_metadata is not None:
        bundled_ids = {entry.mod_id for entry in entries}
        missing_metadata = sorted(bundled_ids - set(display_metadata))
        if missing_metadata:
            raise ModCatalogError(
                "catalog metadata is missing mod_id(s): "
                + ", ".join(missing_metadata)
            )
        unknown_metadata = sorted(set(display_metadata) - bundled_ids)
        if unknown_metadata:
            raise ModCatalogError(
                "catalog metadata references unknown mod_id(s): "
                + ", ".join(unknown_metadata)
            )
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


def _entry_remote_url(
    catalog: ModCatalog, entry: ModCatalogEntry
) -> str | None:
    if entry.url.startswith("https://"):
        return entry.url
    if catalog.source_url is not None:
        try:
            resolved = urljoin(catalog.source_url, entry.url)
        except ValueError as exc:
            raise ModCatalogError(
                f"cannot resolve remote bundle URL: {entry.url}"
            ) from exc
        return _validate_bundle_url(resolved)
    return None


def resolve_catalog_bundle_url(
    catalog: ModCatalog, entry: ModCatalogEntry
) -> str | None:
    """Resolve an entry to an https download URL, or None if local."""
    if not isinstance(catalog, ModCatalog):
        raise ModCatalogError("catalog must be a ModCatalog")
    if not isinstance(entry, ModCatalogEntry):
        raise ModCatalogError("catalog entry must be a ModCatalogEntry")
    if entry not in catalog.entries:
        raise ModCatalogError("catalog entry does not belong to catalog")
    return _entry_remote_url(catalog, entry)


def _local_bundle_root(
    catalog: ModCatalog,
    bundle_dir: str | os.PathLike[str] | None,
) -> Path:
    if bundle_dir is not None:
        return Path(bundle_dir)
    if catalog.path is None:
        raise ModCatalogError(
            "remote catalog has no local bundle directory; use catalog "
            "download"
        )
    return catalog.path.parent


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


def resolve_catalog_bundle_path(
    catalog: ModCatalog,
    entry: ModCatalogEntry,
    bundle_dir: str | os.PathLike[str] | None = None,
) -> Path:
    """Resolve a local catalog entry to its bundle path safely."""
    if not isinstance(catalog, ModCatalog):
        raise ModCatalogError("catalog must be a ModCatalog")
    if not isinstance(entry, ModCatalogEntry):
        raise ModCatalogError("catalog entry must be a ModCatalogEntry")
    if entry not in catalog.entries:
        raise ModCatalogError("catalog entry does not belong to catalog")
    url = _entry_remote_url(catalog, entry)
    if url is not None:
        raise ModCatalogError(
            f"cannot resolve local bundle path for remote catalog entry: {url}"
        )
    root = _local_bundle_root(catalog, bundle_dir)
    return _resolve_local_bundle(root, entry)


def _verify_bundle_metadata(
    bundle: ModBundle, entry: ModCatalogEntry, label: str
) -> None:
    if bundle.mod_id != entry.mod_id:
        raise ModCatalogError(
            f"bundle mod_id mismatch for {label}: "
            f"expected {entry.mod_id!r}, got {bundle.mod_id!r}"
        )
    checks = (
        ("profile", bundle.profile, entry.profile),
        (
            "bundle_format_version",
            BUNDLE_FORMAT_VERSION,
            entry.bundle_format_version,
        ),
        (
            "manifest_format_version",
            bundle.manifest_format_version,
            entry.manifest_format_version,
        ),
        ("bundle_sha256", bundle.archive_sha256, entry.bundle_sha256),
        ("bundle_size", bundle.archive_size, entry.bundle_size),
        ("pak_sha256", bundle.pak_sha256, entry.pak_sha256),
        ("pak_size", bundle.pak_size, entry.pak_size),
        ("pak_version", bundle.pak_version, entry.pak_version),
        ("mount_point", bundle.mount_point, entry.mount_point),
        (
            "source_manifest_sha256",
            bundle.source_manifest_sha256,
            entry.source_manifest_sha256,
        ),
        (
            "source_manifest_size",
            bundle.source_manifest_size,
            entry.source_manifest_size,
        ),
        (
            "source_file_count",
            len(bundle.source_files),
            entry.source_file_count,
        ),
    )
    for field, actual, expected in checks:
        if actual != expected:
            raise ModCatalogError(
                f"catalog metadata mismatch for {label}: {field}"
            )


def _verify_local_entry(root: Path, entry: ModCatalogEntry) -> ModCatalogEntry:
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
    _verify_bundle_metadata(bundle, entry, entry.url)
    return entry


def verify_mod_catalog_entry(
    catalog: ModCatalog,
    mod_id: str,
    bundle_dir: str | os.PathLike[str] | None = None,
) -> ModCatalogEntry:
    """Verify one local catalog entry's bundle, checksum, and metadata."""
    if not isinstance(catalog, ModCatalog):
        raise ModCatalogError("catalog must be a ModCatalog")
    entry = catalog.entry(mod_id)
    url = _entry_remote_url(catalog, entry)
    if url is not None:
        raise ModCatalogError(
            f"cannot verify remote catalog entry locally: {url}"
        )
    root = _local_bundle_root(catalog, bundle_dir)
    return _verify_local_entry(root, entry)


def _publish_download(temp_path: Path, destination: Path) -> None:
    try:
        os.link(temp_path, destination)
        return
    except FileExistsError as exc:
        raise ModCatalogError(
            f"download output already exists: {destination}"
        ) from exc
    except OSError:
        pass
    descriptor: int | None = None
    try:
        descriptor = os.open(
            destination,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_BINARY", 0),
            0o644,
        )
        with os.fdopen(descriptor, "wb") as target:
            descriptor = None
            with temp_path.open("rb") as source:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
    except FileExistsError as exc:
        raise ModCatalogError(
            f"download output already exists: {destination}"
        ) from exc
    except OSError as exc:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
        try:
            destination.unlink(missing_ok=True)
        except OSError:
            pass
        raise ModCatalogError(
            f"cannot write download output {destination}: {exc}"
        ) from exc
    except BaseException:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
        try:
            destination.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def download_catalog_bundle(
    catalog: ModCatalog,
    mod_id: str,
    output_path: str | os.PathLike[str],
) -> Path:
    """Download and fully verify one remote catalog bundle into a new file."""
    if not isinstance(catalog, ModCatalog):
        raise ModCatalogError("catalog must be a ModCatalog")
    entry = catalog.entry(mod_id)
    url = resolve_catalog_bundle_url(catalog, entry)
    if url is None:
        raise ModCatalogError(
            f"catalog entry is local and cannot be downloaded: "
            f"{entry.mod_id!r}"
        )
    if not isinstance(output_path, (str, os.PathLike)):
        raise ModCatalogError("download output must be a path")
    destination = Path(output_path)
    try:
        _assert_no_link_components(destination, "download output")
        if destination.suffix.casefold() != BUNDLE_SUFFIX:
            raise ModCatalogError(
                f"download output must end with {BUNDLE_SUFFIX}: "
                f"{destination}"
            )
        parent = destination.parent
        if not parent.is_dir():
            raise ModCatalogError(
                f"download output directory does not exist: {parent}"
            )
        if destination.exists() or destination.is_symlink():
            raise ModCatalogError(
                f"download output already exists: {destination}"
            )
    except OSError as exc:
        raise ModCatalogError(
            f"cannot inspect download output: {exc}"
        ) from exc
    if entry.bundle_size > _MAX_BUNDLE_BYTES:
        raise ModCatalogError(
            f"catalog bundle size exceeds {_MAX_BUNDLE_BYTES} bytes"
        )
    try:
        descriptor, temp_name = tempfile.mkstemp(
            prefix=".moonanchor-download-",
            suffix=".part",
            dir=os.fspath(parent),
        )
    except OSError as exc:
        raise ModCatalogError(
            f"cannot create download temporary file: {exc}"
        ) from exc
    temp_path = Path(temp_name)
    try:
        try:
            with os.fdopen(descriptor, "wb") as handle:
                digest, size = _download_stream(
                    url,
                    handle,
                    maximum=entry.bundle_size,
                    expected_size=entry.bundle_size,
                    label="bundle",
                )
        except OSError as exc:
            raise ModCatalogError(
                f"cannot write bundle download: {exc}"
            ) from exc
        if digest != entry.bundle_sha256 or size != entry.bundle_size:
            raise ModCatalogError(
                f"bundle checksum mismatch for {url}: "
                f"expected {entry.bundle_sha256}, got {digest}"
            )
        try:
            bundle = load_mod_bundle(temp_path)
        except BundleError as exc:
            raise ModCatalogError(
                f"catalog bundle {url} failed validation: {exc}"
            ) from exc
        _verify_bundle_metadata(bundle, entry, url)
        _publish_download(temp_path, destination)
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
    return destination


def verify_mod_catalog(
    catalog: ModCatalog,
    bundle_dir: str | os.PathLike[str] | None = None,
    *,
    skip_remote: bool = False,
    download: bool = False,
) -> tuple[ModCatalogEntry, ...]:
    """Verify catalog bundles, checksums, sizes and metadata.

    Remote entries cannot be verified without downloading them. They raise
    ModCatalogError by default; pass skip_remote=True to verify local entries
    while skipping remote entries, or download=True to explicitly fetch and
    verify remote entries from their https URLs.
    """
    if not isinstance(catalog, ModCatalog):
        raise ModCatalogError("catalog must be a ModCatalog")
    if not isinstance(skip_remote, bool):
        raise ModCatalogError("skip_remote must be a boolean")
    if not isinstance(download, bool):
        raise ModCatalogError("download must be a boolean")
    if skip_remote and download:
        raise ModCatalogError(
            "skip_remote and download cannot be combined"
        )
    verified: list[ModCatalogEntry] = []
    if download:
        with tempfile.TemporaryDirectory(
            prefix="moonanchor-catalog-verify-"
        ) as temp:
            temp_dir = Path(temp)
            for entry in catalog.entries:
                url = _entry_remote_url(catalog, entry)
                if url is None:
                    root = _local_bundle_root(catalog, bundle_dir)
                    verified.append(_verify_local_entry(root, entry))
                else:
                    destination = (
                        temp_dir / f"{entry.mod_id}{BUNDLE_SUFFIX}"
                    )
                    download_catalog_bundle(
                        catalog, entry.mod_id, destination
                    )
                    verified.append(entry)
        return tuple(verified)
    for entry in catalog.entries:
        url = _entry_remote_url(catalog, entry)
        if url is not None:
            if skip_remote:
                continue
            raise ModCatalogError(
                f"cannot verify remote catalog entry locally: {url}"
            )
        root = _local_bundle_root(catalog, bundle_dir)
        verified.append(_verify_local_entry(root, entry))
    return tuple(verified)


_CATALOG_PAGE_STYLE = """
:root{color-scheme:light dark;--bg:#f5f3ee;--panel:#fffdf8;--ink:#1c1b19;--muted:#5b5852;--line:#d8d2c4;--accent:#7a2e1d;--code:#efece3}
@media (prefers-color-scheme:dark){:root{--bg:#161513;--panel:#201f1c;--ink:#f1ede4;--muted:#b3ada1;--line:#3a372f;--accent:#f0a58c;--code:#2a2823}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
main,header.page,footer.page{width:min(960px,100% - 2rem);margin-inline:auto}
header.page{padding:2.5rem 0 1rem}
h1{margin:0 0 .35rem;font-size:clamp(1.8rem,4vw,2.5rem);line-height:1.15}
h2{margin:0;font-size:1.3rem;line-height:1.25}
h3{margin:1.25rem 0 .4rem;font-size:.8rem;letter-spacing:.08em;text-transform:uppercase;color:var(--muted)}
p{margin:.4rem 0}
.muted{color:var(--muted)}
.meta{display:flex;flex-wrap:wrap;gap:.4rem 1.2rem;padding:0;margin:.6rem 0 0;list-style:none;color:var(--muted);font-size:.9rem}
.entries{display:grid;gap:1rem;padding:0 0 2rem;margin:0;list-style:none}
.entry{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:1.25rem}
.mod-id{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;color:var(--muted);font-size:.9rem}
.tags{display:flex;flex-wrap:wrap;gap:.35rem;padding:0;margin:.6rem 0 0;list-style:none}
.tags li{border:1px solid var(--line);border-radius:999px;padding:.05rem .55rem;font-size:.8rem;color:var(--muted)}
.actions{margin-top:1rem;padding-top:.75rem;border-top:1px solid var(--line)}
code,pre{font-family:ui-monospace,SFMono-Regular,Consolas,monospace}
pre{background:var(--code);border:1px solid var(--line);border-radius:8px;padding:.75rem;overflow-x:auto;font-size:.85rem}
a{color:var(--accent)}
footer.page{padding:0 0 2.5rem;color:var(--muted);font-size:.85rem}
""".strip()


def _page_escape(value: object) -> str:
    return _escape_html(str(value), quote=True)


def _catalog_page_reference(catalog: ModCatalog) -> str:
    if catalog.source_url is not None:
        return catalog.source_url
    return "catalog.json"


def _render_catalog_entry(catalog: ModCatalog, entry: ModCatalogEntry) -> str:
    esc = _page_escape
    display = entry.display
    title = display.name if display is not None else entry.mod_id
    reference = _catalog_page_reference(catalog)
    parts = ["      <li class=\"entry\">"]
    parts.append(f"        <h2>{esc(title)}</h2>")
    parts.append(f"        <p class=\"mod-id\">{esc(entry.mod_id)}</p>")
    meta: list[str] = []
    if display is not None:
        if display.version is not None:
            meta.append(f"<li>Version {esc(display.version)}</li>")
        if display.author is not None:
            meta.append(f"<li>By {esc(display.author)}</li>")
    meta.append(f"<li>Bundle {entry.bundle_size} bytes</li>")
    meta.append(f"<li>Manifest format {esc(entry.manifest_format_version)}</li>")
    parts.append(f"        <ul class=\"meta\">{''.join(meta)}</ul>")
    if display is not None and display.description is not None:
        parts.append(f"        <p>{esc(display.description)}</p>")
    if display is not None:
        if display.homepage is not None:
            parts.append(
                "        <p><a href=\""
                + esc(display.homepage)
                + "\" rel=\"noopener noreferrer\">Project homepage</a></p>"
            )
        if display.tags:
            tags = "".join(
                f"<li>{esc(tag)}</li>" for tag in display.tags
            )
            parts.append(f"        <ul class=\"tags\">{tags}</ul>")
    parts.append("        <div class=\"actions\">")
    parts.append(
        "          <h3>Bundle verifier</h3>"
    )
    parts.append(
        f"          <p class=\"mod-id\">SHA-256 {esc(entry.bundle_sha256)}</p>"
    )
    parts.append(
        f"          <p class=\"mod-id\">Pak {esc(entry.pak_version)} "
        f"mount {esc(entry.mount_point)}</p>"
    )
    remote_url = resolve_catalog_bundle_url(catalog, entry)
    if remote_url is not None:
        parts.append(
            f"          <p><a href=\"{esc(remote_url)}\" "
            "rel=\"noopener noreferrer\">Download bundle (HTTPS)</a> "
            f"<span class=\"muted\">({entry.bundle_size} bytes)</span></p>"
        )
        parts.append("          <h3>Download and install</h3>")
        commands = (
            f"python -B -m moonanchor catalog download "
            f"\"{reference}\" \"{entry.mod_id}\" "
            f"--output \"{entry.mod_id}.moonmod\"\n"
            f"python -B -m moonanchor catalog install "
            f"\"{reference}\" \"{entry.mod_id}\" --download"
        )
        parts.append(f"          <pre><code>{esc(commands)}</code></pre>")
        pin = (
            f"python -B -m moonanchor install \"{entry.mod_id}.moonmod\" "
            f"--sha256 {entry.bundle_sha256}"
        )
        parts.append(
            "          <p class=\"muted\">After manually downloading and "
            "checking the file, install with:</p>"
        )
        parts.append(f"          <pre><code>{esc(pin)}</code></pre>")
    else:
        parts.append(
            f"          <p><a href=\"{esc(entry.url)}\" "
            "rel=\"noopener noreferrer\">Bundle path</a> "
            f"<span class=\"mod-id\">{esc(entry.url)}</span></p>"
        )
        parts.append("          <h3>Install</h3>")
        local_commands = (
            f"python -B -m moonanchor catalog install "
            f"\"{reference}\" \"{entry.mod_id}\"\n"
            f"python -B -m moonanchor catalog install "
            f"\"{reference}\" \"{entry.mod_id}\" --apply"
        )
        parts.append(
            f"          <pre><code>{esc(local_commands)}</code></pre>"
        )
        parts.append(
            "          <p class=\"muted\">Installs remain dry-run until "
            "<code>--apply</code> is passed; close the game first.</p>"
        )
    parts.append("        </div>")
    parts.append("      </li>")
    return "\n".join(parts)


def render_catalog_page(
    catalog: ModCatalog, *, title: str | None = None
) -> str:
    """Render a deterministic, script-free HTML catalog browser page.

    The page is self-contained static HTML with inline styles only. Entry
    display text, URLs, identifiers, and checksums are HTML-escaped; the page
    never includes scripts, external resources, or local filesystem paths.
    """
    if not isinstance(catalog, ModCatalog):
        raise ModCatalogError("catalog must be a ModCatalog")
    page_title = "MOON ANCHOR mod catalog"
    if title is not None:
        page_title = _validate_display_text(
            title, "page title", _MAX_PAGE_TITLE
        )
    esc = _page_escape
    entries = "\n".join(
        _render_catalog_entry(catalog, entry) for entry in catalog.entries
    )
    reference = _catalog_page_reference(catalog)
    if catalog.source_url is not None:
        source_line = (
            "<p class=\"muted\">Catalog URL: "
            f"<span class=\"mod-id\">{esc(reference)}</span></p>"
        )
    else:
        source_line = (
            "<p class=\"muted\">Commands below assume the catalog file is "
            "named <code>catalog.json</code> next to this page; substitute "
            "its local path or hosted URL.</p>"
        )
    parts = [
        "<!DOCTYPE html>",
        "<html lang=\"en\">",
        "<head>",
        "<meta charset=\"utf-8\">",
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">",
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">",
        "<meta name=\"referrer\" content=\"no-referrer\">",
        f"<title>{esc(page_title)}</title>",
        f"<style>\n{_CATALOG_PAGE_STYLE}\n</style>",
        "</head>",
        "<body>",
        "<header class=\"page\">",
        f"<h1>{esc(page_title)}</h1>",
        "<p class=\"muted\">Static catalog for MOON ANCHOR mods. Catalogs "
        "are discovery metadata, not a trust grant: every bundle is verified "
        "by size, SHA-256, bundle metadata, and repak before installation.</p>",
        "<ul class=\"meta\">"
        f"<li>Profile {esc(catalog.profile)}</li>"
        f"<li>{len(catalog.entries)} entries</li>"
        f"<li>Catalog format version {catalog.format_version}</li>"
        "</ul>",
        source_line,
        "</header>",
        "<main>",
        "<ul class=\"entries\">",
        entries,
        "</ul>",
        "</main>",
        "<footer class=\"page\">",
        "<p>Generated by MOON ANCHOR as static HTML with no scripts, "
        "tracking, or external resources. Remote downloads are explicit "
        "opt-in HTTPS requests; the CLI stays offline unless you pass an "
        "HTTPS catalog URL or <code>--download</code>.</p>",
        "</footer>",
        "</body>",
        "</html>",
    ]
    rendered = "\n".join(parts) + "\n"
    if len(rendered.encode("utf-8")) > _MAX_CATALOG_PAGE_BYTES:
        raise ModCatalogError("catalog page exceeds 8 MiB")
    return rendered


def write_catalog_page(
    catalog: ModCatalog,
    output_path: str | os.PathLike[str],
    *,
    title: str | None = None,
) -> Path:
    """Write a static HTML catalog page to a new path without overwriting."""
    if not isinstance(output_path, (str, os.PathLike)):
        raise ModCatalogError("catalog page output must be a path")
    output = Path(output_path)
    _assert_no_link_components(output, "catalog page output")
    try:
        if output.exists() or output.is_symlink():
            raise ModCatalogError(
                f"catalog page output already exists: {output}"
            )
        output_parent = output.parent
        if not output_parent.is_dir():
            raise ModCatalogError(
                f"catalog page output directory does not exist: {output_parent}"
            )
    except OSError as exc:
        raise ModCatalogError(
            f"cannot inspect catalog page output: {exc}"
        ) from exc
    data = render_catalog_page(catalog, title=title).encode("utf-8")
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
            f"catalog page output already exists: {output}"
        ) from exc
    except OSError as exc:
        raise ModCatalogError(
            f"cannot write catalog page output: {exc}"
        ) from exc
    return output


__all__ = [
    "MOD_CATALOG_FORMAT_VERSION",
    "ModCatalog",
    "ModCatalogDisplay",
    "ModCatalogEntry",
    "ModCatalogError",
    "build_mod_catalog",
    "download_catalog_bundle",
    "load_catalog_metadata",
    "load_mod_catalog",
    "load_mod_catalog_url",
    "render_catalog_page",
    "resolve_catalog_bundle_path",
    "resolve_catalog_bundle_url",
    "verify_mod_catalog",
    "verify_mod_catalog_entry",
    "write_catalog_page",
]
