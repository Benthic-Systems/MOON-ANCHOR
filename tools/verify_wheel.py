"""Verify a built moonanchor wheel in a fresh temporary virtual environment."""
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
_WHEEL_RE = re.compile(r"^moonanchor-([^-]+)-.*\.whl$")
_EXPECTED_VALIDATE = "Valid format 1.0.0; checked 1 content file(s)"


def find_wheel(dist: Path) -> tuple[Path, str]:
    wheels = sorted(dist.glob("moonanchor-*.whl"))
    if len(wheels) != 1:
        raise ValueError(
            f"expected one moonanchor wheel in {dist}, found {len(wheels)}"
        )
    wheel = wheels[0]
    match = _WHEEL_RE.fullmatch(wheel.name)
    if match is None:
        raise ValueError(f"unexpected wheel filename: {wheel.name!r}")
    return wheel, match.group(1)


def _venv_python(env_dir: Path) -> Path:
    if sys.platform == "win32":
        return env_dir / "Scripts" / "python.exe"
    return env_dir / "bin" / "python"


def _venv_script(env_dir: Path, name: str) -> Path:
    if sys.platform == "win32":
        return env_dir / "Scripts" / f"{name}.exe"
    return env_dir / "bin" / name


def _run(command: list[str], cwd: Path) -> subprocess.CompletedProcess:
    result = subprocess.run(
        command,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"command failed ({result.returncode}): {' '.join(command)}\n"
            f"{result.stdout}{result.stderr}"
        )
    return result


def verify_wheel(wheel: Path, version: str) -> str:
    with tempfile.TemporaryDirectory(prefix="moonanchor-wheel-") as temp:
        root = Path(temp)
        env_dir = root / "venv"
        venv.EnvBuilder(with_pip=True, clear=True).create(env_dir)
        python = _venv_python(env_dir)
        _run(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--no-deps",
                "--disable-pip-version-check",
                str(wheel.resolve()),
            ],
            cwd=root,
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
            raise RuntimeError("installed wheel Studio verification failed")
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
        return f"Verified installed wheel {wheel.name} (moonanchor {version})"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Install a built wheel in a fresh venv and verify its CLI"
    )
    parser.add_argument(
        "dist",
        type=Path,
        nargs="?",
        default=Path("dist"),
        help="distribution directory containing one moonanchor wheel",
    )
    args = parser.parse_args(argv)
    try:
        wheel, version = find_wheel(args.dist)
        print(verify_wheel(wheel, version))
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
