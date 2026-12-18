"""Command-line validation for MOON ANCHOR manifests."""
import argparse
from pathlib import Path
import sys

from .manifest import content_path, read_object, read_validated_manifest, validate
from .terminal import terminal_text


def main(argv=None):
    parser = argparse.ArgumentParser(description="Validate a MOON ANCHOR manifest")
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args(argv)
    try:
        version, count = validate(args.manifest)
    except (ValueError, OSError, RecursionError) as exc:
        print(f"Invalid: {terminal_text(str(exc))}", file=sys.stderr)
        return 1
    print(f"Valid format {version}; checked {count} content file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
