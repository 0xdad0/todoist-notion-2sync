import hashlib
import json
from dataclasses import replace
from datetime import datetime, timezone

from app.model import Item, decide, item_hash, parse_status_values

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


def test_hash_ignores_description_and_matches_legacy_format():
    legacy = hashlib.sha1(json.dumps({"title": "x", "done": False, "due": None, "priority": 4,
                                      "type": None}, sort_keys=True).encode()).hexdigest()
    assert item_hash(Item("x", False, None, 4, None, "una descrizione")) == legacy


def test_status_none_keeps_legacy_hash_and_status_changes_it():
    base = Item("x", False, None, 4, None)
    assert item_hash(replace(base, status=None)) == item_hash(base)
    assert item_hash(replace(base, status="inprogress")) != item_hash(base)
    assert item_hash(replace(base, status="inprogress")) != item_hash(replace(base, status="inwaiting"))


def test_parse_status_values():
    assert parse_status_values(" inprogress, inwaiting ,,") == ("inprogress", "inwaiting")
    assert parse_status_values("") == ()
