import csv
import io
import json
import time
from pathlib import Path

import pytest

from app.services import payment_cases, provider

FIXTURES = Path(__file__).resolve().parents[3] / "prototype/assets/payment-demo"
TERMS = {"due_date": "2026-12-03", "amount": "170000.00"}
RECEIPT = {"status": "settled", "value_date": "2026-12-02"}


@pytest.mark.parametrize(
    ("receipt", "closing", "shortfall", "eligible"),
    [
        (None, "80000.00", "70000.00", False),
        ({"status": "pending", "value_date": "2026-12-02"}, "80000.00", "70000.00", False),
        ({"status": "settled", "value_date": "2026-12-03"}, "80000.00", "70000.00", False),
        ({"status": "settled", "value_date": "2026-12-01"}, "80000.00", "70000.00", False),
        (RECEIPT, "260000.00", "0.00", True),
    ],
)
def test_approval_cash_calculation(receipt, closing, shortfall, eligible):
    result = payment_cases.payment_projection(TERMS, receipt)
    assert result["closing_cash"] == closing
    assert result["shortfall"] == shortfall
    assert result["eligible"] is eligible


def source_terms():
    return {
        key: {"value": value, "quote": quote, "location": 2 if key == "payment_terms_days" else 1}
        for key, value, quote in [
            ("agreement_supplier", "DEMO-SUPPLIER-01", "Supplier ID: DEMO-SUPPLIER-01"),
            ("payment_terms_days", "2", "Payment is due 2 calendar days after the invoice date."),
            ("invoice_supplier", "DEMO-SUPPLIER-01", "Supplier ID: DEMO-SUPPLIER-01"),
            ("invoice_id", "DEMO-AP-170", "Invoice ID: DEMO-AP-170"),
            ("invoice_date", "2026-12-01", "Invoice date: 2026-12-01"),
            ("amount", "170000.00", "Invoice total: INR 170,000.00"),
            ("currency", "INR", "Invoice total: INR 170,000.00"),
        ]
    }


def test_term_values_require_verified_citations():
    documents = {
        kind: {"id": kind, **payment_cases.read_document(file.name, file.read_bytes())}
        for kind in ("agreement", "invoice")
        for file in [FIXTURES / f"supplier-{kind}.pdf"]
    }
    fields = source_terms()
    assert payment_cases.verified_terms(fields, documents)["terms"]["due_date"] == "2026-12-03"
    fields["amount"]["value"] = "170001.00"
    assert payment_cases.verified_terms(fields, documents)["terms"] is None
    fields = source_terms()
    fields.pop("payment_terms_days")
    assert payment_cases.verified_terms(fields, documents)["issues"]


def tool_call(name, arguments, ordinal):
    return {
        "output": [
            {
                "type": "function_call",
                "name": name,
                "arguments": json.dumps(arguments),
                "call_id": f"call-{ordinal}",
            }
        ]
    }


async def fake_model(user_id, run_id, purpose, messages, tools, *, require_tool):
    if purpose == "payment.extraction":
        return tool_call("submit_document_terms", source_terms(), 0)
    steps = [item for item in messages if item.get("type") == "function_call_output"]
    names = ["read_case_evidence", "check_payment_risk", "project_cash"]
    if len(steps) < len(names):
        return tool_call(names[len(steps)], {}, len(steps))
    return {
        "output": [{"type": "message", "content": [{"type": "output_text", "text": "Briefing."}]}]
    }


def run_agent(client, headers, path, kind, version, expected="complete"):
    response = client.post(f"{path}/{kind}", headers=headers, json={"version": version})
    assert response.status_code == 202, response.text
    started = response.json()
    for _ in range(50):
        result = client.get(f"{path}/runs/{started['id']}", headers=headers).json()
        if result["state"] in ("complete", "failed"):
            assert result["state"] == expected, result
            return result
        time.sleep(0.025)
    pytest.fail("Agent did not complete")


def test_hold_confirmation_approval_and_export(client, headers, monkeypatch):
    monkeypatch.setattr(provider, "call", fake_model)
    base = "/api/v1/payment-cases"
    response = client.post(base, headers=headers)
    assert response.status_code == 201
    path = f"{base}/{response.json()['case']['id']}"
    version = 0
    for kind in ("agreement", "invoice"):
        file = FIXTURES / f"supplier-{kind}.pdf"
        upload = client.post(
            f"{path}/documents",
            headers=headers,
            data={"kind": kind, "version": version},
            files={"file": (file.name, file.read_bytes(), "application/pdf")},
        )
        assert upload.status_code == 200, upload.text
        version = upload.json()["version"]
        document = client.get(
            f"{path}/downloads/evidence/{upload.json()['evidence_id']}",
            headers=headers,
        ).json()["record"]
        assert document["filename"] == file.name
        assert "1" in document["units"]
    extraction = run_agent(client, headers, path, "extract", version)
    extracted_download = f"{path}/downloads/runs/{extraction['id']}"
    csv_response = client.get(extracted_download, params={"format": "csv"}, headers=headers)
    assert csv_response.headers["content-disposition"].endswith('.csv"')
    fields = {
        row["field"]: row
        for row in csv.DictReader(io.StringIO(csv_response.content.decode("utf-8-sig")))
    }
    assert fields["payment_terms_days"]["location"] == "2"
    assert fields["amount"]["value"] == "170000.00"
    extraction_json = client.get(extracted_download, headers=headers).json()["record"]
    assert extraction_json["payload"]["terms"]["due_date"] == "2026-12-03"
    other = client.post(base, headers=headers).json()["case"]["id"]
    assert (
        client.get(
            f"{base}/{other}/downloads/runs/{extraction['id']}",
            headers=headers,
        ).status_code
        == 404
    )
    verified = client.post(
        f"{path}/verify-terms",
        headers=headers,
        json={"version": version, "run_id": extraction["id"]},
    )
    assert verified.status_code == 200, verified.text
    version = verified.json()["version"]
    terms = client.get(
        f"{path}/downloads/evidence/{verified.json()['evidence_id']}",
        headers=headers,
    ).json()["record"]
    assert terms["kind"] == "verified_terms"
    first = run_agent(client, headers, path, "analyze", version)
    assert len(first["payload"]["trace"]) == 3
    decision = {"version": version, "run_id": first["id"], "reason": "Reviewed the supplier case."}
    assert (
        client.post(
            f"{path}/decisions", headers=headers, json={**decision, "action": "approve"}
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"{path}/decisions", headers=headers, json={**decision, "action": "hold"}
        ).status_code
        == 200
    )

    bank = FIXTURES / "bank-confirmation.csv"
    wrong_currency = client.post(
        f"{path}/receipts",
        headers=headers,
        data={"version": version},
        files={"file": (bank.name, bank.read_bytes().replace(b",INR,", b",USD,"), "text/csv")},
    )
    assert wrong_currency.status_code == 422

    def upload_bank(current_version):
        return client.post(
            f"{path}/receipts",
            headers=headers,
            data={"version": current_version},
            files={"file": (bank.name, bank.read_bytes(), "text/csv")},
        )

    matched = upload_bank(version)
    assert matched.status_code == 200
    version = matched.json()["version"]
    receipt = client.get(
        f"{path}/downloads/evidence/{matched.json()['evidence_id']}",
        headers=headers,
    ).json()["record"]
    assert receipt["status"] == "settled"
    assert upload_bank(version).json()["version"] == version
    stale = {**decision, "version": version, "action": "approve"}
    assert client.post(f"{path}/decisions", headers=headers, json=stale).status_code == 409

    async def timed_out(*args, **kwargs):
        raise ValueError("Azure AI is unavailable or timed out.")

    monkeypatch.setattr(provider, "call", timed_out)
    failed = run_agent(client, headers, path, "analyze", version, expected="failed")
    failed_approval = {**stale, "run_id": failed["id"]}
    assert (
        client.post(f"{path}/decisions", headers=headers, json=failed_approval).status_code == 409
    )
    assert "timed out" in failed["payload"]["error"]
    monkeypatch.setattr(provider, "call", fake_model)
    final = run_agent(client, headers, path, "analyze", version)

    assert final["payload"]["calculation"]["closing_cash"] == "260000.00"

    invited = client.post(
        "/api/v1/settings/team",
        headers=headers,
        json={
            "id": "ops",
            "name": "Operator",
            "email": "operator@example.com",
            "role": "collections",
            "password": "Operator-test-password-123!",
            "token_limit": 200000,
        },
    )
    assert invited.status_code in (200, 201), invited.text
    operator = client.post(
        "/api/v1/auth/login",
        json={
            "username": "ops",
            "password": "Operator-test-password-123!",
        },
    ).json()
    approval = {**stale, "run_id": final["id"]}
    assert (
        client.post(
            f"{path}/decisions",
            headers={"Authorization": "Bearer " + operator["token"]},
            json=approval,
        ).status_code
        == 403
    )
    assert client.post(f"{path}/decisions", headers=headers, json=approval).status_code == 200
    packet = client.get(f"{path}/export", headers=headers).json()
    assert [item["action"] for item in packet["decisions"]] == ["hold", "approve"]
    assert packet["case"]["status"] == "approved"
    assert all("units" not in item for item in packet["evidence"])
    for record, expected in zip(packet["decisions"], ("80000.00", "260000.00"), strict=True):
        download = f"{path}/downloads/decisions/{record['id']}"
        decision_export = client.get(download, headers=headers).json()["record"]
        assert decision_export["analysis"]["payload"]["calculation"]["closing_cash"] == expected
        assert (
            client.get(
                download, headers={"Authorization": "Bearer " + operator["token"]}
            ).status_code
            == 404
        )
