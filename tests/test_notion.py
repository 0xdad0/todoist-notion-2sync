from datetime import datetime, timezone

import pytest

from app.model import Item
from app.notion import Notion, parse_db_id
from tests.fakes import FakeSession

PROPS = {"title": "Name", "done": "Done", "due": "Due", "priority": "Priority", "type": "Type"}
DBID = "01234567-89ab-cdef-0123-456789abcdef"


def page(id="p1", title="t", done=True, due="2026-12-13", prio="P2", typ="Work"):
    return {"id": id, "last_edited_time": "2026-01-01T00:00:00.000Z", "properties": {
        "Name": {"title": [{"plain_text": title}]}, "Done": {"checkbox": done},
        "Due": {"date": {"start": due} if due else None},
        "Priority": {"select": {"name": prio} if prio else None},
        "Type": {"select": {"name": typ} if typ else None}}}


def test_parse_db_id():
    u = "https://www.notion.so/ws/My-DB-0123456789abcdef0123456789abcdef?v=1"
    assert parse_db_id(u) == DBID
    assert parse_db_id("0123456789abcdef0123456789abcdef") == DBID
    assert parse_db_id(DBID) == DBID
    with pytest.raises(ValueError):
        parse_db_id("zzz")


def test_list_pages_paginates_and_maps():
    s = FakeSession([("POST", "/query", 200, {"results": [page()], "has_more": True, "next_cursor": "c"}),
                     ("POST", "/query", 200, {"results": [page("p2", prio=None, typ=None, due=None)],
                                              "has_more": False, "next_cursor": None})])
    r = Notion("tok", DBID, PROPS, s).list_pages()
    assert r[0].item == Item("t", True, "2026-12-13", 2, "Work")
    assert r[0].edited == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert r[1].item == Item("t", True, None, 4, None)
    assert s.calls[1][2]["json"]["start_cursor"] == "c"


def test_missing_property_in_page_names_it():
    p = page()
    del p["properties"]["Priority"]
    s = FakeSession([("POST", "/query", 200, {"results": [p], "has_more": False})])
    with pytest.raises(RuntimeError, match="Priority"):
        Notion("tok", DBID, PROPS, s).list_pages()


def test_update_and_create_payload():
    s = FakeSession([("PATCH", "/pages/p1", 200, page()), ("POST", "/pages", 200, page("p9"))])
    n = Notion("tok", DBID, PROPS, s)
    cur = Item("x", False, "2026-01-01", 4, "Work")
    n.update("p1", Item("x", False, None, 1, None), cur)
    props = s.calls[0][2]["json"]["properties"]
    assert props["Priority"] == {"select": {"name": "P1"}}
    assert props["Type"] == {"select": None} and props["Due"] == {"date": None}
    assert "Name" not in props and "Done" not in props  # solo i campi cambiati
    r = n.create(Item("y", False, "2026-01-02", 4, "Work"))
    body = s.calls[1][2]["json"]
    assert body["parent"] == {"database_id": DBID} and r.id == "p9"


def test_ping_missing_property():
    db = {"properties": {"Name": {"type": "title"}, "Done": {"type": "checkbox"},
                         "Due": {"type": "date"}, "Type": {"type": "select"}}}
    s = FakeSession([("GET", f"/databases/{DBID}", 200, db)])
    with pytest.raises(RuntimeError, match="Priority"):
        Notion("tok", DBID, PROPS, s).ping()


def test_ping_wrong_token_and_unshared_db():
    with pytest.raises(RuntimeError, match="token Notion"):
        Notion("tok", DBID, PROPS, FakeSession([("GET", f"/databases/{DBID}", 401, {})])).ping()
    with pytest.raises(RuntimeError, match="condiviso"):
        Notion("tok", DBID, PROPS, FakeSession([("GET", f"/databases/{DBID}", 404, {})])).ping()


def test_update_without_changes_sends_nothing():
    s = FakeSession([])
    it = Item("x", False, None, 4, None)
    Notion("tok", DBID, PROPS, s).update("p1", it, it)
    assert s.calls == []
