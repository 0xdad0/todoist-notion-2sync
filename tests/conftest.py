import pytest

PASSWORD = "correct horse battery"


@pytest.fixture(autouse=True)
def master_password(monkeypatch):
    monkeypatch.setenv("MASTER_PASSWORD", PASSWORD)
