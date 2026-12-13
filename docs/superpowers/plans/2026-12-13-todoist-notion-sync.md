# Todoist Inbox <-> Notion DB Sync Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Container Docker con web UI Flask che sincronizza in entrambe le direzioni l'Inbox Todoist e un database Notion (titolo, done, scadenza, priorità, type), con pagina di setup, intervallo configurabile e log.

**Architecture:** Polling con APScheduler. Ogni ciclo legge tutta l'Inbox (task attivi) e tutte le pagine del DB, confronta l'hash dello stato canonico di ogni lato con l'ultimo hash sincronizzato salvato in SQLite, e propaga il lato cambiato; se cambiano entrambi vince la modifica più recente. Client HTTP sottili su `requests`, motore di sync puro e testabile con fake.

**Tech Stack:** Python 3.12, Flask, waitress, APScheduler, requests, SQLite (stdlib), pytest.

**Spec:** `docs/superpowers/specs/2026-12-13-todoist-notion-sync-design.md`

**Note:** la cartella non è un repo git e l'utente non ha chiesto commit, quindi il piano non ha step di commit; ogni task termina con `pytest` verde.

## Global Constraints

- Python, Docker, un solo container, stato in `/data/app.db` (volume).
- Porta 8080 nel container; compose la pubblica come `127.0.0.1:8080:8080`.
- Basic auth opzionale via env `AUTH_USER` / `AUTH_PASS`.
- Campi sincronizzati: titolo, done, scadenza (solo data), priorità p1-p4, type (prima label Todoist).
- Nomi proprietà Notion configurabili, default `Name`, `Done`, `Due`, `Priority`, `Type`; Priority è un select con opzioni `P1`..`P4`.
- Solo Inbox Todoist; cancellazioni mai propagate; task spostato fuori Inbox => `detached`, pagina Notion intatta.
- Todoist: `https://api.todoist.com/api/v1`, header `Authorization: Bearer <token>`; priorità API 1..4 con 4 = urgente (p1). Notion: `https://api.notion.com/v1`, header `Notion-Version: 2022-06-28` (costante `NOTION_VERSION`, API `databases/{id}/query`; Notion raccomanda 2025-09-03 con data sources, upgrade rimandato).
- Nessun testo con em-dash nell'UI/README. UI in italiano.
- I parametri esatti dell'API Todoist v1 (campo `inbox_project` nei progetti, `GET /tasks/{id}` su task completato, `updated_at`) vanno verificati su developer.todoist.com/api/v1 durante il Task 2; i test dei client fissano ciò che si trova.

## Review Focus

1. Task spostato fuori Inbox o cancellato in Todoist, pagina Notion cancellata: mapping `detached`, nessuna eccezione, nessuna cancellazione sull'altro lato (Task 4).
2. Eco: dopo un sync, un secondo ciclo senza modifiche fa zero scritture (Task 4).
3. Pagina Notion senza titolo, o già `Done` e non mappata: nessun task creato (Task 4).
4. Token errato, proprietà Notion rinominata o rate limit 429: errore chiaro nel log che nomina il problema, scheduler vivo, nessuna scrittura parziale (Task 2, 3, 5).
5. POST cross-site su `/config` e `/sync` rifiutato; token mai renderizzati né loggati; ID DB incollato come URL accettato (Task 5).

---

## File Structure

```
app/__init__.py
app/db.py        config, log, map su SQLite
app/model.py     Item, Remote, item_hash, decide
app/todoist.py   client Todoist
app/notion.py    client Notion
app/sync.py      run_once, sync_from_config
app/web.py       Flask app, scheduler, main
app/templates/index.html
tests/           test_db.py test_model.py test_todoist.py test_notion.py test_sync.py test_web.py
requirements.txt Dockerfile docker-compose.yml .dockerignore
```

### Task 1: DB e modello

**Files:**
- Create: `app/__init__.py` (vuoto), `app/db.py`, `app/model.py`, `requirements.txt`, `tests/test_db.py`, `tests/test_model.py`

**Interfaces:**
- Produces (`app/db.py`):
  - `connect(path: str | None = None) -> sqlite3.Connection`; path default env `DB_PATH` o `/data/app.db`; crea le tabelle `config(key PK, value)`, `map(todoist_id PK, notion_id UNIQUE, hash, detached INTEGER DEFAULT 0)`, `log(id, ts, level, msg)`; `row_factory = sqlite3.Row`.
  - `DEFAULTS: dict[str, str]` con `interval_min="5"`, `prop_title="Name"`, `prop_done="Done"`, `prop_due="Due"`, `prop_priority="Priority"`, `prop_type="Type"`, `todoist_token=""`, `notion_token=""`, `notion_db_id=""`.
  - `get_config(conn) -> dict[str, str]` (DEFAULTS + salvati); `set_config(conn, values: dict[str, str]) -> None`.
  - `log(conn, level: str, msg: str) -> None` (mantiene solo le ultime 5000 righe); `tail_logs(conn, n: int = 200) -> list[tuple[str, str, str]]` (ts, level, msg), più recente per prima.
  - `get_map(conn) -> list[sqlite3.Row]` (solo `detached=0`); `upsert_map(conn, todoist_id: str, notion_id: str, hash: str) -> None`; `detach(conn, todoist_id: str) -> None`.
- Produces (`app/model.py`):
  - `@dataclass(frozen=True) Item(title: str, done: bool, due: str | None, priority: int, type: str | None)`; `priority` è p-number 1..4 (1 = urgente, 4 = nessuna).
  - `@dataclass Remote(id: str, item: Item, edited: datetime, in_scope: bool = True)`.
  - `item_hash(item: Item) -> str` (sha1 di JSON ordinato).
  - `decide(t_hash: str, n_hash: str, last_hash: str, t_edited: datetime, n_edited: datetime) -> Literal["noop", "to_notion", "to_todoist"]`.

- [ ] **Step 1: Test `tests/test_model.py`**

```python
def test_decide_table():
    t0, t1 = datetime(2026,1,1,tzinfo=utc), datetime(2026,1,2,tzinfo=utc)
    assert decide("a","a","a",t0,t0) == "noop"
    assert decide("b","a","a",t0,t0) == "to_notion"      # solo Todoist cambiato
    assert decide("a","b","a",t0,t0) == "to_todoist"     # solo Notion cambiato
    assert decide("b","b","a",t0,t0) == "noop"           # convergenti
    assert decide("b","c","a",t1,t0) == "to_notion"      # conflitto: Todoist più recente
    assert decide("b","c","a",t0,t1) == "to_todoist"     # conflitto: Notion più recente
def test_item_hash_stable_and_sensitive():
    a = Item("x", False, None, 4, None)
    assert item_hash(a) == item_hash(Item("x", False, None, 4, None))
    assert item_hash(a) != item_hash(replace(a, priority=1))
```

- [ ] **Step 2: Test `tests/test_db.py`** (usa `connect(":memory:")`): `get_config` restituisce i default e `set_config` li sovrascrive; `log` 5100 volte lascia 5000 righe e `tail_logs(conn, 3)` ha 3 righe con la più recente per prima; `upsert_map` poi `detach` fa sparire la riga da `get_map`.
- [ ] **Step 3: Run** `pytest tests -v`; atteso FAIL (moduli mancanti).
- [ ] **Step 4: Implementare** `db.py`, `model.py`, `requirements.txt` (`flask`, `waitress`, `apscheduler`, `requests`, `pytest`).
- [ ] **Step 5: Run** `pytest tests -v`; atteso PASS.

### Task 2: Client Todoist

**Files:**
- Create: `app/todoist.py`, `tests/test_todoist.py`

**Interfaces:**
- Consumes: `Item`, `Remote` (Task 1).
- Produces:
  - `class Todoist(token: str, session: requests.Session | None = None)`
  - `ping() -> None` (lancia `RuntimeError` con messaggio leggibile se 401/403).
  - `inbox_id() -> str` (progetto con `inbox_project` true, cache nell'istanza).
  - `list_inbox() -> list[Remote]` (paginazione con `cursor`/`next_cursor`, solo task attivi).
  - `get(task_id: str) -> Remote | None` (None su 404; `item.done=True` se completato; `in_scope=False` se `project_id != inbox_id()`).
  - `create(item: Item) -> Remote` (nel progetto Inbox; se `item.done` non si usa, Task 4 non lo chiama).
  - `update(task_id: str, item: Item, current_done: bool) -> None` (POST campi; `close` se `item.done and not current_done`, `reopen` se l'inverso).
  - Conversioni: `priority_api = 5 - item.priority`; scadenza inviata come `due_date="YYYY-MM-DD"`, azzerata con `due_string="no date"`; letta come `due.date[:10]`; type = prima label; in scrittura `labels = ([type] if type else []) + labels_esistenti[1:]` (solo la prima label è il type, le altre non si toccano; `update` legge le label correnti con un GET del task).
  - Rate limit: su 429 attende `Retry-After` (max 30 s) e riprova una volta; altrimenti `raise_for_status`.

- [ ] **Step 1: Test con `FakeSession`** (classe nel file di test che risponde a `request(method, url, **kw)` con risposte scriptate): `list_inbox` su due pagine (`next_cursor` poi `None`) ritorna tutti i task con priorità convertita (API 4 -> `Item.priority == 1`); `get` su 404 ritorna None; `update` con `current_done=False, item.done=True` chiama `POST .../tasks/{id}/close`; 429 con `Retry-After: 0` seguito da 200 riesce; 401 in `ping` lancia `RuntimeError` che contiene "token Todoist".
- [ ] **Step 2: Run** `pytest tests/test_todoist.py -v`; atteso FAIL.
- [ ] **Step 3: Implementare** `app/todoist.py` come da Interfaces; verificare i campi reali su developer.todoist.com/api/v1 e correggere i test di conseguenza.
- [ ] **Step 4: Run** `pytest tests -v`; atteso PASS.

### Task 3: Client Notion

**Files:**
- Create: `app/notion.py`, `tests/test_notion.py`

**Interfaces:**
- Consumes: `Item`, `Remote` (Task 1); config keys `prop_*`.
- Produces:
  - `NOTION_VERSION = "2022-06-28"`
  - `parse_db_id(s: str) -> str` (accetta URL Notion o 32 hex con/senza trattini; ritorna UUID con trattini; `ValueError` se non valido).
  - `class Notion(token: str, db_id: str, props: dict[str, str], session: requests.Session | None = None)` dove `props` ha chiavi `title, done, due, priority, type` e valori i nomi delle proprietà.
  - `ping() -> None` (GET database; verifica che le 5 proprietà esistano con il tipo giusto: title, checkbox, date, select, select; `RuntimeError` che nomina la proprietà mancante, es. "proprietà Notion 'Priority' non trovata").
  - `list_pages() -> list[Remote]` (query paginata con `start_cursor`/`has_more`, `edited` da `last_edited_time`; select Priority `P1`..`P4` -> int, vuoto o sconosciuto -> 4; `due` = `date.start[:10]`).
  - `create(item: Item) -> Remote`; `update(page_id: str, item: Item) -> None` (PATCH properties; Priority scritta come select `P<n>`, type come select o `None` per svuotare).
  - Stesso retry 429 del client Todoist.

- [ ] **Step 1: Test con `FakeSession`**: `parse_db_id("https://www.notion.so/ws/My-DB-0123456789abcdef0123456789abcdef?v=1")` == `"01234567-89ab-cdef-0123-456789abcdef"`; `parse_db_id("zzz")` lancia `ValueError`; `list_pages` mappa una pagina di esempio in `Item("t", True, "2026-12-13", 2, "Work")`; `update` invia `Priority: {"select": {"name": "P1"}}` per `priority=1`; `ping` con proprietà `Priority` assente lancia `RuntimeError` che contiene "Priority".
- [ ] **Step 2: Run** `pytest tests/test_notion.py -v`; atteso FAIL.
- [ ] **Step 3: Implementare** `app/notion.py`.
- [ ] **Step 4: Run** `pytest tests -v`; atteso PASS.

### Task 4: Motore di sync

**Files:**
- Create: `app/sync.py`, `tests/test_sync.py`

**Interfaces:**
- Consumes: tutti i moduli dei Task 1-3.
- Produces:
  - `run_once(conn, todoist, notion) -> dict[str, int]` con chiavi `created_notion, created_todoist, to_notion, to_todoist, detached`; scrive righe di log (`INFO`) per ogni azione.
  - `sync_from_config(conn) -> None`: legge config, costruisce i client, esegue `ping()` di entrambi e poi `run_once`; con un `threading.Lock` di modulo (se già in corso logga "sync già in corso" e ritorna); ogni eccezione viene catturata e loggata come `ERROR` con messaggio, mai propagata; il messaggio non contiene mai i token.
- Algoritmo di `run_once`:
  1. `t = {r.id: r for r in todoist.list_inbox()}`, `n = {r.id: r for r in notion.list_pages()}`.
  2. Per ogni riga di `get_map`: `nr = n.get(notion_id)`; se None -> `detach` (log). `tr = t.get(todoist_id) or todoist.get(todoist_id)`; se None o `not tr.in_scope` -> `detach`. Altrimenti `decide(item_hash(tr.item), item_hash(nr.item), row.hash, tr.edited, nr.edited)`; `to_notion` -> `notion.update`; `to_todoist` -> `todoist.update(id, nr.item, current_done=tr.item.done)`; dopo qualsiasi esito (anche `noop` con hash convergente) `upsert_map` con l'hash dell'item vincente.
  3. Task in `t` non mappati -> `notion.create(item)` + `upsert_map`. Pagine in `n` non mappate, con titolo non vuoto e `not done` -> `todoist.create(item)` + `upsert_map`. Pagine senza titolo o già `done` non mappate: ignorate (log `WARN` solo per titolo vuoto).

- [ ] **Step 1: Test con `FakeTodoist` e `FakeNotion`** (dict in memoria, stessi metodi, registrano le chiamate di scrittura in `self.writes`): scenari: (a) task nuovo in Todoist -> pagina creata con stessi campi e mapping; (b) pagina nuova in Notion non done -> task creato; (c) modifica del titolo solo in Notion -> `todoist.update` chiamato; (d) done in Notion -> update con `current_done=False`; (e) conflitto con Notion più recente -> vince Notion; (f) secondo `run_once` consecutivo senza modifiche: `writes == []` (Review Focus 2); (g) task sparito dalla lista attiva e `get` -> None, oppure `in_scope=False`: riga `detached`, nessuna scrittura su Notion (Review Focus 1); (h) pagina Notion con titolo vuoto e pagina già `done` non mappata: nessun task creato (Review Focus 3); (i) `sync_from_config` con token vuoti scrive una riga `ERROR` e non solleva.
- [ ] **Step 2: Run** `pytest tests/test_sync.py -v`; atteso FAIL.
- [ ] **Step 3: Implementare** `app/sync.py`.
- [ ] **Step 4: Run** `pytest tests -v`; atteso PASS.

### Task 5: Web UI e scheduler

**Files:**
- Create: `app/web.py`, `app/templates/index.html`, `tests/test_web.py`

**Interfaces:**
- Consumes: `db.*`, `sync.sync_from_config`, `notion.parse_db_id`, `Todoist.ping`, `Notion.ping`.
- Produces:
  - `create_app(db_path: str | None = None, start_scheduler: bool = True) -> Flask`
  - Route: `GET /` (setup + form + log), `POST /config` (salva e riprogramma il job; token vuoto = lascia invariato; `notion_db_id` normalizzato con `parse_db_id`, errore mostrato se non valido; `interval_min` intero >= 1), `POST /sync` (esegue `sync_from_config` in un thread e redirect), `POST /test` (esegue i due `ping` e mostra l'esito), `GET /logs` (text/plain, `tail_logs` formattato `ts LEVEL msg`).
  - Scheduler: `BackgroundScheduler` con job `sync_from_config` ogni `interval_min` minuti, `max_instances=1`, `coalesce=True`; `reschedule_job` al salvataggio.
  - Auth: se `AUTH_USER` e `AUTH_PASS` sono impostate, `before_request` richiede basic auth (confronto `hmac.compare_digest`).
  - CSRF: su ogni POST, se l'header `Origin` è presente e il suo host != `request.host` -> 403.
  - `main()`: `waitress.serve(create_app(), host="0.0.0.0", port=8080)`; `if __name__ == "__main__": main()`.
- Pagina `index.html` (italiano): sezione "Setup" con passi numerati: (1) crea integrazione su notion.so/profile/integrations e copia il token, (2) condividi il database con l'integrazione (menu "..." > Connessioni), (3) copia il link del database e incollalo, (4) crea nel database le proprietà `Name` (titolo), `Done` (checkbox), `Due` (data), `Priority` (select P1-P4), `Type` (select), (5) token Todoist da Todoist > Impostazioni > Integrazioni > Sviluppatore. Poi form di configurazione (i token mostrano solo "impostato" / "non impostato"), pulsanti "Test connessione" e "Sync ora", `<pre id="log">` aggiornato ogni 5 s con `fetch('/logs')`.

- [ ] **Step 1: Test `tests/test_web.py`** (Flask test client, `create_app(":memory:"-equivalente su tmp_path, start_scheduler=False)`): `GET /` 200 e contiene "Setup"; `POST /config` con token `SECRET123` poi `GET /` non contiene `SECRET123` e `get_config` lo ha salvato; `POST /config` con `notion_db_id` = URL Notion salva l'UUID; `interval_min=0` rifiutato; `POST /config` con `Origin: http://evil.example` -> 403 e con `Origin` uguale a host -> 302/200; con `AUTH_USER/AUTH_PASS` (monkeypatch env) senza credenziali -> 401, con credenziali corrette -> 200; `GET /logs` dopo `db.log(...)` contiene il messaggio.
- [ ] **Step 2: Run** `pytest tests/test_web.py -v`; atteso FAIL.
- [ ] **Step 3: Implementare** `web.py` e il template.
- [ ] **Step 4: Run** `pytest tests -v`; atteso PASS.

### Task 6: Docker

**Files:**
- Create: `Dockerfile`, `docker-compose.yml`, `.dockerignore`

**Interfaces:**
- Consumes: `python -m app.web` (Task 5).

- [ ] **Step 1:** `Dockerfile` su `python:3.12-slim`, `pip install -r requirements.txt` (senza pytest se separato, altrimenti accettare), `COPY app`, utente non root, `VOLUME /data`, `ENV DB_PATH=/data/app.db`, `CMD ["python", "-m", "app.web"]`.
- [ ] **Step 2:** `docker-compose.yml`: servizio `sync`, `build: .`, `ports: ["127.0.0.1:8080:8080"]`, volume nominato `sync_data:/data`, `restart: unless-stopped`, env commentate `AUTH_USER` / `AUTH_PASS`.
- [ ] **Step 3: Verifica** `docker compose up -d --build`, poi `curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8080/` atteso `200`; `docker compose down`.
- [ ] **Step 4: Verifica end-to-end manuale** (richiede token reali, a cura dell'utente): compilare il setup, "Test connessione" ok, creare un task in Inbox, "Sync ora", comparsa della pagina in Notion e righe nel log.
