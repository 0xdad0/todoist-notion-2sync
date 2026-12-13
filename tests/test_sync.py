from datetime import datetime, timedelta, timezone
from itertools import count

from app import db, sync
from app.model import Item, Remote

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
_ids = count(100)


def R(id, title="a", done=False, due=None, prio=4, typ=None, at=0, in_scope=True):
    return Remote(id, Item(title, done, due, prio, typ), T0 + timedelta(minutes=at), in_scope)


class FakeSide:
    def __init__(self, *remotes):
        self.active = {r.id: r for r in remotes}
        self.elsewhere = {}  # task completati o spostati: visibili solo con get()
        self.writes = []

    def ping(self):
        pass

    def _create(self, kind, item):
        r = Remote(f"{kind}{next(_ids)}", item, T0)
        self.active[r.id] = r
        self.writes.append(("create", r.id))
        return r


class FakeTodoist(FakeSide):
    def list_inbox(self):
        return list(self.active.values())

    def get(self, id):
        return self.active.get(id) or self.elsewhere.get(id)

    def create(self, item):
        return self._create("t", item)

    fail_on: set = frozenset()
    result = None

    def update(self, id, item, current):
        if id in self.fail_on:
            raise RuntimeError("HTTP 400: content too long")
        if self.result is False:
            return False
        self.writes.append(("update", id, item, current.done))
        self.active[id] = Remote(id, item, T0 + timedelta(days=1))


class FakeNotion(FakeSide):
    def list_pages(self):
        return list(self.active.values())

    def create(self, item):
        return self._create("n", item)

    def update(self, id, item, current):
        self.writes.append(("update", id, item))
        self.active[id] = Remote(id, item, T0 + timedelta(days=1))


def setup():
    return db.connect(":memory:")


def synced(t_remote, n_remote):
    c = setup()
    db.upsert_map(c, t_remote.id, n_remote.id, sync.item_hash(t_remote.item))
    return c


def test_new_todoist_task_creates_page_and_is_stable():
    c, t, n = setup(), FakeTodoist(R("t1", "x", prio=1, typ="W")), FakeNotion()
    assert sync.run_once(c, t, n)["created_notion"] == 1
    (page,) = n.active.values()
    assert page.item == t.active["t1"].item
    t.writes.clear(); n.writes.clear()
    sync.run_once(c, t, n)  # eco: nessuna scrittura
    assert t.writes == [] and n.writes == []


def test_new_notion_page_creates_task():
    c, t, n = setup(), FakeTodoist(), FakeNotion(R("n1", "from notion"))
    assert sync.run_once(c, t, n)["created_todoist"] == 1
    assert next(iter(t.active.values())).item.title == "from notion"


def test_notion_edit_and_done_propagate():
    tr, nr = R("t1", "a"), R("n1", "a")
    c = synced(tr, nr)
    t, n = FakeTodoist(tr), FakeNotion(R("n1", "b", done=True, at=5))
    assert sync.run_once(c, t, n)["to_todoist"] == 1
    _, id, item, current_done = t.writes[0]
    assert id == "t1" and item.title == "b" and item.done and current_done is False


def test_conflict_latest_wins():
    c = synced(R("t1", "a"), R("n1", "a"))
    t, n = FakeTodoist(R("t1", "T", at=10)), FakeNotion(R("n1", "N", at=20))
    sync.run_once(c, t, n)
    assert t.active["t1"].item.title == "N" and n.active["n1"].item.title == "N"


def test_todoist_completion_propagates_via_get():
    tr, nr = R("t1", "a"), R("n1", "a")
    c = synced(tr, nr)
    t, n = FakeTodoist(), FakeNotion(nr)
    t.elsewhere["t1"] = R("t1", "a", done=True, at=5)
    assert sync.run_once(c, t, n)["to_notion"] == 1
    assert n.active["n1"].item.done


def test_gone_or_moved_task_detaches_without_touching_notion_or_recreating():
    for elsewhere in (None, R("t1", in_scope=False)):
        c = synced(R("t1"), R("n1"))
        t, n = FakeTodoist(), FakeNotion(R("n1"))
        if elsewhere:
            t.elsewhere["t1"] = elsewhere
        assert sync.run_once(c, t, n)["detached"] == 1
        sync.run_once(c, t, n)
        assert n.writes == [] and t.writes == [] and "n1" in n.active


def test_deleted_page_detaches_and_task_not_recreated():
    c = synced(R("t1"), R("n1"))
    t, n = FakeTodoist(R("t1")), FakeNotion()
    sync.run_once(c, t, n); sync.run_once(c, t, n)
    assert n.writes == [] and t.writes == []


def test_empty_title_and_done_unmapped_pages_ignored():
    c = setup()
    t, n = FakeTodoist(), FakeNotion(R("n1", title=""), R("n2", "x", done=True))
    sync.run_once(c, t, n)
    assert t.writes == []
    assert any(r[1] == "WARN" for r in db.tail_logs(c))


def test_sync_from_config_without_tokens_logs_error_and_does_not_raise():
    c = setup()
    sync.sync_from_config(c)
    assert db.tail_logs(c)[0][1] == "ERROR"


def test_sync_from_config_never_logs_tokens():
    c = setup()
    db.set_config(c, {"todoist_token": "SECRETTOK", "notion_token": "SECRETNOT", "notion_db_id": "bad"})
    sync.sync_from_config(c)
    assert all("SECRET" not in r[2] for r in db.tail_logs(c))


def test_one_failing_item_does_not_abort_the_cycle():
    ta, na, tb, nb = R("t1", "a"), R("n1", "a"), R("t2", "b"), R("n2", "b")
    c = setup()
    db.upsert_map(c, "t1", "n1", sync.item_hash(ta.item))
    db.upsert_map(c, "t2", "n2", sync.item_hash(tb.item))
    t, n = FakeTodoist(ta, tb), FakeNotion(R("n1", "a2", at=5), R("n2", "b2", at=5))
    t.fail_on = {"t1"}
    assert sync.run_once(c, t, n)["errors"] == 1
    assert t.active["t2"].item.title == "b2"
    assert any(r[1] == "ERROR" and "content too long" in r[2] for r in db.tail_logs(c))


def test_mapped_page_with_emptied_title_is_not_pushed():
    tr, nr = R("t1", "a"), R("n1", "a")
    c = synced(tr, nr)
    t, n = FakeTodoist(tr), FakeNotion(R("n1", "", at=5))
    sync.run_once(c, t, n)
    assert t.writes == [] and any(r[1] == "WARN" for r in db.tail_logs(c))


def test_skipped_update_on_completed_task_keeps_notion_edit():
    tr, nr = R("t1", "a", done=True), R("n1", "a", done=True)
    c = synced(tr, nr)
    t, n = FakeTodoist(tr), FakeNotion(R("n1", "typo fixed", done=True, at=5))
    t.result = False
    sync.run_once(c, t, n); sync.run_once(c, t, n)
    assert n.writes == [] and n.active["n1"].item.title == "typo fixed"
