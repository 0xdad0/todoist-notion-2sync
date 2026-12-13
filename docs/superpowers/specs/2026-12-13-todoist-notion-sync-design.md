# Todoist Inbox <-> Notion DB sync: design

Approvato dall'utente il 2026-12-13.

## Intent
L'utente usa Todoist da mobile e Notion da PC e vuole tutto sincronizzato nei due versi, senza intervento manuale.

## Goals
- Sync bidirezionale tra Inbox Todoist e un database Notion.
- Campi: titolo, completato, scadenza, priorità, type.
- Web UI con pagina di setup (istruzioni), intervallo di polling configurabile, vista log.
- Python, Docker.

## Non-goals (v1)
- Propagazione delle cancellazioni.
- Sync di progetti Todoist diversi dall'Inbox, sottotask, commenti, ricorrenze.
- Webhook, multiutente.

## Anti-goals
- Cancellare o duplicare dati dell'utente per un errore di mapping.
- Esporre i token su rete senza protezione.

## Constraints
- Nessun URL pubblico, quindi polling.
- Un container, stato su volume `/data`.

## Approaches
- **A. Polling con stato SQLite, last-write-wins (scelta, consigliata).** Poco codice, funziona ovunque.
- B. Sync API incrementale Todoist + cursori Notion: meno chiamate ma molta più complessità, scartata.

## Design
- Flask + APScheduler + requests + SQLite (`/data/app.db`): tabelle `config`, `map(todoist_id, notion_id, last_todoist_ts, last_notion_ts, last_hash, detached)`, `log`.
- Porta 8080, bind `127.0.0.1` di default; basic auth opzionale via env `AUTH_USER`/`AUTH_PASS`.
- Pagina `/`: istruzioni di setup, form (token Notion, token Todoist, ID DB, intervallo minuti, nomi proprietà), "Test connessione", "Sync ora", log con auto-refresh.
- Mapping (nomi proprietà Notion configurabili): titolo <-> Name (title); completato <-> Done (checkbox); scadenza <-> Due (date); priorità p1-p4 <-> Priority (select); label <-> Type (select). Scelta dell'assistente, confermata: il "type" è mappato sulla label Todoist.
- Nuovo task Inbox -> nuova pagina Notion; nuova pagina Notion -> nuovo task in Inbox.
- Conflitto: vince la modifica più recente.
- Task spostato fuori dall'Inbox: `detached=1`, pagina Notion intatta.
- Cancellazioni non propagate.

## Left to the builder
Versione API Todoist/Notion da usare (verificare i docs correnti), paginazione, rate limit, formato dei log.
