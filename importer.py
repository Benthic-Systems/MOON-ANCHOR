"""Load validated MOON ANCHOR content as read-only records."""
import sys

from moonanchor.importer import load_mod, main
from moonanchor.model import ContentRecord, LoadedMod

__all__ = ["ContentRecord", "LoadedMod", "load_mod", "main"]

if __name__ == "__main__":
    sys.exit(main())
