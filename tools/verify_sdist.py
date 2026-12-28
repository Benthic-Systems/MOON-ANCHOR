"""Verify a built moonanchor sdist installs into a fresh temporary venv."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import venv

ROOT = Path(__file__).resolve().parents[1]
_SDIST_RE = re.compile(r"^moonanchor-([^-]+)\.tar\.gz$")
_EXPECTED_VALIDATE = "Valid format 1.0.0; checked 1 content file(s)"


def find_sdist(dist: Path) -> tuple[Path, str]:
    sdists = sorted(dist.glob("moonanchor-*.tar.gz"))
    if len(sdists) != 1:
        raise ValueError(
            f"expected one moonanchor sdist in {dist}, found {len(sdists)}"
        )
    sdist = sdists[0]
    match = _SDIST_RE.fullmatch(sdist.name)
    if match is None:
        raise ValueError(f"unexpected sdist filename: {sdist.name!r}")
    return sdist, match.group(1)


def _venv_python(env_dir: Path) -> Path:
    if sys.platform == "win32":
        return env_dir / "Scripts" / "python.exe"
    return env_dir / "bin" / "python"


def _venv_script(env_dir: Path, name: str) -> Path:
    if sys.platform == "win32":
        return env_dir / "Scripts" / f"{name}.exe"
    return env_dir / "bin" / name


def _run(command: list[str], cwd: Path, timeout: int = 120) -> subprocess.CompletedProcess:
    result = subprocess.run(
        command,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"command failed ({result.returncode}): {' '.join(command)}\n"
            f"{result.stdout}{result.stderr}"
        )
    return result


def verify_sdist(sdist: Path, version: str, *, offline: bool = False) -> str:
    with tempfile.TemporaryDirectory(prefix="moonanchor-sdist-") as temp:
        root = Path(temp)
        env_dir = root / "venv"
        venv.EnvBuilder(with_pip=True, clear=True).create(env_dir)
        python = _venv_python(env_dir)
        install_source = sdist.resolve()
        if offline:
            # Use the caller's installed build backend without contacting an index.
            wheels = root / "wheels"
            wheels.mkdir()
            _run([
                sys.executable, "-m", "pip", "wheel", "--no-index", "--no-cache-dir",
                "--no-build-isolation", "--no-deps", "--wheel-dir", str(wheels),
                str(install_source),
            ], cwd=root, timeout=300)
            built = list(wheels.glob("moonanchor-*.whl"))
            if len(built) != 1:
                raise RuntimeError("sdist did not produce exactly one wheel")
            install_source = built[0]
        _run(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--no-deps",
                "--disable-pip-version-check",
                str(install_source),
            ],
            cwd=root,
            timeout=300,
        )
        verify_cwd = root / "verify-cwd"
        verify_cwd.mkdir()
        shutil.copytree(
            ROOT / "examples" / "lantern", verify_cwd / "lantern"
        )
        installed = _run(
            [
                str(python),
                "-c",
                "import moonanchor; "
                "print(moonanchor.__version__); "
                "print(moonanchor.__file__)",
            ],
            cwd=verify_cwd,
        )
        lines = installed.stdout.strip().splitlines()
        if len(lines) != 2 or lines[0] != version:
            raise RuntimeError(
                f"installed package version mismatch: expected {version!r}, "
                f"got {installed.stdout.strip()!r}"
            )
        module_path = Path(lines[1]).resolve()
        if not module_path.is_relative_to(env_dir.resolve()):
            raise RuntimeError(
                f"installed package imported outside venv: {module_path}"
            )
        console = _venv_script(env_dir, "moonanchor")
        version_output = _run([str(console), "--version"], cwd=verify_cwd)
        if version_output.stdout.strip() != f"moonanchor {version}":
            raise RuntimeError(
                "console script version mismatch: "
                f"{version_output.stdout.strip()!r}"
            )
        studio_output = _run([str(console), "creator", "--check-studio"], cwd=verify_cwd)
        if studio_output.stdout.strip() != "Studio preview resources verified.":
            raise RuntimeError("installed sdist Studio verification failed")
        validate_output = _run(
            [
                str(console),
                "validate",
                str(verify_cwd / "lantern" / "manifest.json"),
            ],
            cwd=verify_cwd,
        )
        if _EXPECTED_VALIDATE not in validate_output.stdout:
            raise RuntimeError(
                "console validation output mismatch: "
                f"{validate_output.stdout.strip()!r}"
            )
        return f"Verified installed sdist {sdist.name} (moonanchor {version})"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Install a built sdist in a fresh venv and verify its CLI"
    )
    parser.add_argument(
        "dist",
        type=Path,
        nargs="?",
        default=Path("dist"),
        help="distribution directory containing one moonanchor sdist",
    )
    parser.add_argument("--offline", action="store_true",
                        help="build with the caller's installed backend without accessing an index")
    args = parser.parse_args(argv)
    try:
        sdist, version = find_sdist(args.dist)
        print(verify_sdist(sdist, version, offline=args.offline))
    except (
        OSError,
        RuntimeError,
        ValueError,
        subprocess.SubprocessError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
