"""Validate MOON ANCHOR data without loading or executing it."""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys


def terminal_text(value: str) -> str:
    """Escape controls and non-ASCII characters before terminal display."""
    return "".join(
        char if " " <= char <= "~" and char != "\\" else char.encode("unicode_escape").decode("ascii")
        for char in value
    )


def read_object(path):
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate key: {key}")
            result[key] = value
        return result

    # Check before opening devices or pipes, then verify the opened file as well.
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError("expected a regular JSON file")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("expected a regular JSON file")
        if info.st_size > 65536:
            raise ValueError("JSON file exceeds 64 KiB")
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("JSON file exceeds 64 KiB")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs)
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def content_path(root, name):
    if not isinstance(name, str) or not re.fullmatch(
        r"(?:[a-z0-9_-]+/)*[a-z0-9_-]+\.json", name
    ):
        raise ValueError("unsafe content path")
    parts = name.split("/")
    reserved = r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])"
    if any(re.fullmatch(reserved, part.split(".")[0]) for part in parts):
        raise ValueError("reserved content path")
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink() or path.is_junction():
            raise ValueError("linked content paths are forbidden")
    if not path.resolve().is_relative_to(root):
        raise ValueError("content escapes manifest directory")
    return path


def read_validated_manifest(manifest):
    """Read and validate a manifest and return its checked content in order."""
    manifest = Path(manifest).resolve()
    data = read_object(manifest)
    if set(data) != {"format_version", "id", "content"}:
        raise ValueError("unexpected or missing manifest fields")
    if data["format_version"] != "1.0.0":
        raise ValueError("unsupported format version")
    if not isinstance(data["id"], str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", data["id"]):
        raise ValueError("invalid mod id")
    entries = data["content"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= 100:
        raise ValueError("content must contain 1 to 100 paths")
    seen = set()
    content = []
    for name in entries:
        path = content_path(manifest.parent, name)
        if name in seen or path == manifest:
            raise ValueError("duplicate or self-referencing content")
        seen.add(name)
        item = read_object(path)
        if set(item) != {"title", "description"} or any(
            not isinstance(value, str) or not value.strip() or len(value) > 2000
            for value in item.values()
        ):
            raise ValueError("content must contain only title and description text")
        content.append({"source": name, "title": item["title"], "description": item["description"]})
    return {"format_version": data["format_version"], "id": data["id"], "content": content}


def validate(manifest):
    data = read_validated_manifest(manifest)
    return data["format_version"], len(data["content"])


def main():
    parser = argparse.ArgumentParser(description="Validate a MOON ANCHOR manifest")
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    try:
        version, count = validate(args.manifest)
    except (ValueError, OSError, RecursionError) as exc:
        print(f"Invalid: {terminal_text(str(exc))}", file=sys.stderr)
        return 1
    print(f"Valid format {version}; checked {count} content file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
