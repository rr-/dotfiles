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


def session(store: Store, status: str = "working", cwd: str = "/w") -> None:
    store.sessions.save(
        "s1",
        "claude",
        "kuu",
        "",
        "",
        "",
        1,
        cwd,
        "main",
        None,
        "%1",
        status,
        "",
        "2026-01-01T00:00:00",
    )


def test_stamp_moves_when_another_connection_writes_a_plan(store: Store) -> None:
    before = store.stamp()
    other = Store(store.path)
    try:
        seed(other, "demo", PLAN.format(name="demo"))
    finally:
        other.close()
    assert store.stamp() != before


def test_stamp_moves_after_its_own_write(store: Store) -> None:
    before = store.stamp()
    seed(store, "demo", PLAN.format(name="demo"))
    assert store.stamp() != before


def test_stamp_stays_while_a_session_is_only_busy(store: Store) -> None:
    """Hooks write a session's activity, folder and doing on every tool
    call; none of it is news to a reader."""
    session(store)
    before = store.stamp()
    other = Store(store.path)
    try:
        other.sessions.touch("s1", "working", "2026-01-01T00:05:00", "Bash: ls")
        session(other, cwd="/elsewhere")
    finally:
        other.close()
    assert store.stamp() == before


def test_stamp_moves_when_a_session_changes_status(store: Store) -> None:
    session(store)
    before = store.stamp()
    store.sessions.touch("s1", "idle", None, "")
    assert store.stamp() != before


def test_stamp_stays_when_a_link_is_added_again(store: Store) -> None:
    seed(store, "demo", PLAN.format(name="demo"))
    item = store.item_id("demo", "a")
    with store.atomic():
        store.db.execute(
            "INSERT INTO links (item, other, via, created) VALUES (?, ?, ?, ?)",
            (item, "key:X-1", "key", "2026-01-01T00:00:00"),
        )
    before = store.stamp()
    with store.atomic():
        store.db.execute(
            "UPDATE links SET created = ? WHERE item = ?", ("2026-01-02", item)
        )
    assert store.stamp() == before


def test_item_id_finds_live_and_deleted_tickets(store: Store) -> None:
    seed(store, "demo", PLAN.format(name="demo"))
    live = store.item_id("demo", "a")
    with store.atomic():
        store.db.execute("UPDATE items SET deleted = 'x' WHERE id = ?", (live,))
    assert store.item_id("demo", "a") == live
