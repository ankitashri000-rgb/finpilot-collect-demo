import json

import pytest

from app.services import store


@pytest.mark.parametrize("ar", ["", " ", "[]", '{"invoices":[]}', '{"netsuiteArAging":[]}'])
def test_empty_ar_is_readable_and_creates_no_job_or_model_usage(client, headers, ar):
    r = client.post("/api/v1/reconcile/run", headers=headers, json={"arData": ar, "bankData": "[]"})
    assert r.status_code == 422
    assert isinstance(r.json()["detail"], str)
    assert "invoice" in r.json()["detail"].lower()
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM usage_events").fetchone()[0] == 0


@pytest.mark.parametrize("bank", ["", " ", "[]", '{"bank_credits":[]}'])
def test_bank_receipts_required_before_agent_starts(client, headers, sample, bank):
    r = client.post(
        "/api/v1/reconcile/run",
        headers=headers,
        json={"arData": json.dumps(sample["invoices"]), "bankData": bank},
    )
    assert r.status_code == 422
    assert "bank credit" in r.json()["detail"].lower()
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0


def test_invalid_invoice_record_does_not_echo_private_input_or_validation_dump(
    client, headers, sample
):
    r = client.post(
        "/api/v1/reconcile/run",
        headers=headers,
        json={
            "arData": json.dumps([{"customer_name": "PRIVATE-CUSTOMER"}]),
            "bankData": json.dumps(sample["bank_credits"]),
        },
    )
    assert r.status_code == 422
    assert r.json()["detail"].startswith("Check the AR invoice feed:")
    assert "PRIVATE-CUSTOMER" not in r.text
    assert "validation error" not in r.text.lower()


@pytest.mark.parametrize("ar", ["[42]", '["PRIVATE-INPUT"]'])
def test_non_object_records_get_readable_error(client, headers, sample, ar):
    r = client.post(
        "/api/v1/reconcile/run",
        headers=headers,
        json={"arData": ar, "bankData": json.dumps(sample["bank_credits"])},
    )
    assert r.status_code == 422
    assert "JSON object" in r.json()["detail"]


def test_html_and_assets_revalidate_after_release(client):
    assert client.get("/").headers["cache-control"] == "no-store"
    assert client.get("/assets/hub.js?v=unit-test").headers["cache-control"] == "no-cache"
