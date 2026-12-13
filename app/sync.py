import threading
import time
from dataclasses import replace
from datetime import datetime, timezone

from . import db
from .model import Item, decide, item_hash, parse_status_values
from .notion import Notion, canon, parse_db_id
from .todoist import Todoist

_lock = threading.Lock()
# ponytail: per processo; evita di ripetere a ogni ciclo lo stesso avviso (pagina, testo) di corpo rifiutato
_refused: set[tuple[str, str]] = set()


def is_running() -> bool:
    return _lock.locked()


def _short(item: Item) -> str:
    return repr(item.title[:40])


def run_once(conn, todoist, notion) -> dict[str, int]:
    stats = dict.fromkeys(("created_notion", "created_todoist", "to_notion", "to_todoist",
                           "detached", "errors"), 0)
    t = {r.id: r for r in todoist.list_inbox()}
    n = {r.id: r for r in notion.list_pages()}
    seen_t, seen_n = db.known_ids(conn)  # compresi i detached: mai ricreati

    def sync_pair(row) -> None:
        t0 = time.time()  # prima di leggere/scrivere: vedi la regola del corpo qui sotto
        tid, nid = row["todoist_id"], row["notion_id"]
        nr = n.get(nid)
        tr = (t.get(tid) or todoist.get(tid)) if nr else None
        if nr is None or tr is None or not tr.in_scope:
            db.detach(conn, tid)
            stats["detached"] += 1
            db.log(conn, "INFO", f"scollegato task {tid} / pagina {nid} (spostato, completato da tempo o cancellato); nessuna cancellazione propagata")
            return

        last_desc = row["descr"] or ""
        pending = row["pending"]
        if pending is not None:  # scrittura del corpo interrotta al ciclo precedente: si riprova, non si rilegge
            if notion.write_body(nid, pending):
                last_desc = n_desc = canon(pending)
            else:
                last_desc = n_desc = notion.read_body(nid)
            unchanged = False
        else:
            # Il corpo di una pagina costa una richiesta: lo rileggo solo se la pagina e' stata modificata dopo
            # l'ultima lettura. last_edited_time di Notion e' arrotondato al minuto, quindi una modifica
            # successiva a n_synced ha edited >= minuto(n_synced); 120 s di margine coprono l'orologio sfasato.
            synced = row["n_synced"]
            unchanged = synced is not None and nr.edited.timestamp() < ((synced - 120) // 60) * 60
            n_desc = last_desc if unchanged else notion.read_body(nid)
        t_item, n_item = tr.item, replace(nr.item, description=n_desc)
        t_desc = canon(t_item.description)

        props = decide(item_hash(t_item), item_hash(n_item), row["hash"], tr.edited, nr.edited)
        desc = decide(t_desc, n_desc, last_desc, tr.edited, nr.edited)
        if last_desc == "" and pending is None and t_desc and n_desc and t_desc != n_desc:
            # primo collegamento con testi diversi: il corpo Notion (puo' essere ricco) non si tocca,
            # il testo Todoist sostituito resta nel log
            desc = "to_todoist"
            db.log(conn, "WARN", f"descrizioni diverse al primo collegamento di {_short(t_item)}: "
                                 f"vince il corpo Notion; testo Todoist sostituito: {t_item.description[:1500]!r}")
        t_new, n_new, new_hash = t_item, n_item, item_hash(t_item)
        if props == "to_notion":
            n_new = replace(t_item, description=n_new.description)
        elif props == "to_todoist":
            if n_item.title.strip():
                t_new = replace(n_item, description=t_new.description)
                new_hash = item_hash(n_item)
            else:
                db.log(conn, "WARN", f"pagina Notion {nid} con titolo vuoto: modifica non inviata a Todoist")
                new_hash = row["hash"]
        if desc == "to_notion":
            n_new = replace(n_new, description=t_item.description)
        elif desc == "to_todoist":
            t_new = replace(t_new, description=n_desc)

        stored_desc = canon(t_new.description)
        if t_new != t_item:
            if todoist.update(tid, t_new, t_item) is False:
                db.log(conn, "INFO", f"task {tid} completato: modifica Notion non inviata (resta solo su Notion)")
                return
            db.log(conn, "INFO", f"Notion -> Todoist: {_short(t_new)}")
            stats["to_todoist"] += 1
        if n_new != n_item:
            try:
                refused = notion.update(nid, n_new, n_item) is False
            except Exception:
                if n_new.description != n_item.description:  # puo' essere rimasto un corpo a meta': si riscrive
                    db.set_pending(conn, tid, n_new.description)
                raise
            if refused:
                stored_desc = n_desc  # corpo non scrivibile: la modifica Todoist resta in attesa, non rimbalza
                key = (nid, n_new.description)
                if key not in _refused:
                    _refused.add(key)
                    db.log(conn, "WARN", f"pagina Notion {nid} con contenuti non testuali o formattati: "
                                         "descrizione non aggiornata")
            else:
                db.log(conn, "INFO", f"Todoist -> Notion: {_short(n_new)}")
                stats["to_notion"] += 1
        db.upsert_map(conn, tid, nid, new_hash, stored_desc, None if unchanged else t0)

    def guarded(label: str, fn, *args) -> None:
        try:
            fn(*args)
        except Exception as e:  # un elemento rotto non deve bloccare gli altri
            stats["errors"] += 1
            db.log(conn, "ERROR", f"{label}: {type(e).__name__}: {e}")

    for row in db.get_map(conn):
        guarded(f"coppia {row['todoist_id']}/{row['notion_id']}", sync_pair, row)

    def create_in_notion(tid, tr) -> None:
        t0 = time.time()
        page = notion.create(tr.item)  # solo proprieta': mappata subito, cosi' un errore dopo non lascia orfani
        db.upsert_map(conn, tid, page.id, item_hash(tr.item), "", t0)
        db.log(conn, "INFO", f"nuovo task Todoist -> pagina Notion: {_short(tr.item)}")
        stats["created_notion"] += 1
        if tr.item.description:  # se fallisce, descr resta '' e il ciclo dopo riprova come una modifica Todoist
            notion.write_body(page.id, tr.item.description)
            db.upsert_map(conn, tid, page.id, item_hash(tr.item), canon(tr.item.description), t0)

    def create_in_todoist(nid, nr) -> None:
        t0 = time.time()
        item = replace(nr.item, description=notion.read_body(nid))
        task = todoist.create(item)
        db.upsert_map(conn, task.id, nid, item_hash(item), item.description, t0)
        db.log(conn, "INFO", f"nuova pagina Notion -> task Todoist: {_short(item)}")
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
    status_values = parse_status_values(cfg["status_values"])
    if cfg["prop_status"].strip() and status_values:
        props["status"] = cfg["prop_status"].strip()
    else:  # status disattivato: le label restano label normali
        status_values = ()
    return (Todoist(cfg["todoist_token"], status_values=status_values),
            Notion(cfg["notion_token"], parse_db_id(cfg["notion_db_id"]), props, status_values=status_values))


def sync_from_config(conn) -> None:
    if not _lock.acquire(blocking=False):
        db.log(conn, "INFO", "sync già in corso, salto")
        return
    result, summary = "ok", ""
    try:
        todoist, notion = build_clients(db.get_config(conn))
        notion.ping()  # controlla le proprieta'; gli errori del token Todoist escono gia' da run_once
        for w in notion.warnings:
            if ("", w) not in _refused:
                _refused.add(("", w))
                db.log(conn, "WARN", w)
        if not notion.status_enabled:
            todoist.status_values = ()  # senza proprieta' Notion le label status tornano label normali
        s = run_once(conn, todoist, notion)
        summary = ", ".join(f"{k}={v}" for k, v in s.items())
        db.log(conn, "INFO", "sync completata: " + summary)
        if s["errors"]:
            result = "error"
    except Exception as e:  # lo scheduler deve sopravvivere a qualunque errore
        result, summary = "error", f"{type(e).__name__}: {e}"
        db.log(conn, "ERROR", f"sync fallita: {summary}")
    finally:
        _lock.release()
    db.set_config(conn, {"last_run": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                         "last_result": result, "last_summary": summary})
