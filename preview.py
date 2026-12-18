"""Display validated MOON ANCHOR content in a terminal."""
import sys

from moonanchor.importer import load_mod
from moonanchor.model import LoadedMod
from moonanchor.preview import main, render_preview
from moonanchor.terminal import terminal_text

__all__ = ["LoadedMod", "load_mod", "main", "render_preview", "terminal_text"]

if __name__ == "__main__":
    sys.exit(main())
