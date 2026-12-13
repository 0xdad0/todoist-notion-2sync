from app import db


def test_config_defaults_and_override():
    c = db.connect(":memory:")
    assert db.get_config(c)["prop_title"] == "Name"
    db.set_config(c, {"prop_title": "Titolo"})
    assert db.get_config(c)["prop_title"] == "Titolo"


def test_log_prunes_and_orders():
    c = db.connect(":memory:")
    for i in range(5100):
        db.log(c, "INFO", f"m{i}")
    assert c.execute("select count(*) from log").fetchone()[0] == 5000
    rows = db.tail_logs(c, 3)
    assert len(rows) == 3 and rows[0][2] == "m5099"


def test_map_detach():
    c = db.connect(":memory:")
    db.upsert_map(c, "t1", "n1", "h")
    assert len(db.get_map(c)) == 1
    db.detach(c, "t1")
    assert db.get_map(c) == []


def test_known_ids_include_detached():
    c = db.connect(":memory:")
    db.upsert_map(c, "t1", "n1", "h")
    db.detach(c, "t1")
    assert db.known_ids(c) == ({"t1"}, {"n1"})
