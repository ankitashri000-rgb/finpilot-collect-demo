"""FinPilot Collect morning dataset (synthetic, labelled DEMO) and the demo reset.

The dataset file is fixed. Every date in it is an offset from the run date (UTC), so the
same story plays out on any morning. This module renders it into the feed formats that
``ingest.parse_feeds`` accepts.
"""

import json
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path

from app.models import ledger
from app.services import store
from app.services.ingest import parse_feeds

DATASET_PATH = Path(__file__).resolve().parents[4] / "prototype/sample_data/morning-demo.json"
PLACEHOLDER = re.compile(r"\{\{date([+-])(\d+)\}\}")
EXTRA_PREFIX = "MAIL-DEMO-X"
MAX_EXTRA_MESSAGES = 5


def long_date(d):
    return f"{d.day} {d:%B %Y}"


def day_display(d):
    return f"{d:%A}, {long_date(d)}"


def iso_z(moment):
    """UTC timestamp with second precision, e.g. 2026-11-30T05:00:00Z."""
    if isinstance(moment, str):
        moment = datetime.fromisoformat(moment.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@lru_cache(maxsize=1)
def _raw():
    return DATASET_PATH.read_text(encoding="utf-8")


def dataset():
    """A fresh copy of the fixed dataset (callers may mutate it)."""
    return json.loads(_raw())


def customers():
    return dataset()["customers"]


def render_text(text, today):
    def replace(match):
        days = int(match.group(2)) * (1 if match.group(1) == "+" else -1)
        return long_date(today + timedelta(days=days))

    return PLACEHOLDER.sub(replace, text)


def render(today=None, extra_messages=(), now=None):
    """Render the dataset for ``today``.

    Returns the customers list and the invoice, bank and mailbox feeds both as records and
    as the JSON text that ``parse_feeds`` accepts. ``extra_messages`` are judge emails
    ``{customer_id, subject?, body}``; each is sent from the customer contact and received now.
    """
    today = today or ledger.aging_today()
    now = now or datetime.now(UTC)
    data = dataset()
    invoices = []
    for row in data["invoices"]:
        record = {k: v for k, v in row.items() if k != "due_in_days"}
        record["due_date"] = (today + timedelta(days=row["due_in_days"])).isoformat()
        invoices.append(record)
    banks = []
    for row in data["bank_credits"]:
        record = {k: v for k, v in row.items() if k != "credit_in_days"}
        record["credit_date"] = (today + timedelta(days=row["credit_in_days"])).isoformat()
        banks.append(record)
    messages = []
    for row in data["messages"]:
        hours, minutes = (int(part) for part in row["received_time"].split(":"))
        received = datetime.combine(
            today + timedelta(days=row["received_in_days"]), time(hours, minutes), tzinfo=UTC
        )
        messages.append(
            {
                "messageId": row["messageId"],
                "sender_email": row["sender_email"],
                "received_at": iso_z(received),
                "subject": render_text(row["subject"], today),
                "body": render_text(row["body"], today),
            }
        )
    messages.extend(render_extra_messages(data["customers"], extra_messages, now))
    return {
        "today": today,
        "customers": data["customers"],
        "invoices": invoices,
        "bank_credits": banks,
        "messages": messages,
        "ar_text": json.dumps(invoices),
        "bank_text": json.dumps(banks),
        "mail_text": json.dumps(messages),
    }


def render_extra_messages(customers, extra_messages, now, *, prefix=EXTRA_PREFIX):
    if len(extra_messages) > MAX_EXTRA_MESSAGES:
        raise ValueError(f"Add at most {MAX_EXTRA_MESSAGES} customer emails.")
    by_id = {c["customer_id"]: c for c in customers}
    for index, extra in enumerate(extra_messages, start=1):
        customer = by_id.get(extra.get("customer_id"))
        if customer is None:
            raise ValueError(f"Unknown customer {extra.get('customer_id')}. Pick a demo customer.")
        yield {
            "messageId": f"{prefix}{index}",
            "sender_email": customer["contact_email"],
            "received_at": iso_z(now),
            "subject": (extra.get("subject") or "").strip() or f"Message from {customer['customer_name']}",
            "body": extra["body"].strip(),
        }


@dataclass
class MorningFeeds:
    """Parsed feeds for one morning run."""

    today: object
    customers: list
    invoices: list
    banks: list
    messages: list
    po_numbers: dict = field(default_factory=dict)
    source: str = "synthetic"


def load(today=None, extra_messages=(), now=None):
    rendered = render(today, extra_messages, now)
    invoices, banks, messages = parse_feeds(
        rendered["ar_text"], rendered["bank_text"], rendered["mail_text"]
    )
    return MorningFeeds(
        today=rendered["today"],
        customers=rendered["customers"],
        invoices=invoices,
        banks=banks,
        messages=messages,
        # parse_feeds keeps no purchase order; the copy-request reply needs it.
        po_numbers={
            row["invoice_number"]: row.get("po_number")
            for row in rendered["invoices"]
            if row.get("po_number")
        },
    )


def synthetic_mode():
    return os.getenv("FINPILOT_SYNTHETIC_DEMO") == "1" or os.getenv("HUB_TESTING") == "1"


def reset(user_id, *, row_prefix="DEMO-", mail_prefix="MAIL-DEMO-"):
    """Remove DEMO workspace rows so the morning run can be recorded again.

    Audit, usage, jobs, agent steps and the FinPilot Collect runs and drafts are kept.
    """
    if not synthetic_mode():
        raise PermissionError("Demo reset is only available in synthetic demo mode.")
    rows = row_prefix + "*"
    mail = mail_prefix + "*"
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        proposals = db.execute(
            "SELECT id, run_id FROM proposals "
            "WHERE json_extract(payload,'$.bank_transaction_id') GLOB ?", (rows,)
        ).fetchall()
        proposal_ids = [row["id"] for row in proposals]
        run_ids = sorted({row["run_id"] for row in proposals})
        removed = {}
        reservations = db.execute(
            "DELETE FROM reservations WHERE invoice_id GLOB ?", (rows,)
        ).rowcount
        for proposal_id in proposal_ids:
            reservations += db.execute(
                "DELETE FROM reservations WHERE proposal_id=?", (proposal_id,)
            ).rowcount
        removed["proposals"] = sum(
            db.execute("DELETE FROM proposals WHERE id=?", (proposal_id,)).rowcount
            for proposal_id in proposal_ids
        )
        removed["runs"] = sum(
            db.execute("DELETE FROM runs WHERE id=?", (run_id,)).rowcount for run_id in run_ids
        )
        removed["reservations"] = reservations
        removed["invoices"] = db.execute("DELETE FROM invoices WHERE id GLOB ?", (rows,)).rowcount
        removed["banks"] = db.execute("DELETE FROM banks WHERE id GLOB ?", (rows,)).rowcount
        removed["disputes"] = db.execute(
            "DELETE FROM disputes WHERE invoice_id GLOB ?", (rows,)
        ).rowcount
        removed["remittances"] = db.execute(
            "DELETE FROM remittances WHERE id GLOB ? OR id GLOB ?", (rows, mail)
        ).rowcount
        store.audit(db, user_id, "demo.reset", removed)
    return removed
