import re
from datetime import datetime

import requests

from .model import Item, Remote
from .todoist import raise_for_error, request_with_retry

BASE = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"  # ponytail: Notion raccomanda 2025-09-03 (data sources), upgrade rimandato
TYPES = {"title": "title", "done": "checkbox", "due": "date", "priority": "select", "type": "select",
         "status": "select"}


SUPPORTED = {"paragraph", "heading_1", "heading_2", "heading_3", "bulleted_list_item",
             "numbered_list_item", "to_do", "quote"}
PREFIX = {"heading_1": "# ", "heading_2": "## ", "heading_3": "### ", "bulleted_list_item": "- ",
          "numbered_list_item": "1. ", "quote": "> ", "paragraph": ""}
LINE_RULES = [("### ", "heading_3"), ("## ", "heading_2"), ("# ", "heading_1"),
              ("- ", "bulleted_list_item"), ("> ", "quote")]


def block_to_line(block: dict) -> str | None:
    """Una riga di testo per un blocco semplice; None se il blocco non e' rappresentabile (immagini, tabelle,
    blocchi con figli...)."""
    t = block["type"]
    if t not in SUPPORTED or block.get("has_children"):
        return None
    text = "".join(r["plain_text"] for r in block[t]["rich_text"])
    if t == "to_do":
        return ("[x] " if block[t].get("checked") else "[ ] ") + text
    return PREFIX[t] + text


def canon(text: str) -> str:
    """Il testo come lo rilegge Notion dopo averlo scritto: le liste numerate vengono rinumerate (1., 1., 1.).
    Si confronta e si salva sempre in questa forma, cosi' non c'e' eco verso Todoist."""
    return "\n".join(re.sub(r"^\d+\. ", "1. ", line) for line in text.split("\n"))


_PLAIN = {"bold": False, "italic": False, "strikethrough": False, "underline": False, "code": False,
          "color": "default"}


def _lossy(block: dict) -> bool:
    """True se il testo del blocco ha formattazione (link, grassetto, menzioni...) che una riscrittura perderebbe."""
    t = block["type"]
    for r in block[t]["rich_text"]:
        ann = {**_PLAIN, **(r.get("annotations") or {})}
        if r.get("type", "text") != "text" or r.get("href") or ann != _PLAIN:
            return True
    return False


def _block(t: str, text: str, **extra) -> dict:
    rich = [{"type": "text", "text": {"content": text[i:i + 2000]}} for i in range(0, len(text), 2000)]
    return {"object": "block", "type": t, t: {"rich_text": rich, **extra}}


def line_to_block(line: str) -> dict:
    for prefix, t in LINE_RULES:
        if line.startswith(prefix):
            return _block(t, line[len(prefix):])
    if m := re.match(r"\d+\. ", line):  # ponytail: la numerazione la rifa' Notion ("3." diventa "1.")
        return _block("numbered_list_item", line[m.end():])
    if line.startswith(("[ ] ", "[x] ")):
        return _block("to_do", line[4:], checked=line[1] == "x")
    return _block("paragraph", line)


def parse_db_id(s: str) -> str:
    """Accetta URL Notion o ID (32 hex, con o senza trattini); ritorna UUID con trattini."""
    s = s.strip().split("?")[0]
    m = re.search(r"([0-9a-fA-F]{32})$", s.replace("-", "")) or re.search(r"([0-9a-fA-F]{32})", s.replace("-", ""))
    if not m:
        raise ValueError("ID database Notion non valido")
    h = m.group(1).lower()
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


class Notion:
    def __init__(self, token: str, db_id: str, props: dict[str, str],
                 session: requests.Session | None = None, status_values: tuple[str, ...] = ()):
        self.db_id, self.props, self.s = db_id, props, session or requests.Session()
        self.status_values = status_values
        self.status_enabled = bool(props.get("status")) and bool(status_values)  # opzionale: ping() puo' spegnerlo
        self.warnings: list[str] = []
        self.headers = {"Authorization": f"Bearer {token}", "Notion-Version": NOTION_VERSION}

    def _req(self, method: str, path: str, **kw):
        r = request_with_retry(self.s, method, BASE + path, headers=self.headers, **kw)
        if r.status_code == 401:
            raise RuntimeError("token Notion non valido (HTTP 401)")
        if r.status_code == 404:
            raise RuntimeError("database Notion non trovato o non condiviso con l'integrazione (HTTP 404)")
        raise_for_error(r)
        return r.json()

    def ping(self) -> None:
        db = self._req("GET", f"/databases/{self.db_id}")["properties"]
        for key, name in self.props.items():
            if key == "status":
                continue
            if name not in db or db[name]["type"] != TYPES[key]:
                raise RuntimeError(f"proprietà Notion '{name}' non trovata o di tipo diverso da {TYPES[key]}")
        name = self.props.get("status")
        if self.status_enabled and name not in db:  # lo status e' opzionale: senza la proprieta' si disattiva
            self.status_enabled = False
            self.warnings.append(f"proprietà Notion '{name}' non trovata: sync dello status disattivata "
                                 "(crea un select con quel nome per attivarla)")
        elif self.status_enabled and db[name]["type"] != "select":
            raise RuntimeError(f"proprietà Notion '{name}' deve essere di tipo select, non {db[name]['type']}")

    def _prop(self, page: dict, key: str) -> dict:
        name = self.props[key]
        try:
            return page["properties"][name]
        except KeyError:
            raise RuntimeError(f"proprietà Notion '{name}' non trovata") from None

    def _remote(self, page: dict) -> Remote:
        sel = lambda key: (self._prop(page, key)["select"] or {}).get("name")  # noqa: E731
        prio = sel("priority")
        status = sel("status") if self.status_enabled else None
        due = self._prop(page, "due")["date"]
        item = Item("".join(t["plain_text"] for t in self._prop(page, "title")["title"]),
                    bool(self._prop(page, "done")["checkbox"]),
                    due["start"][:10] if due else None,
                    int(prio[1]) if prio and re.fullmatch(r"P[1-4]", prio) else 4,
                    sel("type"), "", status if status in self.status_values else None)
        return Remote(page["id"], item, datetime.fromisoformat(page["last_edited_time"]))

    def list_pages(self) -> list[Remote]:
        out, cursor = [], None
        while True:
            body = {"page_size": 100}
            if cursor:
                body["start_cursor"] = cursor
            res = self._req("POST", f"/databases/{self.db_id}/query", json=body)
            out += [self._remote(p) for p in res["results"]]
            cursor = res.get("next_cursor")
            if not res.get("has_more") or not cursor:
                return out

    def _children(self, block_id: str) -> list[dict]:
        out, cursor = [], None
        while True:
            params = {"page_size": 100, **({"start_cursor": cursor} if cursor else {})}
            res = self._req("GET", f"/blocks/{block_id}/children", params=params)
            out += res["results"]
            cursor = res.get("next_cursor")
            if not res.get("has_more") or not cursor:
                return out

    def read_body(self, page_id: str) -> str:
        """Corpo della pagina come testo; i blocchi non rappresentabili vengono ignorati."""
        lines = [l for b in self._children(page_id) if (l := block_to_line(b)) is not None]
        return "\n".join(lines).rstrip()

    def write_body(self, page_id: str, text: str) -> bool:
        """Sostituisce il corpo. Rifiuta (False) se la pagina contiene blocchi che il testo non puo' rappresentare
        (immagini, tabelle, contenuti annidati) o testo formattato (link, grassetto, menzioni), per non distruggerli. Aggiunge prima i nuovi blocchi e poi cancella
        i vecchi, cosi' un errore a meta' non lascia la pagina vuota."""
        old = self._children(page_id)
        if any(block_to_line(b) is None or _lossy(b) for b in old):
            return False
        blocks = [line_to_block(l) for l in text.split("\n")] if text else []
        for i in range(0, len(blocks), 100):
            self._req("PATCH", f"/blocks/{page_id}/children", json={"children": blocks[i:i + 100]})
        for b in old:
            self._req("DELETE", f"/blocks/{b['id']}")
        return True

    def _properties(self, item: Item, current: Item | None = None) -> dict:
        """Proprieta' da scrivere; con `current` solo quelle cambiate (titolo, data e select restano intatti)."""
        p = self.props
        fields = {
            "title": (item.title, {"title": [{"text": {"content": item.title}}]}),
            "done": (item.done, {"checkbox": item.done}),
            "due": (item.due, {"date": {"start": item.due} if item.due else None}),
            "priority": (item.priority, {"select": {"name": f"P{item.priority}"}}),
            "type": (item.type, {"select": {"name": item.type} if item.type else None}),
        }
        if self.status_enabled:
            fields["status"] = (item.status, {"select": {"name": item.status} if item.status else None})
        old = {"title": current.title, "done": current.done, "due": current.due,
               "priority": current.priority, "type": current.type, "status": current.status} if current else {}
        return {p[k]: v for k, (val, v) in fields.items() if k not in old or old[k] != val}

    def create(self, item: Item) -> Remote:
        page = self._req("POST", "/pages", json={"parent": {"database_id": self.db_id},
                                                 "properties": self._properties(item)})
        # il corpo (item.description) lo scrive il sync dopo aver salvato il mapping: un errore qui non lascia orfani
        return self._remote(page)

    def update(self, page_id: str, item: Item, current: Item) -> bool:
        """False se la descrizione non e' stata scritta perche' la pagina ha contenuti non rappresentabili."""
        props = self._properties(item, current)
        if props:
            self._req("PATCH", f"/pages/{page_id}", json={"properties": props})
        if item.description != current.description:
            return self.write_body(page_id, item.description)
        return True
