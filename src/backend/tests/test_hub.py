import json

import pytest

from app.services import agent, provider, store, workspace
from app.services.ingest import parse_feeds


def feeds(sample):
    return {
        "arData": json.dumps(sample["invoices"]),
        "bankData": json.dumps(sample["bank_credits"]),
        "mailData": json.dumps(sample["messages"]),
    }


def test_health_static_and_csp(client):
    health = client.get("/api/v1/health").json()
    assert health["version"] == "3.0.0"
    assert health["service"] == "finpilot-collect"
    r = client.get("/")
    assert r.status_code == 200
    assert "/assets/collect.js" in r.text
    assert "script-src 'self';" in r.headers["content-security-policy"]
    classic = client.get("/workspace")
    assert classic.status_code == 200
    assert "/assets/hub.js" in classic.text
    assert "script-src 'self';" in classic.headers["content-security-policy"]
    assert "localStorage" not in client.get("/assets/hub.js").text


@pytest.mark.parametrize("path", ["/workspace", "/usage", "/audit", "/integrations", "/sample"])
def test_private_api_rejects_anonymous(client, path):
    assert client.get("/api/v1" + path).status_code == 401


def test_real_auth_http_only_cookie_and_logout(client, headers):
    assert client.cookies.get("crh_session")
    assert client.get("/api/v1/auth/me").status_code == 200
    assert client.post("/api/v1/auth/logout", json={}).status_code == 200
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401


def test_no_demo_password(client):
    assert (
        client.post(
            "/api/v1/auth/login", json={"username": "admin", "password": "admin123"}
        ).status_code
        == 401
    )


def test_integration_keys_are_not_returned(client, headers):
    body = {
        "values": {
            "AZURE_OPENAI_API_KEY": "DO-NOT-RETURN-THIS-KEY",
            "AZURE_OPENAI_ENDPOINT": "https://unit.services.ai.azure.com/openai/v1",
            "AZURE_OPENAI_DEPLOYMENT": "unit-model",
        }
    }
    r = client.post("/api/v1/integrations", json=body, headers=headers)
    assert r.status_code == 200, r.text
    assert "DO-NOT-RETURN-THIS-KEY" not in r.text
    assert r.json()["ai_configured"] is True
    assert (
        client.post(
            "/api/v1/integrations",
            headers=headers,
            json={"values": {"NETSUITE_WRITES_ENABLED": "true"}},
        ).status_code
        == 422
    )


def test_roles_cannot_be_spoofed(client, headers):
    r = client.post(
        "/api/v1/settings/team",
        headers=headers,
        json={
            "id": "viewer",
            "name": "Viewer",
            "email": "view@example.com",
            "role": "view",
            "password": "Viewer-Password-123!",
        },
    )
    assert r.status_code == 200, r.text
    v = client.post(
        "/api/v1/auth/login", json={"username": "viewer", "password": "Viewer-Password-123!"}
    ).json()
    h = {"Authorization": "Bearer " + v["token"], "X-User-ID": "admin"}
    assert client.get("/api/v1/integrations", headers=h).status_code == 403
    assert (
        client.post(
            "/api/v1/reconcile/approve-and-post", headers=h, json={"proposal_ids": ["invented"]}
        ).status_code
        == 403
    )


def test_feed_parser_accepts_original_hub_schema(sample):
    invoices, banks, messages = parse_feeds(
        **dict(zip(["ar_text", "bank_text", "mail_text"], feeds(sample).values(), strict=False))
    )
    assert len(invoices) == 4
    assert len(banks) == 4
    assert len(messages) == 3


def test_evidence_cannot_invent_invoice_reference(sample):
    inv, bank, msg = parse_feeds(*feeds(sample).values())
    rem = {
        "advice_id": "X",
        "source_id": "MAIL-DEMO-1",
        "sender_email": "x@example.com",
        "received_at": "2026-11-25T00:00:00Z",
        "customer_name": "Demo Kaveri Agro",
        "claimed_amount_inr": "200000",
        "utr_reference": "DEMO-UTR-1",
        "invoice_numbers": ["MADE-UP-INVOICE"],
        "has_dispute": False,
        "evidence_quote": msg[0]["body"],
    }
    with pytest.raises(ValueError, match="unknown invoice"):
        agent.validate_evidence([rem], inv, msg)
    rem["invoice_numbers"] = ["DEMO-INV-1001"]
    rem["evidence_quote"] = "Invented quotation"
    with pytest.raises(ValueError, match="quotation"):
        agent.validate_evidence([rem], inv, msg)


@pytest.mark.asyncio
async def test_agent_really_uses_tools_then_saves_only_validated_amounts(
    client, sample, monkeypatch
):
    inv, banks, messages = parse_feeds(*feeds(sample).values())
    job_id = "TEST-JOB"
    with store.connect() as db:
        db.execute(
            "INSERT INTO jobs VALUES(?,?,?,?,?)", (job_id, "admin", "queued", store.now(), "{}")
        )
    outputs = [
        {
            "type": "function_call",
            "name": "inspect_feed",
            "call_id": "1",
            "arguments": '{"feed":"invoices"}',
        },
        {
            "type": "function_call",
            "name": "inspect_feed",
            "call_id": "2",
            "arguments": '{"feed":"bank_credits"}',
        },
        {
            "type": "function_call",
            "name": "inspect_feed",
            "call_id": "3",
            "arguments": '{"feed":"mailbox"}',
        },
        {
            "type": "function_call",
            "name": "compute_reconciliation",
            "call_id": "4",
            "arguments": '{"remittances":[]}',
        },
    ]
    calls = []

    async def model(*args):
        calls.append(args)
        if len(calls) <= 4:
            return {"output": [outputs[len(calls) - 1]]}
        return {
            "output": [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": '{"executiveBriefing":"Review the computed proposals. No posting occurred."}',
                        }
                    ],
                }
            ]
        }

    monkeypatch.setattr(provider, "call", model)
    await agent.reconcile(job_id, "admin", inv, banks, messages)
    with store.connect() as db:
        job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        assert job["state"] == "complete"
        assert (
            db.execute("SELECT count(*) FROM agent_steps WHERE job_id=?", (job_id,)).fetchone()[0]
            >= 6
        )
    assert len(store.objects("proposals")) == 4
    assert all(p["state"] != "posted" for p in store.objects("proposals"))
    assert len(calls) == 5


@pytest.mark.asyncio
async def test_agent_cannot_call_posting_tool(client, sample, monkeypatch):
    inv, banks, messages = parse_feeds(*feeds(sample).values())
    with store.connect() as db:
        db.execute(
            "INSERT INTO jobs VALUES(?,?,?,?,?)", ("BAD", "admin", "queued", store.now(), "{}")
        )

    async def model(*args):
        return {
            "output": [
                {
                    "type": "function_call",
                    "name": "post_to_netsuite",
                    "call_id": "1",
                    "arguments": "{}",
                }
            ]
        }

    monkeypatch.setattr(provider, "call", model)
    await agent.reconcile("BAD", "admin", inv, banks, messages)
    with store.connect() as db:
        assert db.execute("SELECT state FROM jobs WHERE id='BAD'").fetchone()[0] == "failed"
    assert store.objects("proposals") == []


def test_approval_is_not_settlement(client, headers, sample):
    inv, banks, messages = parse_feeds(*feeds(sample).values())
    result = workspace.create_run(inv, banks, [], "admin")
    p = next(p for p in result["proposals"] if p["state"] == "pending")
    r = client.post(
        "/api/v1/reconcile/approve-and-post",
        headers=headers,
        json={"proposal_ids": [p["proposal_id"]]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["proposals"][0]["state"] == "approved"
    assert (
        client.post(
            "/api/v1/reconcile/approve-and-post",
            headers=headers,
            json={"proposal_ids": [p["proposal_id"]], "post": True},
        ).status_code
        == 422
    )
    assert all(i["status"] != "Settled" for i in store.objects("invoices"))


def test_origin_guard(client, headers):
    assert (
        client.post(
            "/api/v1/auth/logout", headers={"Origin": "https://untrusted.example"}, json={}
        ).status_code
        == 403
    )


def test_usage_unknown_is_not_fake_zero(client, headers):
    with store.connect() as db:
        db.execute(
            "INSERT INTO usage_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("U1", store.now(), "admin", None, "test", "model", 12, 4, 2, 16, 123, None, "R1"),
        )
        db.execute(
            "INSERT INTO usage_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "U2",
                store.now(),
                "admin",
                None,
                "test",
                "model",
                None,
                None,
                None,
                None,
                123,
                "failed",
                None,
            ),
        )
    r = client.get("/api/v1/usage", headers=headers).json()
    assert r["total_tokens"] == 16
    assert r["unknown_usage_calls"] == 1
    assert r["estimated_cost"] is None


def test_sales_portfolio_is_filtered(client, headers, sample):
    inv, banks, messages = parse_feeds(*feeds(sample).values())
    workspace.create_run(inv, [], [], "admin")
    client.post(
        "/api/v1/settings/team",
        headers=headers,
        json={
            "id": "sales",
            "name": "Other Owner",
            "email": "sales@example.com",
            "role": "sales_am",
            "password": "Viewer-Password-123!",
        },
    )
    login = client.post(
        "/api/v1/auth/login", json={"username": "sales", "password": "Viewer-Password-123!"}
    ).json()
    assert (
        client.get(
            "/api/v1/workspace", headers={"Authorization": "Bearer " + login["token"]}
        ).json()["invoices"]
        == []
    )


def test_usage_totals_include_more_than_history_page(client, headers):
    with store.connect() as db:
        for index in range(205):
            db.execute(
                "INSERT INTO usage_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    str(index),
                    store.now(),
                    "admin",
                    None,
                    "test",
                    "model",
                    10,
                    2,
                    0,
                    12,
                    1,
                    None,
                    None,
                ),
            )
    result = client.get("/api/v1/usage", headers=headers).json()
    assert result["total_tokens"] == 205 * 12
    assert result["requests"] == 205
    assert len(result["history"]) == 200


def test_excel_upload_and_invalid_file(client, headers):
    import io

    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.append(["invoice_id", "amount"])
    sheet.append(["INV-1", 100])
    out = io.BytesIO()
    book.save(out)
    result = client.post(
        "/api/v1/ingestion/parse",
        headers=headers,
        files={"file": ("invoices.xlsx", out.getvalue())},
    )
    assert result.status_code == 200, result.text
    assert json.loads(result.json()["text"])[0]["invoice_id"] == "INV-1"
    assert (
        client.post(
            "/api/v1/ingestion/parse", headers=headers, files={"file": ("executable.exe", b"bad")}
        ).status_code
        == 422
    )


def test_clear_objection_cannot_be_omitted_by_model(sample):
    inv, banks, messages = parse_feeds(*feeds(sample).values())
    evidence = agent.validate_evidence([], inv, messages)
    assert any(r.has_dispute and "DEMO-INV-3001" in r.invoice_numbers for r in evidence)


def test_integration_rejects_untrusted_endpoint(client, headers):
    assert (
        client.post(
            "/api/v1/integrations",
            headers=headers,
            json={"values": {"AZURE_OPENAI_ENDPOINT": "https://untrusted.example/collect"}},
        ).status_code
        == 422
    )


def test_import_netsuite_uses_readonly_internal_ids(client, headers, monkeypatch):
    from app.services import netsuite

    monkeypatch.setattr(
        netsuite,
        "fetch_invoice_records",
        lambda: [
            {
                "id": "44",
                "invoice_number": "QS-44",
                "customer_id": "4",
                "customer_name": "Customer",
                "open_amount": "100",
                "currency": "USD",
                "due_date": "2026-12-01",
                "source": "quickstart",
            }
        ],
    )
    monkeypatch.setattr(netsuite, "read_source", lambda: "QuickStart read-only")
    result = client.post("/api/v1/ingestion/netsuite", headers=headers, json={})
    assert result.status_code == 200, result.text
    assert result.json()["invoices"][0]["netsuite_id"] is None


@pytest.mark.asyncio
async def test_provider_records_actual_and_unknown_usage(client, monkeypatch):
    import httpx

    from app.core.config import settings

    settings._test_secrets["AZURE_OPENAI_API_KEY"] = "DO-NOT-LOG"
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://unit.services.ai.azure.com/openai/v1")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "unit-model")
    original = httpx.AsyncClient
    response = {
        "id": "RESPONSE1",
        "status": "completed",
        "output": [],
        "usage": {
            "input_tokens": 11,
            "output_tokens": 7,
            "total_tokens": 18,
            "input_tokens_details": {"cached_tokens": 3},
        },
    }
    monkeypatch.setattr(
        provider.httpx,
        "AsyncClient",
        lambda **kwargs: original(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json=response)), **kwargs
        ),
    )
    await provider.call("admin", None, "test", [{"role": "user", "content": "Hello"}])
    with store.connect() as db:
        row = db.execute("SELECT * FROM usage_events").fetchone()
        assert row["total_tokens"] == 18
        assert row["cached_tokens"] == 3
        assert "DO-NOT-LOG" not in str(dict(row))


def test_monthly_budget_prevents_run(client, headers, sample):
    with store.connect() as db:
        row = db.execute("SELECT payload FROM users WHERE id='admin'").fetchone()
        user = json.loads(row["payload"])
        user["token_limit"] = 100
        db.execute("UPDATE users SET payload=? WHERE id='admin'", (json.dumps(user),))
    assert (
        client.post("/api/v1/reconcile/run", headers=headers, json=feeds(sample)).status_code == 429
    )


def test_admin_budget_update_controls_active_budget(client, headers, sample):
    response = client.patch(
        "/api/v1/settings/team/admin", headers=headers, json={"token_limit": 1000}
    )
    assert response.status_code == 200
    assert client.get("/api/v1/usage", headers=headers).json()["token_limit"] == 1000
    assert (
        client.post("/api/v1/reconcile/run", headers=headers, json=feeds(sample)).status_code == 429
    )
