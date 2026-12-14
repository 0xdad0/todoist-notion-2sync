# Todoist <-> Notion sync

Two-way sync between the Todoist Inbox and a Notion database, with a web UI for configuration and logs.

## What gets synced

| Todoist | Notion (property name is configurable) |
|---|---|
| Title | `Name` (title) |
| Completed | `Done` (checkbox) |
| Due date | `Due` (date) |
| Priority p1-p4 | `Priority` (select) |
| Label | `Type` (select) |

- New Inbox task -> new Notion page, and vice versa.
- Conflicts: the most recent edit wins (last-write-wins).
- A task moved out of the Inbox is no longer synced; the Notion page is left untouched.
- Deletions are not propagated.

## Getting started

```bash
cp .env.example .env   # set MASTER_PASSWORD (min 12 characters)
docker compose up -d --build
```

Open `http://localhost:8080`, log in with the password (the username is ignored) and follow the on-page instructions: Notion token, Todoist token, database ID, polling interval.

State (database, mapping, tokens) lives in a persistent Docker volume (`/data`).

> Port 8080 is exposed on `0.0.0.0` and protected only by `MASTER_PASSWORD`. If you expose it beyond your LAN, put a TLS-terminating reverse proxy in front of it.

## Development

```bash
pip install -r requirements.txt -r requirements-dev.txt
MASTER_PASSWORD=a-long-password python -m app.web
pytest
```

Stack: Flask, Waitress, APScheduler, SQLite. Design and plan in [`docs/superpowers`](docs/superpowers).
