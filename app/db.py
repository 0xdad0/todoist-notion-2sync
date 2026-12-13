import os
import sqlite3
from datetime import datetime, timezone

DEFAULTS = {
    "todoist_token": "", "notion_token": "", "notion_db_id": "", "interval_sec": "300",
    "last_run": "", "last_result": "", "last_summary": "",
    "prop_title": "Name", "prop_done": "Done", "prop_due": "Due",
    "prop_priority": "Priority", "prop_type": "Type", "prop_status": "Status",
    "status_values": "inprogress,inwaiting",  # label Todoist riservate = opzioni del select Notion
}


def connect(path: str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or os.environ.get("DB_PATH", "/data/app.db"))
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        create table if not exists config(key text primary key, value text);
        create table if not exists map(todoist_id text primary key, notion_id text unique,
                                       hash text, detached integer default 0);
        create table if not exists log(id integer primary key autoincrement,
                                       ts text, level text, msg text);
    """)
    _migrate(conn)
    return conn


def _migrate(conn) -> None:
    cols = {r[1] for r in conn.execute("pragma table_info(map)")}
    for col, ddl in (("descr", "text default ''"), ("n_synced", "real"), ("pending", "text")):
        if col not in cols:
            conn.execute(f"alter table map add column {col} {ddl}")
    old = conn.execute("select value from config where key = 'interval_min'").fetchone()
    if old:  # intervallo in minuti -> secondi
        has_new = conn.execute("select 1 from config where key = 'interval_sec'").fetchone()
        if not has_new and old[0].isdigit():
            conn.execute("insert into config values ('interval_sec', ?)", (str(int(old[0]) * 60),))
        conn.execute("delete from config where key = 'interval_min'")
    conn.commit()


def get_config(conn) -> dict[str, str]:
    return {**DEFAULTS, **dict(conn.execute("select key, value from config").fetchall())}


def set_config(conn, values: dict[str, str]) -> None:
    conn.executemany("insert or replace into config values (?, ?)", values.items())
    conn.commit()


def log(conn, level: str, msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("insert into log(ts, level, msg) values (?, ?, ?)", (ts, level, msg))
    conn.execute("delete from log where id <= (select max(id) from log) - 5000")
    conn.commit()


def tail_logs(conn, n: int = 200) -> list[tuple[str, str, str]]:
    rows = conn.execute("select ts, level, msg from log order by id desc limit ?", (n,))
    return [(r["ts"], r["level"], r["msg"]) for r in rows]


def get_map(conn):
    return conn.execute("select * from map where detached = 0").fetchall()


def known_ids(conn) -> tuple[set[str], set[str]]:
    """Tutti gli ID mai mappati (anche detached): non vanno ricreati sull'altro lato."""
    rows = conn.execute("select todoist_id, notion_id from map").fetchall()
    return {r[0] for r in rows}, {r[1] for r in rows}


def upsert_map(conn, todoist_id: str, notion_id: str, hash: str, descr: str = "",
               n_synced: float | None = None) -> None:
    """n_synced: istante (epoch) in cui il corpo Notion e' stato letto; None = lascia il valore precedente."""
    conn.execute(
        "insert into map(todoist_id, notion_id, hash, descr, n_synced) values (?, ?, ?, ?, ?) "
        "on conflict(todoist_id) do update set notion_id=excluded.notion_id, hash=excluded.hash, "
        "descr=excluded.descr, n_synced=coalesce(excluded.n_synced, map.n_synced), pending=NULL",
        (todoist_id, notion_id, hash, descr, n_synced))
    conn.commit()


def set_pending(conn, todoist_id: str, text: str) -> None:
    """Scrittura del corpo Notion interrotta: al prossimo ciclo si riscrive `text` invece di rileggere."""
    conn.execute("update map set pending = ? where todoist_id = ?", (text, todoist_id))
    conn.commit()


def detach(conn, todoist_id: str) -> None:
    conn.execute("update map set detached = 1 where todoist_id = ?", (todoist_id,))
    conn.commit()
