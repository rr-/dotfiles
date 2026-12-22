from __future__ import annotations

import json

from support import Store


def event(store: Store, kind: str, payload: dict) -> int:
    with store.atomic():
        cursor = store.db.execute(
            "INSERT INTO events (kind, at, actor, payload) VALUES (?, ?, ?, ?)",
            (kind, "2026-01-01T00:00:00", "user", json.dumps(payload)),
        )
    return cursor.lastrowid


def test_open_reviews_are_those_with_no_close(store: Store) -> None:
    closed = event(store, "review_opened", {"pid": 1, "range": "a..b"})
    still = event(store, "review_opened", {"pid": 2, "range": "a..c"})
    event(store, "review_closed", {"opened": closed})
    assert [row["id"] for row in store.events.open_reviews()] == [still]
    assert store.events.review_closed(closed)
    assert not store.events.review_closed(still)


def test_a_close_is_found_by_index_not_by_reading_every_event(store: Store) -> None:
    """open_reviews asks for the close of every review ever opened."""
    asked: list[str] = []
    store.db.set_trace_callback(asked.append)
    try:
        store.events.open_reviews()
        store.events.review_closed(1)
    finally:
        store.db.set_trace_callback(None)
    plans = [
        " ".join(str(row[-1]) for row in store.db.execute(f"EXPLAIN QUERY PLAN {sql}"))
        for sql in asked
        if "review_closed" in sql
    ]
    assert len(plans) == 2
    assert all("events_closes" in plan for plan in plans), plans
