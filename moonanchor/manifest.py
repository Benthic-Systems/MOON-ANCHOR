"""Validate declarative MOON ANCHOR data without loading or executing it."""
import json
import os
from pathlib import Path
import re
import stat

from .contracts import (
    ContractError,
    ModOperation,
    strip_extended_path_prefix,
    validate_mod_id,
)


SUPPORTED_FORMAT_VERSIONS = ("1.0.0", "1.1.0")
OPERATIONS_FORMAT_VERSION = "1.1.0"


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
    try:
        value = json.loads(
            raw.decode("utf-8"), object_pairs_hook=unique_pairs
        )
    except RecursionError as exc:
        raise ValueError("JSON nesting is too deep") from exc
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
    if not strip_extended_path_prefix(path.resolve()).is_relative_to(
        strip_extended_path_prefix(root.resolve())
    ):
        raise ValueError("content escapes manifest directory")
    return path


def _parse_operations(entries):
    if not isinstance(entries, list) or not 1 <= len(entries) <= 100:
        raise ValueError("operations must contain 1 to 100 entries")
    operations = []
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict) or set(entry) != {"op", "target", "params"}:
            raise ValueError(
                f"operation {index} must contain only op, target, and params"
            )
        try:
            operations.append(
                ModOperation(entry["op"], entry["target"], entry["params"])
            )
        except ContractError as exc:
            raise ValueError(f"invalid operation {index}: {exc}") from exc
    return tuple(operations)


def read_validated_manifest(manifest):
    """Read and validate a manifest and return its checked content in order."""
    manifest = Path(manifest).resolve()
    data = read_object(manifest)
    version = data.get("format_version")
    if version == "1.0.0":
        expected = {"format_version", "id", "content"}
    elif version == OPERATIONS_FORMAT_VERSION:
        expected = {"format_version", "id", "content", "operations"}
    else:
        raise ValueError("unsupported format version")
    if set(data) != expected:
        raise ValueError("unexpected or missing manifest fields")
    try:
        validate_mod_id(data["id"])
    except ContractError as exc:
        raise ValueError("invalid mod id") from exc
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
    result = {"format_version": version, "id": data["id"], "content": content}
    if version == OPERATIONS_FORMAT_VERSION:
        result["operations"] = _parse_operations(data["operations"])
    return result


def validate(manifest):
    """Validate a manifest and its content files; return (format_version, content_count)."""
    data = read_validated_manifest(manifest)
    return data["format_version"], len(data["content"])
