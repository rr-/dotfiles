"""Every statement lives in track/store.py; no other module touches the database."""

import ast
from pathlib import Path

import pytest

import track

PACKAGE = Path(track.__file__).parent
MODULES = sorted(p for p in PACKAGE.rglob("*.py") if p.name != "store.py")
CALLS = {"execute", "executemany", "executescript", "backup"}


def violations(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    found = []
    for node in ast.walk(tree):
        where = (
            f"{path.relative_to(PACKAGE.parent)}:{node.lineno}"
            if hasattr(node, "lineno")
            else ""
        )
        if isinstance(node, ast.Attribute):
            if node.attr == "db":
                found.append(f"{where}: .db")
            elif node.attr in CALLS:
                found.append(f"{where}: .{node.attr}")
            elif (
                isinstance(node.value, ast.Name)
                and node.value.id == "sqlite3"
                and node.attr != "Row"
            ):
                found.append(f"{where}: sqlite3.{node.attr}")
    return found


def test_the_modules_are_found():
    assert len(MODULES) > 20


@pytest.mark.parametrize("path", MODULES, ids=lambda p: str(p.relative_to(PACKAGE)))
def test_no_sql_outside_the_store(path):
    assert violations(path) == []
