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


@dataclass
class Remote:
    id: str
    item: Item
    edited: datetime
    in_scope: bool = True


def item_hash(item: Item) -> str:
    return hashlib.sha1(json.dumps(asdict(item), sort_keys=True).encode()).hexdigest()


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
