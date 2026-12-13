from dataclasses import replace
from datetime import datetime, timezone

import pytest

from app.model import Item
from app.notion import Notion, block_to_line, canon, line_to_block, parse_db_id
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


def as_api(block, id="b"):
    """Forma di lettura dell'API a partire dal blocco costruito per la scrittura."""
    t = block["type"]
    rich = [{"plain_text": r["text"]["content"]} for r in block[t]["rich_text"]]
    return {"id": id, "type": t, "has_children": False, t: {**block[t], "rich_text": rich}}


def api_block(type_, text, id="b1", **kw):
    return {"id": id, "type": type_, "has_children": kw.pop("has_children", False),
            type_: {"rich_text": [{"plain_text": text}], **kw}}


def test_markdown_lines_roundtrip():
    lines = ["# T", "## S", "### S3", "- a", "1. n", "[ ] todo", "[x] fatto", "> q", "testo", "", "ultima"]
    assert [block_to_line(as_api(line_to_block(l))) for l in lines] == lines


def test_long_line_split_in_rich_text_chunks_and_back():
    line = "x" * 4500
    b = line_to_block(line)
    assert [len(r["text"]["content"]) for r in b["paragraph"]["rich_text"]] == [2000, 2000, 500]
    assert block_to_line(as_api(b)) == line


def test_unsupported_and_nested_blocks_have_no_line():
    assert block_to_line({"id": "i", "type": "image", "has_children": False, "image": {}}) is None
    assert block_to_line(api_block("paragraph", "x", has_children=True)) is None


def test_read_body_paginates_and_skips_unsupported():
    s = FakeSession([
        ("GET", "/children", 200, {"results": [api_block("heading_1", "Titolo")], "has_more": True, "next_cursor": "c"}),
        ("GET", "/children", 200, {"results": [{"id": "i", "type": "image", "has_children": False, "image": {}},
                                               api_block("bulleted_list_item", "voce", id="b2")], "has_more": False})])
    assert Notion("tok", DBID, PROPS, s).read_body("p1") == "# Titolo\n- voce"
    assert s.calls[1][2]["params"]["start_cursor"] == "c"


def test_write_body_appends_then_deletes_old_in_batches_of_100():
    old = [api_block("paragraph", "old", id="o1"), api_block("paragraph", "old2", id="o2")]
    s = FakeSession([("GET", "/children", 200, {"results": old, "has_more": False}),
                     ("PATCH", "/children", 200, {}), ("PATCH", "/children", 200, {}),
                     ("DELETE", "/blocks/o1", 200, {}), ("DELETE", "/blocks/o2", 200, {})])
    assert Notion("tok", DBID, PROPS, s).write_body("p1", "\n".join(f"riga {i}" for i in range(150))) is True
    kinds = [(m, u.rsplit("/", 1)[-1]) for m, u, _ in s.calls]
    assert kinds == [("GET", "children"), ("PATCH", "children"), ("PATCH", "children"), ("DELETE", "o1"), ("DELETE", "o2")]
    assert [len(c[2]["json"]["children"]) for c in s.calls[1:3]] == [100, 50]


def test_write_body_refuses_when_page_has_unsupported_content():
    for old in ([{"id": "i", "type": "image", "has_children": False, "image": {}}],
                [api_block("paragraph", "x", has_children=True)]):
        s = FakeSession([("GET", "/children", 200, {"results": old, "has_more": False})])
        assert Notion("tok", DBID, PROPS, s).write_body("p1", "nuovo") is False
        assert len(s.calls) == 1  # nessuna scrittura, nessuna cancellazione


def test_update_description_goes_through_body_and_reports_refusal():
    s = FakeSession([("GET", "/children", 200, {"results": [], "has_more": False}), ("PATCH", "/children", 200, {})])
    n = Notion("tok", DBID, PROPS, s)
    a, b = Item("x", False, None, 4, None, "nuova"), Item("x", False, None, 4, None, "")
    assert n.update("p1", a, b) is True
    assert [m for m, *_ in s.calls] == ["GET", "PATCH"]  # nessun PATCH delle proprieta': invariate
    s2 = FakeSession([("GET", "/children", 200, {"results": [{"id": "i", "type": "image", "has_children": False}],
                                                 "has_more": False})])
    assert Notion("tok", DBID, PROPS, s2).update("p1", a, b) is False


def test_create_writes_properties_only():
    s = FakeSession([("POST", "/pages", 200, page("p9"))])
    Notion("tok", DBID, PROPS, s).create(Item("y", False, None, 4, None, "corpo"))
    assert len(s.calls) == 1  # il corpo lo scrive il sync dopo aver salvato il mapping


def test_canon_renumbers_like_notion():
    assert canon("1. a\n2. b\n- x\n2024. anno\ntesto") == "1. a\n1. b\n- x\n1. anno\ntesto"


def test_write_body_refuses_formatted_rich_text():
    for rich in ({"plain_text": "x", "href": "https://a.b"}, {"plain_text": "x", "annotations": {"bold": True, "color": "default"}},
                 {"plain_text": "x", "type": "mention"}):
        blk = {"id": "b", "type": "paragraph", "has_children": False, "paragraph": {"rich_text": [rich]}}
        s = FakeSession([("GET", "/children", 200, {"results": [blk], "has_more": False})])
        assert Notion("tok", DBID, PROPS, s).write_body("p1", "nuovo") is False
        assert len(s.calls) == 1


def test_write_body_accepts_plain_annotations():
    blk = {"id": "b", "type": "paragraph", "has_children": False, "paragraph": {"rich_text": [
        {"plain_text": "x", "type": "text", "href": None, "annotations": {"bold": False, "italic": False,
         "strikethrough": False, "underline": False, "code": False, "color": "default"}}]}}
    s = FakeSession([("GET", "/children", 200, {"results": [blk], "has_more": False}),
                     ("PATCH", "/children", 200, {}), ("DELETE", "/blocks/b", 200, {})])
    assert Notion("tok", DBID, PROPS, s).write_body("p1", "nuovo") is True


PROPS_S = {**PROPS, "status": "Status"}
STATUS = ("inprogress", "inwaiting")


def spage(status="inprogress", **kw):
    p = page(**kw)
    p["properties"]["Status"] = {"select": {"name": status} if status else None}
    return p


def test_status_read_known_and_unknown_values():
    s = FakeSession([("POST", "/query", 200, {"results": [spage("inwaiting"), spage("Done"), spage(None)],
                                              "has_more": False})])
    r = Notion("tok", DBID, PROPS_S, s, status_values=STATUS).list_pages()
    assert [x.item.status for x in r] == ["inwaiting", None, None]  # valori non configurati = nessuno stato


def test_status_written_and_cleared():
    s = FakeSession([("PATCH", "/pages/p1", 200, page()), ("PATCH", "/pages/p1", 200, page()),
                     ("POST", "/pages", 200, spage("inprogress", id="p9"))])
    n = Notion("tok", DBID, PROPS_S, s, status_values=STATUS)
    cur = Item("x", False, None, 4, None)
    n.update("p1", replace(cur, status="inprogress"), cur)
    assert s.calls[0][2]["json"]["properties"] == {"Status": {"select": {"name": "inprogress"}}}
    n.update("p1", cur, replace(cur, status="inprogress"))
    assert s.calls[1][2]["json"]["properties"] == {"Status": {"select": None}}
    n.create(replace(cur, status="inwaiting"))
    assert s.calls[2][2]["json"]["properties"]["Status"] == {"select": {"name": "inwaiting"}}


def test_ping_status_property_missing_disables_status_without_error():
    db = {"properties": {"Name": {"type": "title"}, "Done": {"type": "checkbox"}, "Due": {"type": "date"},
                         "Priority": {"type": "select"}, "Type": {"type": "select"}}}
    s = FakeSession([("GET", f"/databases/{DBID}", 200, db)])
    n = Notion("tok", DBID, PROPS_S, s, status_values=STATUS)
    n.ping()
    assert n.status_enabled is False and "Status" in n.warnings[0]
    s2 = FakeSession([("PATCH", "/pages/p1", 200, page())])
    n.update("p1", Item("x", False, None, 4, None, "", "inprogress"), Item("x", False, None, 4, None))
    assert s.calls[-1][1].endswith(f"/databases/{DBID}")  # nessuna scrittura: lo status e' disattivato


def test_ping_status_property_wrong_type_is_an_error():
    db = {"properties": {"Name": {"type": "title"}, "Done": {"type": "checkbox"}, "Due": {"type": "date"},
                         "Priority": {"type": "select"}, "Type": {"type": "select"}, "Status": {"type": "status"}}}
    s = FakeSession([("GET", f"/databases/{DBID}", 200, db)])
    with pytest.raises(RuntimeError, match="Status.*select"):
        Notion("tok", DBID, PROPS_S, s, status_values=STATUS).ping()


def test_status_disabled_without_values_or_property_name():
    assert Notion("tok", DBID, PROPS_S, FakeSession([]), status_values=()).status_enabled is False
    assert Notion("tok", DBID, PROPS, FakeSession([]), status_values=STATUS).status_enabled is False
