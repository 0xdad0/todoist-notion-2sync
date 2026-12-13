from dataclasses import replace
from datetime import datetime, timezone

from app.model import Item, decide, item_hash

utc = timezone.utc


def test_decide_table():
    t0, t1 = datetime(2026, 1, 1, tzinfo=utc), datetime(2026, 1, 2, tzinfo=utc)
    assert decide("a", "a", "a", t0, t0) == "noop"
    assert decide("b", "a", "a", t0, t0) == "to_notion"
    assert decide("a", "b", "a", t0, t0) == "to_todoist"
    assert decide("b", "b", "a", t0, t0) == "noop"
    assert decide("b", "c", "a", t1, t0) == "to_notion"
    assert decide("b", "c", "a", t0, t1) == "to_todoist"


def test_item_hash_stable_and_sensitive():
    a = Item("x", False, None, 4, None)
    assert item_hash(a) == item_hash(Item("x", False, None, 4, None))
    assert item_hash(a) != item_hash(replace(a, priority=1))
