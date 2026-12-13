import sqlite3

from app import db


def test_config_defaults_and_override():
    c = db.connect(":memory:")
    assert db.get_config(c)["prop_title"] == "Name"
    db.set_config(c, {"prop_title": "Titolo"})
    assert db.get_config(c)["prop_title"] == "Titolo"


def test_log_prunes_and_orders():
    c = db.connect(":memory:")
    for i in range(5100):
        db.log(c, "INFO", f"m{i}")
    assert c.execute("select count(*) from log").fetchone()[0] == 5000
    rows = db.tail_logs(c, 3)
    assert len(rows) == 3 and rows[0][2] == "m5099"


def test_map_detach():
    c = db.connect(":memory:")
    db.upsert_map(c, "t1", "n1", "h")
    assert len(db.get_map(c)) == 1
    db.detach(c, "t1")
    assert db.get_map(c) == []


def test_known_ids_include_detached():
    c = db.connect(":memory:")
    db.upsert_map(c, "t1", "n1", "h")
    db.detach(c, "t1")
    assert db.known_ids(c) == ({"t1"}, {"n1"})


def test_migrates_old_database(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript("""
        create table config(key text primary key, value text);
        create table map(todoist_id text primary key, notion_id text unique, hash text, detached integer default 0);
        create table log(id integer primary key autoincrement, ts text, level text, msg text);
        insert into config values ('interval_min', '7');
        insert into map(todoist_id, notion_id, hash) values ('t1', 'n1', 'h');
    """)
    old.commit(); old.close()
    c = db.connect(path)
    assert db.get_config(c)["interval_sec"] == "420"
    assert c.execute("select count(*) from config where key='interval_min'").fetchone()[0] == 0
    row = db.get_map(c)[0]
    assert row["descr"] == "" and row["n_synced"] is None and row["hash"] == "h"
    db.connect(path)  # idempotente


def test_upsert_map_keeps_n_synced_when_none():
    c = db.connect(":memory:")
    db.upsert_map(c, "t1", "n1", "h", "d", 123.0)
    db.upsert_map(c, "t1", "n1", "h2", "d2", None)
    row = db.get_map(c)[0]
    assert (row["hash"], row["descr"], row["n_synced"]) == ("h2", "d2", 123.0)


def test_default_interval_is_seconds():
    assert db.get_config(db.connect(":memory:"))["interval_sec"] == "300"


def test_pending_set_and_cleared_by_upsert():
    c = db.connect(":memory:")
    db.upsert_map(c, "t1", "n1", "h")
    assert db.get_map(c)[0]["pending"] is None
    db.set_pending(c, "t1", "da scrivere")
    assert db.get_map(c)[0]["pending"] == "da scrivere"
    db.upsert_map(c, "t1", "n1", "h")
    assert db.get_map(c)[0]["pending"] is None
