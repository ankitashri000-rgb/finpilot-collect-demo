import json
from datetime import date

import pytest

from app.api.v1.endpoints import hub
from app.models import ledger
from app.services import agent, store


@pytest.mark.parametrize(
    "due,status,expected",
    [
        ("2026-11-25", "Open", 1),
        ("2026-11-26", "Open", 0),
        ("2026-11-27", "Open", 0),
        ("2026-10-01", "Disputed", 56),
        ("2026-10-01", "Partially Settled", 56),
        ("2026-10-01", "Settled", 0),
        ("2024-02-29", "Open", 1001),
    ],
)
def test_calendar_aging(due, status, expected):
    assert ledger.invoice_days_overdue(due, status, date(2026, 11, 26)) == expected


def test_model_recalculates_imported_zero_and_updates_with_date(monkeypatch):
    monkeypatch.setattr(ledger, "aging_today", lambda: date(2026, 11, 26))
    invoice = ledger.ARInvoice(
        invoice_number="KAV-1",
        customer_id="KAV",
        customer_name="Kaveri",
        amount_inr="100",
        due_date="2026-11-20",
        days_overdue=0,
    )
    assert invoice.model_dump()["days_overdue"] == 6
    monkeypatch.setattr(ledger, "aging_today", lambda: date(2026, 11, 27))
    assert invoice.model_dump()["days_overdue"] == 7


def test_saved_aging_matches_workspace_and_copilot_without_rewriting_ledger(
    client, headers, monkeypatch
):
    monkeypatch.setattr(hub, "aging_today", lambda: date(2026, 11, 26))
    records = [
        {
            "invoice_number": "KAV-1",
            "customer_id": "KAV",
            "customer_name": "Kaveri",
            "amount_inr": "100",
            "currency": "INR",
            "due_date": "2026-11-20",
            "days_overdue": 0,
            "status": "Open",
            "account_manager": "Finance Team",
        }
    ]
    with store.connect() as db:
        db.execute("INSERT INTO invoices VALUES(?,?)", ("KAV-1", json.dumps(records[0])))
    workspace = client.get("/api/v1/workspace?currency=INR", headers=headers).json()
    assert workspace["invoices"][0]["days_overdue"] == 6
    assert workspace["aging_as_of"] == "2026-11-26"
    assert workspace["aging_timezone"] == "UTC"
    captured = {}

    async def copilot(user, question, context):
        captured.update(context)
        return "KAV-1 is 6 days overdue; review the unposted payment evidence."

    monkeypatch.setattr(agent, "copilot", copilot)
    response = client.post(
        "/api/v1/copilot",
        headers=headers,
        json={"question": "What is next for Kaveri?", "currency": "INR"},
    )
    assert response.status_code == 200
    assert captured["invoices"] == workspace["invoices"]
    assert captured["aging_as_of"] == workspace["aging_as_of"]
    assert store.objects("invoices")[0]["days_overdue"] == 0


def test_calendar_rollover_does_not_create_another_reconciliation(client, monkeypatch):
    from app.services.workspace import create_run

    monkeypatch.setattr(ledger, "aging_today", lambda: date(2026, 11, 26))
    invoice = ledger.ARInvoice(
        invoice_number="KAV-1",
        customer_id="KAV",
        customer_name="Kaveri",
        amount_inr="100",
        due_date="2026-11-20",
    )
    bank = ledger.BankCredit(
        transaction_id="BANK-KAV",
        credit_date="2026-11-25",
        amount_inr="100",
        raw_narration="KAV-1",
        customer_id="KAV",
    )
    first = create_run([invoice], [bank], [], "admin")
    monkeypatch.setattr(ledger, "aging_today", lambda: date(2026, 11, 27))
    second = create_run([invoice], [bank], [], "admin")
    assert second["id"] == first["id"]
    assert len(store.objects("banks")) == 1
