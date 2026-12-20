from datetime import date

import pytest

from app.services import netsuite, store
from app.services.invoice_filters import InvoiceImportFilters, select_invoices


def records():
    return [
        {
            "id": "1",
            "invoice_number": "INV-001",
            "customer_id": "C1",
            "customer_name": "Orion Technologies",
            "due_date": "2026-10-12",
            "open_amount": "150.10",
            "currency": "USD",
            "source": "quickstart",
        },
        {
            "id": "2",
            "invoice_number": "INV-002",
            "customer_id": "C2",
            "customer_name": "Acme India",
            "due_date": "2026-12-12",
            "open_amount": "200.00",
            "currency": "INR",
            "source": "quickstart",
        },
        {
            "id": "3",
            "invoice_number": "INV-003",
            "customer_id": "C1",
            "customer_name": "Orion Technologies",
            "due_date": "2026-08-01",
            "open_amount": "300.00",
            "currency": "USD",
            "source": "quickstart",
        },
    ]


def stub_source(monkeypatch):
    monkeypatch.setattr(netsuite, "fetch_invoice_records", records)
    monkeypatch.setattr(netsuite, "read_source", lambda: "QuickStart read-only")


def test_combined_filters_inclusive_decimal_dates_and_customer_identity():
    selected, count = select_invoices(
        records(),
        InvoiceImportFilters(
            customer="ORION",
            customer_id="C1",
            invoice_number="001",
            currency="USD",
            due_from="2026-10-12",
            due_to="2026-10-12",
            min_amount="150.10",
            max_amount="150.10",
            aging="31_60",
        ),
        today=date(2026, 11, 26),
    )
    assert count == 1 and selected[0]["id"] == "1"
    assert select_invoices(records(), InvoiceImportFilters(customer="' OR 1=1"))[1] == 0


@pytest.mark.parametrize(
    ("aging", "expected"),
    [
        ("not_due", ["2"]),
        ("overdue", ["3", "1"]),
        ("1_30", []),
        ("31_60", ["1"]),
        ("61_90", []),
        ("90_plus", ["3"]),
    ],
)
def test_aging_uses_due_dates(aging, expected):
    rows, _ = select_invoices(records(), InvoiceImportFilters(aging=aging), date(2026, 11, 26))
    assert [r["id"] for r in rows] == expected


def test_preview_filters_without_ledger_writes_and_audits(client, headers, monkeypatch):
    stub_source(monkeypatch)
    response = client.post(
        "/api/v1/ingestion/netsuite",
        headers=headers,
        json={"customer": "orion", "currency": "USD", "limit": 1, "preview": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert (
        body["count"] == 1
        and body["matched_count"] == 2
        and body["scanned_count"] == 3
        and body["truncated"]
    )
    assert body["totals_by_currency"] == {"USD": "300.00"}
    assert store.objects("invoices") == [] and store.objects("runs") == []
    with store.connect() as db:
        assert (
            db.execute("SELECT count(*) FROM audit WHERE action='netsuite.previewed'").fetchone()[0]
            == 1
        )


def test_import_only_matching_records_and_preserves_other_saved_invoices(
    client, headers, monkeypatch
):
    stub_source(monkeypatch)
    for customer in ["Acme", "Orion"]:
        r = client.post("/api/v1/ingestion/netsuite", headers=headers, json={"customer": customer})
        assert r.status_code == 200, r.text
    assert len(store.objects("invoices")) == 3
    assert all(i["netsuite_id"] is None for i in store.objects("invoices"))
    r = client.post(
        "/api/v1/ingestion/netsuite", headers=headers, json={"customer": "does not exist"}
    )
    assert r.json()["count"] == 0 and len(store.objects("invoices")) == 3


@pytest.mark.parametrize(
    "body",
    [
        {"due_from": "2026-12-01", "due_to": "2026-01-01"},
        {"min_amount": "1"},
        {"currency": "USD", "min_amount": "2", "max_amount": "1"},
        {"currency": "USD", "min_amount": "NaN"},
        {"limit": 201},
        {"invoice_date_from": "2026-01-01"},
        {"aging": "unknown"},
    ],
)
def test_invalid_filters_fail_before_source_read(client, headers, monkeypatch, body):
    def forbidden():
        raise AssertionError("Invalid filters must not read NetSuite")

    monkeypatch.setattr(netsuite, "fetch_invoice_records", forbidden)
    assert client.post("/api/v1/ingestion/netsuite", headers=headers, json=body).status_code == 422


def test_import_retains_controller_conflict_status(client, headers, monkeypatch):
    from fastapi import HTTPException

    from app.services import workspace

    stub_source(monkeypatch)

    def conflict(*args):
        raise HTTPException(409, "Reserved invoice requires review.")

    monkeypatch.setattr(workspace, "create_run", conflict)
    assert client.post("/api/v1/ingestion/netsuite", headers=headers, json={}).status_code == 409
