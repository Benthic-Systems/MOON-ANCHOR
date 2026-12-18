"""Load validated MOON ANCHOR content as read-only records."""
import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import sys

from validate import read_validated_manifest, terminal_text


@dataclass(frozen=True)
class ContentRecord:
    source: str
    title: str
    description: str


@dataclass(frozen=True)
class LoadedMod:
    format_version: str
    id: str
    content: tuple[ContentRecord, ...]


def load_mod(manifest: str | Path) -> LoadedMod:
    """Read a manifest into immutable records, preserving its content order."""
    data = read_validated_manifest(manifest)
    return LoadedMod(
        format_version=data["format_version"],
        id=data["id"],
        content=tuple(ContentRecord(**item) for item in data["content"]),
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Preview validated MOON ANCHOR content")
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args(argv)
    try:
        mod = load_mod(args.manifest)
    except (ValueError, OSError, RecursionError) as exc:
        print(f"Invalid: {terminal_text(str(exc))}", file=sys.stderr)
        return 1
    print(json.dumps(asdict(mod), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
