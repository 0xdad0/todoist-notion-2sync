import pytest

PASSWORD = "correct horse battery"


@pytest.fixture(autouse=True)
def master_password(monkeypatch):
    monkeypatch.setenv("MASTER_PASSWORD", PASSWORD)


@pytest.fixture(autouse=True)
def clean_sync_state():
    from app import sync
    sync._refused.clear()
