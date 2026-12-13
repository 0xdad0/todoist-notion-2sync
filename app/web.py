import hmac
import os
import threading
import time
from datetime import datetime
from urllib.parse import urlparse

from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask, Response, redirect, render_template, request

from . import db
from .notion import parse_db_id
from .sync import build_clients, sync_from_config

SECRETS = ("todoist_token", "notion_token")
MAX_MIN = 1440
MIN_PASSWORD = 12
MAX_FAILS, LOCKOUT_S = 5, 60
PLAIN = ("prop_title", "prop_done", "prop_due", "prop_priority", "prop_type")


def create_app(db_path: str | None = None, start_scheduler: bool = True) -> Flask:
    master = os.environ.get("MASTER_PASSWORD", "")
    if len(master) < MIN_PASSWORD:
        raise RuntimeError(f"MASTER_PASSWORD obbligatoria, almeno {MIN_PASSWORD} caratteri")
    app = Flask(__name__)
    # ponytail: contatore in memoria per IP (dietro reverse proxy vale l'IP del proxy); si azzera al riavvio
    fails: dict[str, tuple[int, float]] = {}

    def conn():
        return db.connect(db_path)

    def sync_job():
        c = conn()
        try:
            sync_from_config(c)
        finally:
            c.close()

    sched = BackgroundScheduler()
    app.sched = sched

    def schedule(minutes: int):
        sched.add_job(sync_job, "interval", minutes=minutes, id="sync", replace_existing=True,
                      max_instances=1, coalesce=True, next_run_time=datetime.now().astimezone())

    def page(msg: str | None = None, status: int = 200):
        c = conn()
        try:
            cfg = db.get_config(c)
            view = {k: v for k, v in cfg.items() if k not in SECRETS}
            view["secrets_set"] = {k: bool(cfg[k]) for k in SECRETS}
            return render_template("index.html", cfg=view, msg=msg), status
        finally:
            c.close()

    @app.before_request
    def guard():
        ip, now = request.remote_addr or "?", time.monotonic()
        count, locked_until = fails.get(ip, (0, 0.0))
        if locked_until > now:
            return Response("Troppi tentativi, riprova più tardi", 429,
                            {"Retry-After": str(int(locked_until - now) + 1)})
        a = request.authorization
        if a is None or a.type != "basic":
            return Response("Autenticazione richiesta", 401, {"WWW-Authenticate": 'Basic realm="sync"'})
        if not hmac.compare_digest((a.password or "").encode(), master.encode()):  # lo username è ignorato
            count += 1
            fails[ip] = (0, now + LOCKOUT_S) if count >= MAX_FAILS else (count, 0.0)
            return Response("Password errata", 401, {"WWW-Authenticate": 'Basic realm="sync"'})
        fails.pop(ip, None)
        origin = request.headers.get("Origin")
        if request.method == "POST" and origin and urlparse(origin).netloc != request.host:
            return Response("Origin non valido", 403)

    @app.after_request
    def headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
            "connect-src 'self'; form-action 'self'; frame-ancestors 'none'")
        return resp

    @app.get("/")
    def index():
        return page(request.args.get("msg"))

    @app.post("/config")
    def config():
        values = {k: request.form[k].strip() for k in SECRETS + PLAIN if request.form.get(k, "").strip()}
        try:
            minutes = int(request.form.get("interval_min", "5"))
            if not 1 <= minutes <= MAX_MIN:
                raise ValueError
        except ValueError:
            return page(f"Intervallo non valido: serve un intero tra 1 e {MAX_MIN}", 400)
        values["interval_min"] = str(minutes)
        if request.form.get("notion_db_id", "").strip():
            try:
                values["notion_db_id"] = parse_db_id(request.form["notion_db_id"])
            except ValueError as e:
                return page(str(e), 400)
        c = conn()
        try:
            db.set_config(c, values)
        finally:
            c.close()
        if start_scheduler:
            schedule(minutes)
        return redirect("/?msg=Configurazione+salvata")

    @app.post("/sync")
    def sync_now():
        threading.Thread(target=sync_job, daemon=True).start()
        return redirect("/?msg=Sync+avviata")

    @app.post("/test")
    def test_connection():
        c = conn()
        try:
            clients = build_clients(db.get_config(c))
        except Exception as e:
            return page(str(e))
        finally:
            c.close()
        out = []
        for name, client in zip(("Todoist", "Notion"), clients):
            try:
                client.ping()
                out.append(f"{name}: ok")
            except Exception as e:
                out.append(f"{name}: {e}")
        return page(" | ".join(out))

    @app.get("/logs")
    def logs():
        c = conn()
        try:
            rows = db.tail_logs(c)
        finally:
            c.close()
        return Response("\n".join(f"{ts} {lvl:5} {msg}" for ts, lvl, msg in rows), mimetype="text/plain")

    if start_scheduler:
        c = conn()
        try:
            stored = db.get_config(c)["interval_min"]
        finally:
            c.close()
        try:  # un valore salvato non valido non deve impedire l'avvio
            minutes = min(max(int(stored), 1), MAX_MIN)
        except ValueError:
            minutes = 5
        schedule(minutes)
        sched.start()
    return app


def main() -> None:
    from waitress import serve
    serve(create_app(), host="0.0.0.0", port=8080)


if __name__ == "__main__":
    main()
