from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

import support  # noqa: F401  (keeps the real ~/.config/track out)
from support import Store


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    """A fresh store in a temporary folder."""
    found = Store(tmp_path / "inbox.sqlite")
    yield found
    found.close()
