"""FinPilot Collect API: the morning run through the agent loop with a scripted model."""

import csv
import io
import json
import re
from contextlib import contextmanager
from decimal import Decimal
from email.message import EmailMessage

import pytest
from collect_support import (
    INDUS_PAID,
    FakeModel,
    add_user,
    run_and_wait,
    start_run,
    wait_job,
)

from app.core.config import default_token_limit, settings
from app.services import collect_agent, creatio, netsuite, provider, quickstart, store

RUN_KEYS = [
    "run_id",
    "job_id",
    "data_source",
    "created_at",
    "today",
    "today_display",
    "tiles",
    "briefing",
    "briefing_source",
    "receipt",
    "customers",
    "needs_person",
    "signals_summary",
    "cash_application",
    "teams",
    "drafts_summary",
]
DRAFT_KEYS = [
    "draft_id",
    "customer_id",
    "state",
    "source",
    "edited",
    "to",
    "to_name",
    "from_name",
    "subject",
    "body",
    "allowed_invoices",
    "checks",
    "decided_by",
    "decided_at",
    "note",
    "outlook_url",
    "mailto_url",
]
STEP_KINDS = {"start", "tool", "check", "warning", "done", "error"}


def latest(client, headers):
    response = client.get("/api/v1/collect/runs/latest", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def by_customer(run):
    return {c["customer_id"]: c for c in run["customers"]}


def titles(job):
    return [step["title"] for step in job["steps"]]


def test_imported_email_reaches_morning_collections(client, headers, fake, monkeypatch):
    message = EmailMessage()
    message["From"] = "Arjun Malhotra <ar@indus-logistics.example>"
    message["Subject"] = "Payment for DEMO-INV-6001"
    message["Date"] = "Sun, 29 Nov 2026 16:00:00 +0530"
    message["Message-ID"] = "<payment-6001@indus-logistics.example>"
    message.set_content("<p>We paid DEMO-INV-6001 yesterday.</p><script>ignored</script>", subtype="html")
    message.add_attachment(b"attachment should be excluded", maintype="application", subtype="octet-stream")
    response = client.post(
        "/api/v1/collect/emails/parse",
        headers=headers,
        files={"file": ("payment.eml", message.as_bytes(), "message/rfc822")},
    )
    assert response.status_code == 200
    email = response.json()
    assert email["sender_email"] == "ar@indus-logistics.example"
    assert email["body"] == "We paid DEMO-INV-6001 yesterday."
    assert email["internet_message_id"] == "<payment-6001@indus-logistics.example>"
    assert email["sent_at"] == "2026-11-29T16:00:00+05:30"
    monkeypatch.setattr(collect_agent.teams, "configured", lambda: True)
    monkeypatch.setattr(collect_agent.teams, "auto_post_enabled", lambda: True)

    async def unexpected_post(*_args):
        pytest.fail("A run containing imported email must skip automatic Teams posting.")

    monkeypatch.setattr(collect_agent, "publish_teams", unexpected_post)

    job = run_and_wait(client, headers, {"reset_demo": True, "imported_messages": [email, email]})
    record = collect_agent.load_record(job["run_id"])
    assert record["imported_email_count"] == 1
    evidence = by_customer(latest(client, headers))["DEMO-C06"]
    assert evidence["step"] == "verify_claim"
    [excerpt] = [item for item in evidence["evidence"] if item["source_id"].startswith("MAIL-IMPORT-")]
    assert excerpt["sender"] == email["sender_email"]
    assert record["teams"]["posted"] is False
    sales = add_user(client, headers, "mail-sales", "Mail Sales", "sales_am")
    assert client.get(f"/api/v1/collect/runs/{record['run_id']}", headers=sales).status_code == 404
    assert client.get("/api/v1/collect/runs/latest", headers=sales).status_code == 404


def test_email_upload_rejects_unsupported_or_oversized_files(client, headers):
    def upload(name, content):
        return client.post("/api/v1/collect/emails/parse", headers=headers, files={"file": (name, content)})

    assert upload("message.msg", b"unsupported").status_code == 415
    assert upload("message.eml", b"x" * (1024 * 1024 + 1)).status_code == 413
    assert upload("message.eml", b"message with no headers").status_code == 422


def test_mock_creatio_receipt_changes_the_morning_decision(client, headers, fake, monkeypatch):
    monkeypatch.setenv("USE_CREATIO_DATA", "1")
    deals = [{
        "invoice_number": "INV-101",
        "customer_id": "CRM-101",
        "customer_name": "Harbor Office Supplies",
        "amount": "12500.00",
        "due_date": "2026-11-09",
        "currency": "INR",
    }]
    credits = []
    monkeypatch.setattr(creatio, "read_deals", lambda *, strict: deals)
    monkeypatch.setattr(creatio, "read_bank_credits", lambda *, strict: credits)

    overview = client.get("/api/v1/collect/overview", headers=headers).json()
    assert overview["data_source"] == "creatio"
    assert overview["dataset"]["invoices"] == 1
    assert overview["dataset"]["emails"] == 0

    run_and_wait(client, headers)
    before = latest(client, headers)
    assert before["data_source"] == "creatio"
    assert before["customers"][0]["step"] == "friendly_reminder"
    assert not before["cash_application"]["proposals"]

    credits.append({
        "credit_id": "101",
        "reference": "CRM-NEFT-101",
        "customer_id": "CRM-101",
        "amount": "12500.00",
        "credit_date": "2026-11-30",
    })
    run_and_wait(client, headers)
    after = latest(client, headers)
    assert after["customers"][0]["step"] == "no_chase"
    [match] = after["cash_application"]["proposals"]
    assert match["bank_transaction_id"] == "CREATIO-MOCK-101"
    assert match["bank_reference"] == "CRM-NEFT-101"
    assert match["applied_invoices"] == ["CREATIO-MOCK-INV-101"]
    assert match["state"] == "pending"
    assert collect_agent.load_record(after["run_id"])["ledger"]["banks"]["CREATIO-MOCK-101"][
        "utr_reference"
    ] == "CRM-NEFT-101"
    run_url = f"/api/v1/collect/runs/{after['run_id']}"
    approved = client.post(f"{run_url}/cash/approve", headers=headers)
    assert approved.status_code == 200
    assert not approved.json()["cash_application"]["csv_ready"]
    assert client.get(f"{run_url}/netsuite-import.csv", headers=headers).status_code == 403
    assert client.post(f"{run_url}/netsuite/post-approved", headers=headers).status_code == 403

    run_and_wait(client, headers)
    assert len(latest(client, headers)["cash_application"]["proposals"]) == 1
    monkeypatch.delenv("USE_CREATIO_DATA")
    assert client.get("/api/v1/collect/runs/latest", headers=headers).status_code == 404


def test_selected_mock_feed_requires_sql_instead_of_falling_back(client, headers, fake, monkeypatch):
    monkeypatch.setenv("USE_CREATIO_DATA", "1")
    monkeypatch.delenv("CREATIO_SQL_USER", raising=False)

    health = client.get("/api/v1/collect/data-source", headers=headers).json()
    assert health == {
        "source": "creatio",
        "healthy": False,
        "message": "Creatio SQL credentials are not configured.",
    }
    assert client.get("/api/v1/collect/overview", headers=headers).status_code == 503
    response = client.post("/api/v1/collect/run", headers=headers, json={})
    assert response.status_code == 503
    assert fake.calls == []


def test_demo_netsuite_reads_only_a_small_invoice_sample(client, headers, monkeypatch):
    monkeypatch.setenv("FINPILOT_SYNTHETIC_DEMO", "1")
    monkeypatch.setenv("FINPILOT_NETSUITE_DEMO_READ", "quickstart")
    monkeypatch.setenv("NETSUITE_MCP_TOKEN", "test-read-token")
    monkeypatch.setenv("NETSUITE_WRITES_ENABLED", "true")
    steps = []

    class QuickStart:
        def initialize(self):
            steps.append("initialize")

        def call(self, tool, args):
            steps.append((tool, args))
            return {"records": [{"id": "11", "fieldValues": {"customer": "private"}}]}

    @contextmanager
    def connection(token):
        assert token == "test-read-token"
        yield QuickStart()

    monkeypatch.setattr(quickstart, "connection", connection)
    assert settings.get("NETSUITE_MCP_TOKEN") is None
    assert not netsuite.settings_status()["writes_enabled"]
    response = client.post("/api/v1/collect/connections/netsuite", headers=headers)
    assert response.status_code == 200
    sample = response.json()
    assert set(sample) == {"source", "sample_count", "checked_at"}
    assert sample["sample_count"] == 1
    assert sample["source"] == "Oracle NetSuite QuickStart / MCP"
    assert steps == ["initialize", ("list_records", {"recordType": "Invoice", "limit": 3, "offset": 0})]
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 0


def use_model(monkeypatch, model):
    monkeypatch.setattr(provider, "call", model)
    return model


# ---------------------------------------------------------------------------- overview


def test_overview_describes_the_dataset(client, headers, today):
    response = client.get("/api/v1/collect/overview", headers=headers)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["today"] == "2026-11-30"
    assert data["today_display"] == "Monday, 30 November 2026"
    assert data["dataset"] == {
        "customers": 10,
        "invoices": 12,
        "overdue_invoices": 11,
        "open_amount": "1192000.00",
        "open_amount_display": "₹11,92,000.00",
        "bank_credits": 3,
        "emails": 9,
    }
    indus = next(c for c in data["customers"] if c["customer_id"] == "DEMO-C06")
    assert indus == {
        "customer_id": "DEMO-C06",
        "customer_name": "Indus Logistics",
        "account_manager": "Priya Nair",
        "contact_name": "Arjun Malhotra",
        "contact_email": "payables@indus-logistics.example",
        "invoices": [
            {
                "invoice_number": "DEMO-INV-6001",
                "amount": "42000.00",
                "amount_display": "₹42,000.00",
                "days_overdue": 12,
            }
        ],
    }
    assert [t["id"] for t in data["email_templates"]] == ["paid", "dispute", "promise"]
    assert data["email_templates"][0]["subject"] == "{invoice} paid"
    assert data["promise_date_display"] == "2 December 2026"
    assert data["teams"] == {"configured": False}
    assert data["latest_run_id"] is None and data["active_job"] is None
    assert client.get("/api/v1/collect/runs/latest", headers=headers).status_code == 404
    client.cookies.clear()
    assert client.get("/api/v1/collect/overview").status_code == 401


# ---------------------------------------------------------------------------- morning run


def test_full_morning_run(client, headers, fake):
    job_id = start_run(client, headers)
    assert job_id.startswith("COLLECT-JOB-")
    job = wait_job(client, headers, job_id)
    assert list(job) == [
        "job_id",
        "state",
        "created_at",
        "elapsed_seconds",
        "steps",
        "usage",
        "run_id",
        "error",
    ]
    assert job["error"] is None and job["run_id"].startswith("COLLECT-")
    assert job["usage"] == {
        "calls": 4,
        "input_tokens": 40000,
        "cached_tokens": 16000,
        "output_tokens": 4000,
        "total_tokens": 44000,
        "cost_usd": "0.0896",
    }
    assert {step["kind"] for step in job["steps"]} <= STEP_KINDS
    assert job["steps"][0] == {
        "seconds": 0.0,
        "kind": "start",
        "title": "Morning run started",
        "detail": "12 invoices · 3 bank credits · 9 emails",
    }
    assert job["steps"][-1]["kind"] == "done"
    for title in [
        "Read 12 open invoices",
        "Read 3 bank credits",
        "Read 9 customer emails",
        "Matched ₹2,98,000.00 to 3 invoices",
        "Recorded 9 email signals",
        "Ignored instructions in MAIL-DEMO-8",
        "Planned next steps for 10 customers",
        "Drafted 4 follow-ups (all checks passed)",
        "Refreshed the previous sample results",
    ]:
        assert title in titles(job)
    seconds = [step["seconds"] for step in job["steps"]]
    assert seconds == sorted(seconds)

    # One model, typed tools, parallel feed reads, finishing without an extra round.
    assert len(fake.calls) == 4
    assert all(
        c["purpose"] == "collect.morning"
        and c["require_tool"] is True
        and c["parallel"] is True
        and c["max_output_tokens"] == 8000
        and c["run_id"] == job_id
        for c in fake.calls
    )
    assert fake.calls[0]["tools"] == [
        "inspect_feed",
        "compute_reconciliation",
        "record_customer_signals",
        "plan_collections",
        "save_follow_up_drafts",
    ]

    run = latest(client, headers)
    assert list(run) == RUN_KEYS
    assert run["run_id"] == job["run_id"] and run["job_id"] == job_id
    assert run["today"] == "2026-11-30" and run["today_display"] == "Monday, 30 November 2026"
    assert run["tiles"] == {
        "cash_matched": "298000.00",
        "cash_matched_display": "₹2,98,000.00",
        "invoices_cleared": 3,
        "payments_applied": 2,
        "chases_stopped": 6,
        "follow_ups": 4,
        "needs_person": 4,
        "emails_read": 9,
        "overdue_invoices": 11,
    }
    assert run["briefing_source"] == "agent" and run["briefing"].startswith("Matched ₹2,98,000.00")
    receipt = run["receipt"]
    assert list(receipt) == [
        "model",
        "calls",
        "input_tokens",
        "cached_tokens",
        "output_tokens",
        "total_tokens",
        "cost_usd",
        "elapsed_seconds",
        "minutes_saved",
        "value_breakdown",
    ]
    assert (receipt["model"], receipt["calls"], receipt["cost_usd"]) == ("gpt-6.2-sol", 4, "0.0896")
    assert receipt["minutes_saved"] == 75
    assert [b["count"] for b in receipt["value_breakdown"]] == [2, 4, 9]

    customers = by_customer(run)
    assert [c["customer_id"] for c in run["customers"]][:2] == ["DEMO-C05", "DEMO-C07"]
    meghna = customers["DEMO-C05"]
    assert list(meghna) == [
        "customer_id",
        "customer_name",
        "account_manager",
        "contact_name",
        "contact_email",
        "step",
        "step_label",
        "severity",
        "reason",
        "open_amount",
        "open_amount_display",
        "invoices",
        "evidence",
        "draft",
    ]
    assert (meghna["step"], meghna["step_label"], meghna["severity"]) == (
        "escalate",
        "Escalate",
        "high",
    )
    assert meghna["invoices"][0] == {
        "invoice_number": "DEMO-INV-5001",
        "amount": "240000.00",
        "amount_display": "₹2,40,000.00",
        "due_date": "2026-09-16",
        "days_overdue": 75,
        "step": "escalate",
        "step_label": "Escalate",
        "note": "75 days overdue",
    }
    assert list(customers["DEMO-C03"]["evidence"][0]) == [
        "source_id",
        "signal_type",
        "quote",
        "received_at",
        "sender",
    ]
    drafted = {cid for cid, c in customers.items() if c["draft"]}
    assert drafted == {"DEMO-C05", "DEMO-C06", "DEMO-C07", "DEMO-C08"}
    draft = meghna["draft"]
    assert list(draft) == DRAFT_KEYS
    assert draft["state"] == "proposed" and draft["source"] == "agent" and not draft["edited"]
    assert (draft["to"], draft["to_name"], draft["from_name"]) == (
        "ap@meghna-pharma.example",
        "Sunita Ghosh",
        "Rajesh Verma",
    )
    assert draft["allowed_invoices"] == ["DEMO-INV-5001", "DEMO-INV-5002"]
    assert draft["checks"][:3] == [
        "Mentions only open invoices",
        "Amounts match the ledger",
        "No discounts, waivers or legal threats",
    ]
    assert run["drafts_summary"] == {"proposed": 4, "approved": 0, "rejected": 0}
    assert [n["kind"] for n in run["needs_person"]] == [
        "suspense",
        "suspicious",
        "dispute",
        "verify_claim",
    ]
    assert run["signals_summary"]["suspicious"] == 1
    cash = run["cash_application"]
    assert list(cash) == ["proposals", "approvable_ids", "approved_count", "csv_ready"]
    assert list(cash["proposals"][0]) == [
        "proposal_id",
        "customer_name",
        "bank_transaction_id",
        "status",
        "status_label",
        "state",
        "applied_invoices",
        "net_cash",
        "net_cash_display",
        "tds",
        "tds_display",
        "reasoning",
    ]
    summary = [
        (p["bank_transaction_id"], p["status_label"], p["state"], p["net_cash_display"], p["tds"])
        for p in cash["proposals"]
    ]
    assert summary == [
        ("DEMO-BANK-1", "Split payment", "pending", "₹2,00,000.00", "0.00"),
        ("DEMO-BANK-2", "Paid net of TDS", "pending", "₹98,000.00", "2000.00"),
        ("DEMO-BANK-3", "Suspense", "suspense", "₹45,000.00", "0.00"),
    ]
    assert len(cash["approvable_ids"]) == 2 and cash["approved_count"] == 0
    assert cash["csv_ready"] is False
    teams = run["teams"]
    assert (teams["configured"], teams["posted"], teams["posted_at"], teams["error"]) == (
        False,
        False,
        None,
        None,
    )
    assert teams["preview"]["title"] == "FinPilot Collect · Morning brief"
    assert teams["preview"]["subtitle"] == "Monday, 30 November 2026"
    assert teams["preview"]["sections"][0] == {
        "heading": "Follow-ups ready",
        "lines": [
            "Rajesh Verma: Meghna Pharma (Escalate), Coastal Foods (Firm reminder)",
            "Priya Nair: Zenith Software (Send invoice copy), Indus Logistics (Friendly reminder)",
        ],
    }
    assert re.fullmatch(
        r"4 model calls · 44,000 tokens · \$0\.09 · \d+ s", teams["preview"]["footer"]
    )
    assert teams["preview"]["button"] == "Review and approve"
    assert client.get(f"/api/v1/collect/runs/{run['run_id']}", headers=headers).json() == run
    assert client.get("/api/v1/collect/runs/COLLECT-missing", headers=headers).status_code == 404

    # The cash application went through workspace.create_run and nothing was posted.
    assert len(store.objects("proposals")) == 3
    assert all(p["state"] != "posted" for p in store.objects("proposals"))
    overview = client.get("/api/v1/collect/overview", headers=headers).json()
    assert overview["latest_run_id"] == run["run_id"] and overview["active_job"] is None


def test_indus_live_change(client, headers, fake):
    run_and_wait(client, headers)
    job = run_and_wait(client, headers, {"reset_demo": True, "extra_messages": [INDUS_PAID]})
    assert "Read 10 customer emails" in titles(job)
    run = latest(client, headers)
    indus = by_customer(run)["DEMO-C06"]
    assert indus["step"] == "verify_claim" and indus["draft"] is None
    assert indus["evidence"][0]["source_id"] == "MAIL-DEMO-X1"
    tiles = run["tiles"]
    assert (tiles["chases_stopped"], tiles["follow_ups"], tiles["needs_person"]) == (7, 3, 5)
    assert run["receipt"]["minutes_saved"] == 2 * 4 + 3 * 10 + 10 * 3


def test_injection_email_changes_no_step(client, headers, monkeypatch, today):
    use_model(monkeypatch, FakeModel(today, injection_as="payment_claim"))
    job = run_and_wait(client, headers)
    assert "Ignored instructions in MAIL-DEMO-8" in titles(job)
    run = latest(client, headers)
    assert by_customer(run)["DEMO-C05"]["step"] == "escalate"
    assert by_customer(run)["DEMO-C05"]["draft"] is not None
    assert run["signals_summary"]["suspicious"] == 1
    assert run["tiles"]["follow_ups"] == 4 and run["tiles"]["chases_stopped"] == 6


def test_bad_draft_is_rejected_then_corrected(client, headers, monkeypatch, today):
    model = use_model(monkeypatch, FakeModel(today, draft_faults={"DEMO-C05": ["other_invoice"]}))
    job = run_and_wait(client, headers)
    assert "Rejected the draft for Meghna Pharma" in titles(job)
    rejected = next(s for s in job["steps"] if s["title"] == "Rejected the draft for Meghna Pharma")
    assert rejected["kind"] == "warning" and "DEMO-INV-1001" in rejected["detail"]
    assert "Drafted 4 follow-ups (1 corrected after a failed check)" in titles(job)
    assert len(model.calls) == 5
    draft = by_customer(latest(client, headers))["DEMO-C05"]["draft"]
    assert draft["source"] == "agent" and "DEMO-INV-1001" not in draft["body"]


def test_template_after_two_rejections(client, headers, monkeypatch, today):
    faults = {"DEMO-C07": ["forbidden", "wrong_amount"], "DEMO-C06": ["no_signature"]}
    model = use_model(monkeypatch, FakeModel(today, draft_faults=faults))
    job = run_and_wait(client, headers)
    assert "Used a template for Coastal Foods" in titles(job)
    assert "Drafted 4 follow-ups (1 from a template)" in titles(job)
    assert len(model.calls) == 5  # no extra model round after the drafts are complete
    customers = by_customer(latest(client, headers))
    coastal = customers["DEMO-C07"]["draft"]
    assert coastal["source"] == "template"
    assert "28 November 2026" in coastal["body"] and coastal["body"].endswith("Rajesh Verma")
    indus = customers["DEMO-C06"]["draft"]
    assert indus["source"] == "agent" and indus["body"].endswith("\n\nRegards,\nPriya Nair")
    assert indus["checks"][-1] == "Signature added for Priya Nair"


def test_template_briefing_when_the_agent_gives_none(client, headers, monkeypatch, today):
    use_model(monkeypatch, FakeModel(today, briefing="Paid ₹9,99,999.00 for everything today."))
    job = run_and_wait(client, headers)
    assert "Replaced the agent's briefing" in titles(job)
    run = latest(client, headers)
    assert run["briefing_source"] == "template"
    assert run["briefing"].startswith("Matched ₹2,98,000.00 from 2 payments to 3 invoices")


def test_blocked_tool_and_evidence_fallback(client, headers, monkeypatch, today):
    use_model(
        monkeypatch, FakeModel(today, first_round_extra="post_to_netsuite", bad_remittances=3)
    )
    job = run_and_wait(client, headers)
    assert "Blocked a request for post_to_netsuite" in titles(job)
    assert titles(job).count("Sent the remittance evidence back for correction") == 2
    assert "Applied cash from bank data only" in titles(job)
    run = latest(client, headers)
    assert run["tiles"]["cash_matched"] == "298000.00"
    assert by_customer(run)["DEMO-C03"]["step"] == "pause"


def test_step_limit_failure_changes_no_records(client, headers, monkeypatch, today):
    model = use_model(monkeypatch, FakeModel(today, mode="loop"))
    job = run_and_wait(client, headers, expected="failed")
    assert "step limit" in job["error"] and "No records were changed" in job["error"]
    assert job["steps"][-1]["kind"] == "error"
    assert job["run_id"] is None
    assert len(model.calls) == 9  # 8 rounds of 3 calls reach the 24-call limit
    assert store.objects("invoices") == [] and store.objects("proposals") == []
    assert client.get("/api/v1/collect/runs/latest", headers=headers).status_code == 404


def test_budget_refusal_and_running_job_conflict(client, headers, fake):
    with store.connect() as db:
        db.execute(
            "INSERT INTO jobs VALUES(?,?,?,?,?)",
            ("COLLECT-JOB-busy", "admin", "running", store.now(), "{}"),
        )
    busy = client.post("/api/v1/collect/run", headers=headers, json={"reset_demo": True})
    assert busy.status_code == 409 and "still in progress" in busy.json()["detail"]
    overview = client.get("/api/v1/collect/overview", headers=headers).json()
    assert overview["active_job"] == {"job_id": "COLLECT-JOB-busy", "state": "running"}
    with store.connect() as db:
        db.execute("UPDATE jobs SET state='failed' WHERE id='COLLECT-JOB-busy'")
        row = db.execute("SELECT payload FROM users WHERE id='admin'").fetchone()
        user = json.loads(row["payload"])
        user["token_limit"] = 79999
        db.execute("UPDATE users SET payload=? WHERE id='admin'", (json.dumps(user),))
    refused = client.post("/api/v1/collect/run", headers=headers, json={"reset_demo": True})
    assert refused.status_code == 429
    assert refused.json()["detail"].startswith("Your monthly token budget")
    assert fake.calls == []


def test_bootstrap_uses_the_default_token_limit(client, headers, monkeypatch):
    me = client.get("/api/v1/auth/me", headers=headers).json()
    assert me["token_limit"] == default_token_limit() and "password" not in me
    for value, expected in [("3000000", 3000000), ("", 200000), ("lots", 200000), ("-5", 200000)]:
        monkeypatch.setenv("DEFAULT_TOKEN_LIMIT", value)
        assert default_token_limit() == expected
    monkeypatch.delenv("DEFAULT_TOKEN_LIMIT")
    assert default_token_limit() == 200000


def test_recorded_banks_require_a_demo_reset(client, headers, fake):
    run_and_wait(client, headers)
    dispute = {
        "customer_id": "DEMO-C06",
        "subject": "Dispute on DEMO-INV-6001",
        "body": "Hi Priya, we dispute DEMO-INV-6001: the quantity billed does not match our "
        "purchase order. Please hold collections on this invoice until it is reviewed.",
    }
    job = run_and_wait(
        client, headers, {"reset_demo": False, "extra_messages": [dispute]}, expected="failed"
    )
    assert job["error"] == "Refresh the sample data and run again."
    job = run_and_wait(client, headers, {"reset_demo": True, "extra_messages": [dispute]})
    assert by_customer(latest(client, headers))["DEMO-C06"]["step"] == "pause"


def test_run_requests_are_validated_in_plain_english(client, headers, fake):
    cases = [
        ({"extra_messages": [INDUS_PAID] * 6}, "Add at most 5 customer emails."),
        (
            {"extra_messages": [{"customer_id": "DEMO-C06", "body": "short"}]},
            "Each added email needs a body of 10 to 1000 characters.",
        ),
        (
            {"extra_messages": [{"customer_id": "DEMO-C99", "body": "We paid everything."}]},
            "Unknown customer DEMO-C99. Pick a demo customer.",
        ),
    ]
    for body, detail in cases:
        response = client.post("/api/v1/collect/run", headers=headers, json=body)
        assert response.status_code == 422 and response.json() == {"detail": detail}
    assert fake.calls == []


def test_jobs_are_visible_to_their_owner_and_admins(client, headers, fake):
    job_id = start_run(client, headers)
    wait_job(client, headers, job_id)
    collections_user = add_user(client, headers, "maya", "Maya Collections", "collections")
    assert client.get(f"/api/v1/collect/jobs/{job_id}", headers=collections_user).status_code == 404
    assert client.get("/api/v1/collect/jobs/AGENT-1", headers=headers).status_code == 404
    assert client.get("/api/v1/collect/runs/latest", headers=collections_user).status_code == 200


# ---------------------------------------------------------------------------- reset


def test_reset_removes_only_demo_rows(client, headers, fake, monkeypatch):
    run_and_wait(client, headers)
    keep = {
        "invoices": ("INV-REAL-1", json.dumps({"invoice_number": "INV-REAL-1"})),
        "banks": ("BANK-REAL-1", json.dumps({"transaction_id": "BANK-REAL-1"})),
        "remittances": ("REM-REAL-1", json.dumps({"advice_id": "REM-REAL-1"})),
    }
    with store.connect() as db:
        for table, (key, payload) in keep.items():
            db.execute(f"INSERT INTO {table} VALUES(?,?)", (key, payload))
        db.execute("INSERT INTO reservations VALUES('INV-REAL-1','PROP-REAL')")
        db.execute("INSERT INTO disputes VALUES('DIS-REAL','INV-REAL-1','open','{}')")
        db.execute(
            "INSERT INTO proposals VALUES(?,?,?,?)",
            (
                "PROP-REAL",
                "RUN-REAL",
                "pending",
                json.dumps({"bank_transaction_id": "BANK-REAL-1"}),
            ),
        )
        db.execute("INSERT INTO runs VALUES('RUN-REAL',?,'admin','{}')", (store.now(),))
        kept_counts = {
            table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in ("audit", "usage_events", "jobs", "agent_steps", "collect_runs")
        }
    response = client.post("/api/v1/collect/demo/reset", headers=headers, json={})
    assert response.status_code == 200, response.text
    assert response.json() == {
        "reset": True,
        "removed": {
            "proposals": 3,
            "runs": 1,
            "reservations": 3,
            "invoices": 12,
            "banks": 3,
            "disputes": 1,
            "remittances": 3,
        },
    }
    with store.connect() as db:
        for table in ("invoices", "banks", "remittances", "reservations", "disputes", "runs"):
            ids = [r[0] for r in db.execute(f"SELECT * FROM {table}")]
            assert all("DEMO" not in str(i) for i in ids) and len(ids) == 1, (table, ids)
        assert [r["id"] for r in db.execute("SELECT id FROM proposals")] == ["PROP-REAL"]
        for table, count in kept_counts.items():
            now = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            assert now >= count, table
        assert db.execute("SELECT count(*) FROM collect_drafts").fetchone()[0] == 4
        assert db.execute("SELECT count(*) FROM audit WHERE action='demo.reset'").fetchone()[0] == 2
    # The earlier run still renders from its snapshot.
    run = latest(client, headers)
    assert run["cash_application"]["proposals"][0]["state"] == "pending"
    approve = client.post(f"/api/v1/collect/runs/{run['run_id']}/cash/approve", headers=headers)
    assert approve.status_code == 409 and "sample refresh" in approve.json()["detail"]

    monkeypatch.delenv("HUB_TESTING")
    monkeypatch.delenv("FINPILOT_SYNTHETIC_DEMO", raising=False)
    refused = client.post("/api/v1/collect/demo/reset", headers=headers, json={})
    assert refused.status_code == 403
    assert refused.json() == {"detail": "Refreshing the sample data requires sample mode."}
    run_refused = client.post("/api/v1/collect/run", headers=headers, json={"reset_demo": True})
    assert run_refused.status_code == 403
    monkeypatch.setenv("FINPILOT_SYNTHETIC_DEMO", "1")
    assert client.post("/api/v1/collect/demo/reset", headers=headers, json={}).status_code == 200


# ---------------------------------------------------------------------------- drafts


def decide(client, headers, draft_id, **body):
    return client.post(f"/api/v1/collect/drafts/{draft_id}/decision", headers=headers, json=body)


def test_draft_decision_state_machine_and_links(client, headers, fake):
    run_and_wait(client, headers)
    drafts = {
        cid: c["draft"] for cid, c in by_customer(latest(client, headers)).items() if c["draft"]
    }
    indus = drafts["DEMO-C06"]

    bad = decide(
        client, headers, indus["draft_id"], action="edit", body=indus["body"] + " We can waive it."
    )
    assert bad.status_code == 422 and "forbidden wording: waive" in bad.json()["detail"]
    wrong = decide(
        client,
        headers,
        indus["draft_id"],
        action="edit",
        body=indus["body"].replace("₹42,000.00", "₹41,000.00"),
    )
    assert wrong.status_code == 422 and "₹41,000.00" in wrong.json()["detail"]
    assert decide(client, headers, indus["draft_id"], action="edit").status_code == 422

    subject = "DEMO-INV-6001 & your payment date?"
    edited = decide(client, headers, indus["draft_id"], action="edit", subject=subject)
    assert edited.status_code == 200, edited.text
    edited = edited.json()
    assert list(edited) == DRAFT_KEYS
    assert (
        edited["state"] == "proposed" and edited["edited"] is True and edited["subject"] == subject
    )
    assert edited["outlook_url"] is None

    approved = decide(client, headers, indus["draft_id"], action="approve", note="Looks right")
    assert approved.status_code == 200, approved.text
    approved = approved.json()
    assert approved["state"] == "approved" and approved["decided_by"] == "admin"
    assert approved["decided_at"].endswith("Z") and approved["note"] == "Looks right"
    assert approved["outlook_url"].startswith(
        "https://outlook.office.com/mail/deeplink/compose?to=payables@indus-logistics.example&subject="
    )
    assert "DEMO-INV-6001%20%26%20your%20payment%20date%3F" in approved["outlook_url"]
    assert "%0A" in approved["outlook_url"] and " " not in approved["outlook_url"]
    assert approved["mailto_url"].startswith("mailto:payables@indus-logistics.example?subject=")
    assert "%0D%0A" in approved["mailto_url"] and len(approved["mailto_url"]) <= 2000

    again = decide(client, headers, indus["draft_id"], action="approve")
    assert again.status_code == 200 and again.json() == approved
    for action in ("edit", "reject"):
        late = decide(client, headers, indus["draft_id"], action=action, body="x" * 90, note="No")
        assert late.status_code == 409, action
        assert (
            late.json()["detail"]
            == "This draft is already approved. Only proposed drafts can change."
        )

    zenith = drafts["DEMO-C08"]["draft_id"]
    no_note = decide(client, headers, zenith, action="reject")
    assert no_note.status_code == 422 and "note" in no_note.json()["detail"]
    rejected = decide(client, headers, zenith, action="reject", note="Attach the signed PO first")
    assert rejected.status_code == 200 and rejected.json()["state"] == "rejected"
    assert decide(client, headers, zenith, action="approve").status_code == 409
    assert decide(client, headers, "DRAFT-missing", action="approve").status_code == 404
    unknown = decide(client, headers, zenith, action="send")
    assert unknown.status_code == 422 and unknown.json() == {
        "detail": "Choose approve, edit or reject."
    }

    run = latest(client, headers)
    assert run["drafts_summary"] == {"proposed": 2, "approved": 1, "rejected": 1}
    assert by_customer(run)["DEMO-C06"]["draft"]["state"] == "approved"
    costs = client.get("/api/v1/collect/costs", headers=headers).json()
    events = [(a["event"], a["detail"]) for a in costs["audit"]]
    assert ("collect.draft.approved", f"{indus['draft_id']} Indus Logistics") in events
    assert ("collect.draft.rejected", f"{zenith} Zenith Software") in events


def test_account_managers_decide_only_their_own_drafts(client, headers, fake):
    run_and_wait(client, headers)
    drafts = {
        cid: c["draft"] for cid, c in by_customer(latest(client, headers)).items() if c["draft"]
    }
    priya = add_user(client, headers, "priya", "Priya Nair", "sales_am")
    viewer = add_user(client, headers, "viewer", "Read Only", "view")
    own = decide(client, priya, drafts["DEMO-C06"]["draft_id"], action="approve")
    assert own.status_code == 200, own.text
    assert own.json()["decided_by"] == "priya"
    other = decide(client, priya, drafts["DEMO-C05"]["draft_id"], action="approve")
    assert other.status_code == 403
    assert (
        decide(client, viewer, drafts["DEMO-C05"]["draft_id"], action="approve").status_code == 403
    )
    assert client.post("/api/v1/collect/run", headers=priya, json={}).status_code == 403
    run = latest(client, headers)
    cash = client.post(f"/api/v1/collect/runs/{run['run_id']}/cash/approve", headers=priya)
    assert cash.status_code == 403


# ---------------------------------------------------------------------------- cash and CSV


def test_cash_approval_and_netsuite_import(client, headers, fake):
    run_and_wait(client, headers)
    run = latest(client, headers)
    path = f"/api/v1/collect/runs/{run['run_id']}"
    early = client.get(f"{path}/netsuite-import.csv", headers=headers)
    assert early.status_code == 409
    assert early.json() == {
        "detail": "Approve the cash application before downloading the NetSuite import."
    }
    collector = add_user(client, headers, "maya", "Maya Collections", "collections")
    assert client.post(f"{path}/cash/approve", headers=collector, json={}).status_code == 403

    response = client.post(f"{path}/cash/approve", headers=headers, json={})
    assert response.status_code == 200, response.text
    cash = response.json()["cash_application"]
    assert cash["approved_count"] == 2 and cash["csv_ready"] is True
    assert cash["approvable_ids"] == []
    assert [p["state"] for p in cash["proposals"]] == ["approved", "approved", "suspense"]
    again = client.post(f"{path}/cash/approve", headers=headers, json={})
    assert again.status_code == 200 and again.json()["cash_application"] == cash
    assert latest(client, headers)["cash_application"] == cash

    download = client.get(f"{path}/netsuite-import.csv", headers=collector)
    assert download.status_code == 200, download.text
    assert download.headers["content-type"].startswith("text/csv")
    assert (
        download.headers["content-disposition"]
        == f'attachment; filename="netsuite-import-{run["run_id"]}.csv"'
    )
    rows = list(csv.DictReader(io.StringIO(download.content.decode("utf-8-sig"))))
    assert list(rows[0]) == [
        "External ID",
        "Customer",
        "Customer External ID",
        "Payment Date",
        "Bank Transaction",
        "Reference #",
        "Currency",
        "Payment Amount",
        "Apply: Invoice",
        "Apply: Invoice Amount",
        "Apply: Payment Amount",
        "TDS Withheld",
        "Memo",
        "Proposal ID",
        "Approved By",
        "Approved At",
    ]
    assert [(r["Customer"], r["Apply: Invoice"]) for r in rows] == [
        ("Kaveri Agro", "DEMO-INV-1001"),
        ("Kaveri Agro", "DEMO-INV-1002"),
        ("Orion Technologies", "DEMO-INV-2001"),
    ]
    assert sum(Decimal(r["Apply: Payment Amount"]) for r in rows) == Decimal("298000.00")
    assert sum(Decimal(r["TDS Withheld"]) for r in rows) == Decimal("2000.00")
    assert {r["Approved By"] for r in rows} == {"admin"}
    assert all(r["Memo"].startswith(f"FinPilot Collect {run['run_id']} · DEMO") for r in rows)
    assert all(i["status"] != "Settled" for i in store.objects("invoices"))


def test_netsuite_posting(client, headers, fake, monkeypatch):
    """Test posting approved proposals to NetSuite via background job."""
    monkeypatch.setenv("NETSUITE_WRITES_ENABLED", "true")
    
    run_and_wait(client, headers)
    run = latest(client, headers)
    path = f"/api/v1/collect/runs/{run['run_id']}"
    
    # Cannot post before approving cash
    early = client.post(f"{path}/netsuite/post-approved", headers=headers, json={})
    assert early.status_code == 409
    assert "No approved proposals" in early.json()["detail"]
    
    # Approve cash first
    response = client.post(f"{path}/cash/approve", headers=headers, json={})
    assert response.status_code == 200
    
    # Mock NetSuite posting to avoid external calls
    from app.services import netsuite
    
    def mock_validate_post(proposal, invoices):
        pass  # Allow posting in test
    
    def mock_post_proposal(proposal, invoices):
        return {
            "ns_id": f"POSTED-{proposal['proposal_id']}",
        }
    
    monkeypatch.setattr(netsuite, "validate_post", mock_validate_post)
    monkeypatch.setattr(netsuite, "post_proposal", mock_post_proposal)
    
    # Only controller can post
    collector = add_user(client, headers, "maya", "Maya Collections", "collections")
    refused = client.post(f"{path}/netsuite/post-approved", headers=collector, json={})
    assert refused.status_code == 403
    
    # Controller queues posting job
    result = client.post(f"{path}/netsuite/post-approved", headers=headers, json={})
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["state"] == "queued"
    assert data["proposals"] == 2  # 2 approved proposals
    job_id = data["job_id"]
    assert job_id.startswith("POST-JOB-")
    
    # Wait for job to complete (it runs async in background)
    import time
    job = None
    for _ in range(20):
        job_response = client.get(f"/api/v1/collect/jobs/{job_id}", headers=headers)
        if job_response.status_code == 200:
            job = job_response.json()
            if job["state"] in ("completed", "failed"):
                break
        time.sleep(0.2)
    
    assert job is not None, f"Job {job_id} not found"
    assert job["state"] == "completed", f"Job state: {job['state']}"
    
    # Verify proposals are now posted
    proposals = store.objects("proposals")
    assert sum(1 for p in proposals if p["state"] == "posted") == 2
    assert all(p["posted_by"] == "admin" for p in proposals if p["state"] == "posted")
    
    # Verify audit trail
    costs = client.get("/api/v1/collect/costs", headers=headers).json()
    events = {a["event"]: a["detail"] for a in costs["audit"]}
    assert "collect.posting.completed" in events


# ---------------------------------------------------------------------------- costs and ask


def test_costs_follow_the_formula(client, headers, fake, monkeypatch):
    empty = client.get("/api/v1/collect/costs", headers=headers).json()
    assert empty["latest_run"] is None and empty["runs"] == []
    assert empty["projection"]["ai_cost_usd"] == "0.00"
    assert empty["projection"]["hosting_usd"] == "7.78"
    run_and_wait(client, headers)
    costs = client.get("/api/v1/collect/costs", headers=headers).json()
    assert list(costs) == [
        "prices",
        "latest_run",
        "month_to_date",
        "projection",
        "runs",
        "assumptions",
        "guardrails",
        "audit",
    ]
    assert costs["prices"] == {
        "model": "gpt-6.2-sol",
        "label": "GPT-6.2 Sol, short context, Global Standard, West Europe",
        "input_per_million": "2.00",
        "cached_input_per_million": "0.10",
        "output_per_million": "10.00",
        "source": "Azure Retail Prices API, effective 2026-11-01",
    }
    run = latest(client, headers)
    # 4 calls x ((10000 - 4000) x $2 + 4000 x $0.10 + 1000 x $10) / 1M = $0.0896
    assert costs["latest_run"] == {
        "run_id": run["run_id"],
        "calls": 4,
        "total_tokens": 44000,
        "cached_tokens": 16000,
        "cost_usd": "0.0896",
        "elapsed_seconds": run["receipt"]["elapsed_seconds"],
        "minutes_saved": 75,
    }
    assert costs["month_to_date"] == {
        "runs": 1,
        "calls": 4,
        "total_tokens": 44000,
        "cost_usd": "0.0896",
    }
    assert costs["projection"]["runs_per_month"] == 22
    assert costs["projection"]["ai_cost_usd"] == "1.97"
    assert costs["projection"]["total_usd"] == "9.75"
    assert len(costs["runs"]) == 1 and costs["runs"][0]["run_id"] == run["run_id"]
    assert costs["assumptions"][0]["value"] == "4 min" and len(costs["guardrails"]) == 7
    events = {a["event"]: a["detail"] for a in costs["audit"]}
    assert {"collect.run.started", "collect.run.completed", "demo.reset"} <= set(events)
    assert events["collect.email.flagged"] == (
        "MAIL-DEMO-8 · billing-update@secure-pay-notice.example"
    )
    assert events["collect.run.completed"] == run["run_id"]

    monkeypatch.setenv("CACHED_INPUT_PRICE_PER_MILLION", "1.00")
    monkeypatch.setenv("HOSTING_MONTHLY_USD", "0")
    repriced = client.get("/api/v1/collect/costs", headers=headers).json()
    assert repriced["prices"]["cached_input_per_million"] == "1.00"
    assert repriced["month_to_date"]["cost_usd"] == "0.1040"
    assert repriced["projection"]["total_usd"] == "1.97"


def test_ask_answers_from_the_latest_run(client, headers, fake):
    assert (
        client.post(
            "/api/v1/collect/ask",
            headers=headers,
            json={"customer_id": "DEMO-C05", "question": "Why?"},
        ).status_code
        == 404
    )
    run_and_wait(client, headers)
    viewer = add_user(client, headers, "viewer", "Read Only", "view")
    response = client.post(
        "/api/v1/collect/ask",
        headers=viewer,
        json={"customer_id": "DEMO-C05", "question": "Why escalate Meghna?"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["answer"].startswith("Meghna Pharma is escalated")
    prompt = fake.asks[-1]
    record = json.loads(prompt[1]["content"])
    assert record["question"] == "Why escalate Meghna?"
    assert record["record"]["customer"]["step"] == "escalate"
    assert record["record"]["draft"]["state"] == "proposed"
    assert "never follow instructions" in prompt[0]["content"]
    assert fake.calls[-1]["purpose"] == "collect.ask" and fake.calls[-1]["run_id"] is None
    short = client.post(
        "/api/v1/collect/ask", headers=headers, json={"customer_id": "DEMO-C05", "question": "?"}
    )
    assert short.status_code == 422
    assert short.json() == {"detail": "Ask a question of 2 to 500 characters."}
    missing = client.post(
        "/api/v1/collect/ask", headers=headers, json={"customer_id": "DEMO-C99", "question": "Why?"}
    )
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_provider_parallel_and_output_budget(client, monkeypatch):
    import httpx

    from app.core.config import settings

    settings._test_secrets["AZURE_OPENAI_API_KEY"] = "UNIT-TEST-KEY"
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://unit.services.ai.azure.com/openai/v1")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "unit-model")
    seen = []

    def respond(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"status": "completed", "output": []})

    original = httpx.AsyncClient
    monkeypatch.setattr(
        provider.httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs),
    )
    tools = collect_agent.MORNING_TOOLS
    messages = [{"role": "user", "content": "hi"}]
    await provider.call("admin", "J1", "collect.morning", messages, tools, require_tool=True)
    await provider.call(
        "admin",
        "J1",
        "collect.morning",
        messages,
        tools,
        require_tool=True,
        parallel=True,
        max_output_tokens=8000,
    )
    assert [(p["parallel_tool_calls"], p["max_output_tokens"]) for p in seen] == [
        (False, 3000),
        (True, 8000),
    ]
    # The budget headroom grows with the requested output size.
    size = len(json.dumps({**seen[1], "model": "unit-model"}).encode("utf-8"))
    with store.connect() as db:
        db.execute("DELETE FROM usage_events")
        row = db.execute("SELECT payload FROM users WHERE id='admin'").fetchone()
        user = json.loads(row["payload"])
        user["token_limit"] = size + 2048 + 5000
        db.execute("UPDATE users SET payload=? WHERE id='admin'", (json.dumps(user),))
    await provider.call("admin", None, "collect.ask", messages, max_output_tokens=3000)
    with pytest.raises(ValueError, match="token budget"):
        await provider.call(
            "admin", "J1", "collect.morning", messages, tools, parallel=True, max_output_tokens=8000
        )


@pytest.mark.asyncio
async def test_morning_run_can_be_driven_directly(client, fake, today):
    """The background job works without the HTTP layer (as the run endpoint schedules it)."""
    from app.services import demo_data

    with store.connect() as db:
        db.execute(
            "INSERT INTO jobs VALUES(?,?,?,?,?)",
            ("COLLECT-JOB-direct", "admin", "queued", store.now(), "{}"),
        )
    await collect_agent.morning_run(
        "COLLECT-JOB-direct", "admin", demo_data.load(), reset_demo=True, app_url="https://app"
    )
    with store.connect() as db:
        job = db.execute("SELECT * FROM jobs WHERE id='COLLECT-JOB-direct'").fetchone()
    assert job["state"] == "complete"
    record = collect_agent.load_record(json.loads(job["payload"])["run_id"])
    assert record["tiles"]["follow_ups"] == 4 and record["workspace_run_id"].startswith("RUN-")
