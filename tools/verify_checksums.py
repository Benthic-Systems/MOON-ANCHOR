"""Verify a sha256sum-style checksum file against its artifact directory."""
from __future__ import annotations

import argparse
from fnmatch import fnmatch
import hashlib
from pathlib import Path
import re
import sys

_LINE_RE = re.compile(r"^([0-9a-fA-F]{64}) [ *]([^\r\n]+)$")


def parse_checksums(text: str) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        match = _LINE_RE.fullmatch(line)
        if match is None:
            raise ValueError(
                f"malformed checksum line {line_number}: {line!r}"
            )
        digest = match.group(1).lower()
        name = match.group(2)
        path = Path(name)
        if (
            not name
            or path.is_absolute()
            or "\\" in name
            or any(part in ("", ".", "..") for part in path.parts)
            or len(path.parts) != 1
        ):
            raise ValueError(
                f"unsafe checksum filename on line {line_number}: {name!r}"
            )
        if name in seen:
            raise ValueError(f"duplicate checksum entry: {name!r}")
        seen.add(name)
        entries.append((digest, name))
    if not entries:
        raise ValueError("checksum file contains no entries")
    return entries


def verify_checksums(
    directory: Path,
    *,
    requirements: list[str] | None = None,
) -> tuple[str, ...]:
    checksum_file = directory / "SHA256SUMS"
    try:
        text = checksum_file.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"cannot read {checksum_file}: {exc}") from exc
    entries = parse_checksums(text)
    verified: list[str] = []
    for expected, name in entries:
        target = directory / name
        try:
            data = target.read_bytes()
        except OSError as exc:
            raise ValueError(f"cannot read artifact {name}: {exc}") from exc
        actual = hashlib.sha256(data).hexdigest()
        if actual != expected:
            raise ValueError(
                f"checksum mismatch for {name}: expected {expected}, got {actual}"
            )
        verified.append(name)
    for pattern in requirements or []:
        if not any(fnmatch(name, pattern) for name in verified):
            raise ValueError(
                f"checksum file has no entry matching required pattern {pattern!r}"
            )
    return tuple(verified)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify SHA256SUMS entries for a distribution directory"
    )
    parser.add_argument(
        "directory",
        type=Path,
        nargs="?",
        default=Path("dist"),
        help="directory containing SHA256SUMS and its referenced artifacts",
    )
    parser.add_argument(
        "--require",
        action="append",
        default=[],
        metavar="GLOB",
        help="require at least one verified entry matching this filename glob",
    )
    args = parser.parse_args(argv)
    try:
        verified = verify_checksums(
            args.directory, requirements=args.require
        )
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"Verified {len(verified)} checksum(s) in {args.directory}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
