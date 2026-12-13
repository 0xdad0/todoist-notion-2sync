import pytest

from app.model import Item
from app.todoist import Todoist
from tests.fakes import FakeSession

PROJECTS = ("GET", "/projects", 200, {"results": [{"id": "P", "inbox_project": True}], "next_cursor": None})


def task(id, **kw):
    return {"id": id, "content": "t" + id, "checked": False, "due": None, "priority": 1,
            "labels": [], "project_id": "P", "updated_at": "2026-01-01T00:00:00Z", **kw}


def test_list_inbox_paginates_and_converts_priority():
    s = FakeSession([PROJECTS,
                     ("GET", "/tasks", 200, {"results": [task("1", priority=4, labels=["Work", "x"],
                                                              due={"date": "2026-12-13T10:00:00"})],
                                             "next_cursor": "c1"}),
                     ("GET", "/tasks", 200, {"results": [task("2")], "next_cursor": None})])
    r = Todoist("tok", s).list_inbox()
    assert [x.id for x in r] == ["1", "2"]
    assert r[0].item == Item("t1", False, "2026-12-13", 1, "Work")
    assert r[1].item.priority == 4
    assert s.calls[2][2]["params"]["cursor"] == "c1"


def test_get_404_then_found_in_completed():
    s = FakeSession([PROJECTS, ("GET", "/tasks/9", 404, {}),
                     ("GET", "/tasks/completed/by_completion_date", 200,
                      {"items": [task("9", checked=True)]})])
    r = Todoist("tok", s).get("9")
    assert r.item.done and r.in_scope


def test_get_404_not_in_completed_is_none():
    s = FakeSession([PROJECTS, ("GET", "/tasks/9", 404, {}),
                     ("GET", "/tasks/completed/by_completion_date", 200, {"items": []})])
    assert Todoist("tok", s).get("9") is None


def test_get_other_project_out_of_scope():
    s = FakeSession([PROJECTS, ("GET", "/tasks/9", 200, task("9", project_id="OTHER"))])
    assert Todoist("tok", s).get("9").in_scope is False


def test_update_closes_when_becoming_done():
    s = FakeSession([("GET", "/tasks/1", 200, task("1", labels=["old", "keep"])),
                     ("POST", "/tasks/1", 200, task("1")),
                     ("POST", "/tasks/1/close", 204, None)])
    cur = Item("old", False, "2026-01-05", 4, "old")
    Todoist("tok", s).update("1", Item("n", True, None, 1, "new"), cur)
    body = s.calls[1][2]["json"]
    assert body == {"content": "n", "priority": 4, "due_string": "no date", "labels": ["new", "keep"]}
    assert s.calls[2][1].endswith("/tasks/1/close")


def test_update_reopens_first_and_sends_only_changed_fields():
    s = FakeSession([("POST", "/tasks/1/reopen", 204, None), ("POST", "/tasks/1", 200, task("1"))])
    Todoist("tok", s).update("1", Item("n", False, "2026-01-02", 4, None), Item("t", True, None, 4, None))
    assert s.calls[0][1].endswith("/reopen")
    assert s.calls[1][2]["json"] == {"content": "n", "due_date": "2026-01-02"}


def test_update_unchanged_due_is_not_sent_so_recurrence_survives():
    s = FakeSession([("POST", "/tasks/1", 200, task("1"))])
    Todoist("tok", s).update("1", Item("n", False, "2026-01-02", 4, None), Item("t", False, "2026-01-02", 4, None))
    assert s.calls[0][2]["json"] == {"content": "n"}


def test_update_completed_task_is_skipped_and_reports_false():
    s = FakeSession([])
    same = Item("t", True, None, 4, None)
    assert Todoist("tok", s).update("1", Item("changed", True, None, 4, None), same) is False
    assert s.calls == []


def test_http_error_includes_body():
    s = FakeSession([("GET", "/projects", 400, {"error": "content too long"})])
    with pytest.raises(RuntimeError, match="content too long"):
        Todoist("tok", s).ping()


def test_retry_on_429():
    s = FakeSession([("GET", "/projects", 429, {}, {"Retry-After": "0"}), PROJECTS])
    assert Todoist("tok", s).inbox_id() == "P"


def test_ping_401_message():
    s = FakeSession([("GET", "/projects", 401, {})])
    with pytest.raises(RuntimeError, match="token Todoist"):
        Todoist("tok", s).ping()
