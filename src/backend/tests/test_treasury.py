import pytest

from app.core.config import settings
from app.services.treasury import project_cash


@pytest.mark.parametrize(
    ("delay", "low", "day", "shortfall", "last_close"),
    [
        (0, "260000.00", 3, "0.00", "260000.00"),
        (1, "80000.00", 3, "70000.00", "260000.00"),
        (3, "80000.00", 3, "70000.00", "260000.00"),
        (7, "80000.00", 3, "70000.00", "80000.00"),
    ],
)
def test_cash_projection_accounts_for_receipt_timing(delay, low, day, shortfall, last_close):
    projection = project_cash(delay)
    assert projection["lowest_cash"] == low
    assert projection["lowest_day"] == day
    assert projection["buffer_shortfall"] == shortfall
    assert projection["daily"][-1]["closing_cash"] == last_close


def test_synthetic_demo_ignores_netsuite_configuration(monkeypatch):
    monkeypatch.setenv("FINPILOT_SYNTHETIC_DEMO", "1")
    monkeypatch.setenv("NETSUITE_WRITES_ENABLED", "true")
    monkeypatch.setenv("NETSUITE_MCP_TOKEN", "test-token")
    assert settings.get("NETSUITE_WRITES_ENABLED") is None
    assert settings.get("NETSUITE_MCP_TOKEN") is None
