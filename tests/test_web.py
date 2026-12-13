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


def test_index_has_setup(client):
    r = client[0].get("/")
    assert r.status_code == 200 and "Setup" in r.text


def test_config_saves_and_never_renders_tokens(client):
    c, path = client
    assert c.post("/config", data={"todoist_token": "SECRET123", "interval_min": "7"}).status_code == 302
    assert cfg(path)["todoist_token"] == "SECRET123" and cfg(path)["interval_min"] == "7"
    assert "SECRET123" not in c.get("/").text
    c.post("/config", data={"todoist_token": "", "interval_min": "7"})  # vuoto = invariato
    assert cfg(path)["todoist_token"] == "SECRET123"


def test_config_db_url_normalized_and_bad_values_rejected(client):
    c, path = client
    u = "https://www.notion.so/My-DB-0123456789abcdef0123456789abcdef?v=1"
    c.post("/config", data={"notion_db_id": u, "interval_min": "5"})
    assert cfg(path)["notion_db_id"] == "01234567-89ab-cdef-0123-456789abcdef"
    assert c.post("/config", data={"interval_min": "0"}).status_code == 400
    assert c.post("/config", data={"interval_min": "abc"}).status_code == 400
    assert c.post("/config", data={"notion_db_id": "zzz", "interval_min": "5"}).status_code == 400


def test_cross_site_post_rejected(client):
    c, path = client
    d = {"todoist_token": "EVIL", "interval_min": "5"}
    assert c.post("/config", data=d, headers={"Origin": "http://evil.example"}).status_code == 403
    assert c.post("/sync", headers={"Origin": "http://evil.example"}).status_code == 403
    assert cfg(path)["todoist_token"] == ""
    assert c.post("/config", data=d, headers={"Origin": "http://localhost"}).status_code == 302


def test_master_password_required(tmp_path):
    app = web.create_app(str(tmp_path / "a.db"), start_scheduler=False)
    c = app.test_client()
    assert c.get("/").status_code == 401
    assert c.get("/logs").status_code == 401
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


def test_test_connection_reports_missing_config(client):
    r = client[0].post("/test")
    assert r.status_code == 200 and "configurazione incompleta" in r.text


def test_sync_endpoint_redirects(client, monkeypatch):
    called = []
    monkeypatch.setattr(web, "sync_from_config", lambda conn: called.append(1))
    r = client[0].post("/sync")
    assert r.status_code == 302


def test_huge_interval_rejected(client):
    c, path = client
    assert c.post("/config", data={"interval_min": "10000000000"}).status_code == 400
    assert cfg(path)["interval_min"] == "5"


def test_bad_stored_interval_does_not_crash_startup(tmp_path):
    path = str(tmp_path / "s.db")
    conn = db.connect(path)
    db.set_config(conn, {"interval_min": "99999999999999999999"})
    conn.close()
    app = web.create_app(path, start_scheduler=True)
    app.sched.shutdown(wait=False)
