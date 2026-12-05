"""Text utilities."""

import re


def wrap_long_text(text: str, length: int = 70) -> str:
    """Word-wrap plain text to maximum of length columns."""
    return "\n".join(
        line.strip() for line in re.findall(rf".{{1,{length}}}(?:\s+|$)", text)
    )


def expand_sgml(text: str) -> str:
    """Replaces &#...; SGML entities to their Unicode character equivalents."""
    return re.sub(r"&#(\d+);", lambda m: chr(int(m.group(1))), text)


def strip_html(text: str) -> str:
    """Strip HTML tags from the input text."""
    return re.sub("<[^>]*>", "", text)


def strip_ansi_sequences(text: str) -> str:
    """Strip ANSI sequences from the input text."""
    return re.sub(
        r"(?:\x1B[@-Z\\-_]|"
        r"[\x80-\x9A\x9C-\x9F]|"
        r"(?:\x1B\[|\x9B)[0-?]*[ -/]*[@-~])",
        "",
        text,
    )
