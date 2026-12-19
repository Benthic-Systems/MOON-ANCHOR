"""Terminal-safe rendering helpers."""


def terminal_text(value: str) -> str:
    """Escape controls and non-ASCII characters before terminal display."""
    return "".join(
        char if " " <= char <= "~" and char != "\\" else char.encode("unicode_escape").decode("ascii")
        for char in value
    )
