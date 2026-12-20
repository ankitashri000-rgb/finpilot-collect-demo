import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app

PASSWORD = "Local-test-password-381!"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_TESTING", "1")
    monkeypatch.setenv("O2C_DB_PATH", str(tmp_path / "hub.sqlite3"))
    monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", PASSWORD)
    settings._test_secrets.clear()
    settings.cache.clear()
    with TestClient(app) as c:
        yield c


@pytest.fixture
def headers(client):
    response = client.post("/api/v1/auth/login", json={"username": "admin", "password": PASSWORD})
    assert response.status_code == 200, response.text
    return {"Authorization": "Bearer " + response.json()["token"]}


@pytest.fixture
def sample():
    import json

    return json.loads(
        (Path(__file__).resolve().parents[3] / "prototype/sample_data/agent-demo.json").read_text()
    )


@pytest.fixture
def today(monkeypatch):
    """Freeze the FinPilot Collect run date (UTC) at Monday 30 November 2026."""
    from datetime import date

    from app.models import ledger

    day = date(2026, 11, 30)
    monkeypatch.setattr(ledger, "aging_today", lambda: day)
    return day


@pytest.fixture
def fake(monkeypatch, today):
    """A scripted model in place of the Azure Responses API."""
    from collect_support import FakeModel

    from app.services import provider

    model = FakeModel(today)
    monkeypatch.setattr(provider, "call", model)
    return model
