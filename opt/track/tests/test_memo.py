from __future__ import annotations

from support import Store, seed

PLAN = """# {name}

| id | parent | item | size | status | decomp |
|----|--------|------|------|--------|--------|
| a  |        | A    | S    | todo   |        |
"""


def counter() -> tuple[list[int], object]:
    calls: list[int] = []

    def compute() -> int:
        calls.append(1)
        return len(calls)

    return calls, compute


def test_memo_keeps_while_the_database_is_unchanged(store: Store) -> None:
    calls, compute = counter()
    assert store.memo("k", compute) == 1
    assert store.memo("k", compute) == 1
    assert len(calls) == 1


def test_memo_drops_after_its_own_write(store: Store) -> None:
    calls, compute = counter()
    store.memo("k", compute)
    seed(store, "demo", PLAN.format(name="demo"))
    assert store.memo("k", compute) == 2


def test_memo_drops_after_another_connection_commits(store: Store) -> None:
    calls, compute = counter()
    store.memo("k", compute)
    other = Store(store.path)
    try:
        seed(other, "demo", PLAN.format(name="demo"))
    finally:
        other.close()
    assert store.memo("k", compute) == 2


def test_memo_keeps_nothing_inside_a_transaction(store: Store) -> None:
    calls, compute = counter()
    with store.atomic():
        store.memo("k", compute)
        store.memo("k", compute)
    assert len(calls) == 2


def test_item_id_finds_live_and_deleted_tickets(store: Store) -> None:
    seed(store, "demo", PLAN.format(name="demo"))
    live = store.item_id("demo", "a")
    with store.atomic():
        store.db.execute("UPDATE items SET deleted = 'x' WHERE id = ?", (live,))
    assert store.item_id("demo", "a") == live
