import re
from datetime import datetime

import requests

from .model import Item, Remote
from .todoist import raise_for_error, request_with_retry

BASE = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"  # ponytail: Notion raccomanda 2025-09-03 (data sources), upgrade rimandato
TYPES = {"title": "title", "done": "checkbox", "due": "date", "priority": "select", "type": "select"}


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
                 session: requests.Session | None = None):
        self.db_id, self.props, self.s = db_id, props, session or requests.Session()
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
            if name not in db or db[name]["type"] != TYPES[key]:
                raise RuntimeError(f"proprietà Notion '{name}' non trovata o di tipo diverso da {TYPES[key]}")

    def _prop(self, page: dict, key: str) -> dict:
        name = self.props[key]
        try:
            return page["properties"][name]
        except KeyError:
            raise RuntimeError(f"proprietà Notion '{name}' non trovata") from None

    def _remote(self, page: dict) -> Remote:
        sel = lambda key: (self._prop(page, key)["select"] or {}).get("name")  # noqa: E731
        prio = sel("priority")
        due = self._prop(page, "due")["date"]
        item = Item("".join(t["plain_text"] for t in self._prop(page, "title")["title"]),
                    bool(self._prop(page, "done")["checkbox"]),
                    due["start"][:10] if due else None,
                    int(prio[1]) if prio and re.fullmatch(r"P[1-4]", prio) else 4,
                    sel("type"))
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
        old = {"title": current.title, "done": current.done, "due": current.due,
               "priority": current.priority, "type": current.type} if current else {}
        return {p[k]: v for k, (val, v) in fields.items() if k not in old or old[k] != val}

    def create(self, item: Item) -> Remote:
        page = self._req("POST", "/pages", json={"parent": {"database_id": self.db_id},
                                                 "properties": self._properties(item)})
        return self._remote(page)

    def update(self, page_id: str, item: Item, current: Item) -> None:
        props = self._properties(item, current)
        if props:
            self._req("PATCH", f"/pages/{page_id}", json={"properties": props})
