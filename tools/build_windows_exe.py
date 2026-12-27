"""Build the optional standalone Windows moonanchor executable archive.

This script runs only in Windows build environments. PyInstaller is a build
dependency; the resulting executable bundles the same stdlib-only Python
package. Release builds can include a pinned `repak` executable and licenses
so patch-pak operations work for players without a separate install.

Reproducibility: PyInstaller is run with a fixed `PYTHONHASHSEED` and
`SOURCE_DATE_EPOCH`, and the surrounding one-folder archive is written with
sorted entries and fixed ZIP metadata. On the same source tree and toolchain
(pinned PyInstaller and CPython distribution), repeated builds produce
byte-identical archives and checksums. `--verify-reproducible` builds twice
and compares the outputs. `SOURCE_DATE_EPOCH` may be supplied explicitly; when
omitted the latest git commit time is used, falling back to a fixed epoch.
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ENTRY_SCRIPT = ROOT / "tools" / "windows_exe_entry.py"
WINDOWS_SPEC = ROOT / "tools" / "moonanchor_windows.spec"
_QUICKSTART_SOURCE = ROOT / "tools" / "windows_quickstart.txt"
_ASSETS_SOURCE_DIR = ROOT / "moonanchor" / "assets"
_ASSET_FILES = ("logo.png", "logo-64.png")
_REPAK_BUNDLE_FILES = (
    "repak.exe",
    "LICENSE-APACHE",
    "LICENSE-MIT",
    "README.md",
)
_FIXED_ZIP_TIME = (1980, 1, 1, 0, 0, 0)
_REPRODUCIBLE_HASH_SEED = "0"
_DEFAULT_SOURCE_DATE_EPOCH = 315532800  # 1980-01-01T00:00:00Z
_SOURCE_DATE_EPOCH_RE = re.compile(r"[0-9]{1,10}\Z")
_MAX_U32 = 0xFFFFFFFF


class WindowsExeError(ValueError):
    """Raised when the Windows executable archive cannot be built."""


def _package_version() -> str:
    sys.path.insert(0, str(ROOT))
    import moonanchor

    return moonanchor.__version__


def _iter_regular_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or path.is_junction():
            raise WindowsExeError(f"built executable contains a link: {path}")
        if path.is_file():
            files.append(path)
        elif path.is_dir():
            continue
        else:
            raise WindowsExeError(
                f"built executable contains an unsupported entry: {path}"
            )
    return files


def _write_deterministic_zip(
    source_dir: Path,
    archive_path: Path,
    root_name: str,
) -> None:
    files = _iter_regular_files(source_dir)
    if not files:
        raise WindowsExeError("built executable directory is empty")
    entries: list[tuple[str, Path]] = []
    for path in files:
        relative = path.relative_to(source_dir).as_posix()
        entries.append((f"{root_name}/{relative}", path))
    entries.sort(key=lambda item: item[0])
    try:
        with archive_path.open("xb") as raw:
            with zipfile.ZipFile(
                raw,
                "w",
                compression=zipfile.ZIP_DEFLATED,
                compresslevel=9,
            ) as archive:
                for arcname, path in entries:
                    info = zipfile.ZipInfo(arcname, _FIXED_ZIP_TIME)
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.create_system = 3
                    info.external_attr = 0o100644 << 16
                    archive.writestr(
                        info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9
                    )
    except FileExistsError as exc:
        raise WindowsExeError(
            f"Windows executable archive already exists: {archive_path}"
        ) from exc
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        try:
            archive_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise WindowsExeError(
            f"cannot write Windows executable archive: {exc}"
        ) from exc


def _validate_source_date_epoch(value: object) -> str:
    if not isinstance(value, str) or _SOURCE_DATE_EPOCH_RE.fullmatch(value) is None:
        raise WindowsExeError(
            "SOURCE_DATE_EPOCH must be a non-negative integer number of seconds"
        )
    epoch = int(value)
    if epoch > _MAX_U32:
        raise WindowsExeError(
            "SOURCE_DATE_EPOCH must fit in an unsigned 32-bit timestamp"
        )
    return str(epoch)


def _git_source_date_epoch() -> str | None:
    try:
        result = subprocess.run(
            ["git", "log", "-1", "--format=%ct"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    value = result.stdout.strip()
    if (
        _SOURCE_DATE_EPOCH_RE.fullmatch(value) is None
        or int(value) > _MAX_U32
    ):
        return None
    return str(int(value))


def _resolve_source_date_epoch(
    env: Mapping[str, str] | None = None,
) -> str:
    values = os.environ if env is None else env
    if "SOURCE_DATE_EPOCH" in values:
        return _validate_source_date_epoch(values["SOURCE_DATE_EPOCH"])
    from_git = _git_source_date_epoch()
    if from_git is not None:
        return from_git
    return str(_DEFAULT_SOURCE_DATE_EPOCH)


def _reproducible_build_environment(
    source_date_epoch: str,
) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONHASHSEED"] = _REPRODUCIBLE_HASH_SEED
    env["SOURCE_DATE_EPOCH"] = _validate_source_date_epoch(
        source_date_epoch
    )
    return env


def _python_license_source() -> Path:
    """Locate the license supplied with the Python runtime being bundled."""
    source = Path(sys.base_prefix) / "LICENSE.txt"
    if not source.is_file():
        raise WindowsExeError(f"missing Python runtime license: {source}")
    return source


# These hashes identify the OpenSSL and libffi DLLs in the verified
# CPython 3.12.16+20261201 Windows standalone distribution.
_RUNTIME_NOTICE_DLLS = {
    "libffi-8.dll": "58fbee63b5522f617d9ccea994a05c43b2638dabf66ac267949cafbf178db000",
    "libcrypto-3-x64.dll": "1ba421c57e9616284cdd3c229603c4bbf742b4651ce260a964119fb666dd613a",
    "libssl-3-x64.dll": "ee91ccf667f24d31be70a1a7003eaf4351cc743434cb2ccca4a0f1515154a98c",
}
_RUNTIME_NOTICE_FILES = (
    "libffi-3.8.2/LICENSE",
    "openssl-3.5.10/LICENSE.txt",
    "openssl-3.5.10/COPYRIGHT.txt",
    "microsoft/REDISTRIBUTION.md",
)


def _stage_runtime_notices(built_dir: Path) -> None:
    """Only attach version-specific notices to the verified runtime DLLs."""
    for name, expected in _RUNTIME_NOTICE_DLLS.items():
        dll = built_dir / "_internal" / name
        if not dll.is_file() or _sha256_file(dll) != expected:
            raise WindowsExeError(
                f"unrecognized bundled {name}; verify runtime provenance and notices"
            )
    for relative in _RUNTIME_NOTICE_FILES:
        source = ROOT / "licenses" / relative
        if not source.is_file() or source.stat().st_size == 0:
            raise WindowsExeError(f"missing runtime notice: {source}")
        target = built_dir / "licenses" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def _verify_external_runtime(built_dir: Path) -> None:
    """Reject Microsoft runtime files after PyInstaller collection."""
    from PyInstaller.utils.win32.versioninfo import read_version_info_from_executable
    sys.path.insert(0, str(ROOT / "tools"))
    from windows_runtime_policy import is_prerequisite

    for path in _iter_regular_files(built_dir):
        if is_prerequisite(path.name):
            raise WindowsExeError(f"bundled Windows prerequisite: {path.name}")
        if path.suffix.lower() not in {".dll", ".pyd", ".exe"}:
            continue
        try:
            info = read_version_info_from_executable(str(path))
        except Exception as exc:
            # These Windows errors mean the PE has no version resource.
            if exc.args and exc.args[0] in (1812, 1813):
                continue
            raise WindowsExeError(f"cannot inspect runtime metadata: {path}") from exc
        if info is not None and "microsoft corporation" in str(info).lower():
            raise WindowsExeError(f"bundled Microsoft binary: {path.name}")


def _repak_bundle_sources(
    repak_dir: str | os.PathLike[str],
) -> tuple[tuple[str, Path], ...]:
    source = Path(repak_dir)
    if source.is_symlink() or source.is_junction() or not source.is_dir():
        raise WindowsExeError(f"invalid repak bundle directory: {source}")
    sources: list[tuple[str, Path]] = []
    for name in _REPAK_BUNDLE_FILES:
        path = source / name
        if path.is_symlink() or not path.is_file():
            raise WindowsExeError(f"missing repak bundle file: {path}")
        if path.stat().st_size == 0:
            raise WindowsExeError(f"empty repak bundle file: {path}")
        sources.append((name, path))
    return tuple(sources)


def _stage_repak_bundle(
    built_dir: Path, sources: tuple[tuple[str, Path], ...]
) -> None:
    for name, source_path in sources:
        if name == "repak.exe":
            target = built_dir / name
        else:
            target = built_dir / "licenses" / "repak" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_path, target)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def build_windows_exe(
    output_dir: str | os.PathLike[str],
    *,
    python: str | None = None,
    repak_dir: str | os.PathLike[str] | None = None,
) -> tuple[Path, Path]:
    """Build a one-folder PyInstaller executable and deterministic zip."""
    if sys.platform != "win32":
        raise WindowsExeError(
            "the standalone Windows executable can only be built on Windows"
        )
    if python is None:
        python = sys.executable
    source_date_epoch = _resolve_source_date_epoch()
    build_env = _reproducible_build_environment(source_date_epoch)
    output = Path(output_dir)
    version = _package_version()
    archive_path = output / f"moonanchor-{version}-win64.zip"
    checksum_path = output / "SHA256SUMS"
    if archive_path.exists() or archive_path.is_symlink():
        raise WindowsExeError(
            f"Windows executable archive already exists: {archive_path}"
        )
    if checksum_path.exists() or checksum_path.is_symlink():
        raise WindowsExeError(
            f"checksum file already exists: {checksum_path}"
        )
    if not ENTRY_SCRIPT.is_file() or not WINDOWS_SPEC.is_file():
        raise WindowsExeError("missing Windows entry script or spec")
    if not _QUICKSTART_SOURCE.is_file():
        raise WindowsExeError(
            f"missing Windows quickstart file: {_QUICKSTART_SOURCE}"
        )
    for asset_name in _ASSET_FILES:
        asset_path = _ASSETS_SOURCE_DIR / asset_name
        if not asset_path.is_file() or asset_path.is_symlink():
            raise WindowsExeError(
                f"missing UI asset file: {asset_path}"
            )
    repak_sources = (
        _repak_bundle_sources(repak_dir) if repak_dir is not None else None
    )
    try:
        output.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise WindowsExeError(
            f"cannot create output directory {output}: {exc}"
        ) from exc
    try:
        import PyInstaller  # noqa: F401
    except ImportError as exc:
        raise WindowsExeError(
            "PyInstaller is required to build the Windows executable; "
            "install the pinned build dependency first"
        ) from exc
    with tempfile.TemporaryDirectory(prefix="moonanchor-exe-") as temp:
        temp_root = Path(temp)
        dist_dir = temp_root / "dist"
        work_dir = temp_root / "work"
        build_env["PYINSTALLER_CONFIG_DIR"] = str(temp_root / "pyinstaller-cache")
        command = [
            python, "-m", "PyInstaller",
            "--noconfirm", "--clean",
            "--distpath", str(dist_dir),
            "--workpath", str(work_dir),
            str(WINDOWS_SPEC),
        ]
        try:
            result = subprocess.run(
                command,
                cwd=ROOT,
                env=build_env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=600,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise WindowsExeError(f"cannot run PyInstaller: {exc}") from exc
        if result.returncode != 0:
            tail = (result.stdout + result.stderr)[-4000:]
            raise WindowsExeError(
                f"PyInstaller failed ({result.returncode}): {tail}"
            )
        built_dir = dist_dir / "moonanchor"
        executable = built_dir / "moonanchor.exe"
        if not executable.is_file():
            raise WindowsExeError(
                f"PyInstaller did not create expected executable: {executable}"
            )
        shutil.copyfile(_QUICKSTART_SOURCE, built_dir / "QUICKSTART.txt")
        shutil.copyfile(ROOT / "LICENSE", built_dir / "LICENSE.txt")
        python_license = built_dir / "licenses" / "python" / "LICENSE.txt"
        python_license.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_python_license_source(), python_license)
        _stage_runtime_notices(built_dir)
        if repak_sources is not None:
            _stage_repak_bundle(built_dir, repak_sources)
        _verify_external_runtime(built_dir)
        staging_zip = temp_root / "bundle.zip"
        _write_deterministic_zip(
            built_dir, staging_zip, f"moonanchor-{version}-win64"
        )
        try:
            with staging_zip.open("rb") as source, archive_path.open("xb") as target:
                shutil.copyfileobj(source, target, length=1024 * 1024)
        except FileExistsError as exc:
            raise WindowsExeError(
                f"Windows executable archive already exists: {archive_path}"
            ) from exc
        except OSError as exc:
            try:
                archive_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise WindowsExeError(
                f"cannot publish Windows executable archive: {exc}"
            ) from exc
    digest = _sha256_file(archive_path)
    try:
        checksum_path.write_text(
            f"{digest}  {archive_path.name}\n", encoding="ascii"
        )
    except OSError as exc:
        try:
            archive_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise WindowsExeError(f"cannot write checksum file: {exc}") from exc
    return archive_path, checksum_path


def _remove_build_outputs(*paths: Path) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _reproducibility_mismatches(
    archive: Path,
    checksum: Path,
    second_archive: Path,
    second_checksum: Path,
) -> list[str]:
    mismatches: list[str] = []
    if archive.name != second_archive.name:
        mismatches.append(
            f"archive name {archive.name!r} != {second_archive.name!r}"
        )
    first_digest = _sha256_file(archive)
    second_digest = _sha256_file(second_archive)
    if first_digest != second_digest:
        mismatches.append(
            f"archive SHA-256 {first_digest} != {second_digest}"
        )
    first_checksum = checksum.read_bytes()
    second_checksum_bytes = second_checksum.read_bytes()
    if first_checksum != second_checksum_bytes:
        mismatches.append(
            "checksum file "
            f"{first_checksum!r} != {second_checksum_bytes!r}"
        )
    return mismatches


def verify_reproducible_windows_exe(
    output_dir: str | os.PathLike[str],
    *,
    python: str | None = None,
    repak_dir: str | os.PathLike[str] | None = None,
) -> tuple[Path, Path]:
    """Build twice and require byte-identical archive and checksum files."""
    build_options: dict[str, object] = {"python": python}
    if repak_dir is not None:
        build_options["repak_dir"] = repak_dir
    archive, checksum = build_windows_exe(output_dir, **build_options)
    try:
        with tempfile.TemporaryDirectory(
            prefix="moonanchor-exe-repro-"
        ) as temp:
            second_archive, second_checksum = build_windows_exe(
                Path(temp) / "output", **build_options
            )
            mismatches = _reproducibility_mismatches(
                archive, checksum, second_archive, second_checksum
            )
    except BaseException:
        _remove_build_outputs(archive, checksum)
        raise
    if mismatches:
        _remove_build_outputs(archive, checksum)
        raise WindowsExeError(
            "Windows executable build is not reproducible: "
            + "; ".join(mismatches)
        )
    return archive, checksum


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build the optional standalone Windows moonanchor archive"
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("dist") / "windows",
        help="directory for the executable zip and SHA256SUMS",
    )
    parser.add_argument(
        "--verify-reproducible",
        action="store_true",
        help="build twice and require byte-identical archive and checksum output",
    )
    parser.add_argument(
        "--repak-dir",
        type=Path,
        default=None,
        help="directory from tools/fetch_repak.py to bundle repak.exe and licenses",
    )
    final_args = parser.parse_args(argv)
    try:
        if final_args.verify_reproducible:
            archive, checksum = verify_reproducible_windows_exe(
                final_args.output, repak_dir=final_args.repak_dir
            )
        else:
            archive, checksum = build_windows_exe(
                final_args.output, repak_dir=final_args.repak_dir
            )
    except (WindowsExeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if final_args.verify_reproducible:
        print(f"Verified reproducible build: {archive.name}")
    print(f"Built Windows executable archive: {archive}")
    print(f"Checksums: {checksum}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
