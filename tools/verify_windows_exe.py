"""Verify a built standalone Windows moonanchor zip archive."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from windows_runtime_policy import is_prerequisite
_VERSION_RE = re.compile(r"^moonanchor-([^-]+)-win64\.zip$")
_EXPECTED_VALIDATE = "Valid format 1.0.0; checked 1 content file(s)"
_EXPECTED_REPAK_VERSION = "repak_cli 0.2.3"
_REPAK_REQUIRED_FILES = (
    "repak.exe",
    "QUICKSTART.txt",
    "licenses/repak/LICENSE-APACHE",
    "licenses/repak/LICENSE-MIT",
    "licenses/repak/README.md",
)


class WindowsExeVerifyError(ValueError):
    """Raised when the Windows executable archive fails verification."""


def find_archive(path: str | os.PathLike[str]) -> tuple[Path, str]:
    archive = Path(path)
    match = _VERSION_RE.fullmatch(archive.name)
    if match is None:
        raise WindowsExeVerifyError(
            f"unexpected Windows executable archive name: {archive.name!r}"
        )
    if not archive.is_file():
        raise WindowsExeVerifyError(f"archive does not exist: {archive}")
    return archive, match.group(1)


def _safe_members(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    members = archive.infolist()
    if not members:
        raise WindowsExeVerifyError("archive is empty")
    seen: set[str] = set()
    for info in members:
        name = info.filename
        if (
            not name
            or name.startswith("/")
            or "\\" in name
            or ":" in name
            or "\x00" in name
            or any(part in ("", ".", "..") for part in name.split("/"))
        ):
            raise WindowsExeVerifyError(f"unsafe archive member: {name!r}")
        if is_prerequisite(name):
            raise WindowsExeVerifyError(f"bundled Windows prerequisite: {name!r}")
        if name in seen:
            raise WindowsExeVerifyError(f"duplicate archive member: {name!r}")
        seen.add(name)
        if info.is_dir():
            continue
        if ((info.external_attr >> 16) & 0o170000) == 0o120000:
            raise WindowsExeVerifyError(f"archive member is a link: {name!r}")
    return members


def _extract_archive(archive_path: Path, destination: Path) -> None:
    try:
        with zipfile.ZipFile(archive_path, "r") as archive:
            members = _safe_members(archive)
            for info in members:
                target = destination.joinpath(*info.filename.split("/"))
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info, "r") as source, target.open("xb") as sink:
                    shutil.copyfileobj(source, sink, length=1024 * 1024)
    except WindowsExeVerifyError:
        raise
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        raise WindowsExeVerifyError(
            f"cannot extract Windows executable archive: {exc}"
        ) from exc


def _clean_environment() -> dict[str, str]:
    env = dict(os.environ)
    for key in (
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONSTARTUP",
        "PYTHONUSERBASE",
        "VIRTUAL_ENV",
    ):
        env.pop(key, None)
    windows_dir = env.get("SystemRoot", r"C:\Windows")
    env["PATH"] = os.pathsep.join(
        [os.path.join(windows_dir, "System32"), windows_dir]
    )
    return env


def _run(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            env=_clean_environment(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise WindowsExeVerifyError(f"cannot run executable: {exc}") from exc
    if result.returncode != 0:
        raise WindowsExeVerifyError(
            f"executable failed ({result.returncode}): {result.stdout}{result.stderr}"
        )
    return result


def verify_windows_exe(
    archive_path: str | os.PathLike[str], *, require_repak: bool = False
) -> str:
    if sys.platform != "win32":
        raise WindowsExeVerifyError(
            "the standalone Windows executable can only be verified on Windows"
        )
    archive, version = find_archive(archive_path)
    with tempfile.TemporaryDirectory(prefix="moonanchor-exe-verify-") as temp:
        root = Path(temp)
        extracted = root / "extracted"
        extracted.mkdir()
        _extract_archive(archive.resolve(), extracted)
        top_name = f"moonanchor-{version}-win64"
        executable = extracted / top_name / "moonanchor.exe"
        if not executable.is_file():
            raise WindowsExeVerifyError(
                f"archive is missing {top_name}/moonanchor.exe"
            )
        if require_repak:
            for relative in _REPAK_REQUIRED_FILES:
                if not (extracted / top_name / relative).is_file():
                    raise WindowsExeVerifyError(
                        f"archive is missing {top_name}/{relative}"
                    )
            repak = extracted / top_name / "repak.exe"
            repak_output = _run([str(repak), "--version"], root)
            if repak_output.stdout.strip() != _EXPECTED_REPAK_VERSION:
                raise WindowsExeVerifyError(
                    "bundled repak version output mismatch: "
                    f"{repak_output.stdout.strip()!r}"
                )
        version_output = _run([str(executable), "--version"], root)
        if version_output.stdout.strip() != f"moonanchor {version}":
            raise WindowsExeVerifyError(
                "executable version output mismatch: "
                f"{version_output.stdout.strip()!r}"
            )
        studio_output = _run([str(executable), "creator", "--check-studio"], root)
        if studio_output.stdout.strip() != "Studio preview resources verified.":
            raise WindowsExeVerifyError("executable Studio verification failed")
        sample = root / "lantern"
        shutil.copytree(ROOT / "examples" / "lantern", sample)
        validate_output = _run(
            [str(executable), "validate", str(sample / "manifest.json")],
            root,
        )
        if _EXPECTED_VALIDATE not in validate_output.stdout:
            raise WindowsExeVerifyError(
                "executable validation output mismatch: "
                f"{validate_output.stdout.strip()!r}"
            )
        return f"Verified Windows executable archive {archive.name} (moonanchor {version})"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify a built standalone Windows moonanchor zip archive"
    )
    parser.add_argument("archive", type=Path)
    parser.add_argument(
        "--require-repak",
        action="store_true",
        help="require bundled repak.exe, licenses, and matching version",
    )
    args = parser.parse_args(argv)
    try:
        print(
            verify_windows_exe(
                args.archive, require_repak=args.require_repak
            )
        )
    except (WindowsExeVerifyError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
