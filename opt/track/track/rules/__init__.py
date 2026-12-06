"""Optional per-identity rules, chosen by `rules = "<name>"` on an identity.

A rules module may define:

    adjust(row, remote, state) -> State
        the state of a remote item, after core resolved it
    suggest_reviewers(store, row) -> list[str]
        whom to ask to review a change request
    actions(row, state) -> list[state.Action]
        actions beyond the core table's for an item (actions.py)

Core works without any; deleting a plugin breaks nothing else.
"""

from __future__ import annotations

import importlib
from types import ModuleType

from ..config import Config


def plugin(name: str) -> ModuleType | None:
    if not name:
        return None
    try:
        return importlib.import_module(f".{name}", __package__)
    except ModuleNotFoundError:
        return None


def for_identity(cfg: Config, identity: str) -> ModuleType | None:
    return plugin(cfg.identity(identity).rules)
