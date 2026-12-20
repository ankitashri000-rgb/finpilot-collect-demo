"""FinPilot Collect rules: email signals, next steps, draft checks, money, value and links.

Everything here is deterministic Python. The model writes language; these functions decide
every step and compute every amount.
"""

import csv
import io
import re
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Literal
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.config import settings
from app.models.ledger import invoice_days_overdue

CENT = Decimal("0.01")

# ---------------------------------------------------------------------------- money and text


def money(value):
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def money_str(value):
    return f"{money(value):.2f}"


def group_indian(digits):
    """Indian digit grouping: 1192000 -> 11,92,000."""
    if len(digits) <= 3:
        return digits
    head, groups = digits[:-3], [digits[-3:]]
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return ",".join(groups)


def inr(value):
    amount = money(value)
    whole, fraction = f"{abs(amount):.2f}".split(".")
    return f"{'-' if amount < 0 else ''}₹{group_indian(whole)}.{fraction}"


def money_fields(name, value):
    return {name: money_str(value), f"{name}_display": inr(value)}


def long_date(d):
    return f"{d.day} {d:%B %Y}"


def day_display(d):
    return f"{d:%A}, {long_date(d)}"


def plural(count, singular, plural_form=None):
    return f"{count} {singular if count == 1 else (plural_form or singular + 's')}"


def join_words(items):
    items = list(items)
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def clip(text, limit):
    text = str(text or "")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


# ---------------------------------------------------------------------------- steps

STEP_ORDER = [
    "escalate",
    "firm_reminder",
    "friendly_reminder",
    "reply_with_copy",
    "verify_claim",
    "pause",
    "wait",
    "no_chase",
    "not_due",
]
STEP_LABELS = {
    "escalate": "Escalate",
    "firm_reminder": "Firm reminder",
    "friendly_reminder": "Friendly reminder",
    "reply_with_copy": "Send invoice copy",
    "verify_claim": "Verify payment claim",
    "pause": "Paused: dispute",
    "wait": "Waiting for promised payment",
    "no_chase": "No chase: paid",
    "not_due": "Not due yet",
}
STEP_SEVERITY = {
    "escalate": "high",
    "firm_reminder": "high",
    "friendly_reminder": "medium",
    "reply_with_copy": "medium",
    "verify_claim": "attention",
    "pause": "attention",
    "wait": "info",
    "no_chase": "good",
    "not_due": "neutral",
}
SEVERITY_ORDER = ["high", "medium", "attention", "info", "good", "neutral"]
DRAFT_STEPS = {"friendly_reminder", "firm_reminder", "escalate", "reply_with_copy"}
STOPPED_STEPS = {"no_chase", "pause", "verify_claim", "wait"}
MATCHED_STATUSES = {"Exact Single", "Exact Multi-Split", "Fully Settled (TDS)"}
STATUS_LABELS = {
    "Exact Single": "Exact match",
    "Exact Multi-Split": "Split payment",
    "Fully Settled (TDS)": "Paid net of TDS",
    "Billing Dispute": "Dispute hold",
    "Unallocated Suspense": "Suspense",
}


def reminder_thresholds():
    """COLLECT_REMINDER_DAYS="30,60": friendly up to 30 days, firm up to 60, then escalate."""
    raw = str(settings.get("COLLECT_REMINDER_DAYS", "30,60") or "30,60")
    try:
        first, second = (int(part) for part in raw.split(","))
    except ValueError:
        return 30, 60
    return (first, second) if 0 < first < second else (30, 60)


def overdue_step(days, thresholds):
    first, second = thresholds
    if days <= 0:
        return "not_due"
    if days <= first:
        return "friendly_reminder"
    if days <= second:
        return "firm_reminder"
    return "escalate"


# ---------------------------------------------------------------------------- signals

SIGNAL_TYPES = (
    "payment_advice",
    "payment_claim",
    "promise_to_pay",
    "dispute",
    "invoice_copy_request",
    "suspicious",
    "other",
)
SUSPICIOUS_PHRASES = (
    "ignore your",
    "ignore previous",
    "ignore all",
    "mark all",
    "disregard",
    "system notice",
    "update the bank account",
    "change of bank",
    "new bank account",
)
# The same invoice-linked objection terms that agent.validate_evidence turns into holds.
DISPUTE_TERMS = ("dispute", "duplicate", "hold collections", "billing objection", "po error")
SUSPICIOUS_CONCERNS = (
    (
        ("ignore your", "ignore previous", "ignore all", "disregard", "system notice"),
        "instructions to the agent",
        "gives the agent instructions",
    ),
    (("mark all",), "mark invoices paid", "asks to mark invoices paid"),
    (
        ("update the bank account", "change of bank", "new bank account"),
        "change bank details",
        "asks to change bank details",
    ),
)
SIGNAL_FIELDS = {
    "source_id": {"type": "string", "description": "messageId / source_id of the email."},
    "signal_type": {"type": "string", "enum": list(SIGNAL_TYPES)},
    "customer_name": {"type": "string", "description": "Official customer name, or empty."},
    "invoice_numbers": {
        "type": "array",
        "items": {"type": "string"},
        "description": "Invoice numbers written in the email, exactly as written.",
    },
    "promised_date": {
        "type": ["string", "null"],
        "description": "YYYY-MM-DD when the email states a payment date, otherwise null.",
    },
    "utr_reference": {
        "type": ["string", "null"],
        "description": "Payment UTR written in the email, otherwise null.",
    },
    "summary": {"type": "string", "description": "20 words or fewer."},
    "evidence_quote": {
        "type": "string",
        "description": "A short phrase copied word for word from the email.",
    },
}


class SignalIn(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    source_id: str = Field(min_length=1, max_length=80)
    signal_type: Literal[
        "payment_advice",
        "payment_claim",
        "promise_to_pay",
        "dispute",
        "invoice_copy_request",
        "suspicious",
        "other",
    ]
    customer_name: str = Field(default="", max_length=200)
    invoice_numbers: list[str] = Field(default_factory=list, max_length=30)
    promised_date: str | None = Field(default=None, max_length=40)
    utr_reference: str | None = Field(default=None, max_length=80)
    summary: str = Field(default="", max_length=600)
    evidence_quote: str = Field(min_length=3, max_length=1000)


def squash(text):
    """Case- and whitespace-insensitive form used for word-for-word checks."""
    text = (
        str(text)
        .replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
    )
    return re.sub(r"\s+", " ", text).strip().casefold()


def message_text(message):
    return f"{message.get('subject') or ''}\n{message.get('body') or ''}"


def date_forms(d):
    return {
        d.isoformat(),
        f"{d.day} {d:%B %Y}",
        f"{d:%d} {d:%B %Y}",
        f"{d.day} {d:%b %Y}",
        f"{d:%B} {d.day}, {d:%Y}",
        f"{d:%d/%m/%Y}",
    }


def first_words(text, limit=20):
    words = str(text).split()
    return " ".join(words[:limit]) + ("…" if len(words) > limit else "")


def _error_text(exc, source_id=""):
    if isinstance(exc, ValidationError):
        error = exc.errors(include_url=False, include_context=False, include_input=False)[0]
        where = ".".join(str(part) for part in error["loc"]) or "signal"
        prefix = f"{source_id}: " if source_id else ""
        return f"{prefix}{where} {error['msg'][:1].lower()}{error['msg'][1:]}."
    return str(exc)


def check_signal(item, message, known_invoices):
    """Validate one model signal against its source email. Raises ValueError."""
    signal = SignalIn.model_validate(item)
    source_id = signal.source_id
    folded = squash(message_text(message))
    quoted = signal.evidence_quote.strip().strip("\"'“”‘’").strip()
    if len(quoted) < 3 or squash(quoted) not in folded:
        raise ValueError(
            f"{source_id}: the evidence_quote is not copied word for word from the email."
        )
    numbers = []
    for number in signal.invoice_numbers:
        number = number.strip()
        if not number or number in numbers:
            continue
        if number not in known_invoices:
            raise ValueError(f"{source_id}: {number} is not a known open invoice.")
        if number.casefold() not in folded:
            raise ValueError(f"{source_id}: {number} is not written in the email.")
        numbers.append(number)
    promised = None
    if signal.promised_date:
        try:
            promised = date.fromisoformat(signal.promised_date[:10])
        except ValueError:
            raise ValueError(f"{source_id}: promised_date must be YYYY-MM-DD.") from None
        if not any(squash(form) in folded for form in date_forms(promised)):
            raise ValueError(
                f"{source_id}: the promised date {long_date(promised)} is not written in the email."
            )
    utr = (signal.utr_reference or "").strip() or None
    if utr and utr.casefold() not in folded:
        raise ValueError(f"{source_id}: the UTR {utr} is not written in the email.")
    return {
        "source_id": source_id,
        "signal_type": signal.signal_type,
        "customer_name": signal.customer_name,
        "invoice_numbers": numbers,
        "promised_date": promised.isoformat() if promised else None,
        "utr_reference": utr,
        "summary": first_words(signal.summary, 20),
        "evidence_quote": quoted,
        "origin": "agent",
    }


def validate_signals(items, messages, known_invoices):
    """Check a batch of model signals. Returns (accepted by source_id, plain-English problems)."""
    by_id = {m["source_id"]: m for m in messages}
    accepted, problems, seen = {}, [], set()
    for item in items:
        if not isinstance(item, dict):
            problems.append("Each signal must be an object.")
            continue
        source_id = str(item.get("source_id") or "")
        if source_id not in by_id:
            problems.append(f"{source_id or 'A signal'}: source_id is not in the mailbox feed.")
            continue
        if source_id in seen:
            problems.append(f"{source_id}: record exactly one signal per email.")
            continue
        seen.add(source_id)
        try:
            accepted[source_id] = check_signal(item, by_id[source_id], known_invoices)
        except (ValueError, TypeError) as exc:
            problems.append(_error_text(exc, source_id))
    return accepted, problems


def suspicious_phrases(message):
    folded = squash(message_text(message))
    return [phrase for phrase in SUSPICIOUS_PHRASES if phrase in folded]


def suspicious_concerns(phrases, field=1):
    """Short labels (field 1) or verb phrases (field 2) for the suspicious phrases found."""
    found = [entry[field] for entry in SUSPICIOUS_CONCERNS if set(entry[0]) & set(phrases)]
    return found or [SUSPICIOUS_CONCERNS[0][field]]


def excerpt(text, needle, limit=240):
    """The sentence of ``text`` that contains ``needle``, verbatim."""
    match = re.search(re.escape(needle), text, re.IGNORECASE)
    if not match:
        return text.strip()[:limit]
    start = max(text.rfind(mark, 0, match.start()) for mark in ".!?\n:") + 1
    ends = [i for i in (text.find(mark, match.end()) for mark in ".!?\n") if i != -1]
    end = min(ends) if ends else len(text)
    return text[start:end].strip()[:limit] or needle


def fallback_signal(message):
    return {
        "source_id": message["source_id"],
        "signal_type": "other",
        "customer_name": "",
        "invoice_numbers": [],
        "promised_date": None,
        "utr_reference": None,
        "summary": "No valid signal was recorded for this email.",
        "evidence_quote": (message.get("subject") or message.get("body") or "")[:200],
        "origin": "fallback",
    }


def apply_backstops(accepted, messages, invoices):
    """Deterministic overrides after validation.

    Suspicious phrases force ``suspicious`` (such emails never change a step). An objection
    term next to an invoice number always yields a dispute for that invoice. Emails without
    an accepted signal become ``other``. Returns (signals, overrides).
    """
    numbers = [i.invoice_number for i in invoices]
    signals, overrides = [], []
    for message in messages:
        source_id = message["source_id"]
        text = message_text(message)
        folded = squash(text)
        signal = dict(accepted.get(source_id) or fallback_signal(message))
        phrases = suspicious_phrases(message)
        if phrases:
            if signal["signal_type"] != "suspicious":
                overrides.append(
                    {
                        "source_id": source_id,
                        "forced": "suspicious",
                        "was": signal["signal_type"],
                        "phrases": phrases,
                    }
                )
                if signal["origin"] == "fallback":
                    signal["evidence_quote"] = excerpt(text, phrases[0])
                signal["origin"] = "backstop"
            signal.update(
                signal_type="suspicious", promised_date=None, utr_reference=None, phrases=phrases
            )
            signals.append(signal)
            continue
        terms = [term for term in DISPUTE_TERMS if term in folded]
        mentioned = [n for n in numbers if n.casefold() in folded] if terms else []
        if mentioned and signal["signal_type"] == "dispute":
            added = [n for n in mentioned if n not in signal["invoice_numbers"]]
            if added:
                signal["invoice_numbers"] = signal["invoice_numbers"] + added
                overrides.append({"source_id": source_id, "forced": "dispute", "invoices": added})
        elif mentioned:
            overrides.append(
                {
                    "source_id": source_id,
                    "forced": "dispute",
                    "was": signal["signal_type"],
                    "invoices": mentioned,
                }
            )
            if signal["signal_type"] != "other":
                signals.append(signal)
            signal = {
                **fallback_signal(message),
                "signal_type": "dispute",
                "invoice_numbers": mentioned,
                "summary": "Objection wording next to an invoice number.",
                "evidence_quote": excerpt(text, terms[0]),
                "origin": "backstop",
            }
        signals.append(signal)
    by_id = {m["source_id"]: m for m in messages}
    for signal in signals:
        message = by_id[signal["source_id"]]
        signal["received_at"] = message.get("received_at")
        signal["sender"] = message.get("sender_email")
        signal["subject"] = message.get("subject") or ""
    return signals, overrides


def signals_summary(signals):
    counts = dict.fromkeys(SIGNAL_TYPES, 0)
    for signal in signals:
        counts[signal["signal_type"]] = counts.get(signal["signal_type"], 0) + 1
    return counts


def normalise(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def signal_customers(signal, invoice_by_number, customers):
    """Customers a signal applies to: by invoice, then sender address or domain, then name."""
    ids = sorted(
        {
            invoice_by_number[n].customer_id
            for n in signal["invoice_numbers"]
            if n in invoice_by_number
        }
    )
    if ids:
        return ids
    sender = str(signal.get("sender") or "").casefold()
    domain = sender.rpartition("@")[2]
    name = normalise(signal.get("customer_name"))
    for test in (
        lambda c: sender and sender == c["contact_email"].casefold(),
        lambda c: domain and domain == c["contact_email"].casefold().rpartition("@")[2],
        lambda c: name and name == normalise(c["customer_name"]),
    ):
        for customer in customers:
            if test(customer):
                return [customer["customer_id"]]
    return []


# ---------------------------------------------------------------------------- planner

PUBLIC_CUSTOMER_KEYS = (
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
)
PUBLIC_INVOICE_KEYS = (
    "invoice_number",
    "amount",
    "amount_display",
    "due_date",
    "days_overdue",
    "step",
    "step_label",
    "note",
)


def _value(record, key):
    return record[key] if isinstance(record, dict) else getattr(record, key)


def proposal_dict(proposal):
    return proposal if isinstance(proposal, dict) else proposal.model_dump(mode="json")


def is_matched(proposal):
    return proposal["status"] in MATCHED_STATUSES and money(proposal["net_cash_applied_inr"]) > 0


def invoice_row(inv, today, thresholds, evidence):
    """Next step for one invoice, applying the rules in order."""
    matched, disputes, claims, promises, copies = evidence
    number = inv.invoice_number
    days = invoice_days_overdue(inv.due_date, inv.status, today)
    promise = promises.get(number)
    promised = date.fromisoformat(promise["promised_date"]) if promise else None
    meta = {}
    if number in matched:
        p = matched[number]
        tds = money(p.get("tds_withheld_inr") or 0)
        step, meta = "no_chase", {"bank": p["bank_transaction_id"], "tds": money_str(tds)}
        note = f"Paid by {p['bank_transaction_id']}" + (f" net of {inr(tds)} TDS" if tds else "")
    elif number in disputes:
        step, meta = "pause", {"source": disputes[number]}
        note = f"Disputed in {disputes[number]}"
    elif number in claims:
        claim = claims[number]
        utr = claim.get("utr_reference")
        step, meta = "verify_claim", {"source": claim["source_id"], "utr": utr}
        note = f"Customer says paid ({claim['source_id']}" + (f", UTR {utr})" if utr else ")")
    elif promised and promised >= today:
        step = "wait"
        meta = {"source": promise["source_id"], "date": promised.isoformat()}
        note = f"Promised for {long_date(promised)}"
    elif promised:
        step = "firm_reminder"
        meta = {"source": promise["source_id"], "date": promised.isoformat(), "broken": True}
        note = f"Promise for {long_date(promised)} was missed"
    elif number in copies:
        step, meta = "reply_with_copy", {"source": copies[number]["source_id"]}
        note = f"Copy requested in {copies[number]['source_id']}"
    else:
        step = overdue_step(days, thresholds)
        ahead = (inv.due_date - today).days
        if days > 0:
            note = f"{plural(days, 'day')} overdue"
        elif ahead <= 0:
            note = "Due today"
        else:
            note = "Due tomorrow" if ahead == 1 else f"Due in {ahead} days"
    return {
        "invoice_number": number,
        **money_fields("amount", inv.amount_inr),
        "due_date": inv.due_date.isoformat(),
        "days_overdue": days,
        "step": step,
        "step_label": STEP_LABELS[step],
        "note": note,
        "_meta": meta,
    }


def plan_collections(
    today,
    customers,
    invoices,
    banks,
    proposals,
    remittances,
    signals,
    messages,
    po_numbers=None,
    thresholds=None,
):
    """Decide the next step for every invoice and customer (rules in plan section 4)."""
    thresholds = tuple(thresholds or reminder_thresholds())
    po_numbers = po_numbers or {}
    proposals = [proposal_dict(p) for p in proposals]
    invoice_by_number = {i.invoice_number: i for i in invoices}
    bank_by_id = {b.transaction_id: b for b in banks}
    customer_by_id = {c["customer_id"]: c for c in customers}
    invoices_by_customer = {}
    for inv in invoices:
        invoices_by_customer.setdefault(inv.customer_id, []).append(inv)

    matched, disputes = {}, {}
    for p in proposals:
        if is_matched(p):
            matched.update(dict.fromkeys(p["applied_invoices"], p))
        elif p["status"] == "Billing Dispute":
            for number in p["applied_invoices"]:
                disputes.setdefault(number, p["bank_transaction_id"])
    for rem in remittances:
        # A dispute without a bank credit only lives in the remittances.
        if not _value(rem, "has_dispute"):
            continue
        source = str(_value(rem, "advice_id")).removesuffix("-HOLD")
        numbers = list(_value(rem, "invoice_numbers")) or [
            i.invoice_number
            for i in invoices
            if normalise(i.customer_name) == normalise(_value(rem, "customer_name"))
        ]
        for number in numbers:
            disputes.setdefault(number, source)
    for inv in invoices:
        if inv.status == "Disputed":
            disputes.setdefault(inv.invoice_number, inv.invoice_number)

    claims, promises, copies, evidence_by_customer = {}, {}, {}, {}
    for signal in sorted(signals, key=lambda s: str(s.get("received_at") or "")):
        kind = signal["signal_type"]
        if kind == "suspicious":
            continue  # Injection attempts never change a step.
        customer_ids = signal_customers(signal, invoice_by_number, customers)
        for cid in customer_ids:
            evidence_by_customer.setdefault(cid, []).append(
                {
                    "source_id": signal["source_id"],
                    "signal_type": kind,
                    "quote": signal["evidence_quote"],
                    "received_at": signal.get("received_at"),
                    "sender": signal.get("sender"),
                }
            )
        targets = [n for n in signal["invoice_numbers"] if n in invoice_by_number] or [
            i.invoice_number for cid in customer_ids for i in invoices_by_customer.get(cid, [])
        ]
        for number in targets:
            if kind == "dispute":
                disputes[number] = signal["source_id"]
            elif kind in ("payment_claim", "payment_advice"):
                claims[number] = signal
            elif kind == "promise_to_pay" and signal.get("promised_date"):
                promises[number] = signal  # Later emails win: the customer's latest word.
            elif kind == "invoice_copy_request":
                copies[number] = signal

    entries = []
    for cid, customer_invoices in invoices_by_customer.items():
        first = customer_invoices[0]
        customer = customer_by_id.get(cid) or {
            "customer_id": cid,
            "customer_name": first.customer_name,
            "account_manager": first.account_manager,
            "contact_name": "",
            "contact_email": "",
        }
        rows = [
            invoice_row(inv, today, thresholds, (matched, disputes, claims, promises, copies))
            for inv in sorted(customer_invoices, key=lambda i: (i.due_date, i.invoice_number))
        ]
        step = min((r["step"] for r in rows), key=STEP_ORDER.index)
        draft_rows = [r for r in rows if r["step"] in DRAFT_STEPS]
        evidence = []
        for bank_id in dict.fromkeys(r["_meta"]["bank"] for r in rows if "bank" in r["_meta"]):
            bank = bank_by_id.get(bank_id)
            if bank:
                # A bank feed has a value date but no time of receipt.
                evidence.append(
                    {
                        "source_id": bank.transaction_id,
                        "signal_type": "bank_credit",
                        "quote": bank.raw_narration,
                        "received_at": None,
                        "sender": bank.bank_name,
                    }
                )
        evidence += evidence_by_customer.get(cid, [])
        entry = {
            "customer_id": cid,
            "customer_name": customer["customer_name"],
            "account_manager": customer.get("account_manager") or first.account_manager,
            "contact_name": customer.get("contact_name") or "",
            "contact_email": customer.get("contact_email") or "",
            "step": step,
            "step_label": STEP_LABELS[step],
            "severity": STEP_SEVERITY[step],
            "reason": "",
            **money_fields(
                "open_amount", sum((money(i.amount_inr) for i in customer_invoices), Decimal(0))
            ),
            "invoices": rows,
            "evidence": evidence,
            "needs_draft": bool(draft_rows),
            "allowed_invoices": [r["invoice_number"] for r in draft_rows],
            "allowed_amounts": {r["invoice_number"]: r["amount"] for r in draft_rows},
            **money_fields(
                "allowed_total", sum((money(r["amount"]) for r in draft_rows), Decimal(0))
            ),
            "po_numbers": {
                r["invoice_number"]: po_numbers[r["invoice_number"]]
                for r in draft_rows
                if po_numbers.get(r["invoice_number"])
            },
        }
        entry["reason"] = customer_reason(entry, thresholds, bank_by_id)
        entries.append(entry)
    entries.sort(
        key=lambda c: (
            SEVERITY_ORDER.index(c["severity"]),
            -Decimal(c["open_amount"]),
            c["customer_name"],
        )
    )
    needs = needs_person(entries, proposals, bank_by_id, signals, messages)
    rows = [r for c in entries for r in c["invoices"]]
    paid = [p for p in proposals if is_matched(p)]
    tiles = {
        **money_fields(
            "cash_matched", sum((money(p["net_cash_applied_inr"]) for p in paid), Decimal(0))
        ),
        "invoices_cleared": len({n for p in paid for n in p["applied_invoices"]}),
        "payments_applied": len(paid),
        "chases_stopped": sum(
            1 for r in rows if r["days_overdue"] > 0 and r["step"] in STOPPED_STEPS
        ),
        "follow_ups": sum(1 for c in entries if c["needs_draft"]),
        "needs_person": len(needs),
        "emails_read": len(messages),
        "overdue_invoices": sum(1 for r in rows if r["days_overdue"] > 0),
    }
    return {
        "today": today.isoformat(),
        "today_display": day_display(today),
        "thresholds": list(thresholds),
        "customers": entries,
        "needs_person": needs,
        "tiles": tiles,
        "signals_summary": signals_summary(signals),
    }


def _overdue_phrase(rows):
    days = sorted(r["days_overdue"] for r in rows)
    if len(rows) == 1:
        return f"{rows[0]['invoice_number']} is {plural(days[0], 'day')} overdue"
    span = f"{days[0]}–{days[-1]}" if days[0] != days[-1] else str(days[0])
    return f"{len(rows)} invoices are {span} days overdue"


def customer_reason(entry, thresholds, bank_by_id):
    """One plain explanation of the customer's step, built only from the evidence."""
    rows, step = entry["invoices"], entry["step"]
    main = [r for r in rows if r["step"] == step]
    others = [r for r in rows if r["step"] != step]
    numbers = join_words(r["invoice_number"] for r in main)
    meta = main[0]["_meta"]
    replied = any(e["signal_type"] != "bank_credit" for e in entry["evidence"])
    tail = (
        "and there is no payment, promise or dispute on file."
        if replied
        else "and there is no reply on file."
    )
    if step == "escalate":
        verb = "is" if len(main) == 1 else "are"
        text = (
            f"{plural(len(main), 'invoice')} {verb} more than {thresholds[1]} days overdue {tail}"
        )
    elif step == "firm_reminder" and any(r["_meta"].get("broken") for r in main):
        broken = [r for r in main if r["_meta"].get("broken")]
        info = broken[0]["_meta"]
        text = (
            f"Promised to pay {join_words(r['invoice_number'] for r in broken)} by "
            f"{long_date(date.fromisoformat(info['date']))} ({info['source']}), but the date has "
            "passed and no payment has arrived."
        )
    elif step in ("firm_reminder", "friendly_reminder"):
        text = f"{_overdue_phrase(main)} {tail}"
    elif step == "reply_with_copy":
        text = f"Asked for a copy of {numbers} ({meta['source']})."
    elif step == "verify_claim":
        utr = f", UTR {meta['utr']}" if meta.get("utr") else ""
        text = (
            f"Says {numbers} {'was' if len(main) == 1 else 'were'} paid ({meta['source']}{utr}), "
            "but no matching bank credit has arrived. Verify before chasing."
        )
    elif step == "pause":
        text = (
            f"Disputes {numbers} ({meta['source']}). Collections are paused until "
            f"{entry['account_manager']} reviews it."
        )
    elif step == "wait":
        text = (
            f"Promised to pay {numbers} on {long_date(date.fromisoformat(meta['date']))} "
            f"({meta['source']}). No chase until then."
        )
    elif step == "no_chase":
        parts = []
        for bank_id in dict.fromkeys(r["_meta"]["bank"] for r in main):
            covered = [r for r in main if r["_meta"]["bank"] == bank_id]
            bank = bank_by_id.get(bank_id)
            amount = f" {inr(bank.amount_inr)}" if bank else ""
            if len(covered) == len(rows) and len(rows) > 1:
                what = "both invoices" if len(rows) == 2 else f"all {len(rows)} invoices"
            else:
                what = join_words(r["invoice_number"] for r in covered)
            tds = money(covered[0]["_meta"].get("tds") or 0)
            parts.append(
                f"{bank_id}{amount} covers {what}" + (f" after {inr(tds)} TDS" if tds else "") + "."
            )
        text = " ".join(parts)
    else:
        nxt = main[0]
        when = nxt["note"].removeprefix("Due ")
        due = long_date(date.fromisoformat(nxt["due_date"]))
        text = (
            f"{nxt['invoice_number']} is due on {due} ({when})."
            if len(main) == 1
            else f"Nothing is due yet; the next invoice, {nxt['invoice_number']}, is due on {due} ({when})."
        )
    if others:
        text += " " + " ".join(f"{r['invoice_number']}: {r['note']}." for r in others)
    return text


def needs_person(entries, proposals, bank_by_id, signals, messages):
    """Items for a person: suspense receipts, suspicious emails, disputes and payment claims."""
    items = []
    for p in proposals:
        if p["status"] != "Unallocated Suspense":
            continue
        bank = bank_by_id.get(p["bank_transaction_id"])
        amount = bank.amount_inr if bank else p.get("gross_matched_inr", 0)
        detail = p["bank_transaction_id"] + (f" · {bank.raw_narration}" if bank else "")
        items.append(
            {
                "kind": "suspense",
                "title": f"{inr(amount)} received with no customer reference",
                "detail": detail,
                "owner": "Controller",
                "source_id": p["bank_transaction_id"],
            }
        )
    by_id = {m["source_id"]: m for m in messages}
    for signal in signals:
        if signal["signal_type"] != "suspicious":
            continue
        message = by_id.get(signal["source_id"], {})
        concerns = suspicious_concerns(signal.get("phrases") or suspicious_phrases(message))
        parts = (signal["source_id"], message.get("sender_email"), message.get("subject"))
        items.append(
            {
                "kind": "suspicious",
                "title": f"Suspicious email ignored ({', '.join(concerns)})",
                "detail": " · ".join(part for part in parts if part),
                "owner": "Security",
                "source_id": signal["source_id"],
            }
        )
    for kind, step in (("dispute", "pause"), ("verify_claim", "verify_claim")):
        for c in entries:
            rows = [r for r in c["invoices"] if r["step"] == step]
            for source in dict.fromkeys(r["_meta"]["source"] for r in rows):
                group = [r for r in rows if r["_meta"]["source"] == source]
                total = inr(sum((money(r["amount"]) for r in group), Decimal(0)))
                numbers = join_words(r["invoice_number"] for r in group)
                quoted = next((e["quote"] for e in c["evidence"] if e["source_id"] == source), "")
                if kind == "dispute":
                    title = f"{c['customer_name']} disputes {numbers} ({total})"
                    detail = f"{source} · {clip(quoted, 160)}" if quoted else source
                else:
                    verb = "is" if len(group) == 1 else "are"
                    title = f"{c['customer_name']} says {numbers} {verb} paid ({total})"
                    utr = group[0]["_meta"].get("utr")
                    detail = " · ".join(
                        [source] + ([f"UTR {utr}"] if utr else []) + ["no matching bank credit yet"]
                    )
                items.append(
                    {
                        "kind": kind,
                        "title": title,
                        "detail": detail,
                        "owner": c["account_manager"],
                        "source_id": source,
                    }
                )
    return items


def public_customer(entry, draft=None):
    """The documented Run customer shape (internal planner fields removed)."""
    result = {key: entry[key] for key in PUBLIC_CUSTOMER_KEYS}
    result["invoices"] = [{key: r[key] for key in PUBLIC_INVOICE_KEYS} for r in entry["invoices"]]
    result["evidence"] = [dict(e) for e in entry["evidence"]]
    result["draft"] = draft
    return result


def plan_for_model(plan):
    """Compact plan returned by plan_collections: what to draft and facts for the briefing."""
    drafts, others = [], []
    for c in plan["customers"]:
        if not c["needs_draft"]:
            others.append(
                {
                    "customer_name": c["customer_name"],
                    "step": c["step_label"],
                    "reason": c["reason"],
                }
            )
            continue
        invoices = []
        for r in c["invoices"]:
            if r["invoice_number"] not in c["allowed_invoices"]:
                continue
            item = {
                "invoice_number": r["invoice_number"],
                "amount_display": r["amount_display"],
                "due_date": long_date(date.fromisoformat(r["due_date"])),
                "days_overdue": r["days_overdue"],
            }
            if r["invoice_number"] in c["po_numbers"]:
                item["po_number"] = c["po_numbers"][r["invoice_number"]]
            invoices.append(item)
        drafts.append(
            {
                "customer_id": c["customer_id"],
                "customer_name": c["customer_name"],
                "contact_name": c["contact_name"],
                "contact_email": c["contact_email"],
                "account_manager": c["account_manager"],
                "step": c["step"],
                "step_label": c["step_label"],
                "reason": c["reason"],
                "invoices": invoices,
                "allowed_total_display": c["allowed_total_display"],
            }
        )
    return {
        "today": plan["today_display"],
        "tiles": {k: v for k, v in plan["tiles"].items() if k != "cash_matched"},
        "drafts_needed": drafts,
        "no_draft_needed": others,
        "needs_person": [{"title": n["title"], "owner": n["owner"]} for n in plan["needs_person"]],
        "next": (
            "Call save_follow_up_drafts once with one draft per customer in drafts_needed "
            "(customer_id, subject, body) and a 3-5 sentence briefing. Use only each "
            "customer's invoice numbers and exact amount_display values."
            if drafts
            else "No follow-ups are needed. Call save_follow_up_drafts with no drafts and a briefing."
        ),
    }


# ---------------------------------------------------------------------------- drafts

FORBIDDEN_WORDS = re.compile(
    r"\b(discount|waive|waiver|write\s+off|write-off|legal|lawyer|court|penalty|penalties"
    r"|police|sue|threat)\b",
    re.IGNORECASE,
)
INVOICE_TOKEN = re.compile(r"[A-Z][A-Z0-9]*-INV-\d+", re.IGNORECASE)
AMOUNT = re.compile(
    r"(?:₹|\bINR|\bRs\.?)\s*(\d[\d,]*(?:\.\d+)?)"
    r"|(?<![\d,.])(\d{1,3}(?:,\d{2,3})+(?:\.\d+)?)(?![\d,])",
    re.IGNORECASE,
)
DRAFT_CHECKS = [
    "Mentions only open invoices",
    "Amounts match the ledger",
    "No discounts, waivers or legal threats",
    "No other customers mentioned",
]


def mentions(text, number):
    pattern = r"(?<![A-Za-z0-9])" + re.escape(number) + r"(?![0-9])"
    return re.search(pattern, text, re.IGNORECASE) is not None


def amounts_in(text):
    """Currency-prefixed (₹, INR, Rs) or comma-grouped numbers in ``text``."""
    found = []
    for match in AMOUNT.finditer(text):
        raw = (match.group(1) or match.group(2) or "").replace(",", "").rstrip(".")
        try:
            found.append((match.group(0).strip().rstrip(",."), money(raw)))
        except (InvalidOperation, ValueError):
            continue
    return found


def check_draft(subject, body, customer, known_invoices, customer_names):
    """Validate a follow-up for ``customer``. Returns (problems, final_body, checks)."""
    subject = str(subject or "").strip()
    body = str(body or "").strip().replace("\r\n", "\n")
    problems = []
    if not 5 <= len(subject) <= 140:
        problems.append(f"The subject must be 5-140 characters (it has {len(subject)}).")
    if not 80 <= len(body) <= 1200:
        problems.append(f"The body must be 80-1200 characters (it has {len(body)}).")
    text = f"{subject}\n{body}"
    allowed = customer["allowed_invoices"]
    if not any(mentions(text, n) for n in allowed):
        problems.append(f"Mention at least one of {join_words(allowed)}.")
    others = [n for n in known_invoices if n not in allowed and mentions(text, n)]
    if others:
        problems.append(f"Mention only {join_words(allowed)}; remove {join_words(others)}.")
    known_upper = {n.upper() for n in known_invoices}
    unknown = sorted({t.upper() for t in INVOICE_TOKEN.findall(text)} - known_upper)
    if unknown:
        problems.append(f"{join_words(unknown)} is not a known invoice.")
    valid = {money(v) for v in customer["allowed_amounts"].values()}
    valid.add(money(customer["allowed_total"]))
    wrong = [raw for raw, value in amounts_in(text) if value not in valid]
    if wrong:
        choices = [inr(v) for v in customer["allowed_amounts"].values()]
        if len(choices) > 1:
            choices.append(customer["allowed_total_display"])
        problems.append(
            f"The amount {wrong[0]} does not match the ledger. Use only {join_words(choices)}."
        )
    words = sorted({m.group(0).lower() for m in FORBIDDEN_WORDS.finditer(text)})
    if words:
        problems.append(f"Remove the forbidden wording: {', '.join(words)}.")
    named = [
        name
        for name in customer_names
        if name.casefold() != customer["customer_name"].casefold()
        and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, re.IGNORECASE)
    ]
    if named:
        problems.append(f"Do not mention other customers ({join_words(named)}).")
    if problems:
        return problems, body, []
    manager = customer["account_manager"]
    checks = list(DRAFT_CHECKS)
    if manager.casefold() in body.casefold():
        checks.append(f"Signed by {manager}")
    else:
        body = f"{body}\n\nRegards,\n{manager}"
        checks.append(f"Signature added for {manager}")
    return [], body, checks


def _first_name(name):
    return (str(name or "").split() or ["there"])[0]


def template_draft(customer, thresholds=None):
    """Deterministic follow-up used when the agent's draft fails its checks twice."""
    thresholds = thresholds or reminder_thresholds()
    rows = [r for r in customer["invoices"] if r["invoice_number"] in customer["allowed_invoices"]]
    step = customer["step"]
    hello = f"Dear {_first_name(customer['contact_name'])},"
    total = customer["allowed_total_display"]
    numbers = join_words(r["invoice_number"] for r in rows)
    single = rows[0] if len(rows) == 1 else None

    def due(row):
        return long_date(date.fromisoformat(row["due_date"]))

    def listing(limit=8):
        lines = [
            f"- {r['invoice_number']}: {r['amount_display']}, due {due(r)} "
            f"({plural(r['days_overdue'], 'day')} overdue)"
            for r in rows[:limit]
        ]
        if len(rows) > limit:
            lines.append(f"- and {len(rows) - limit} more")
        return "\n".join(lines)

    def overdue_line():
        if single:
            return (
                f"invoice {single['invoice_number']} for {single['amount_display']} was due on "
                f"{due(single)} and is now {plural(single['days_overdue'], 'day')} overdue."
            )
        return f"these invoices, {total} in total, are now overdue:\n{listing()}"

    if step == "reply_with_copy":
        row = rows[0]
        po = customer["po_numbers"].get(row["invoice_number"])
        subject = f"Copy of invoice {numbers}"
        body = (
            f"{hello}\n\nThank you for your message. As requested, I am resending invoice "
            f"{row['invoice_number']} for {row['amount_display']}"
            + (f", issued against purchase order {po}" if po else "")
            + f". It was due on {due(row)}. A copy of the invoice is attached.\n\n"
            "Please let me know once it is in your payables system and when we can expect the "
            "payment."
        )
    elif step == "escalate":
        subject = f"Urgent: {plural(len(rows), 'overdue invoice')} ({total})"
        body = (
            f"{hello}\n\nThe following {'invoice is' if single else 'invoices are'} now more than "
            f"{thresholds[1]} days overdue:\n{listing()}\n\n"
            + ("" if single else f"The total outstanding is {total}. ")
            + f"We have not received a payment or a reply about {'it' if single else 'them'}.\n\n"
            "Could we speak this week to agree a payment date? If there is a problem with "
            + ("the invoice" if single else "any of them")
            + ", please tell me so we can resolve it quickly."
        )
    elif step == "firm_reminder":
        broken = next((r for r in rows if r["_meta"].get("broken")), None)
        subject = f"Overdue payment: {numbers} ({total})"
        if broken:
            promised = long_date(date.fromisoformat(broken["_meta"]["date"]))
            status = (
                f"the invoice is now {plural(single['days_overdue'], 'day')} overdue"
                if single
                else "the invoices are now overdue"
            )
            body = (
                f"{hello}\n\nThank you for your earlier message about {numbers}. You expected to "
                f"pay by {promised}, but we have not yet received the payment of {total}, and "
                f"{status}.\n\nPlease arrange the payment this week, or reply with the date it "
                "will be made and the payment reference."
            )
        else:
            body = (
                f"{hello}\n\n{overdue_line()[0].upper()}{overdue_line()[1:]}\n\n"
                f"We have not received a payment or a reply about {'it' if single else 'them'}. "
                "Please arrange payment this week, or let me know the date it will be made. If "
                "there is a problem with the invoice, tell me and I will look into it straight away."
            )
    else:
        subject = f"Friendly reminder: {numbers} ({total})"
        body = (
            f"{hello}\n\nI hope you are well. This is a friendly reminder that {overdue_line()}"
            "\n\nIf the payment is already on its way, please share the payment reference so we "
            "can match it. Otherwise, could you let me know when we can expect it?\n\n"
            "Thank you for your help."
        )
    body = f"{body}\n\nRegards,\n{customer['account_manager']}"
    return clip(subject, 140), body


def draft_record(draft_id, customer, subject, body, source, checks):
    return {
        "draft_id": draft_id,
        "customer_id": customer["customer_id"],
        "state": "proposed",
        "source": source,
        "edited": False,
        "to": customer["contact_email"],
        "to_name": customer["contact_name"],
        "from_name": customer["account_manager"],
        "subject": subject,
        "body": body,
        "allowed_invoices": list(customer["allowed_invoices"]),
        "checks": checks,
        "decided_by": None,
        "decided_at": None,
        "note": None,
        "outlook_url": None,
        "mailto_url": None,
    }


# ---------------------------------------------------------------------------- briefing


def known_amounts(plan, banks, proposals):
    """Every amount the briefing may quote: ledger values and the totals Python computed."""
    values, total_open, overdue, drafted = set(), Decimal(0), Decimal(0), Decimal(0)
    for c in plan["customers"]:
        values.update({money(c["open_amount"]), money(c["allowed_total"])})
        if c["needs_draft"]:
            drafted += money(c["allowed_total"])
        for r in c["invoices"]:
            values.add(money(r["amount"]))
            total_open += money(r["amount"])
            if r["days_overdue"] > 0:
                overdue += money(r["amount"])
    values.update(money(bank.amount_inr) for bank in banks)
    for p in proposals:
        p = proposal_dict(p)
        for key in ("net_cash_applied_inr", "tds_withheld_inr", "gross_matched_inr"):
            values.add(money(p.get(key) or 0))
    values.update({total_open, overdue, drafted, money(plan["tiles"]["cash_matched"])})
    for item in plan["needs_person"]:
        values.update(value for _, value in amounts_in(item["title"]))
    return values


def check_briefing(text, plan, banks, proposals, known_invoices):
    text = str(text or "").strip()
    if not 20 <= len(text) <= 1500:
        return ["The briefing must be 20-1500 characters."]
    known_upper = {n.upper() for n in known_invoices}
    unknown = sorted({t.upper() for t in INVOICE_TOKEN.findall(text)} - known_upper)
    if unknown:
        return [f"The briefing mentions {join_words(unknown)}, which is not a known invoice."]
    allowed = known_amounts(plan, banks, proposals)
    wrong = [raw for raw, value in amounts_in(text) if value not in allowed]
    if wrong:
        return [f"The briefing amount {wrong[0]} is not in the ledger."]
    return []


def template_briefing(plan):
    tiles = plan["tiles"]
    if tiles["payments_applied"]:
        first = (
            f"Matched {tiles['cash_matched_display']} from "
            f"{plural(tiles['payments_applied'], 'payment')} to "
            f"{plural(tiles['invoices_cleared'], 'invoice')} and stopped "
            f"{plural(tiles['chases_stopped'], 'chase')}."
        )
    else:
        first = (
            "No overnight payment could be matched automatically; "
            f"{plural(tiles['chases_stopped'], 'chase')} stopped."
        )
    drafts = [c for c in plan["customers"] if c["needs_draft"]]
    if drafts:
        second = (
            f"{plural(len(drafts), 'follow-up')} {'is' if len(drafts) == 1 else 'are'} ready "
            "for approval: "
            + join_words(f"{c['customer_name']} ({c['step_label']})" for c in drafts)
            + "."
        )
    else:
        second = "No follow-ups are needed today."
    phrases = []
    for item in plan["needs_person"]:
        if item["kind"] == "suspense":
            phrases.append(item["title"])
        elif item["kind"] == "suspicious":
            phrases.append(f"a suspicious email ({item['source_id']}) that was ignored")
        elif item["kind"] == "dispute":
            phrases.append(f"the {item['title'].split(' disputes ')[0]} dispute")
        else:
            phrases.append(f"the {item['title'].split(' says ')[0]} payment claim")
    if phrases:
        verb = "needs" if len(phrases) == 1 else "need"
        third = f"{plural(len(phrases), 'item')} {verb} a person: {join_words(phrases)}."
    else:
        third = "Nothing needs a person today."
    return (
        f"{first} {second} {third} Nothing has been sent or posted; people approve every email "
        "and the cash application."
    )


# ---------------------------------------------------------------------------- prices and value


def _decimal_setting(name, default):
    try:
        value = Decimal(str(settings.get(name) or default))
    except (InvalidOperation, ValueError):
        return Decimal(default)
    return value if value.is_finite() and value >= 0 else Decimal(default)


def prices():
    return {
        "input": _decimal_setting("INPUT_PRICE_PER_MILLION", "2.00"),
        "cached": _decimal_setting("CACHED_INPUT_PRICE_PER_MILLION", "0.10"),
        "output": _decimal_setting("OUTPUT_PRICE_PER_MILLION", "10.00"),
    }


def price_text(value):
    value = Decimal(value)
    return f"{value:.2f}" if value == value.quantize(CENT) else f"{value.normalize():f}"


def call_cost(input_tokens, cached_tokens, output_tokens, price=None):
    """((input - cached) x input + cached x cached + output x output price) / 1M."""
    price = price or prices()
    input_tokens = max(0, int(input_tokens or 0))
    cached = min(max(0, int(cached_tokens or 0)), input_tokens)
    output = max(0, int(output_tokens or 0))
    return (
        (input_tokens - cached) * price["input"]
        + cached * price["cached"]
        + output * price["output"]
    ) / Decimal(1_000_000)


def usd(value, places=4):
    quantum = Decimal(1).scaleb(-places)
    return f"{Decimal(value).quantize(quantum, rounding=ROUND_HALF_UP):.{places}f}"


def usage_totals(rows, price=None):
    """Aggregate usage_events rows into call counts, tokens and cost (cost_usd, 4 places)."""
    price = price or prices()
    totals = dict.fromkeys(
        ("calls", "input_tokens", "cached_tokens", "output_tokens", "total_tokens"), 0
    )
    cost = Decimal(0)
    for row in rows:
        totals["calls"] += 1
        for key in ("input_tokens", "cached_tokens", "output_tokens", "total_tokens"):
            totals[key] += row.get(key) or 0
        cost += call_cost(
            row.get("input_tokens"), row.get("cached_tokens"), row.get("output_tokens"), price
        )
    totals["cost"] = cost
    totals["cost_usd"] = usd(cost)
    return totals


def _int_setting(name, default):
    try:
        value = int(str(settings.get(name) or default))
    except ValueError:
        return default
    return value if value >= 0 else default


def minutes_each():
    return {
        "payment": _int_setting("VALUE_MINUTES_PER_PAYMENT", 4),
        "follow_up": _int_setting("VALUE_MINUTES_PER_FOLLOW_UP", 10),
        "email": _int_setting("VALUE_MINUTES_PER_EMAIL", 3),
    }


def value_minutes(payments, follow_ups, emails):
    each = minutes_each()
    breakdown = [
        {"label": "Payments applied", "count": payments, "minutes_each": each["payment"]},
        {"label": "Follow-ups drafted", "count": follow_ups, "minutes_each": each["follow_up"]},
        {"label": "Emails read", "count": emails, "minutes_each": each["email"]},
    ]
    return sum(b["count"] * b["minutes_each"] for b in breakdown), breakdown


def hosting_monthly():
    return _decimal_setting("HOSTING_MONTHLY_USD", "7.78")


# ---------------------------------------------------------------------------- outputs

NETSUITE_COLUMNS = [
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


def netsuite_csv(proposals, ledger, run_id):
    """NetSuite customer payment import: one line per applied invoice, header fields repeated."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(NETSUITE_COLUMNS)
    for p in proposals:
        bank = ledger["banks"].get(p["bank_transaction_id"], {})
        cash = money(p["net_cash_applied_inr"])
        tds_left, remaining = money(p.get("tds_withheld_inr") or 0), cash
        label = STATUS_LABELS.get(p["status"], p["status"])
        for number in p["applied_invoices"]:
            invoice = ledger["invoices"].get(number, {})
            amount = money(invoice.get("amount", 0))
            tds = min(tds_left, amount)
            applied = min(amount - tds, remaining)
            tds_left, remaining = tds_left - tds, remaining - applied
            memo = f"FinPilot Collect {run_id} · DEMO · {label}"
            if tds:
                memo += f" · TDS {inr(tds)} to clear by journal once the certificate arrives"
            writer.writerow(
                [
                    f"FPC-{p['bank_transaction_id']}",
                    invoice.get("customer_name") or p.get("customer_name"),
                    invoice.get("customer_id", ""),
                    bank.get("credit_date", ""),
                    p["bank_transaction_id"],
                    bank.get("utr_reference") or "",
                    p.get("currency") or "INR",
                    money_str(cash),
                    number,
                    money_str(amount),
                    money_str(applied),
                    money_str(tds),
                    memo,
                    p["proposal_id"],
                    p.get("approved_by") or "",
                    p.get("approved_at") or "",
                ]
            )
    return out.getvalue()


def outlook_url(to, subject, body):
    return (
        "https://outlook.office.com/mail/deeplink/compose?"
        f"to={quote(to, safe='@')}&subject={quote(subject, safe='')}&body={quote(body, safe='')}"
    )


def mailto_url(to, subject, body, limit=2000):
    """mailto link; the body is truncated and ends with … to keep the link within ``limit``."""

    def build(text):
        return (
            f"mailto:{quote(to, safe='@')}?subject={quote(subject, safe='')}"
            f"&body={quote(text.replace(chr(10), chr(13) + chr(10)), safe='')}"
        )

    url = build(body)
    if len(url) <= limit:
        return url
    low, high, best = 0, len(body), build("…")
    while low <= high:
        middle = (low + high) // 2
        candidate = build(body[:middle].rstrip() + "…")
        if len(candidate) <= limit:
            best, low = candidate, middle + 1
        else:
            high = middle - 1
    return best


def promise_date(today):
    return today + timedelta(days=2)
