import time
from datetime import datetime, timedelta, timezone

import requests

from .model import Item, Remote

BASE = "https://api.todoist.com/api/v1"
EPOCH = datetime.min.replace(tzinfo=timezone.utc)


def request_with_retry(session, method: str, url: str, **kw):
    """Una sola ripetizione su 429, rispettando Retry-After (max 30 s)."""
    r = session.request(method, url, timeout=30, **kw)
    if r.status_code == 429:
        time.sleep(min(float(r.headers.get("Retry-After", 1)), 30))
        r = session.request(method, url, timeout=30, **kw)
    return r


def raise_for_error(r) -> None:
    """Come raise_for_status, ma il messaggio contiene il corpo della risposta (mai gli header)."""
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code}: {str(r.text)[:300]}")


class Todoist:
    def __init__(self, token: str, session: requests.Session | None = None, status_values: tuple[str, ...] = ()):
        self.status_values = status_values  # label riservate allo status; il Type e' la prima label che non lo e'
        self.s = session or requests.Session()
        self.headers = {"Authorization": f"Bearer {token}"}
        self._inbox: str | None = None
        self._completed: dict[str, dict] | None = None

    def _req(self, method: str, path: str, ok404: bool = False, **kw):
        r = request_with_retry(self.s, method, BASE + path, headers=self.headers, **kw)
        if r.status_code in (401, 403):
            raise RuntimeError(f"token Todoist non valido (HTTP {r.status_code})")
        if not (ok404 and r.status_code == 404):
            raise_for_error(r)
        return r

    def ping(self) -> None:
        self._req("GET", "/projects", params={"limit": 1})

    def inbox_id(self) -> str:
        if self._inbox is None:
            cursor = None
            while self._inbox is None:
                body = self._req("GET", "/projects", params={"limit": 200, "cursor": cursor}).json()
                for p in body["results"]:
                    if p.get("inbox_project"):
                        self._inbox = p["id"]
                cursor = body.get("next_cursor")
                if not cursor:
                    break
            if self._inbox is None:
                raise RuntimeError("progetto Inbox Todoist non trovato")
        return self._inbox

    def _remote(self, d: dict, in_scope: bool = True) -> Remote:
        labels = d.get("labels") or []
        status = next((l for l in labels if l in self.status_values), None)
        labels = [l for l in labels if l not in self.status_values]
        due = d.get("due")
        ts = d.get("updated_at") or d.get("added_at")
        desc = (d.get("description") or "").replace("\r\n", "\n").rstrip()
        item = Item(d["content"], bool(d.get("checked")), due["date"][:10] if due else None,
                    5 - d["priority"], labels[0] if labels else None, desc, status)
        return Remote(d["id"], item, datetime.fromisoformat(ts) if ts else EPOCH, in_scope)

    def labels(self) -> list[str]:
        """Nomi delle label dell'account: sono i valori possibili del campo Type."""
        out, cursor = [], None
        while True:
            body = self._req("GET", "/labels", params={"limit": 200, "cursor": cursor}).json()
            out += [d["name"] for d in body["results"]]
            cursor = body.get("next_cursor")
            if not cursor:
                return out

    def list_inbox(self) -> list[Remote]:
        out, cursor = [], None
        while True:
            body = self._req("GET", "/tasks", params={"project_id": self.inbox_id(), "limit": 200,
                                                      "cursor": cursor}).json()
            out += [self._remote(d) for d in body["results"]]
            cursor = body.get("next_cursor")
            if not cursor:
                return out

    def _completed_inbox(self) -> dict[str, dict]:
        # ponytail: GET /tasks/{id} copre solo task attivi; i completati si cercano negli ultimi 89 giorni
        # (limite API 3 mesi). Un task completato da più tempo risulta "sparito" e viene staccato.
        if self._completed is None:
            self._completed, cursor = {}, None
            now = datetime.now(timezone.utc)
            while True:
                body = self._req("GET", "/tasks/completed/by_completion_date", params={
                    "since": (now - timedelta(days=89)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "until": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "project_id": self.inbox_id(), "limit": 200, "cursor": cursor}).json()
                for d in body.get("items", []):
                    self._completed[d["id"]] = d
                cursor = body.get("next_cursor")
                if not cursor:
                    break
        return self._completed

    def get(self, task_id: str) -> Remote | None:
        r = self._req("GET", f"/tasks/{task_id}", ok404=True)
        if r.status_code == 404:
            d = self._completed_inbox().get(task_id)
            if d is None:
                return None
            return self._remote({**d, "checked": True})
        d = r.json()
        return self._remote(d, in_scope=d.get("project_id") == self.inbox_id())

    def create(self, item: Item) -> Remote:
        body = {"content": item.title, "project_id": self.inbox_id(), "priority": 5 - item.priority}
        if item.due:
            body["due_date"] = item.due
        if item.type or item.status:
            body["labels"] = [l for l in (item.type, item.status) if l]
        if item.description:
            body["description"] = item.description
        return self._remote(self._req("POST", "/tasks", json=body).json())

    def update(self, task_id: str, item: Item, current: Item) -> bool:
        """Scrive solo i campi cambiati (cosi' ricorrenze, orari e altre label restano intatti).
        Ritorna False se non ha scritto: un task completato non si modifica."""
        if current.done and item.done:
            return False
        if current.done and not item.done:
            self._req("POST", f"/tasks/{task_id}/reopen")
        body: dict = {}
        if item.title != current.title:
            body["content"] = item.title
        if item.priority != current.priority:
            body["priority"] = 5 - item.priority
        if item.due != current.due:
            # ponytail: azzerare la scadenza con "no date" non e' documentato in API v1, verificare dal vivo
            body.update({"due_date": item.due} if item.due else {"due_string": "no date"})
        if item.description != current.description:
            body["description"] = item.description
        if item.type != current.type or item.status != current.status:
            # type = prima label non-status, status = label riservata; le altre label restano come sono su Todoist
            labels = self._req("GET", f"/tasks/{task_id}").json().get("labels") or []
            rest = [l for l in labels if l not in self.status_values]
            body["labels"] = [l for l in (item.type, item.status) if l] + rest[1:]
        if body:
            self._req("POST", f"/tasks/{task_id}", json=body)
        if item.done and not current.done:
            self._req("POST", f"/tasks/{task_id}/close")
        return True
