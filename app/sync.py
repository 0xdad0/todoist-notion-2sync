import threading

from . import db
from .model import Item, decide, item_hash
from .notion import Notion, parse_db_id
from .todoist import Todoist

_lock = threading.Lock()


def _short(item: Item) -> str:
    return repr(item.title[:40])


def run_once(conn, todoist, notion) -> dict[str, int]:
    stats = dict.fromkeys(("created_notion", "created_todoist", "to_notion", "to_todoist",
                           "detached", "errors"), 0)
    t = {r.id: r for r in todoist.list_inbox()}
    n = {r.id: r for r in notion.list_pages()}
    seen_t, seen_n = db.known_ids(conn)  # compresi i detached: mai ricreati

    def sync_pair(row) -> None:
        tid, nid = row["todoist_id"], row["notion_id"]
        nr = n.get(nid)
        tr = (t.get(tid) or todoist.get(tid)) if nr else None
        if nr is None or tr is None or not tr.in_scope:
            db.detach(conn, tid)
            stats["detached"] += 1
            db.log(conn, "INFO", f"scollegato task {tid} / pagina {nid} (spostato, completato da tempo o cancellato); nessuna cancellazione propagata")
            return
        th, nh = item_hash(tr.item), item_hash(nr.item)
        action = decide(th, nh, row["hash"], tr.edited, nr.edited)
        if action == "to_notion":
            notion.update(nid, tr.item, nr.item)
            db.log(conn, "INFO", f"Todoist -> Notion: {_short(tr.item)}")
            stats["to_notion"] += 1
            db.upsert_map(conn, tid, nid, th)
        elif action == "to_todoist":
            if not nr.item.title.strip():
                db.log(conn, "WARN", f"pagina Notion {nid} con titolo vuoto: modifica non inviata a Todoist")
            elif todoist.update(tid, nr.item, tr.item) is False:
                db.log(conn, "INFO", f"task {tid} completato: modifica Notion non inviata (resta solo su Notion)")
            else:
                db.log(conn, "INFO", f"Notion -> Todoist: {_short(nr.item)}")
                stats["to_todoist"] += 1
                db.upsert_map(conn, tid, nid, nh)
        else:
            db.upsert_map(conn, tid, nid, th)

    def guarded(label: str, fn, *args) -> None:
        try:
            fn(*args)
        except Exception as e:  # un elemento rotto non deve bloccare gli altri
            stats["errors"] += 1
            db.log(conn, "ERROR", f"{label}: {type(e).__name__}: {e}")

    for row in db.get_map(conn):
        guarded(f"coppia {row['todoist_id']}/{row['notion_id']}", sync_pair, row)

    def create_in_notion(tid, tr) -> None:
        page = notion.create(tr.item)
        db.upsert_map(conn, tid, page.id, item_hash(tr.item))
        db.log(conn, "INFO", f"nuovo task Todoist -> pagina Notion: {_short(tr.item)}")
        stats["created_notion"] += 1

    def create_in_todoist(nid, nr) -> None:
        task = todoist.create(nr.item)
        db.upsert_map(conn, task.id, nid, item_hash(nr.item))
        db.log(conn, "INFO", f"nuova pagina Notion -> task Todoist: {_short(nr.item)}")
        stats["created_todoist"] += 1

    for tid, tr in t.items():
        if tid not in seen_t:
            guarded(f"creazione pagina per task {tid}", create_in_notion, tid, tr)
    for nid, nr in n.items():
        if nid in seen_n:
            continue
        if not nr.item.title.strip():
            db.log(conn, "WARN", f"pagina Notion {nid} senza titolo: ignorata")
        elif not nr.item.done:  # le pagine gia' completate e mai sincronizzate non generano task
            guarded(f"creazione task per pagina {nid}", create_in_todoist, nid, nr)
    return stats


def build_clients(cfg: dict[str, str]) -> tuple[Todoist, Notion]:
    missing = [k for k in ("todoist_token", "notion_token", "notion_db_id") if not cfg[k]]
    if missing:
        raise RuntimeError("configurazione incompleta, mancano: " + ", ".join(missing))
    props = {k: cfg[f"prop_{k}"] for k in ("title", "done", "due", "priority", "type")}
    return (Todoist(cfg["todoist_token"]),
            Notion(cfg["notion_token"], parse_db_id(cfg["notion_db_id"]), props))


def sync_from_config(conn) -> None:
    if not _lock.acquire(blocking=False):
        db.log(conn, "INFO", "sync già in corso, salto")
        return
    try:
        todoist, notion = build_clients(db.get_config(conn))
        todoist.ping()
        notion.ping()
        s = run_once(conn, todoist, notion)
        db.log(conn, "INFO", "sync completata: " + ", ".join(f"{k}={v}" for k, v in s.items()))
    except Exception as e:  # lo scheduler deve sopravvivere a qualunque errore
        db.log(conn, "ERROR", f"sync fallita: {type(e).__name__}: {e}")
    finally:
        _lock.release()
