"""Load validated MOON ANCHOR content as read-only records."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys

from .manifest import read_validated_manifest
from .model import ContentRecord, LoadedMod, PayloadRecord
from .terminal import terminal_text


def load_mod(manifest: str | Path) -> LoadedMod:
    """Read a manifest into immutable records, preserving its content order."""
    data = read_validated_manifest(manifest)
    return LoadedMod(
        format_version=data["format_version"],
        id=data["id"],
        content=tuple(ContentRecord(**item) for item in data["content"]),
        operations=tuple(data.get("operations", ())),
        payloads=tuple(PayloadRecord(**item) for item in data.get("payloads", ())),
    )


def _serialize_mod(mod: LoadedMod) -> dict[str, object]:
    result: dict[str, object] = {
        "format_version": mod.format_version,
        "id": mod.id,
        "content": [asdict(item) for item in mod.content],
    }
    if mod.operations:
        result["operations"] = [item.to_dict() for item in mod.operations]
    if mod.payloads:
        result["payloads"] = [asdict(item) for item in mod.payloads]
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Inspect validated MOON ANCHOR content")
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args(argv)
    try:
        mod = load_mod(args.manifest)
    except (ValueError, OSError, RecursionError) as exc:
        print(f"Invalid: {terminal_text(str(exc))}", file=sys.stderr)
        return 1
    print(json.dumps(_serialize_mod(mod), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
