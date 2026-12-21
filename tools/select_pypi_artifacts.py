"""Select the verified wheel and sdist for PyPI trusted publishing."""
from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import sys
from pathlib import Path

from verify_checksums import parse_checksums

_WHEEL_RE = re.compile(r"^moonanchor-([^-]+)-.*\.whl$")
_SDIST_RE = re.compile(r"^moonanchor-([^-]+)\.tar\.gz$")


def _find_distribution(directory: Path, pattern: str, kind: str) -> Path:
    matches = sorted(directory.glob(pattern))
    if len(matches) != 1:
        raise ValueError(
            f"expected one moonanchor {kind} in {directory}, found {len(matches)}"
        )
    return matches[0]


def _read_checksums(manifest: Path) -> dict[str, str]:
    try:
        text = manifest.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"cannot read {manifest}: {exc}") from exc
    return {name: digest for digest, name in parse_checksums(text)}


def select_artifacts(
    source: Path,
    destination: Path,
    version: str,
) -> tuple[str, str]:
    """Copy exactly one wheel and sdist matching ``version`` to ``destination``."""
    wheel = _find_distribution(source, "moonanchor-*.whl", "wheel")
    sdist = _find_distribution(source, "moonanchor-*.tar.gz", "sdist")
    wheel_match = _WHEEL_RE.fullmatch(wheel.name)
    if wheel_match is None:
        raise ValueError(f"unexpected wheel filename: {wheel.name!r}")
    sdist_match = _SDIST_RE.fullmatch(sdist.name)
    if sdist_match is None:
        raise ValueError(f"unexpected sdist filename: {sdist.name!r}")
    for kind, found in (
        ("wheel", wheel_match.group(1)),
        ("sdist", sdist_match.group(1)),
    ):
        if found != version:
            raise ValueError(
                f"{kind} version {found!r} does not match release version "
                f"{version!r}"
            )
    checksums = _read_checksums(source / "SHA256SUMS")
    for item in (wheel, sdist):
        expected = checksums.get(item.name)
        if expected is None:
            raise ValueError(
                f"{item.name} is not covered by SHA256SUMS"
            )
        actual = hashlib.sha256(item.read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError(
                f"checksum mismatch for {item.name}: "
                f"expected {expected}, got {actual}"
            )
    if destination.exists() and (
        not destination.is_dir() or any(destination.iterdir())
    ):
        raise ValueError(
            f"destination {destination} is not an empty directory"
        )
    destination.mkdir(parents=True, exist_ok=True)
    for item in (wheel, sdist):
        shutil.copy2(item, destination / item.name)
    return wheel.name, sdist.name


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Select the verified wheel and sdist for PyPI publishing"
    )
    parser.add_argument(
        "source",
        type=Path,
        help="directory containing the built distributions",
    )
    parser.add_argument(
        "--version",
        required=True,
        help="release version, such as 1.2.3",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("pypi-dist"),
        help="empty destination directory (default: pypi-dist)",
    )
    args = parser.parse_args(argv)
    try:
        wheel, sdist = select_artifacts(
            args.source, args.output, args.version
        )
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"Selected PyPI distributions: {wheel}, {sdist}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
