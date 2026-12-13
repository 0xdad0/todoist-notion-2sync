import hmac
import os
import re
import threading
import time
from datetime import datetime
from urllib.parse import urlparse

from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask, Response, jsonify, redirect, render_template, request

from . import db
from .model import parse_status_values
from .notion import parse_db_id
from .sync import build_clients, is_running, sync_from_config
from .todoist import Todoist

SECRETS = ("todoist_token", "notion_token")
UNITS = {"s": 1, "m": 60, "h": 3600}
MIN_SEC, MAX_SEC, DEFAULT_SEC = 10, 86400, 300
MIN_PASSWORD = 12
MAX_FAILS, LOCKOUT_S = 5, 60
PLAIN = ("prop_title", "prop_done", "prop_due", "prop_priority", "prop_type")


def as_seconds(stored: str) -> int:
    """Valore salvato -> secondi validi; un valore corrotto non deve impedire l'avvio."""
    try:
        return min(max(int(stored), MIN_SEC), MAX_SEC)
    except ValueError:
        return DEFAULT_SEC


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

    def schedule(seconds: int):
        sched.add_job(sync_job, "interval", seconds=seconds, id="sync", replace_existing=True,
                      max_instances=1, coalesce=True, next_run_time=datetime.now().astimezone())

    def page(msg: str | None = None, status: int = 200):
        c = conn()
        try:
            cfg = db.get_config(c)
            view = {k: v for k, v in cfg.items() if k not in SECRETS}
            view["secrets_set"] = {k: bool(cfg[k]) for k in SECRETS}
            secs = as_seconds(cfg["interval_sec"])
            unit = "h" if secs % 3600 == 0 else "m" if secs % 60 == 0 else "s"
            view["interval_value"], view["interval_unit"] = secs // UNITS[unit], unit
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
        if "interval_value" in request.form:
            try:
                value, unit = request.form["interval_value"].strip(), request.form.get("interval_unit", "s")
                seconds = int(value) * UNITS[unit] if value.isdigit() else 0
            except (ValueError, KeyError):
                seconds = 0
            if not MIN_SEC <= seconds <= MAX_SEC:
                return page(f"Intervallo non valido: da {MIN_SEC} secondi a 24 ore", 400)
            values["interval_sec"] = str(seconds)
        if "prop_status" in request.form:  # vuoto = status disattivato
            values["prop_status"] = request.form["prop_status"].strip()
        if "status_values" in request.form:
            vals = parse_status_values(request.form["status_values"])
            if len(vals) > 10 or len(set(vals)) != len(vals) or any(len(v) > 60 or re.search(r"\s", v) for v in vals):
                return page("Valori di status non validi: fino a 10 nomi distinti, separati da virgola, "
                            "senza spazi (sono label Todoist)", 400)
            values["status_values"] = ",".join(vals)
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
        if start_scheduler and "interval_sec" in values:
            schedule(int(values["interval_sec"]))
        return redirect("/?msg=Configurazione+salvata")

    @app.post("/sync")
    def sync_now():
        threading.Thread(target=sync_job, daemon=True).start()
        if "application/json" in request.headers.get("Accept", ""):
            return jsonify(started=True), 202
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

    @app.get("/status")
    def status():
        c = conn()
        try:
            cfg, rows = db.get_config(c), db.tail_logs(c, 200)
        finally:
            c.close()
        job = sched.get_job("sync") if sched.running else None
        next_run = job.next_run_time.isoformat() if job and job.next_run_time else None
        return jsonify(last_run=cfg["last_run"], last_result=cfg["last_result"], last_summary=cfg["last_summary"],
                       next_run=next_run, running=is_running(), interval_sec=as_seconds(cfg["interval_sec"]),
                       logs=[list(r) for r in rows])

    @app.get("/types")
    def types():
        """Valori possibili del campo Type: le label Todoist dell'account."""
        c = conn()
        try:
            cfg = db.get_config(c)
        finally:
            c.close()
        token, status = cfg["todoist_token"], parse_status_values(cfg["status_values"])
        if not token:
            return jsonify(ok=False, error="token Todoist non impostato")
        try:
            labels = [l for l in Todoist(token).labels() if l not in status]  # le label di status non sono Type
            return jsonify(ok=True, labels=labels, status=list(status))
        except Exception as e:
            return jsonify(ok=False, error=str(e))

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
            stored = db.get_config(c)["interval_sec"]
        finally:
            c.close()
        schedule(as_seconds(stored))
        sched.start()
    return app


def main() -> None:
    from waitress import serve
    serve(create_app(), host="0.0.0.0", port=8080)


if __name__ == "__main__":
    main()
