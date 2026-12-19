"""Validate MOON ANCHOR data without loading or executing it."""
import os  # noqa: F401 - kept on this module for compatibility with callers/tests
import sys

from moonanchor.manifest import (
    content_path,
    read_object,
    read_validated_manifest,
    validate,
)
from moonanchor.terminal import terminal_text
from moonanchor.validate_cli import main

__all__ = [
    "content_path",
    "main",
    "read_object",
    "read_validated_manifest",
    "terminal_text",
    "validate",
]

if __name__ == "__main__":
    sys.exit(main())
