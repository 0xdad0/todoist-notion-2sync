import base64

import pytest

from tests.conftest import PASSWORD

from app import db, web


def basic(user, pw):
    return "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()


@pytest.fixture
def client(tmp_path):
    path = str(tmp_path / "t.db")
    app = web.create_app(path, start_scheduler=False)
    c = app.test_client()
    c.environ_base["HTTP_AUTHORIZATION"] = basic("admin", PASSWORD)
    return c, path


def cfg(path):
    c = db.connect(path)
    try:
        return db.get_config(c)
    finally:
        c.close()


def test_index_has_setup_and_interval_fields(client):
    r = client[0].get("/")
    assert r.status_code == 200 and "Setup" in r.text
    assert 'name="interval_value"' in r.text and 'name="interval_unit"' in r.text


def test_config_saves_and_never_renders_tokens(client):
    c, path = client
    d = {"todoist_token": "SECRET123", "interval_value": "7", "interval_unit": "m"}
    assert c.post("/config", data=d).status_code == 302
    assert cfg(path)["todoist_token"] == "SECRET123" and cfg(path)["interval_sec"] == "420"
    assert "SECRET123" not in c.get("/").text
    c.post("/config", data={**d, "todoist_token": ""})  # vuoto = invariato
    assert cfg(path)["todoist_token"] == "SECRET123"


@pytest.mark.parametrize("value,unit,expected", [("30", "s", "30"), ("10", "s", "10"), ("2", "h", "7200"),
                                                  ("1", "m", "60"), ("86400", "s", "86400")])
def test_interval_units_to_seconds(client, value, unit, expected):
    c, path = client
    assert c.post("/config", data={"interval_value": value, "interval_unit": unit}).status_code == 302
    assert cfg(path)["interval_sec"] == expected


@pytest.mark.parametrize("value,unit", [("9", "s"), ("0", "m"), ("abc", "s"), ("-5", "s"), ("", "s"),
                                         ("10000000000", "s"), ("25", "h"), ("5", "x")])
def test_bad_intervals_rejected_and_not_saved(client, value, unit):
    c, path = client
    assert c.post("/config", data={"interval_value": value, "interval_unit": unit}).status_code == 400
    assert cfg(path)["interval_sec"] == "300"


def test_config_without_interval_fields_keeps_current(client):
    c, path = client
    c.post("/config", data={"interval_value": "45", "interval_unit": "s"})
    assert c.post("/config", data={"prop_title": "Titolo"}).status_code == 302
    assert cfg(path)["interval_sec"] == "45" and cfg(path)["prop_title"] == "Titolo"


def test_config_db_url_normalized_and_bad_db_rejected(client):
    c, path = client
    u = "https://www.notion.so/My-DB-0123456789abcdef0123456789abcdef?v=1"
    c.post("/config", data={"notion_db_id": u})
    assert cfg(path)["notion_db_id"] == "01234567-89ab-cdef-0123-456789abcdef"
    assert c.post("/config", data={"notion_db_id": "zzz"}).status_code == 400


def test_cross_site_post_rejected(client):
    c, path = client
    d = {"todoist_token": "EVIL"}
    assert c.post("/config", data=d, headers={"Origin": "http://evil.example"}).status_code == 403
    assert c.post("/sync", headers={"Origin": "http://evil.example"}).status_code == 403
    assert cfg(path)["todoist_token"] == ""
    assert c.post("/config", data=d, headers={"Origin": "http://localhost"}).status_code == 302


def test_master_password_required(tmp_path):
    app = web.create_app(str(tmp_path / "a.db"), start_scheduler=False)
    c = app.test_client()
    for path in ("/", "/logs", "/status", "/types"):
        assert c.get(path).status_code == 401
    assert c.post("/sync").status_code == 401
    assert c.get("/", headers={"Authorization": basic("x", "wrong password!!")}).status_code == 401
    assert c.get("/", headers={"Authorization": basic("anything", PASSWORD)}).status_code == 200


def test_failed_attempts_lock_out_even_correct_password(tmp_path):
    c = web.create_app(str(tmp_path / "a.db"), start_scheduler=False).test_client()
    assert c.get("/").status_code == 401  # senza credenziali non conta come tentativo
    for _ in range(5):
        assert c.get("/", headers={"Authorization": basic("a", "bad")}).status_code == 401
    r = c.get("/", headers={"Authorization": basic("a", PASSWORD)})
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0


def test_success_resets_failure_counter(tmp_path):
    c = web.create_app(str(tmp_path / "a.db"), start_scheduler=False).test_client()
    for _ in range(4):
        c.get("/", headers={"Authorization": basic("a", "bad")})
    assert c.get("/", headers={"Authorization": basic("a", PASSWORD)}).status_code == 200
    for _ in range(4):
        c.get("/", headers={"Authorization": basic("a", "bad")})
    assert c.get("/", headers={"Authorization": basic("a", PASSWORD)}).status_code == 200


@pytest.mark.parametrize("value", [None, "", "short"])
def test_refuses_to_start_without_strong_master_password(tmp_path, monkeypatch, value):
    if value is None:
        monkeypatch.delenv("MASTER_PASSWORD")
    else:
        monkeypatch.setenv("MASTER_PASSWORD", value)
    with pytest.raises(RuntimeError, match="MASTER_PASSWORD"):
        web.create_app(str(tmp_path / "a.db"), start_scheduler=False)


def test_logs_endpoint_and_escaping(client):
    c, path = client
    conn = db.connect(path)
    db.log(conn, "INFO", "ciao <script>x</script>")
    conn.close()
    r = c.get("/logs")
    assert r.mimetype == "text/plain" and "ciao" in r.text
    assert "<script>x</script>" not in c.get("/").text


def test_status_endpoint(client):
    c, path = client
    conn = db.connect(path)
    db.log(conn, "WARN", "attenzione")
    db.set_config(conn, {"last_run": "2026-12-13T10:00:00+00:00", "last_result": "ok", "last_summary": "tutto ok"})
    conn.close()
    j = c.get("/status").get_json()
    assert j["last_result"] == "ok" and j["last_summary"] == "tutto ok" and j["interval_sec"] == 300
    assert j["next_run"] is None  # scheduler spento nei test
    assert j["running"] is False
    assert j["logs"][0][1:] == ["WARN", "attenzione"]
    assert not any("token" in k for k in j)


def test_test_connection_reports_missing_config(client):
    r = client[0].post("/test")
    assert r.status_code == 200 and "configurazione incompleta" in r.text


def test_sync_endpoint_redirects(client, monkeypatch):
    monkeypatch.setattr(web, "sync_from_config", lambda conn: None)
    assert client[0].post("/sync").status_code == 302


def test_sync_endpoint_json_for_ajax(client, monkeypatch):
    monkeypatch.setattr(web, "sync_from_config", lambda conn: None)
    r = client[0].post("/sync", headers={"Accept": "application/json"})
    assert r.status_code == 202 and r.get_json() == {"started": True}


def test_types_endpoint(client, monkeypatch):
    c, _ = client
    j = c.get("/types").get_json()
    assert j["ok"] is False and "token Todoist" in j["error"]

    class Fake:
        def __init__(self, token): self.token = token
        def labels(self): return ["Work", "inprogress", "Home"]

    monkeypatch.setattr(web, "Todoist", Fake)
    c.post("/config", data={"todoist_token": "SECRET123"})
    j = c.get("/types").get_json()
    assert j == {"ok": True, "labels": ["Work", "Home"], "status": ["inprogress", "inwaiting"]}

    class Broken(Fake):
        def labels(self): raise RuntimeError("token Todoist non valido (HTTP 401)")

    monkeypatch.setattr(web, "Todoist", Broken)
    j = c.get("/types").get_json()
    assert j["ok"] is False and "non valido" in j["error"] and "SECRET123" not in str(j)


def test_bad_stored_interval_does_not_crash_startup(tmp_path):
    path = str(tmp_path / "s.db")
    conn = db.connect(path)
    db.set_config(conn, {"interval_sec": "99999999999999999999"})
    conn.close()
    app = web.create_app(path, start_scheduler=True)
    app.sched.shutdown(wait=False)


def test_status_reports_running_sync(client):
    from app import sync
    with sync._lock:
        assert client[0].get("/status").get_json()["running"] is True
    assert client[0].get("/status").get_json()["running"] is False


def test_index_has_state_labels(client):
    html = client[0].get("/").text
    assert "In attesa" in html and "In corso" in html


def test_status_config_saved_validated_and_can_be_disabled(client):
    c, path = client
    assert cfg(path)["status_values"] == "inprogress,inwaiting" and cfg(path)["prop_status"] == "Status"
    assert c.post("/config", data={"status_values": " todo , doing ", "prop_status": "Stato"}).status_code == 302
    assert cfg(path)["status_values"] == "todo,doing" and cfg(path)["prop_status"] == "Stato"
    for bad in ("in progress", "a,a", ",".join(f"s{i}" for i in range(11)), "x" * 61):
        assert c.post("/config", data={"status_values": bad}).status_code == 400
    assert cfg(path)["status_values"] == "todo,doing"
    assert c.post("/config", data={"status_values": "", "prop_status": ""}).status_code == 302
    assert cfg(path)["status_values"] == "" and cfg(path)["prop_status"] == ""


def test_index_shows_status_fields(client):
    html = client[0].get("/").text
    assert 'name="status_values"' in html and 'name="prop_status"' in html
