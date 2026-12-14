"""Where track keeps its files; each one can be moved by the environment.

TRACK_HOME is the folder (default ~/.config/track); TRACK_DB,
TRACK_CONFIG and TRACK_BACKUPS move one file or folder on their own.
Tests set TRACK_HOME so they never touch the real files.
"""

from __future__ import annotations

import os
from pathlib import Path


def home() -> Path:
    return Path(os.environ.get("TRACK_HOME", Path.home() / ".config/track"))


def database() -> Path:
    return Path(os.environ.get("TRACK_DB", home() / "inbox.sqlite"))


def config() -> Path:
    return Path(os.environ.get("TRACK_CONFIG", home() / "config.toml"))


def backups() -> Path:
    return Path(os.environ.get("TRACK_BACKUPS", home() / "backups"))


def derive_log() -> Path:
    """Follows that failed: the write committed, its derived state did not."""
    return Path(os.environ.get("TRACK_DERIVE_LOG", home() / "derive.log"))


def tui_state() -> Path:
    """The live view's own state: folds per tab."""
    return Path(os.environ.get("TRACK_TUI_STATE", home() / "tui.json"))
