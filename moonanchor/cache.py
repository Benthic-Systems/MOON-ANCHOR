"""Local, integrity-checked cache for vanilla asset bundles.

The cache lives outside the game installation (for example under the
gitignored ``.cache/`` directory) and stores file contents by SHA-256. Only
validated relative asset paths appear in the index; blob paths are derived
from verified hashes, so an asset path can never escape the cache root.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
import time
from typing import Any, Iterator

from .contracts import AssetBundle, AssetInfo, ContractError, validate_asset_path


class CacheError(ValueError):
    """Raised when the local asset cache is corrupt or unusable."""


_INDEX_VERSION = 1
_INDEX_FILE = "index.json"
_LOCK_FILE = ".lock"
_BLOBS_DIR = "blobs"
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_MAX_INDEX_BYTES = 64 * 1024 * 1024
_VERIFY_CHUNK_BYTES = 64 * 1024
_VERIFY_CACHE_BYTES = 8 * 1024 * 1024
_VERIFY_CACHE_ITEM_BYTES = 1024 * 1024
_THREAD_LOCK = threading.RLock()
_LOCK_TIMEOUT = 30.0
BLOB_VALID = "valid"
BLOB_MISSING = "missing"
BLOB_CORRUPT = "corrupt"
BLOB_INACCESSIBLE = "inaccessible"


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validate_fingerprint(value: object) -> str | None:
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 1024
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise ContractError("cache fingerprint must be a non-empty string without control characters")
    return value


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise CacheError(f"duplicate key in cache index: {key!r}")
        result[key] = value
    return result


def _acquire_file_lock(handle: Any) -> None:
    if os.name == "nt":
        import msvcrt

        deadline = time.monotonic() + _LOCK_TIMEOUT
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise CacheError("timed out waiting for the cache write lock")
                time.sleep(0.01)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)


def _release_file_lock(handle: Any) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    except BaseException:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


@dataclass(frozen=True)
class CacheBlobReport:
    """Read-only integrity result for one unique cached blob."""

    digest: str
    size: int
    state: str
    detail: str = ""


@dataclass(frozen=True)
class CacheVerification:
    """Read-only integrity summary for a whole asset cache."""

    asset_count: int
    references: int
    blobs: tuple[CacheBlobReport, ...]
    complete: bool
    detail: str = ""
    bundle_digest_mismatches: int = 0
    reconstruction_failures: int = 0

    def blobs_in_state(self, state: str) -> tuple[CacheBlobReport, ...]:
        return tuple(blob for blob in self.blobs if blob.state == state)

    def state_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for blob in self.blobs:
            counts[blob.state] = counts.get(blob.state, 0) + 1
        return counts

    @property
    def physical_bytes(self) -> int:
        """Bytes of unique blobs verified as valid (actual storage)."""
        return sum(
            blob.size for blob in self.blobs if blob.state == BLOB_VALID
        )


class AssetCache:
    """Read and write :class:`AssetBundle` values in a local directory.

    ``AssetCache`` implements the :class:`AssetSource` shape for cached
    entries: :meth:`list_assets` returns metadata and :meth:`read_asset`
    reloads and verifies the bundle. Writing is explicit through
    :meth:`write_asset`; reading never creates directories or files.
    """

    def __init__(self, root: str | os.PathLike[str]) -> None:
        if not isinstance(root, (str, os.PathLike)) or not str(root):
            raise CacheError("cache root must be a non-empty path")
        self.root = Path(root)
        if self.root.exists() and not self.root.is_dir():
            raise CacheError(f"cache root is not a directory: {self.root}")
        self._index_path = self.root / _INDEX_FILE

    def __repr__(self) -> str:
        return f"AssetCache({str(self.root)!r})"

    @property
    def index_path(self) -> Path:
        return self._index_path

    def _blob_path(self, digest: str) -> Path:
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise CacheError(f"invalid blob digest in cache index: {digest!r}")
        return self.root / _BLOBS_DIR / digest[:2] / digest

    @contextmanager
    def _write_lock(self) -> Iterator[None]:
        """Serialize index read-modify-write cycles across threads/processes.

        Blob writes are content-addressed and atomic, so they happen outside
        this lock; only loading, merging, and replacing the index must be
        mutually exclusive to avoid losing concurrent entries.
        """
        with _THREAD_LOCK:
            try:
                self.root.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise CacheError(f"cannot create cache root {self.root}: {exc}") from exc
            lock_path = self.root / _LOCK_FILE
            if lock_path.is_symlink():
                raise CacheError("cache lock must not be a symbolic link")
            try:
                handle = open(lock_path, "a+b")
            except OSError as exc:
                raise CacheError(f"cannot open cache lock {lock_path}: {exc}") from exc
            with handle:
                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                _acquire_file_lock(handle)
                try:
                    yield
                finally:
                    try:
                        _release_file_lock(handle)
                    except OSError:
                        pass

    def _load_index(self) -> dict[str, Any]:
        if self._index_path.is_symlink():
            raise CacheError("cache index must not be a symbolic link")
        if not self._index_path.exists():
            return {"version": _INDEX_VERSION, "assets": {}}
        try:
            with self._index_path.open("rb") as handle:
                raw = handle.read(_MAX_INDEX_BYTES + 1)
        except OSError as exc:
            raise CacheError(f"cannot read cache index {self._index_path}: {exc}") from exc
        if len(raw) > _MAX_INDEX_BYTES:
            raise CacheError("cache index is too large")
        try:
            index = json.loads(raw.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys)
        except CacheError:
            raise
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CacheError(f"invalid cache index JSON: {exc}") from exc
        if not isinstance(index, dict) or index.get("version") != _INDEX_VERSION:
            raise CacheError("unsupported cache index format")
        assets = index.get("assets")
        if not isinstance(assets, dict):
            raise CacheError("cache index 'assets' must be an object")
        for asset_path, record in assets.items():
            validate_asset_path(asset_path)
            self._validate_index_record(asset_path, record)
        return index

    @staticmethod
    def _validate_index_record(asset_path: str, record: object) -> None:
        if not isinstance(record, dict):
            raise CacheError(f"invalid cache record for {asset_path!r}")
        digest = record.get("digest")
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise CacheError(f"invalid bundle digest for {asset_path!r}")
        files = record.get("files")
        if not isinstance(files, dict) or not files:
            raise CacheError(f"invalid file list for {asset_path!r}")
        total = 0
        for file_path, file_record in files.items():
            validate_asset_path(file_path)
            if not isinstance(file_record, dict):
                raise CacheError(f"invalid file record for {asset_path!r}")
            file_digest = file_record.get("sha256")
            size = file_record.get("size")
            if not isinstance(file_digest, str) or not _SHA256_RE.fullmatch(file_digest):
                raise CacheError(f"invalid file digest for {asset_path!r}")
            if not _is_int(size) or not 0 <= size < 2**64:
                raise CacheError(f"invalid file size for {asset_path!r}")
            total += size
        if record.get("size") != total:
            raise CacheError(f"bundle size mismatch for {asset_path!r}")
        fingerprint = record.get("fingerprint")
        if fingerprint is not None and not isinstance(fingerprint, str):
            raise CacheError(f"invalid cache fingerprint for {asset_path!r}")

    def _write_index(self, index: dict[str, Any]) -> None:
        encoded = json.dumps(
            index, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        _atomic_write(self._index_path, encoded)

    def _store_blob(self, data: bytes) -> str:
        digest = _sha256(data)
        blob_path = self._blob_path(digest)
        if blob_path.is_symlink():
            raise CacheError(f"cache blob must not be a symbolic link: {blob_path}")
        if blob_path.exists():
            try:
                if blob_path.read_bytes() == data:
                    return digest
            except OSError as exc:
                raise CacheError(f"cannot inspect cache blob {blob_path}: {exc}") from exc
        _atomic_write(blob_path, data)
        return digest

    def _read_blob(self, digest: str, size: int) -> bytes:
        blob_path = self._blob_path(digest)
        if blob_path.is_symlink():
            raise CacheError(f"cache blob must not be a symbolic link: {blob_path}")
        try:
            data = blob_path.read_bytes()
        except OSError as exc:
            raise CacheError(f"missing or unreadable cache blob {digest}: {exc}") from exc
        if len(data) != size or _sha256(data) != digest:
            raise CacheError(f"cache blob failed integrity check: {digest}")
        return data

    def write_asset(
        self,
        path: str,
        bundle: AssetBundle,
        *,
        fingerprint: str | None = None,
    ) -> AssetInfo:
        """Store a bundle atomically and return catalog-style metadata.

        ``fingerprint`` optionally records the source revision the bundle was
        fetched from; :meth:`matches_fingerprint` uses it to reject stale
        entries when the installation or catalog changes.
        """
        validate_asset_path(path)
        if not isinstance(bundle, AssetBundle):
            raise ContractError("bundle must be an AssetBundle")
        fingerprint = _validate_fingerprint(fingerprint)
        files: dict[str, dict[str, object]] = {}
        total = 0
        for file_path in bundle.paths:
            data = bundle.files[file_path]
            digest = self._store_blob(data)
            files[file_path] = {"sha256": digest, "size": len(data)}
            total += len(data)
        record = {
            "digest": bundle.digest,
            "size": total,
            "files": files,
            "fingerprint": fingerprint,
        }
        with self._write_lock():
            index = self._load_index()
            index["assets"][path] = record
            self._write_index(index)
        return AssetInfo(path=path, size=total)

    put = write_asset

    def matches_fingerprint(self, path: str, fingerprint: str) -> bool:
        """Return whether ``path`` is cached at the given source fingerprint."""
        validate_asset_path(path)
        expected = _validate_fingerprint(fingerprint)
        if expected is None:
            raise ContractError("fingerprint must not be None")
        record = self._load_index()["assets"].get(path)
        return record is not None and record.get("fingerprint") == expected

    def _read_record(self, path: str, record: dict[str, Any]) -> AssetBundle:
        files: dict[str, bytes] = {}
        for file_path in sorted(record["files"]):
            file_record = record["files"][file_path]
            files[file_path] = self._read_blob(file_record["sha256"], file_record["size"])
        bundle = AssetBundle(files)
        if bundle.digest != record["digest"]:
            raise CacheError(f"cache bundle digest mismatch for {path!r}")
        return bundle


    def _verify_blob(self, digest: str, size: int, consume=None) -> CacheBlobReport:
        blob_path = self._blob_path(digest)
        try:
            if blob_path.is_symlink():
                return CacheBlobReport(
                    digest, size, BLOB_INACCESSIBLE, "blob is a symbolic link"
                )
            info = blob_path.stat()
        except FileNotFoundError:
            return CacheBlobReport(digest, size, BLOB_MISSING, "blob is missing")
        except OSError as exc:
            return CacheBlobReport(
                digest, size, BLOB_INACCESSIBLE, f"cannot inspect blob: {exc}"
            )
        if not stat.S_ISREG(info.st_mode):
            return CacheBlobReport(
                digest, size, BLOB_INACCESSIBLE, "blob is not a regular file"
            )
        if info.st_size != size:
            return CacheBlobReport(
                digest,
                size,
                BLOB_CORRUPT,
                f"size mismatch: metadata {size}, file {info.st_size}",
            )
        hasher = hashlib.sha256()
        count = 0
        try:
            with blob_path.open("rb") as handle:
                while True:
                    chunk = handle.read(min(_VERIFY_CHUNK_BYTES, size + 1 - count))
                    if not chunk:
                        break
                    count += len(chunk)
                    if count > size:
                        break
                    hasher.update(chunk)
                    if consume is not None:
                        consume(chunk)
        except OSError as exc:
            return CacheBlobReport(
                digest, size, BLOB_INACCESSIBLE, f"cannot read blob: {exc}"
            )
        if count != size:
            return CacheBlobReport(
                digest, size, BLOB_CORRUPT, "read size does not match metadata"
            )
        if hasher.hexdigest() != digest:
            return CacheBlobReport(digest, size, BLOB_CORRUPT, "SHA-256 mismatch")
        return CacheBlobReport(digest, size, BLOB_VALID)

    def verify(self) -> CacheVerification:
        """Read-only integrity scan of every blob referenced by the index.

        Checks existence, regular-file type, size, and SHA-256 for each unique
        blob and never repairs, deletes, or rewrites anything. Duplicate
        references are counted once for physical storage.
        """
        try:
            index = self._load_index()
        except (CacheError, ContractError) as exc:
            return CacheVerification(
                asset_count=0,
                references=0,
                blobs=(),
                complete=False,
                detail=f"cannot read cache index: {exc}",
            )
        sizes: dict[str, int] = {}
        references = 0
        inconsistent: set[str] = set()
        for record in index["assets"].values():
            for file_record in record["files"].values():
                references += 1
                digest = file_record["sha256"]
                size = file_record["size"]
                previous = sizes.get(digest)
                if previous is not None and previous != size:
                    inconsistent.add(digest)
                else:
                    sizes.setdefault(digest, size)
        # Retain a bounded amount of verified data for shared small blobs.
        # Larger blobs are streamed again into each bundle hash.
        cached: dict[str, bytes] = {}
        retained = 0
        reports = []
        for digest, size in sorted(sizes.items()):
            capture = (bytearray() if size <= _VERIFY_CACHE_ITEM_BYTES
                       and retained + size <= _VERIFY_CACHE_BYTES else None)
            report = self._verify_blob(
                digest, size, capture.extend if capture is not None else None
            )
            reports.append(report)
            if report.state == BLOB_VALID and capture is not None:
                cached[digest] = bytes(capture)
                retained += size
        blobs = tuple(reports)
        blob_states = {blob.digest: blob.state for blob in blobs}
        bundle_digest_mismatches = 0
        reconstruction_failures = 0
        details = []
        if inconsistent:
            details.append(
                f"{len(inconsistent)} blob(s) have inconsistent size metadata"
            )
        for asset_path, record in index["assets"].items():
            referenced = tuple(
                file_record["sha256"]
                for file_record in record["files"].values()
            )
            if any(
                digest in inconsistent or blob_states.get(digest) != BLOB_VALID
                for digest in referenced
            ):
                continue
            hasher = hashlib.sha256()
            valid = True
            for file_path, file_record in sorted(record["files"].items()):
                encoded = file_path.encode("utf-8")
                hasher.update(len(encoded).to_bytes(4, "big"))
                hasher.update(encoded)
                size = file_record["size"]
                hasher.update(size.to_bytes(8, "big"))
                digest = file_record["sha256"]
                if digest in cached:
                    hasher.update(cached[digest])
                elif self._verify_blob(digest, size, hasher.update).state != BLOB_VALID:
                    valid = False
                    break
            if not valid:
                reconstruction_failures += 1
            elif hasher.hexdigest() != record["digest"]:
                bundle_digest_mismatches += 1
        if bundle_digest_mismatches:
            details.append(
                f"{bundle_digest_mismatches} bundle digest mismatch(es)"
            )
        if reconstruction_failures:
            details.append(
                f"{reconstruction_failures} bundle reconstruction failure(s)"
            )
        complete = (
            not inconsistent
            and all(blob.state == BLOB_VALID for blob in blobs)
            and bundle_digest_mismatches == 0
            and reconstruction_failures == 0
        )
        if not complete and not details:
            details.append("integrity scan incomplete")
        return CacheVerification(
            asset_count=len(index["assets"]),
            references=references,
            blobs=blobs,
            complete=complete,
            detail="; ".join(details),
            bundle_digest_mismatches=bundle_digest_mismatches,
            reconstruction_failures=reconstruction_failures,
        )

    def read_asset(self, path: str) -> AssetBundle:
        """Load and verify a cached bundle; raise ``ContractError`` if absent."""
        validate_asset_path(path)
        index = self._load_index()
        try:
            record = index["assets"][path]
        except KeyError as exc:
            raise ContractError(f"unknown asset: {path!r}") from exc
        return self._read_record(path, record)

    get = read_asset

    def read_asset_matching(self, path: str, fingerprint: str) -> AssetBundle | None:
        """Atomically check fingerprint and load the bundle from one index snapshot.

        Returns ``None`` when the path is absent or stored under a different
        fingerprint. Using a single index snapshot prevents a concurrent cache
        writer from swapping in another installation's bundle between a
        separate freshness check and the read.
        """
        validate_asset_path(path)
        expected = _validate_fingerprint(fingerprint)
        if expected is None:
            raise ContractError("fingerprint must not be None")
        index = self._load_index()
        record = index["assets"].get(path)
        if record is None or record.get("fingerprint") != expected:
            return None
        return self._read_record(path, record)

    def contains(self, path: str) -> bool:
        validate_asset_path(path)
        return path in self._load_index()["assets"]

    def __contains__(self, path: object) -> bool:
        if not isinstance(path, str):
            return False
        try:
            return self.contains(path)
        except (ContractError, CacheError):
            return False

    def remove_asset(self, path: str) -> bool:
        validate_asset_path(path)
        with self._write_lock():
            index = self._load_index()
            if path not in index["assets"]:
                return False
            del index["assets"][path]
            self._write_index(index)
            return True

    def list_assets(self) -> tuple[AssetInfo, ...]:
        index = self._load_index()
        return tuple(
            AssetInfo(path=path, size=record["size"])
            for path, record in sorted(index["assets"].items())
        )

    def iter_assets(self) -> Iterable[AssetInfo]:
        return iter(self.list_assets())


__all__ = [
    "AssetCache",
    "BLOB_CORRUPT",
    "BLOB_INACCESSIBLE",
    "BLOB_MISSING",
    "BLOB_VALID",
    "CacheBlobReport",
    "CacheError",
    "CacheVerification",
]
