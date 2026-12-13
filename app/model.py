import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Literal


@dataclass(frozen=True)
class Item:
    title: str
    done: bool
    due: str | None  # YYYY-MM-DD
    priority: int  # p-number: 1 = urgente ... 4 = nessuna
    type: str | None
    description: str = ""  # Todoist description <-> corpo della pagina Notion; ha un suo stato (map.descr)
    status: str | None = None  # es. inprogress / inwaiting: label Todoist riservata <-> select Notion


@dataclass
class Remote:
    id: str
    item: Item
    edited: datetime
    in_scope: bool = True


def parse_status_values(s: str) -> tuple[str, ...]:
    return tuple(v.strip() for v in s.split(",") if v.strip())


def item_hash(item: Item) -> str:
    d = asdict(item)
    d.pop("description")  # esclusa: gli hash salvati prima della feature restano validi
    if d["status"] is None:
        d.pop("status")  # idem: senza status l'hash e' quello di prima
    return hashlib.sha1(json.dumps(d, sort_keys=True).encode()).hexdigest()


def decide(t_hash: str, n_hash: str, last_hash: str,
           t_edited: datetime, n_edited: datetime) -> Literal["noop", "to_notion", "to_todoist"]:
    if t_hash == n_hash:
        return "noop"
    t_changed, n_changed = t_hash != last_hash, n_hash != last_hash
    if t_changed and not n_changed:
        return "to_notion"
    if n_changed and not t_changed:
        return "to_todoist"
    # conflitto: vince la modifica più recente, a pari merito Notion
    return "to_notion" if t_edited > n_edited else "to_todoist"
