"""Extract changelog release notes for a version tag.

Used by the tag-driven release workflow and usable locally to preview the
GitHub Release body before tagging.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CHANGELOG = ROOT / "CHANGELOG.md"
_VERSION_RE = re.compile(
    r"v?([0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?)"
)
_SECTION_RE = re.compile(r"^## \[", re.MULTILINE)


def extract_release_notes(changelog: str, version: str) -> str:
    """Return the changelog section for ``version`` (optionally prefixed by v)."""
    match = _VERSION_RE.fullmatch(version)
    if match is None:
        raise ValueError(f"invalid release version: {version!r}")
    normalized = match.group(1)
    heading = re.compile(
        rf"^## \[{re.escape(normalized)}\](?:[ \t]+-[ \t]+[^\r\n]*)?[ \t]*$",
        re.MULTILINE,
    )
    headings = list(heading.finditer(changelog))
    if not headings:
        raise ValueError(
            f"CHANGELOG.md has no section for version {normalized}"
        )
    if len(headings) > 1:
        raise ValueError(
            f"CHANGELOG.md has duplicate sections for version {normalized}"
        )
    start = headings[0].start()
    next_section = _SECTION_RE.search(changelog, headings[0].end())
    end = next_section.start() if next_section is not None else len(changelog)
    if not changelog[headings[0].end() : end].strip():
        raise ValueError(
            f"CHANGELOG.md section for version {normalized} is empty"
        )
    return changelog[start:end].strip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Print GitHub Release notes from CHANGELOG.md"
    )
    parser.add_argument("version", help="release version or tag, e.g. v0.12.0")
    parser.add_argument(
        "--changelog",
        type=Path,
        default=DEFAULT_CHANGELOG,
        help="path to CHANGELOG.md (default: repository changelog)",
    )
    args = parser.parse_args(argv)
    try:
        changelog = args.changelog.read_text(encoding="utf-8")
        notes = extract_release_notes(changelog, args.version)
    except (OSError, UnicodeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(notes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
