from dataclasses import replace
from datetime import datetime, timedelta, timezone
from itertools import count

from app import db, sync
from app.notion import canon
from app.model import Item, Remote

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
_ids = count(100)


def R(id, title="a", done=False, due=None, prio=4, typ=None, at=0, in_scope=True, desc="", status=None):
    return Remote(id, Item(title, done, due, prio, typ, desc, status), T0 + timedelta(minutes=at), in_scope)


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
        self.writes.append(("create", r.id, item))
        return r


class FakeTodoist(FakeSide):
    fail_on: set = frozenset()
    result = None

    def list_inbox(self):
        return list(self.active.values())

    def get(self, id):
        return self.active.get(id) or self.elsewhere.get(id)

    def create(self, item):
        return self._create("t", item)

    def update(self, id, item, current):
        if id in self.fail_on:
            raise RuntimeError("HTTP 400: content too long")
        if self.result is False:
            return False
        self.writes.append(("update", id, item, current.done))
        self.active[id] = Remote(id, item, T0 + timedelta(days=1))


class FakeNotion(FakeSide):
    """Come Notion: rinumera le liste numerate (canon), puo' rifiutare il corpo o fallire a meta' scrittura."""

    def __init__(self, *remotes):
        super().__init__(*remotes)
        self.bodies = {r.id: r.item.description for r in remotes}
        self.reads, self.body_writes = [], []
        self.refuse_body = False
        self.fail_once = False

    def list_pages(self):  # come l'API reale: la descrizione (corpo) non e' letta
        return [replace(r, item=replace(r.item, description="")) for r in self.active.values()]

    def read_body(self, id):
        self.reads.append(id)
        return self.bodies.get(id, "")

    def write_body(self, id, text):
        self.body_writes.append((id, text))
        if self.refuse_body:
            return False
        self.bodies[id] = canon(text)
        return True

    def create(self, item):  # solo proprieta': il corpo si scrive dopo con write_body
        r = self._create("n", item)
        self.bodies[r.id] = ""
        return r

    def update(self, id, item, current):
        if self.fail_once:
            self.fail_once = False
            raise RuntimeError("HTTP 429: rate limited")
        self.writes.append(("update", id, item))
        ok = item.description == current.description or self.write_body(id, item.description)
        self.active[id] = Remote(id, item, T0 + timedelta(days=1))
        return None if ok else False


def setup():
    return db.connect(":memory:")


def synced(t_remote, n_remote, descr="", n_synced=None):
    c = setup()
    db.upsert_map(c, t_remote.id, n_remote.id, sync.item_hash(t_remote.item), descr, n_synced)
    return c


def test_new_todoist_task_creates_page_and_is_stable():
    c, t, n = setup(), FakeTodoist(R("t1", "x", prio=1, typ="W")), FakeNotion()
    assert sync.run_once(c, t, n)["created_notion"] == 1
    (page,) = n.active.values()
    assert page.item == t.active["t1"].item
    t.writes.clear(); n.writes.clear(); n.reads.clear()
    sync.run_once(c, t, n)  # eco: nessuna scrittura e nessuna lettura del corpo
    assert t.writes == [] and n.writes == [] and n.reads == []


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


def test_sync_from_config_without_tokens_logs_error_records_status_and_does_not_raise():
    c = setup()
    sync.sync_from_config(c)
    assert db.tail_logs(c)[0][1] == "ERROR"
    cfg = db.get_config(c)
    assert cfg["last_result"] == "error" and "configurazione incompleta" in cfg["last_summary"] and cfg["last_run"]


def test_sync_from_config_never_logs_tokens():
    c = setup()
    db.set_config(c, {"todoist_token": "SECRETTOK", "notion_token": "SECRETNOT", "notion_db_id": "bad"})
    sync.sync_from_config(c)
    assert all("SECRET" not in r[2] for r in db.tail_logs(c))
    assert "SECRET" not in db.get_config(c)["last_summary"]


def test_one_failing_item_does_not_abort_the_cycle():
    ta, tb = R("t1", "a"), R("t2", "b")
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


# ---- descrizione: Todoist description <-> corpo pagina Notion

def test_description_todoist_to_notion():
    tr, nr = R("t1", desc="ciao dal task"), R("n1")
    c = synced(R("t1"), nr)  # ultimo stato sincronizzato: descrizione vuota
    t, n = FakeTodoist(tr), FakeNotion(nr)
    sync.run_once(c, t, n)
    assert n.bodies["n1"] == "ciao dal task" and t.writes == []
    assert db.get_map(c)[0]["descr"] == "ciao dal task"


def test_description_notion_to_todoist():
    c = synced(R("t1", desc="vecchia"), R("n1"), descr="vecchia", n_synced=T0.timestamp() - 3600)
    t, n = FakeTodoist(R("t1", desc="vecchia")), FakeNotion(R("n1", at=5, desc="nuovo corpo"))
    sync.run_once(c, t, n)
    assert n.reads == ["n1"]
    assert t.writes[0][2].description == "nuovo corpo" and n.writes == []


def test_preexisting_rows_never_wipe_a_todoist_description():
    # riga creata prima della feature: descr '' e n_synced NULL; Notion piu' recente ma senza corpo
    c = synced(R("t1", desc="da non perdere"), R("n1"))
    t, n = FakeTodoist(R("t1", desc="da non perdere")), FakeNotion(R("n1", at=10))
    sync.run_once(c, t, n)
    assert t.writes == [] and n.bodies["n1"] == "da non perdere"


def test_body_not_read_when_page_unchanged_since_last_sync():
    c = synced(R("t1", desc="salvata"), R("n1"), descr="salvata", n_synced=T0.timestamp() + 3600)
    t, n = FakeTodoist(R("t1", desc="salvata")), FakeNotion(R("n1", at=0))
    sync.run_once(c, t, n)
    assert n.reads == [] and t.writes == [] and n.writes == []


def test_body_read_when_page_edited_in_the_same_minute_as_last_sync():
    sync_time = T0.timestamp() + 5 * 60 + 30  # page edit (arrotondata al minuto) = stesso minuto del sync
    c = synced(R("t1"), R("n1"), n_synced=sync_time)
    t, n = FakeTodoist(R("t1")), FakeNotion(R("n1", at=5))
    sync.run_once(c, t, n)
    assert n.reads == ["n1"]


def test_new_items_carry_description_both_ways():
    c = setup()
    t, n = FakeTodoist(R("t1", "x", desc="dal task")), FakeNotion(R("n1", "y", desc="dal corpo"))
    sync.run_once(c, t, n)
    created_task = [w for w in t.writes if w[0] == "create"][0][2]
    assert created_task.description == "dal corpo"
    page_id = [w for w in n.writes if w[0] == "create"][0][1]
    assert n.bodies[page_id] == "dal task"


def test_refused_body_write_does_not_revert_todoist_edit():
    c = synced(R("t1", desc="v1"), R("n1", desc="v1"), descr="v1", n_synced=T0.timestamp() + 3600)
    t, n = FakeTodoist(R("t1", desc="v2", at=5)), FakeNotion(R("n1", desc="v1"))
    n.refuse_body = True
    sync.run_once(c, t, n); sync.run_once(c, t, n)
    assert t.active["t1"].item.description == "v2"  # mai sovrascritta col vecchio corpo Notion
    warns = [r for r in db.tail_logs(c) if r[1] == "WARN"]
    assert db.get_map(c)[0]["descr"] == "v1" and len(warns) == 1  # avviso una sola volta, non a ogni ciclo


def test_is_running_reflects_lock():
    assert sync.is_running() is False
    with sync._lock:
        assert sync.is_running() is True
    assert sync.is_running() is False


# ---- fix della revisione

def test_numbered_list_renumbering_does_not_echo_back_into_todoist():
    raw = "1. a\n2. b\n3. c"
    c = synced(R("t1"), R("n1"))
    t, n = FakeTodoist(R("t1", desc=raw)), FakeNotion(R("n1"))
    sync.run_once(c, t, n)
    assert n.bodies["n1"] == "1. a\n1. b\n1. c"  # cosi' le rilegge Notion
    c.execute("update map set n_synced = NULL")  # forza la rilettura del corpo
    t.writes.clear()
    sync.run_once(c, t, n)
    assert t.writes == [] and t.active["t1"].item.description == raw


def test_interrupted_body_write_is_retried_and_never_overwrites_todoist():
    c = synced(R("t1", desc="X"), R("n1"), descr="O", n_synced=T0.timestamp() + 3600)
    t, n = FakeTodoist(R("t1", desc="X")), FakeNotion(R("n1", desc="O"))
    n.fail_once = True
    assert sync.run_once(c, t, n)["errors"] == 1
    assert db.get_map(c)[0]["pending"] == "X"
    n.bodies["n1"] = "X\nO"  # stato a meta': blocchi nuovi + vecchi rimasti
    sync.run_once(c, t, n)
    assert n.bodies["n1"] == "X" and db.get_map(c)[0]["pending"] is None
    assert t.active["t1"].item.description == "X" and t.writes == []


def test_failed_body_write_on_creation_leaves_no_orphan_and_retries():
    c = setup()
    t, n = FakeTodoist(R("t1", "x", desc="corpo")), FakeNotion()
    n.refuse_body = False
    orig = n.write_body
    n.write_body = lambda id, text: (_ for _ in ()).throw(RuntimeError("HTTP 500"))
    assert sync.run_once(c, t, n)["errors"] == 1
    assert len(n.active) == 1 and len(db.get_map(c)) == 1  # pagina creata e gia' mappata
    n.write_body = orig
    sync.run_once(c, t, n)
    assert len(n.active) == 1 and list(n.bodies.values()) == ["corpo"]  # nessun duplicato, corpo scritto al giro dopo


def test_first_contact_with_different_descriptions_keeps_notion_body_and_logs_todoist_text():
    c = synced(R("t1", desc="testo todoist"), R("n1"))  # riga pre-esistente: descr '' e n_synced NULL
    t = FakeTodoist(R("t1", desc="testo todoist", at=10))  # Todoist piu' recente
    n = FakeNotion(R("n1", desc="testo notion", at=0))
    sync.run_once(c, t, n)
    assert n.bodies["n1"] == "testo notion" and n.body_writes == []
    assert t.active["t1"].item.description == "testo notion"
    assert any(r[1] == "WARN" and "testo todoist" in r[2] for r in db.tail_logs(c))


def test_lazy_read_has_clock_skew_margin():
    # modifica al minuto 5, sync registrato al minuto 7: senza margine la pagina risulterebbe "invariata"
    c = synced(R("t1"), R("n1"), n_synced=T0.timestamp() + 7 * 60)
    t, n = FakeTodoist(R("t1")), FakeNotion(R("n1", at=5))
    sync.run_once(c, t, n)
    assert n.reads == ["n1"]


def test_status_propagates_both_ways_and_on_creation():
    tr, nr = R("t1"), R("n1")
    c = synced(tr, nr)
    t, n = FakeTodoist(tr), FakeNotion(R("n1", status="inprogress", at=5))
    sync.run_once(c, t, n)
    assert t.writes[0][2].status == "inprogress"  # Notion -> Todoist
    c2 = synced(R("t1"), R("n1"))
    t2, n2 = FakeTodoist(R("t1", status="inwaiting", at=5)), FakeNotion(R("n1"))
    sync.run_once(c2, t2, n2)
    assert n2.active["n1"].item.status == "inwaiting"  # Todoist -> Notion
    c3 = setup()
    t3, n3 = FakeTodoist(R("t9", "x", status="inwaiting")), FakeNotion()
    sync.run_once(c3, t3, n3)
    assert list(n3.active.values())[0].item.status == "inwaiting"


def test_build_clients_status_config():
    cfg = {**db.DEFAULTS, "todoist_token": "a", "notion_token": "b", "notion_db_id": "0123456789abcdef0123456789abcdef"}
    t, n = sync.build_clients(cfg)
    assert t.status_values == ("inprogress", "inwaiting") and n.status_enabled and n.props["status"] == "Status"
    t, n = sync.build_clients({**cfg, "prop_status": ""})
    assert not n.status_enabled
    t, n = sync.build_clients({**cfg, "status_values": ""})
    assert t.status_values == () and not n.status_enabled
