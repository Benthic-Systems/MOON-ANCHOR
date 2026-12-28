"""Normalize a locally built sdist for repeatable gzip and tar metadata."""
from __future__ import annotations

import argparse
import gzip
import os
from pathlib import Path, PurePosixPath
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def source_epoch() -> int:
    value = os.environ.get("SOURCE_DATE_EPOCH")
    if value is None:
        try:
            value = subprocess.check_output(
                ["git", "log", "-1", "--format=%ct"], cwd=ROOT, text=True
            ).strip()
        except (OSError, subprocess.SubprocessError):
            value = "315532800"
    if not value.isascii() or not value.isdecimal() or not 0 <= int(value) <= 0xFFFFFFFF:
        raise ValueError("SOURCE_DATE_EPOCH must be an unsigned 32-bit integer")
    return int(value)


def normalize_sdist(path: Path, epoch: int, *, check: bool = False) -> None:
    if path.is_symlink() or not path.is_file() or not path.name.endswith(".tar.gz"):
        raise ValueError("expected a regular .tar.gz file")
    if not 0 <= epoch <= 0xFFFFFFFF:
        raise ValueError("epoch must be an unsigned 32-bit integer")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as raw:
            temporary = Path(raw.name)
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=epoch) as zipped:
                with tarfile.open(path, "r:gz") as original, tarfile.open(
                    fileobj=zipped, mode="w|", format=tarfile.PAX_FORMAT
                ) as output:
                    members = sorted(original.getmembers(), key=lambda item: item.name)
                    seen = set()
                    for member in members:
                        name = PurePosixPath(member.name)
                        if (not name.parts or name.is_absolute() or ".." in name.parts
                                or "\\" in member.name or member.name in seen
                                or not (member.isdir() or member.isfile())):
                            raise ValueError("unsupported sdist member: " + member.name)
                        seen.add(member.name)
                        info = tarfile.TarInfo(member.name)
                        info.type = tarfile.DIRTYPE if member.isdir() else tarfile.REGTYPE
                        info.mode = 0o755 if member.isdir() or member.mode & 0o111 else 0o644
                        info.size = 0 if member.isdir() else member.size
                        info.mtime = epoch
                        if member.isdir():
                            output.addfile(info)
                        else:
                            with original.extractfile(member) as content:
                                output.addfile(info, content)
        if check:
            if path.read_bytes() != temporary.read_bytes():
                raise ValueError("sdist metadata is not normalized")
        else:
            os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdist", type=Path)
    parser.add_argument("--check", action="store_true", help="verify without changing the archive")
    args = parser.parse_args()
    try:
        path = args.sdist
        if path.is_dir():
            archives = list(path.glob("moonanchor-*.tar.gz"))
            if len(archives) != 1:
                raise ValueError("expected exactly one moonanchor sdist")
            path = archives[0]
        normalize_sdist(path, source_epoch(), check=args.check)
    except (OSError, ValueError, tarfile.TarError) as exc:
        parser.exit(1, str(exc) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
