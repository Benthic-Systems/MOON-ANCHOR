"""Record patch-pak packaging for verified staged builds.

Only changed staged output targets are packaged, so a patch pak never includes
unchanged base-game assets. Legacy staged builds without recorded changed state
are rejected. The external ``repak`` backend packs a temporary directory into a
UE4.27 V11 pak with a ``../../../`` mount point, then the result's reported
mount point, version, file count, and exact staged path/SHA-256 set are
verified before being published under a new output path. Concurrent
publication attempts cannot overwrite one another. Existing patch paks can be
re-verified with ``repak`` and converted into a no-overwrite installer payload
for placement in a game's ``Record/Content/Paks`` directory as a ``_P.pak``
patch. No encryption key or game installation is required.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import errno
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

from ...build import STAGED_BUILD_VERSION, StagedBuild, StagedFile
from ...contracts import (
    ContractError,
    is_platform_root_system_link,
    strip_extended_path_prefix,
    validate_asset_path,
    validate_mod_id,
)
from ...install import InstallPayload, InstallPayloadFile
from .repak import PakInfo, RepakCli, RepakError
from .source import SCRIPT_ARCHIVE_TARGET


class PatchPakError(ValueError):
    """Raised when a staged build cannot be packaged or verified as a patch pak."""


RECORD_PAK_VERSION = "V11"
RECORD_PAK_MOUNT_POINT = "../../../"
RECORD_PAK_INSTALL_DIR = "Record/Content/Paks"
RECORD_PATCH_PAK_SUFFIX = "_P.pak"

_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_PAKS_DIRECTORY_KEY = "record/content/paks"


def _is_reserved_pak_path(path: str) -> bool:
    key = path.casefold()
    return (
        key == _PAKS_DIRECTORY_KEY
        or _PAKS_DIRECTORY_KEY.startswith(key + "/")
        or key.startswith(_PAKS_DIRECTORY_KEY + "/")
    )


def _find_prefix_collision(
    paths: dict[str, str],
) -> tuple[str, str] | None:
    seen = set(paths)
    for key, display in paths.items():
        parts = key.split("/")
        for index in range(1, len(parts)):
            prefix = "/".join(parts[:index])
            if prefix in seen:
                return display, paths[prefix]
    return None


@dataclass(frozen=True)
class PatchPakFile:
    path: str
    sha256: str
    size: int | None = None


_PATCH_PAK_VERIFICATION_TOKEN = object()


@dataclass(frozen=True)
class PatchPak:
    path: Path
    mod_id: str
    sha256: str
    size: int
    pak_version: str
    mount_point: str
    files: tuple[PatchPakFile, ...]
    _verified_data: bytes | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _verification: object | None = field(
        default=None, init=False, repr=False, compare=False
    )


def _make_verified_patch_pak(
    *,
    path: Path,
    mod_id: str,
    sha256: str,
    size: int,
    pak_version: str,
    mount_point: str,
    files: tuple[PatchPakFile, ...],
    data: bytes,
) -> PatchPak:
    patch_pak = PatchPak(
        path=path,
        mod_id=mod_id,
        sha256=sha256,
        size=size,
        pak_version=pak_version,
        mount_point=mount_point,
        files=files,
    )
    object.__setattr__(patch_pak, "_verified_data", data)
    object.__setattr__(patch_pak, "_verification", _PATCH_PAK_VERIFICATION_TOKEN)
    return patch_pak


def _is_link(path: Path, label: str) -> bool:
    try:
        return path.is_symlink() or path.is_junction()
    except OSError as exc:
        raise PatchPakError(f"cannot inspect {label} {path}: {exc}") from exc


def _assert_no_link_components(path: Path, label: str) -> None:
    # Walk lexical components without normalizing away ``..`` so a link before
    # ``..`` is inspected and rejected on every platform.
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
        if _is_link(current, label):
            if is_platform_root_system_link(current):
                continue
            raise PatchPakError(f"{label} must not traverse or be a link: {path}")


def _is_within(candidate: Path, root: Path) -> bool:
    try:
        strip_extended_path_prefix(candidate).relative_to(
            strip_extended_path_prefix(root)
        )
    except ValueError:
        return False
    return True


def _write_exclusive_file(
    destination: Path, data: bytes, mode: int = 0o600
) -> None:
    """Publish with exclusive creation, not crash atomicity."""
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_BINARY", 0)
    )
    descriptor = os.open(destination, flags, mode)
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


def _publish_no_overwrite(source: Path, destination: Path) -> None:
    """Publish ``source`` at ``destination`` without overwriting it.

    POSIX hard-link publication falls back to exclusive create/write on
    filesystems that do not support hard links; the fallback is no-overwrite
    but not crash-atomic.
    """
    if destination.exists() or destination.is_symlink():
        raise PatchPakError(f"patch pak output already exists: {destination}")
    try:
        if os.name == "nt":
            # Windows os.rename fails with FileExistsError instead of replacing.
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
            source_mode = stat.S_IMODE(source.stat().st_mode)
            data = source.read_bytes()
            _write_exclusive_file(destination, data, source_mode)
    except FileExistsError as exc:
        raise PatchPakError(
            f"patch pak output already exists: {destination}"
        ) from exc
    except OSError as exc:
        raise PatchPakError(f"cannot publish patch pak: {exc}") from exc
    try:
        source.unlink()
    except OSError:
        pass


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validate_staged_files(staged: StagedBuild) -> tuple[tuple[StagedFile, bytes], ...]:
    if not isinstance(staged, StagedBuild):
        raise PatchPakError("staged build must be a StagedBuild")
    if (
        not isinstance(staged.stage_version, int)
        or isinstance(staged.stage_version, bool)
        or staged.stage_version != STAGED_BUILD_VERSION
    ):
        raise PatchPakError(
            "legacy or unsupported staged build does not record changed "
            "targets; re-run build and restage before packaging"
        )
    try:
        validate_mod_id(staged.mod_id)
    except ContractError as exc:
        raise PatchPakError(
            f"invalid staged build mod id: {staged.mod_id!r}"
        ) from exc
    if not isinstance(staged.files, tuple) or not staged.files:
        raise PatchPakError("staged build has no files")
    target_changed: dict[str, bool] = {}
    seen: dict[str, str] = {}
    selected: list[tuple[StagedFile, bytes]] = []
    for index, item in enumerate(staged.files, start=1):
        if not isinstance(item, StagedFile):
            raise PatchPakError(f"staged file {index} is not a StagedFile")
        if not isinstance(item.changed, bool):
            raise PatchPakError(
                f"staged file {index} has a non-boolean changed flag"
            )
        try:
            path = validate_asset_path(item.path)
            target = validate_asset_path(item.target)
        except ContractError as exc:
            raise PatchPakError(f"invalid staged file {index}: {exc}") from exc
        if not path.startswith("Record/"):
            raise PatchPakError(
                f"Record patch pak path must start with 'Record/': {path!r}"
            )
        if SCRIPT_ARCHIVE_TARGET.casefold() in {
            path.casefold(),
            target.casefold(),
        }:
            raise PatchPakError(
                "Record patch paks cannot package the loose "
                "Record/Content/Script.uep target; install the staged build "
                "through the loose-file installer"
            )
        if _is_reserved_pak_path(path):
            raise PatchPakError(
                f"Record patch pak must not replace files under Record/Content/Paks: "
                f"{path!r}"
            )
        previous_changed = target_changed.get(target)
        if previous_changed is not None and previous_changed != item.changed:
            raise PatchPakError(
                f"staged target {target!r} mixes changed and unchanged files"
            )
        target_changed[target] = item.changed
        key = path.casefold()
        if key in seen:
            raise PatchPakError(
                f"duplicate or case-colliding staged path: {path!r} conflicts "
                f"with {seen[key]!r}"
            )
        seen[key] = path
        if not item.changed:
            continue
        if not isinstance(item.data, (bytes, bytearray, memoryview)):
            raise PatchPakError(f"staged file {path!r} does not contain bytes")
        data = bytes(item.data)
        if (
            not isinstance(item.size, int)
            or isinstance(item.size, bool)
            or item.size != len(data)
        ):
            raise PatchPakError(f"staged file {path!r} has an invalid size")
        if (
            not isinstance(item.sha256, str)
            or not _SHA256_RE.fullmatch(item.sha256)
            or _sha256(data) != item.sha256
        ):
            raise PatchPakError(f"staged file {path!r} failed integrity verification")
        selected.append((item, data))
    collision = _find_prefix_collision(seen)
    if collision is not None:
        raise PatchPakError(
            f"staged patch pak path collision: {collision[0]!r} and "
            f"{collision[1]!r}"
        )
    if not selected:
        raise PatchPakError("staged build has no changed files to package")
    selected.sort(key=lambda pair: pair[0].path)
    return tuple(selected)


def _validate_output_path(staged: StagedBuild, output_pak: object) -> Path:
    if (
        not isinstance(output_pak, (str, os.PathLike))
        or not isinstance(os.fspath(output_pak), str)
        or not os.fspath(output_pak)
        or "\x00" in os.fspath(output_pak)
    ):
        raise PatchPakError("patch pak output path must be a non-empty path")
    try:
        raw_stage_root = os.fspath(staged.root)
    except TypeError as exc:
        raise PatchPakError("staged build root must be a non-empty path") from exc
    if (
        not isinstance(raw_stage_root, str)
        or not raw_stage_root
        or "\x00" in raw_stage_root
    ):
        raise PatchPakError("staged build root must be a non-empty path")
    output = Path(output_pak)
    if output.suffix.casefold() != ".pak":
        raise PatchPakError("patch pak output must use a .pak extension")
    _assert_no_link_components(output, "patch pak output")
    try:
        stage_root = Path(raw_stage_root).resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise PatchPakError(f"cannot resolve staged build root: {exc}") from exc
    try:
        resolved_output = output.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise PatchPakError(f"cannot resolve patch pak output: {exc}") from exc
    if _is_within(resolved_output, stage_root):
        raise PatchPakError("patch pak output must not be inside the staged build")
    if output.exists():
        raise PatchPakError(f"patch pak output already exists: {output}")
    return output


def patch_pak_install_path(mod_id: object) -> str:
    """Return the game-relative placement path for a mod patch pak.

    The ``_P.pak`` suffix makes UE4.27 give the pak patch priority over the
    base game pak, so its changed assets override the originals at startup.
    """
    try:
        validate_mod_id(mod_id)
    except ContractError as exc:
        raise PatchPakError(f"invalid patch pak mod id: {mod_id!r}") from exc
    relative = f"{RECORD_PAK_INSTALL_DIR}/{mod_id}{RECORD_PATCH_PAK_SUFFIX}"
    try:
        validate_asset_path(relative)
    except ContractError as exc:
        raise PatchPakError(f"invalid patch pak install path: {exc}") from exc
    return relative


def _validate_pak_file_path(pak_path: object) -> Path:
    if (
        not isinstance(pak_path, (str, os.PathLike))
        or not isinstance(os.fspath(pak_path), str)
        or not os.fspath(pak_path)
        or "\x00" in os.fspath(pak_path)
    ):
        raise PatchPakError("patch pak path must be a non-empty path")
    path = Path(pak_path)
    if path.suffix.casefold() != ".pak":
        raise PatchPakError("patch pak must use a .pak extension")
    if _is_link(path, "patch pak") or not path.is_file():
        raise PatchPakError(f"patch pak is missing or not a regular file: {path}")
    return path


def _read_pak_file(path: Path) -> bytes:
    """Read a regular pak file without following a final-component link."""
    try:
        before = os.stat(path, follow_symlinks=False)
    except FileNotFoundError as exc:
        raise PatchPakError(
            f"patch pak is missing or not a regular file: {path}"
        ) from exc
    except OSError as exc:
        raise PatchPakError(f"cannot inspect patch pak {path}: {exc}") from exc
    if not stat.S_ISREG(before.st_mode):
        raise PatchPakError(
            f"patch pak is missing or not a regular file: {path}"
        )
    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError as exc:
        raise PatchPakError(
            f"patch pak is missing or not a regular file: {path}"
        ) from exc
    except OSError as exc:
        raise PatchPakError(f"cannot read patch pak {path}: {exc}") from exc
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise PatchPakError(
                f"patch pak is missing or not a regular file: {path}"
            )
        try:
            path_stat = os.stat(path, follow_symlinks=False)
        except OSError as exc:
            raise PatchPakError(f"cannot inspect patch pak {path}: {exc}") from exc
        identity = (opened.st_dev, opened.st_ino)
        if (
            not stat.S_ISREG(path_stat.st_mode)
            or identity != (path_stat.st_dev, path_stat.st_ino)
            or identity != (before.st_dev, before.st_ino)
        ):
            raise PatchPakError(f"patch pak changed while opening: {path}")
        chunks: list[bytes] = []
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError as exc:
        raise PatchPakError(f"cannot read patch pak {path}: {exc}") from exc
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


def _verify_patch_pak_snapshot(
    data: bytes,
    source: Path,
    repak: RepakCli,
    *,
    version: str,
    mount_point: str,
) -> tuple[PakInfo, dict[str, str]]:
    """Verify an immutable snapshot so changes to ``source`` cannot mix bytes."""
    try:
        with tempfile.TemporaryDirectory(prefix="moonanchor-pak-verify-") as temp:
            snapshot = Path(temp) / "patch.pak"
            snapshot.write_bytes(data)
            try:
                info = repak.pak_info(snapshot)
            except (ContractError, RepakError) as exc:
                raise PatchPakError(
                    f"cannot inspect Record patch pak with repak: {exc}"
                ) from exc
            if not isinstance(info, PakInfo):
                raise PatchPakError("repak backend returned invalid pak metadata")
            if info.mount_point != mount_point:
                raise PatchPakError(
                    "patch pak verification failed: "
                    f"mount point {info.mount_point!r} does not match {mount_point!r}"
                )
            if info.version != version:
                raise PatchPakError(
                    "patch pak verification failed: "
                    f"version {info.version!r} does not match {version!r}"
                )
            try:
                hashes = repak.hash_list(snapshot)
            except (ContractError, RepakError) as exc:
                raise PatchPakError(
                    f"cannot verify Record patch pak with repak: {exc}"
                ) from exc
            try:
                verified_data = snapshot.read_bytes()
            except OSError as exc:
                raise PatchPakError(
                    f"cannot re-read patch pak snapshot: {exc}"
                ) from exc
            if verified_data != data:
                raise PatchPakError("patch pak changed during verification")
    except OSError as exc:
        raise PatchPakError(f"cannot verify patch pak snapshot {source}: {exc}") from exc
    return info, hashes


def _validate_archive_entries(hashes: object) -> dict[str, str]:
    if not isinstance(hashes, dict) or not hashes:
        raise PatchPakError("patch pak verification failed: pak has no entries")
    seen: dict[str, str] = {}
    validated_hashes: dict[str, str] = {}
    for asset_path, asset_digest in hashes.items():
        try:
            validated = validate_asset_path(asset_path)
        except ContractError as exc:
            raise PatchPakError(
                f"patch pak verification failed: invalid entry path: {exc}"
            ) from exc
        if not validated.startswith("Record/"):
            raise PatchPakError(
                "patch pak verification failed: entry path must start with "
                f"'Record/': {validated!r}"
            )
        if _is_reserved_pak_path(validated):
            raise PatchPakError(
                "patch pak verification failed: entry must not be under "
                f"Record/Content/Paks: {validated!r}"
            )
        if (
            not isinstance(asset_digest, str)
            or not _SHA256_RE.fullmatch(asset_digest)
        ):
            raise PatchPakError(
                f"patch pak verification failed: invalid digest for {validated!r}"
            )
        key = validated.casefold()
        if key in seen:
            raise PatchPakError(
                "patch pak verification failed: duplicate or case-colliding "
                f"entry: {validated!r}"
            )
        seen[key] = validated
        validated_hashes[validated] = asset_digest
    collision = _find_prefix_collision(seen)
    if collision is not None:
        raise PatchPakError(
            "patch pak verification failed: entry path "
            f"{collision[0]!r} collides with {collision[1]!r}"
        )
    return validated_hashes


def verify_patch_pak(
    pak_path: str | os.PathLike[str],
    repak: RepakCli,
    *,
    mod_id: str,
    version: str = RECORD_PAK_VERSION,
    mount_point: str = RECORD_PAK_MOUNT_POINT,
) -> PatchPak:
    """Verify an existing Record patch pak with ``repak`` before installing."""
    if not isinstance(repak, RepakCli):
        raise PatchPakError("repak backend must be a RepakCli")
    patch_pak_install_path(mod_id)
    path = _validate_pak_file_path(pak_path)
    data = _read_pak_file(path)
    digest = _sha256(data)
    size = len(data)
    info, hashes = _verify_patch_pak_snapshot(
        data,
        path,
        repak,
        version=version,
        mount_point=mount_point,
    )
    hashes = _validate_archive_entries(hashes)
    if info.file_count is not None:
        if (
            not isinstance(info.file_count, int)
            or isinstance(info.file_count, bool)
            or info.file_count != len(hashes)
        ):
            raise PatchPakError(
                "patch pak verification failed: "
                f"file count {info.file_count!r} does not match {len(hashes)}"
            )
    current = _read_pak_file(path)
    if current != data:
        raise PatchPakError("patch pak changed during verification")
    return _make_verified_patch_pak(
        path=path,
        mod_id=mod_id,
        sha256=digest,
        size=size,
        pak_version=info.version,
        mount_point=info.mount_point,
        files=tuple(
            PatchPakFile(path=asset_path, sha256=hashes[asset_path])
            for asset_path in sorted(hashes)
        ),
        data=data,
    )


def _validate_patch_pak_files(files: object) -> None:
    if not isinstance(files, tuple) or not files:
        raise PatchPakError("patch pak metadata has no files")
    seen: dict[str, str] = {}
    for index, item in enumerate(files, start=1):
        if not isinstance(item, PatchPakFile):
            raise PatchPakError(f"patch pak metadata file {index} is invalid")
        try:
            path = validate_asset_path(item.path)
        except ContractError as exc:
            raise PatchPakError(
                f"patch pak metadata file {index} has an invalid path: {exc}"
            ) from exc
        if not path.startswith("Record/") or _is_reserved_pak_path(path):
            raise PatchPakError(
                f"patch pak metadata file {index} is not a safe Record path"
            )
        if not isinstance(item.sha256, str) or not _SHA256_RE.fullmatch(item.sha256):
            raise PatchPakError(
                f"patch pak metadata file {index} has an invalid digest"
            )
        if item.size is not None and (
            not isinstance(item.size, int)
            or isinstance(item.size, bool)
            or item.size < 0
        ):
            raise PatchPakError(
                f"patch pak metadata file {index} has an invalid size"
            )
        key = path.casefold()
        if key in seen:
            raise PatchPakError(
                "patch pak metadata has a duplicate or case-colliding path: "
                f"{path!r}"
            )
        seen[key] = path
    collision = _find_prefix_collision(seen)
    if collision is not None:
        raise PatchPakError(
            "patch pak metadata path collision: "
            f"{collision[0]!r} and {collision[1]!r}"
        )


def patch_pak_install_payload(patch_pak: PatchPak) -> InstallPayload:
    """Build a no-overwrite installer payload for a verified patch pak."""
    if not isinstance(patch_pak, PatchPak):
        raise PatchPakError("patch_pak must be a PatchPak")
    if patch_pak._verification is not _PATCH_PAK_VERIFICATION_TOKEN:
        raise PatchPakError(
            "patch pak must be produced by verify_patch_pak or build_patch_pak"
        )
    if patch_pak.pak_version != RECORD_PAK_VERSION:
        raise PatchPakError(
            f"unsupported patch pak version: {patch_pak.pak_version!r}"
        )
    if patch_pak.mount_point != RECORD_PAK_MOUNT_POINT:
        raise PatchPakError(
            f"unsupported patch pak mount point: {patch_pak.mount_point!r}"
        )
    _validate_patch_pak_files(patch_pak.files)
    destination = patch_pak_install_path(patch_pak.mod_id)
    if (
        not isinstance(patch_pak.path, (str, os.PathLike))
        or not isinstance(os.fspath(patch_pak.path), str)
        or "\x00" in os.fspath(patch_pak.path)
    ):
        raise PatchPakError("patch pak path must be a non-empty path")
    source = Path(patch_pak.path)
    if source.suffix.casefold() != ".pak":
        raise PatchPakError("patch pak must use a .pak extension")
    if _is_link(source, "patch pak") or not source.is_file():
        raise PatchPakError(f"patch pak is missing or not a regular file: {source}")
    if (
        not isinstance(patch_pak.sha256, str)
        or not _SHA256_RE.fullmatch(patch_pak.sha256)
        or not isinstance(patch_pak.size, int)
        or isinstance(patch_pak.size, bool)
        or patch_pak.size < 0
    ):
        raise PatchPakError("patch pak metadata has an invalid digest or size")
    verified_data = patch_pak._verified_data
    if not isinstance(verified_data, bytes):
        raise PatchPakError("patch pak verified snapshot is missing")
    if len(verified_data) != patch_pak.size or _sha256(verified_data) != patch_pak.sha256:
        raise PatchPakError("patch pak verified snapshot is invalid")
    data = _read_pak_file(source)
    if len(data) != patch_pak.size or _sha256(data) != patch_pak.sha256:
        raise PatchPakError("patch pak changed after verification")
    if data != verified_data:
        raise PatchPakError("patch pak changed after verification")
    return InstallPayload(
        mod_id=patch_pak.mod_id,
        files=(
            InstallPayloadFile(
                path=destination,
                data=data,
                sha256=patch_pak.sha256,
                size=patch_pak.size,
            ),
        ),
        allow_replace=False,
    )


def build_patch_pak(
    staged: StagedBuild,
    output_pak: str | os.PathLike[str],
    repak: RepakCli,
    *,
    version: str = RECORD_PAK_VERSION,
    mount_point: str = RECORD_PAK_MOUNT_POINT,
) -> PatchPak:
    """Package changed staged outputs into a verified Record patch pak."""
    if not isinstance(repak, RepakCli):
        raise PatchPakError("repak backend must be a RepakCli")
    selected = _validate_staged_files(staged)
    output = _validate_output_path(staged, output_pak)
    expected = {
        item.path: PatchPakFile(
            path=item.path,
            sha256=item.sha256,
            size=len(data),
        )
        for item, data in selected
    }
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PatchPakError(f"cannot create patch pak output directory: {exc}") from exc
    _assert_no_link_components(output, "patch pak output")
    if _is_link(output.parent, "patch pak output directory") or not output.parent.is_dir():
        raise PatchPakError(
            f"patch pak output directory is not a real directory: {output.parent}"
        )
    try:
        with (
            tempfile.TemporaryDirectory(prefix="moonanchor-patch-pak-") as input_temp,
            tempfile.TemporaryDirectory(
                prefix=".moonanchor-pak-", dir=output.parent
            ) as output_temp,
        ):
            input_root = Path(input_temp)
            temporary_pak = Path(output_temp) / "patch.pak"
            for item, data in selected:
                destination = input_root.joinpath(*item.path.split("/"))
                destination.parent.mkdir(parents=True, exist_ok=True)
                if not _is_within(
                    destination.resolve(strict=False), input_root.resolve()
                ):
                    raise PatchPakError(
                        f"staged path escapes the patch pak workspace: {item.path!r}"
                    )
                destination.write_bytes(data)
            try:
                repak.pack_directory(
                    input_root,
                    temporary_pak,
                    version=version,
                    mount_point=mount_point,
                )
            except (ContractError, RepakError) as exc:
                raise PatchPakError(f"cannot pack Record patch pak: {exc}") from exc
            if _is_link(temporary_pak, "packed patch pak") or not temporary_pak.is_file():
                raise PatchPakError("repak backend did not produce a patch pak file")
            try:
                packed_data = temporary_pak.read_bytes()
            except OSError as exc:
                raise PatchPakError(
                    f"cannot read packed patch pak: {exc}"
                ) from exc
            digest = _sha256(packed_data)
            size = len(packed_data)
            snapshot_pak = Path(output_temp) / "verified.pak"
            try:
                snapshot_pak.write_bytes(packed_data)
            except OSError as exc:
                raise PatchPakError(
                    f"cannot snapshot packed patch pak: {exc}"
                ) from exc
            try:
                info = repak.pak_info(snapshot_pak)
            except (ContractError, RepakError) as exc:
                raise PatchPakError(
                    f"cannot inspect Record patch pak with repak: {exc}"
                ) from exc
            if not isinstance(info, PakInfo):
                raise PatchPakError("repak backend returned invalid pak metadata")
            if info.mount_point != mount_point:
                raise PatchPakError(
                    "patch pak verification failed: "
                    f"mount point {info.mount_point!r} does not match {mount_point!r}"
                )
            if info.version != version:
                raise PatchPakError(
                    "patch pak verification failed: "
                    f"version {info.version!r} does not match {version!r}"
                )
            if info.file_count is not None:
                if (
                    not isinstance(info.file_count, int)
                    or isinstance(info.file_count, bool)
                    or info.file_count != len(selected)
                ):
                    raise PatchPakError(
                        "patch pak verification failed: "
                        f"file count {info.file_count!r} does not match {len(selected)}"
                    )
            try:
                actual = repak.hash_list(snapshot_pak)
            except (ContractError, RepakError) as exc:
                raise PatchPakError(
                    f"cannot verify Record patch pak with repak: {exc}"
                ) from exc
            actual = _validate_archive_entries(actual)
            expected_digests = {
                item.path: item.sha256 for item, _data in selected
            }
            if actual != expected_digests:
                missing = sorted(set(expected_digests) - set(actual))
                extra = sorted(set(actual) - set(expected_digests))
                mismatched = sorted(
                    path
                    for path in set(expected_digests) & set(actual)
                    if expected_digests[path] != actual[path]
                )
                raise PatchPakError(
                    "patch pak verification failed: "
                    f"missing={len(missing)} extra={len(extra)} "
                    f"mismatched={len(mismatched)}"
                )
            try:
                verified_data = snapshot_pak.read_bytes()
            except OSError as exc:
                raise PatchPakError(
                    f"cannot read verified patch pak snapshot: {exc}"
                ) from exc
            if verified_data != packed_data:
                raise PatchPakError(
                    "patch pak changed during verification"
                )
            _assert_no_link_components(output, "patch pak output")
            if output.exists():
                raise PatchPakError(f"patch pak output already exists: {output}")
            _publish_no_overwrite(snapshot_pak, output)
    except OSError as exc:
        raise PatchPakError(f"cannot package Record patch pak: {exc}") from exc
    return _make_verified_patch_pak(
        path=output,
        mod_id=staged.mod_id,
        sha256=digest,
        size=size,
        pak_version=version,
        mount_point=mount_point,
        files=tuple(expected[path] for path in sorted(expected)),
        data=packed_data,
    )


__all__ = [
    "PatchPak",
    "PatchPakError",
    "PatchPakFile",
    "RECORD_PAK_INSTALL_DIR",
    "RECORD_PAK_MOUNT_POINT",
    "RECORD_PAK_VERSION",
    "RECORD_PATCH_PAK_SUFFIX",
    "build_patch_pak",
    "patch_pak_install_path",
    "patch_pak_install_payload",
    "verify_patch_pak",
]
