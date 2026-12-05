"""ANSI escape codes for the terminals that support it."""

COLOR_RESET = "\x1b[0m"


def _color(foreground: int, background: int) -> str:
    """256-colour foreground and background."""
    return f"\x1b[38;5;{foreground}m\x1b[48;5;{background}m"


COLOR_HIGHLIGHT = _color(223, 58)
COLOR_ERROR = _color(196, 52)
COLOR_PROMPT = _color(194, 64)
