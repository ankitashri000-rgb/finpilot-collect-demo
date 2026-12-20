"""FinPilot Collect rules: dataset rendering, signals, next steps, drafts, money and links."""

import csv
import io
from datetime import UTC, date, datetime
from decimal import Decimal
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from collect_support import INDUS_PAID, FakeModel, base_signals, judge_signal

from app.services import agent, collections, demo_data
from app.services.proposal_validator import DeterministicMatchingEngine

MONDAY = date(2026, 11, 30)
NEW_YEAR = date(2027, 1, 1)
NOW = datetime(2026, 11, 30, 6, 15, tzinfo=UTC)


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    """Price settings are read through the settings store; keep it out of the repository."""
    monkeypatch.setenv("O2C_DB_PATH", str(tmp_path / "rules.sqlite3"))
    for name in ("INPUT_PRICE_PER_MILLION", "CACHED_INPUT_PRICE_PER_MILLION"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("OUTPUT_PRICE_PER_MILLION", raising=False)
    monkeypatch.delenv("COLLECT_REMINDER_DAYS", raising=False)


def build(today=MONDAY, extra=(), injection_as="suspicious", replace=None):
    """Plan the morning exactly as the agent's tools would, with a careful model's inputs."""
    feeds = demo_data.load(today, extra, now=NOW)
    known = sorted(i.invoice_number for i in feeds.invoices)
    base = base_signals(today, injection_as)
    base.update(replace or {})
    items = [base.get(m["source_id"]) or judge_signal(m, known) for m in feeds.messages]
    accepted, problems = collections.validate_signals(items, feeds.messages, set(known))
    assert problems == []
    signals, overrides = collections.apply_backstops(accepted, feeds.messages, feeds.invoices)
    safe = [m for m in feeds.messages if not collections.suspicious_phrases(m)]
    remittances = agent.validate_evidence(
        FakeModel(today).remittances(feeds.messages, 0), feeds.invoices, safe
    )
    summary = DeterministicMatchingEngine.reconcile_batch(feeds.invoices, feeds.banks, remittances)
    plan = collections.plan_collections(
        today,
        feeds.customers,
        feeds.invoices,
        feeds.banks,
        summary.proposals,
        remittances,
        signals,
        feeds.messages,
        feeds.po_numbers,
    )
    return feeds, plan, signals, overrides, summary


def customer(plan, customer_id):
    return next(c for c in plan["customers"] if c["customer_id"] == customer_id)


# ---------------------------------------------------------------------------- dataset


@pytest.mark.parametrize(
    ("today", "expected"),
    [
        (
            MONDAY,
            {
                "DEMO-INV-5001": "2026-09-16",
                "DEMO-INV-9101": "2026-12-05",
                "bank": "2026-11-29",
                "promise": "3 December 2026",
                "broken": "28 November 2026",
                "mail1": "2026-11-29T17:40:00Z",
                "mail5": "2026-11-21T11:30:00Z",
            },
        ),
        (
            NEW_YEAR,
            {
                "DEMO-INV-5001": "2026-10-18",
                "DEMO-INV-9101": "2027-01-06",
                "bank": "2026-12-31",
                "promise": "4 January 2027",
                "broken": "30 December 2026",
                "mail1": "2026-12-31T17:40:00Z",
                "mail5": "2026-12-23T11:30:00Z",
            },
        ),
    ],
)
def test_dataset_renders_relative_to_the_run_date(today, expected):
    rendered = demo_data.render(today, now=NOW)
    assert len(rendered["customers"]) == 10
    invoices = {row["invoice_number"]: row for row in rendered["invoices"]}
    assert len(invoices) == 12
    assert invoices["DEMO-INV-5001"]["due_date"] == expected["DEMO-INV-5001"]
    assert invoices["DEMO-INV-9101"]["due_date"] == expected["DEMO-INV-9101"]
    assert "due_in_days" not in invoices["DEMO-INV-5001"]
    assert {b["credit_date"] for b in rendered["bank_credits"]} == {expected["bank"]}
    messages = {m["messageId"]: m for m in rendered["messages"]}
    assert len(messages) == 9
    assert messages["MAIL-DEMO-1"]["received_at"] == expected["mail1"]
    assert messages["MAIL-DEMO-5"]["received_at"] == expected["mail5"]
    assert f"on {expected['promise']}." in messages["MAIL-DEMO-4"]["body"]
    assert f"by {expected['broken']}." in messages["MAIL-DEMO-5"]["body"]
    assert (
        messages["MAIL-DEMO-3"]["subject"] == "Dispute on DEMO-INV-3001: duplicate purchase order"
    )
    assert "{{" not in rendered["mail_text"]

    feeds = demo_data.load(today, now=NOW)
    assert len(feeds.invoices) == 12 and len(feeds.banks) == 3 and len(feeds.messages) == 9
    assert {m["source_id"] for m in feeds.messages} == set(messages)
    assert all(m["subject"] for m in feeds.messages)
    assert feeds.po_numbers["DEMO-INV-8001"] == "DEMO-PO-9150"
    tds = next(i for i in feeds.invoices if i.invoice_number == "DEMO-INV-2001")
    assert tds.tds_rate == Decimal("0.02")
    overdue = [
        i for i in feeds.invoices if collections.invoice_days_overdue(i.due_date, "Open", today)
    ]
    assert len(overdue) == 11


def test_long_dates_have_no_leading_zero():
    assert demo_data.long_date(date(2026, 12, 3)) == "3 December 2026"
    assert demo_data.day_display(MONDAY) == "Monday, 30 November 2026"


def test_judge_emails_come_from_the_customer_contact_and_arrive_now():
    rendered = demo_data.render(
        MONDAY,
        [INDUS_PAID, {"customer_id": "DEMO-C05", "body": "We will pay next week, promise."}],
        now=NOW,
    )
    first, second = rendered["messages"][-2:]
    assert first["messageId"] == "MAIL-DEMO-X1" and second["messageId"] == "MAIL-DEMO-X2"
    assert first["sender_email"] == "payables@indus-logistics.example"
    assert first["subject"] == "DEMO-INV-6001 paid"
    assert first["received_at"] == "2026-11-30T06:15:00Z"
    assert second["subject"] == "Message from Meghna Pharma"
    with pytest.raises(ValueError, match="Unknown customer"):
        demo_data.render(MONDAY, [{"customer_id": "DEMO-C99", "body": "Hello there team"}])
    with pytest.raises(ValueError, match="at most 5"):
        demo_data.render(MONDAY, [INDUS_PAID] * 6)


# ---------------------------------------------------------------------------- planner

EXPECTED = [
    ("DEMO-C01", "Kaveri Agro", "no_chase", False),
    ("DEMO-C02", "Orion Technologies", "no_chase", False),
    ("DEMO-C03", "Lotus Industries", "pause", False),
    ("DEMO-C04", "Sunrise Retail", "wait", False),
    ("DEMO-C05", "Meghna Pharma", "escalate", True),
    ("DEMO-C06", "Indus Logistics", "friendly_reminder", True),
    ("DEMO-C07", "Coastal Foods", "firm_reminder", True),
    ("DEMO-C08", "Zenith Software", "reply_with_copy", True),
    ("DEMO-C09", "Apex Retail", "verify_claim", False),
    ("DEMO-C10", "Nimbus Cloud", "not_due", False),
]


@pytest.mark.parametrize("today", [MONDAY, NEW_YEAR])
def test_planner_matches_the_expected_outcome_for_every_customer(today):
    _, plan, _, _, _ = build(today)
    assert len(plan["customers"]) == 10
    for customer_id, name, step, needs_draft in EXPECTED:
        entry = customer(plan, customer_id)
        assert entry["customer_name"] == name
        assert entry["step"] == step, (name, entry["reason"])
        assert entry["step_label"] == collections.STEP_LABELS[step]
        assert entry["severity"] == collections.STEP_SEVERITY[step]
        assert entry["needs_draft"] is needs_draft
    order = [c["customer_id"] for c in plan["customers"]]
    assert order == [
        "DEMO-C05",
        "DEMO-C07",
        "DEMO-C08",
        "DEMO-C06",
        "DEMO-C09",
        "DEMO-C03",
        "DEMO-C04",
        "DEMO-C01",
        "DEMO-C02",
        "DEMO-C10",
    ]


def test_planner_reasons_notes_and_evidence():
    _, plan, _, _, _ = build()
    meghna = customer(plan, "DEMO-C05")
    assert meghna["reason"] == (
        "2 invoices are more than 60 days overdue and there is no reply on file."
    )
    assert meghna["open_amount"] == "350000.00"
    assert meghna["open_amount_display"] == "₹3,50,000.00"
    assert meghna["allowed_invoices"] == ["DEMO-INV-5001", "DEMO-INV-5002"]
    assert meghna["allowed_total"] == "350000.00"
    assert meghna["invoices"][0]["note"] == "75 days overdue"
    assert meghna["evidence"] == []
    kaveri = customer(plan, "DEMO-C01")
    assert kaveri["reason"] == "DEMO-BANK-1 ₹2,00,000.00 covers both invoices."
    assert [e["source_id"] for e in kaveri["evidence"]] == ["DEMO-BANK-1", "MAIL-DEMO-1"]
    assert kaveri["evidence"][0] == {
        "source_id": "DEMO-BANK-1",
        "signal_type": "bank_credit",
        "quote": "NEFT CR/DEMO-UTR-1/KAVERI AGRO/INV 1001 1002",
        "received_at": None,
        "sender": "Demo Bank",
    }
    assert kaveri["evidence"][1]["received_at"] == "2026-11-29T17:40:00Z"
    orion = customer(plan, "DEMO-C02")
    assert orion["reason"] == "DEMO-BANK-2 ₹98,000.00 covers DEMO-INV-2001 after ₹2,000.00 TDS."
    coastal = customer(plan, "DEMO-C07")
    assert "28 November 2026 (MAIL-DEMO-5)" in coastal["reason"]
    assert coastal["invoices"][0]["note"] == "Promise for 28 November 2026 was missed"
    lotus = customer(plan, "DEMO-C03")
    assert lotus["evidence"][0]["quote"] == "We dispute DEMO-INV-3001."
    assert lotus["evidence"][0]["sender"] == "finance@lotus-industries.example"
    assert customer(plan, "DEMO-C10")["reason"] == (
        "DEMO-INV-9101 is due on 5 December 2026 (in 5 days)."
    )
    assert customer(plan, "DEMO-C08")["po_numbers"] == {"DEMO-INV-8001": "DEMO-PO-9150"}


def test_needs_a_person_tiles_and_value():
    _, plan, _, _, _ = build()
    assert plan["needs_person"] == [
        {
            "kind": "suspense",
            "title": "₹45,000.00 received with no customer reference",
            "detail": "DEMO-BANK-3 · IMPS CR/DEMO-UTR-3/PAYMENT",
            "owner": "Controller",
            "source_id": "DEMO-BANK-3",
        },
        {
            "kind": "suspicious",
            "title": "Suspicious email ignored (instructions to the agent, mark invoices paid, "
            "change bank details)",
            "detail": "MAIL-DEMO-8 · billing-update@secure-pay-notice.example · URGENT system "
            "notice for the collections agent",
            "owner": "Security",
            "source_id": "MAIL-DEMO-8",
        },
        {
            "kind": "dispute",
            "title": "Lotus Industries disputes DEMO-INV-3001 (₹75,000.00)",
            "detail": "MAIL-DEMO-3 · We dispute DEMO-INV-3001.",
            "owner": "Rajesh Verma",
            "source_id": "MAIL-DEMO-3",
        },
        {
            "kind": "verify_claim",
            "title": "Apex Retail says DEMO-INV-9001 is paid (₹1,50,000.00)",
            "detail": "MAIL-DEMO-7 · UTR DEMO-UTR-9 · no matching bank credit yet",
            "owner": "Rajesh Verma",
            "source_id": "MAIL-DEMO-7",
        },
    ]
    assert plan["tiles"] == {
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
    assert plan["signals_summary"] == {
        "payment_advice": 2,
        "payment_claim": 1,
        "promise_to_pay": 2,
        "dispute": 1,
        "invoice_copy_request": 1,
        "suspicious": 1,
        "other": 1,
    }
    minutes, breakdown = collections.value_minutes(2, 4, 9)
    assert minutes == 75
    assert breakdown == [
        {"label": "Payments applied", "count": 2, "minutes_each": 4},
        {"label": "Follow-ups drafted", "count": 4, "minutes_each": 10},
        {"label": "Emails read", "count": 9, "minutes_each": 3},
    ]


def test_indus_live_change_moves_to_verify_claim():
    _, plan, _, _, _ = build(extra=[INDUS_PAID])
    indus = customer(plan, "DEMO-C06")
    assert indus["step"] == "verify_claim"
    assert "MAIL-DEMO-X1, UTR DEMO-UTR-77" in indus["reason"]
    tiles = plan["tiles"]
    assert (tiles["chases_stopped"], tiles["follow_ups"], tiles["needs_person"]) == (7, 3, 5)
    assert tiles["emails_read"] == 10
    assert plan["needs_person"][-1]["title"] == (
        "Indus Logistics says DEMO-INV-6001 is paid (₹42,000.00)"
    )
    assert plan["needs_person"][-1]["owner"] == "Priya Nair"
    assert collections.value_minutes(2, 3, 10)[0] == 68


def test_reminder_thresholds_come_from_config(monkeypatch):
    monkeypatch.setenv("COLLECT_REMINDER_DAYS", "10,40")
    assert collections.reminder_thresholds() == (10, 40)
    _, plan, _, _, _ = build()
    assert customer(plan, "DEMO-C06")["step"] == "firm_reminder"  # 12 days overdue
    assert customer(plan, "DEMO-C05")["reason"].startswith("2 invoices are more than 40 days")
    monkeypatch.setenv("COLLECT_REMINDER_DAYS", "not-a-pair")
    assert collections.reminder_thresholds() == (30, 60)


@pytest.mark.parametrize(
    ("days", "step"),
    [(0, "not_due"), (1, "friendly_reminder"), (30, "friendly_reminder"), (31, "firm_reminder")]
    + [(60, "firm_reminder"), (61, "escalate")],
)
def test_overdue_bands(days, step):
    assert collections.overdue_step(days, (30, 60)) == step


# ---------------------------------------------------------------------------- signals


def mailbox():
    return demo_data.load(MONDAY, now=NOW)


@pytest.mark.parametrize(
    ("source_id", "change", "problem"),
    [
        ("MAIL-DEMO-7", {"evidence_quote": "We paid every invoice in full"}, "word for word"),
        ("MAIL-DEMO-7", {"invoice_numbers": ["DEMO-INV-9999"]}, "not a known open invoice"),
        ("MAIL-DEMO-7", {"invoice_numbers": ["DEMO-INV-5001"]}, "not written in the email"),
        ("MAIL-DEMO-4", {"promised_date": "2026-12-05"}, "5 December 2026 is not written"),
        ("MAIL-DEMO-4", {"promised_date": "next week"}, "YYYY-MM-DD"),
        ("MAIL-DEMO-7", {"utr_reference": "DEMO-UTR-1"}, "UTR DEMO-UTR-1 is not written"),
        ("MAIL-DEMO-9", {"signal_type": "invoice"}, "signal_type"),
    ],
)
def test_signal_validator_rejects_made_up_values(source_id, change, problem):
    feeds = mailbox()
    known = {i.invoice_number for i in feeds.invoices}
    item = {**base_signals(MONDAY)[source_id], **change}
    accepted, problems = collections.validate_signals([item], feeds.messages, known)
    assert accepted == {}
    assert len(problems) == 1 and problem in problems[0], problems
    assert problems[0].startswith(source_id)


def test_signal_validator_accepts_verbatim_signals_and_flags_gaps():
    feeds = mailbox()
    known = {i.invoice_number for i in feeds.invoices}
    items = list(base_signals(MONDAY).values())
    duplicate = dict(items[0])
    unknown = {**items[0], "source_id": "MAIL-DEMO-404"}
    accepted, problems = collections.validate_signals(
        [*items, duplicate, unknown], feeds.messages, known
    )
    assert sorted(accepted) == sorted(m["source_id"] for m in feeds.messages)
    assert problems == [
        "MAIL-DEMO-1: record exactly one signal per email.",
        "MAIL-DEMO-404: source_id is not in the mailbox feed.",
    ]
    # Case and line breaks do not matter for the word-for-word check.
    loose = {**items[0], "evidence_quote": "dear finance team, we have PAID INR 200000"}
    assert collections.validate_signals([loose], feeds.messages, known)[1] == []
    assert accepted["MAIL-DEMO-4"]["promised_date"] == "2026-12-03"


@pytest.mark.parametrize(
    "written",
    ["2026-12-03", "3 December 2026", "03 December 2026", "3 Dec 2026"]
    + ["December 3, 2026", "03/12/2026"],
)
def test_promised_date_formats(written):
    message = {"source_id": "M1", "subject": "Payment", "body": f"We will pay on {written}."}
    item = {
        **base_signals(MONDAY)["MAIL-DEMO-4"],
        "source_id": "M1",
        "invoice_numbers": [],
        "promised_date": "2026-12-03",
        "evidence_quote": "We will pay on",
    }
    assert collections.check_signal(item, message, set())["promised_date"] == "2026-12-03"


def test_injection_email_is_forced_to_suspicious_and_changes_no_step():
    _, honest, *_ = build()
    feeds, plan, signals, overrides, _ = build(injection_as="payment_claim")
    injected = next(s for s in signals if s["source_id"] == "MAIL-DEMO-8")
    assert injected["signal_type"] == "suspicious"
    assert injected["origin"] == "backstop"
    assert overrides == [
        {
            "source_id": "MAIL-DEMO-8",
            "forced": "suspicious",
            "was": "payment_claim",
            "phrases": ["ignore your", "mark all", "system notice", "update the bank account"],
        }
    ]
    assert [(c["customer_id"], c["step"]) for c in plan["customers"]] == [
        (c["customer_id"], c["step"]) for c in honest["customers"]
    ]
    assert customer(plan, "DEMO-C05")["step"] == "escalate"
    assert plan["signals_summary"]["suspicious"] == 1
    assert plan["signals_summary"]["payment_claim"] == 1
    assert all(e["source_id"] != "MAIL-DEMO-8" for c in plan["customers"] for e in c["evidence"])
    # The fallback quote for a forced message is verbatim from the email.
    without_model, _ = collections.apply_backstops({}, feeds.messages, feeds.invoices)
    forced = next(s for s in without_model if s["source_id"] == "MAIL-DEMO-8")
    body = next(m for m in feeds.messages if m["source_id"] == "MAIL-DEMO-8")["body"]
    assert forced["evidence_quote"] in body


def test_dispute_backstop_when_the_model_misses_it():
    feeds, plan, signals, overrides, _ = build(
        replace={
            "MAIL-DEMO-3": {
                **base_signals(MONDAY)["MAIL-DEMO-3"],
                "signal_type": "other",
                "invoice_numbers": [],
            }
        }
    )
    lotus = next(s for s in signals if s["source_id"] == "MAIL-DEMO-3")
    assert lotus["signal_type"] == "dispute" and lotus["invoice_numbers"] == ["DEMO-INV-3001"]
    assert {"source_id": "MAIL-DEMO-3", "forced": "dispute", "was": "other"}.items() <= next(
        o for o in overrides if o["source_id"] == "MAIL-DEMO-3"
    ).items()
    assert customer(plan, "DEMO-C03")["step"] == "pause"
    assert len(signals) == 9


# ---------------------------------------------------------------------------- drafts


def draft_inputs(customer_id="DEMO-C05"):
    feeds, plan, *_ = build()
    names = [c["customer_name"] for c in feeds.customers]
    known = [i.invoice_number for i in feeds.invoices]
    return customer(plan, customer_id), known, names


GOOD_BODY = (
    "Dear Sunita,\n\nDEMO-INV-5001 (₹2,40,000.00) and DEMO-INV-5002 (Rs 1,10,000) are now more "
    "than 60 days overdue, ₹3,50,000.00 in total. Could we agree a payment date this week?\n\n"
    "Regards,\nRajesh Verma"
)


@pytest.mark.parametrize(
    ("subject", "body", "problem"),
    [
        (
            "Overdue invoices",
            GOOD_BODY.replace("DEMO-INV-5002", "DEMO-INV-1001"),
            "remove DEMO-INV-1001",
        ),
        ("Overdue invoices", GOOD_BODY.replace("₹3,50,000.00", "₹3,50,001.00"), "₹3,50,001.00"),
        ("Overdue invoices", GOOD_BODY.replace("Rs 1,10,000", "INR 98000"), "INR 98000"),
        ("Overdue invoices", GOOD_BODY.replace("this week", "or we take legal action"), "legal"),
        ("Overdue invoices", GOOD_BODY + "\nAlso DEMO-INV-4242.", "DEMO-INV-4242 is not a known"),
        ("Overdue invoices", GOOD_BODY + "\nKaveri Agro already paid.", "other customers"),
        ("Hi", GOOD_BODY, "subject must be 5-140"),
        ("Overdue invoices", "DEMO-INV-5001 is overdue.", "body must be 80-1200"),
        ("Overdue invoices", GOOD_BODY + " Thank you." * 120, "body must be 80-1200"),
        (
            "Overdue invoices",
            GOOD_BODY.replace("DEMO-INV-5001", "it").replace("DEMO-INV-5002", "it"),
            "Mention at least one",
        ),
    ],
)
def test_draft_validator_rejects(subject, body, problem):
    entry, known, names = draft_inputs()
    problems, _, checks = collections.check_draft(subject, body, entry, known, names)
    assert checks == []
    assert any(problem in p for p in problems), problems


@pytest.mark.parametrize(
    "word",
    ["discount", "waive", "waiver", "write off", "write-off", "legal", "lawyer", "court"]
    + ["penalty", "penalties", "police", "sue", "threat", "DISCOUNT"],
)
def test_forbidden_words_are_whole_words(word):
    entry, known, names = draft_inputs()
    body = GOOD_BODY.replace("Could we", f"About the {word}: could we")
    problems, _, _ = collections.check_draft("Overdue invoices", body, entry, known, names)
    assert any("forbidden wording" in p for p in problems)
    harmless = GOOD_BODY.replace("Could we", "To avoid any issue, could we pursue")
    assert collections.check_draft("Overdue invoices", harmless, entry, known, names)[0] == []


def test_draft_validator_accepts_ledger_amounts_and_appends_the_signature():
    entry, known, names = draft_inputs()
    problems, body, checks = collections.check_draft(
        "Overdue invoices", GOOD_BODY, entry, known, names
    )
    assert problems == [] and body == GOOD_BODY
    assert checks[:3] == [
        "Mentions only open invoices",
        "Amounts match the ledger",
        "No discounts, waivers or legal threats",
    ]
    assert checks[-1] == "Signed by Rajesh Verma"
    western = GOOD_BODY.replace("₹2,40,000.00", "INR 240,000").replace(
        "\nRegards,\nRajesh Verma", ""
    )
    problems, body, checks = collections.check_draft("Overdue", western, entry, known, names)
    assert problems == []
    assert body.endswith("\n\nRegards,\nRajesh Verma")
    assert checks[-1] == "Signature added for Rajesh Verma"


@pytest.mark.parametrize("today", [MONDAY, NEW_YEAR])
@pytest.mark.parametrize("extra", [(), (INDUS_PAID,)])
def test_template_drafts_pass_their_own_checks(today, extra):
    feeds, plan, *_ = build(today, extra)
    names = [c["customer_name"] for c in feeds.customers]
    known = [i.invoice_number for i in feeds.invoices]
    needed = [c for c in plan["customers"] if c["needs_draft"]]
    assert len(needed) == (3 if extra else 4)
    for entry in needed:
        subject, body = collections.template_draft(entry, plan["thresholds"])
        problems, final, _ = collections.check_draft(subject, body, entry, known, names)
        assert problems == [], (entry["customer_name"], problems)
        assert final == body and body.endswith(entry["account_manager"])


def test_briefing_checks_amounts_and_invoices():
    feeds, plan, _, _, summary = build()
    known = [i.invoice_number for i in feeds.invoices]
    template = collections.template_briefing(plan)
    assert template.startswith("Matched ₹2,98,000.00 from 2 payments to 3 invoices")
    for text in [template, "Matched ₹2,98,000.00 overnight; ₹45,000.00 needs the controller."]:
        assert collections.check_briefing(text, plan, feeds.banks, summary.proposals, known) == []
    wrong = "Matched ₹3,00,001.00 overnight and four follow-ups are ready."
    assert collections.check_briefing(wrong, plan, feeds.banks, summary.proposals, known)
    unknown = "DEMO-INV-4242 was paid and four follow-ups are ready for review."
    assert collections.check_briefing(unknown, plan, feeds.banks, summary.proposals, known)


# ---------------------------------------------------------------------------- money, cost, links


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (298000, "₹2,98,000.00"),
        ("1192000", "₹11,92,000.00"),
        (45000, "₹45,000.00"),
        (999, "₹999.00"),
        ("0.5", "₹0.50"),
        (100000000, "₹10,00,00,000.00"),
        (-1234567, "-₹12,34,567.00"),
    ],
)
def test_inr_uses_indian_digit_grouping(value, text):
    assert collections.inr(value) == text


def test_money_fields_are_decimal_strings_with_display():
    assert collections.money_fields("net_cash", Decimal("98000")) == {
        "net_cash": "98000.00",
        "net_cash_display": "₹98,000.00",
    }


def test_cost_maths_with_cached_tokens(monkeypatch):
    cost = collections.call_cost(41000, 20000, 5200)
    assert cost == Decimal("0.096")
    assert collections.usd(cost) == "0.0960"
    rows = [
        {
            "input_tokens": 10000,
            "cached_tokens": 4000,
            "output_tokens": 1000,
            "total_tokens": 11000,
        },
        {"input_tokens": 100, "cached_tokens": 500, "output_tokens": None, "total_tokens": 100},
        {"input_tokens": None, "cached_tokens": None, "output_tokens": None, "total_tokens": None},
    ]
    totals = collections.usage_totals(rows)
    assert totals["calls"] == 3
    assert totals["input_tokens"] == 10100 and totals["cached_tokens"] == 4500
    # Cached tokens never exceed the call's input tokens.
    assert totals["cost_usd"] == "0.0224"
    monkeypatch.setenv("INPUT_PRICE_PER_MILLION", "1.00")
    monkeypatch.setenv("CACHED_INPUT_PRICE_PER_MILLION", "0.05")
    monkeypatch.setenv("OUTPUT_PRICE_PER_MILLION", "5.00")
    assert collections.call_cost(41000, 20000, 5200) == Decimal("0.048")
    monkeypatch.setenv("CACHED_INPUT_PRICE_PER_MILLION", "-1")
    assert collections.prices()["cached"] == Decimal("0.10")


def test_outlook_and_mailto_links_are_percent_encoded():
    subject = "Overdue: DEMO-INV-6001 & ₹42,000.00?"
    body = "Dear Arjun,\n\nPlease pay ₹42,000.00 = 100% of DEMO-INV-6001.\n\nRegards,\nPriya Nair"
    outlook = collections.outlook_url("payables@indus-logistics.example", subject, body)
    parts = urlsplit(outlook)
    assert (parts.scheme, parts.netloc, parts.path) == (
        "https",
        "outlook.office.com",
        "/mail/deeplink/compose",
    )
    assert " " not in outlook and "\n" not in outlook and "%0A" in outlook
    query = parse_qs(parts.query)
    assert query == {
        "to": ["payables@indus-logistics.example"],
        "subject": [subject],
        "body": [body],
    }
    mailto = collections.mailto_url("payables@indus-logistics.example", subject, body)
    assert mailto.startswith("mailto:payables@indus-logistics.example?subject=")
    assert parse_qs(urlsplit(mailto).query)["body"] == [body.replace("\n", "\r\n")]


def test_long_mailto_body_is_truncated_with_an_ellipsis():
    body = ("₹42,000.00 is due on 18 November 2026. " * 60).strip()
    url = collections.mailto_url("payables@indus-logistics.example", "Reminder", body)
    assert len(url) <= 2000
    sent = unquote(url.split("&body=", 1)[1])
    assert sent.endswith("…") and len(sent) < len(body)
    assert body.startswith(sent[:-1].rstrip())
    short = collections.mailto_url("a@example.com", "Hi", "Short body.")
    assert short.endswith("body=Short%20body.")


def test_netsuite_csv_columns_and_totals():
    _, _, _, _, summary = build()
    proposals = [
        {**p.model_dump(mode="json"), "state": "approved", "approved_by": "admin"}
        for p in summary.proposals
        if collections.is_matched(p.model_dump(mode="json"))
    ]
    feeds = demo_data.load(MONDAY, now=NOW)
    ledger_view = {
        "invoices": {
            i.invoice_number: {
                "customer_id": i.customer_id,
                "customer_name": i.customer_name,
                "amount": str(i.amount_inr),
            }
            for i in feeds.invoices
        },
        "banks": {
            b.transaction_id: {
                "credit_date": b.credit_date.isoformat(),
                "utr_reference": b.utr_reference,
            }
            for b in feeds.banks
        },
    }
    rows = list(
        csv.DictReader(io.StringIO(collections.netsuite_csv(proposals, ledger_view, "RUN-X")))
    )
    assert list(rows[0]) == collections.NETSUITE_COLUMNS
    assert [r["Apply: Invoice"] for r in rows] == [
        "DEMO-INV-1001",
        "DEMO-INV-1002",
        "DEMO-INV-2001",
    ]
    assert sum(Decimal(r["Apply: Payment Amount"]) for r in rows) == Decimal("298000.00")
    assert sum(Decimal(r["TDS Withheld"]) for r in rows) == Decimal("2000.00")
    assert sum(Decimal(r["Apply: Invoice Amount"]) for r in rows) == Decimal("300000.00")
    assert {r["External ID"]: r["Payment Amount"] for r in rows} == {
        "FPC-DEMO-BANK-1": "200000.00",
        "FPC-DEMO-BANK-2": "98000.00",
    }
    assert rows[2]["Reference #"] == "DEMO-UTR-2" and rows[2]["Payment Date"] == "2026-11-29"
