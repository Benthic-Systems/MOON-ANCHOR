"""Unified command-line entry point for MOON ANCHOR."""
import argparse
from pathlib import Path

from . import __version__
from .importer import main as importer_main
from .preview import main as preview_main
from .validate_cli import main as validate_main


def build_parser():
    parser = argparse.ArgumentParser(
        prog="moonanchor",
        description="Inspect and validate MOON ANCHOR mod packages",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    for name, help_text in (
        ("validate", "validate a manifest and its content files"),
        ("inspect", "print validated mod content as JSON"),
        ("preview", "render validated mod content for the terminal"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("manifest", type=Path)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command == "validate":
        return validate_main([str(args.manifest)])
    if args.command == "inspect":
        return importer_main([str(args.manifest)])
    if args.command == "preview":
        return preview_main([str(args.manifest)])
    raise AssertionError(f"unhandled command: {args.command}")
