"""Display validated MOON ANCHOR content in a terminal."""
import argparse
from pathlib import Path
import sys

from importer import LoadedMod, load_mod


def terminal_text(value: str) -> str:
    """Escape controls and non-ASCII characters before terminal display."""
    return "".join(
        char if " " <= char <= "~" and char != "\\" else char.encode("unicode_escape").decode("ascii")
        for char in value
    )


def render_preview(mod: LoadedMod) -> str:
    """Format an imported mod without changing its records."""
    lines = [
        "MOON ANCHOR preview",
        f"Mod: {terminal_text(mod.id)}",
        f"Format: {terminal_text(mod.format_version)}",
        f"Content: {len(mod.content)}",
    ]
    for index, item in enumerate(mod.content, start=1):
        lines.extend([
            "",
            f"{index}. {terminal_text(item.title)}",
            f"   Source: {terminal_text(item.source)}",
            f"   Description: {terminal_text(item.description)}",
        ])
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Preview validated MOON ANCHOR content")
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args(argv)
    try:
        mod = load_mod(args.manifest)
    except (ValueError, OSError, RecursionError) as exc:
        print(f"Invalid: {terminal_text(str(exc))}", file=sys.stderr)
        return 1
    print(render_preview(mod))
    return 0


if __name__ == "__main__":
    sys.exit(main())
