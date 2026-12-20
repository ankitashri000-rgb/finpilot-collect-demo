"""Select the bundled morning dataset or the read-only Azure SQL mock Creatio feed."""

import json
import os
from datetime import UTC, datetime

from fastapi import HTTPException
from pydantic import ValidationError

from app.models.ledger import ARInvoice, BankCredit, aging_today
from app.services import creatio, demo_data
from app.services.ingest import parse_mailbox

CREATIO_MOCK = "creatio"
CREATIO_ROW_PREFIX = "CREATIO-MOCK-"
CREATIO_MAIL_PREFIX = "MAIL-CREATIO-MOCK-"


def active_source():
    return CREATIO_MOCK if os.getenv("USE_CREATIO_DATA") == "1" else "synthetic"


def get_invoices(today=None):
    if active_source() != CREATIO_MOCK:
        return demo_data.load(today=today).invoices
    invoices = []
    for deal in creatio.read_deals(strict=True):
        number = deal["invoice_number"]
        if not number or not number.strip():
            raise ValueError("The mock Creatio feed contains an invoice without a document number.")
        invoices.append(ARInvoice(
            invoice_number=CREATIO_ROW_PREFIX + number,
            customer_id=deal["customer_id"],
            customer_name=deal["customer_name"],
            amount_inr=deal["amount"],
            due_date=deal["due_date"],
            currency=deal["currency"],
        ))
    if any(invoice.currency != "INR" for invoice in invoices):
        raise ValueError("The mock Creatio feed must contain only INR invoices.")
    if len({invoice.invoice_number for invoice in invoices}) != len(invoices):
        raise ValueError("The mock Creatio feed contains duplicate invoice numbers.")
    return invoices


def get_bank_credits():
    if active_source() != CREATIO_MOCK:
        return demo_data.load().banks
    # BankCredits does not carry currency. This mock feed contains INR rows only.
    banks = [
        BankCredit(
            transaction_id=CREATIO_ROW_PREFIX + credit["credit_id"],
            bank_name="Mock Creatio bank feed",
            credit_date=credit["credit_date"],
            amount_inr=credit["amount"],
            raw_narration=f"Creatio mock bank reference {credit['reference']}",
            utr_reference=credit["reference"],
            customer_id=credit["customer_id"],
        )
        for credit in creatio.read_bank_credits(strict=True)
    ]
    if len({bank.transaction_id for bank in banks}) != len(banks):
        raise ValueError("The mock Creatio feed contains duplicate bank credit IDs.")
    return banks


def _creatio_customers(invoices):
    customers = {}
    for invoice in invoices:
        if invoice.customer_id not in customers:
            customers[invoice.customer_id] = {
                "customer_id": invoice.customer_id,
                "customer_name": invoice.customer_name,
                "contact_name": "Mock customer contact",
                "contact_email": f"customer-{len(customers) + 1}@creatio.example.invalid",
                "account_manager": invoice.account_manager,
            }
    return list(customers.values())


def get_customers():
    if active_source() != CREATIO_MOCK:
        return demo_data.customers()
    return _creatio_customers(get_invoices())


def load_morning(today=None, extra_messages=()):
    if active_source() != CREATIO_MOCK:
        return demo_data.load(today=today, extra_messages=extra_messages)
    today = today or aging_today()
    try:
        invoices = get_invoices()
        banks = get_bank_credits()
        if len(invoices) > 200 or len(banks) > 200:
            raise ValueError("Mock Creatio supports at most 200 invoices and 200 bank credits per run.")
    except ValidationError:
        raise HTTPException(503, "The Creatio mock feed contains invalid invoices or bank credits.") from None
    except ValueError as exc:
        raise HTTPException(503, str(exc)) from None
    customers = _creatio_customers(invoices)
    mailbox = list(demo_data.render_extra_messages(
        customers, extra_messages, datetime.now(UTC), prefix=CREATIO_MAIL_PREFIX,
    ))
    messages = parse_mailbox(json.dumps(mailbox))
    return demo_data.MorningFeeds(today, customers, invoices, banks, messages, source=CREATIO_MOCK)


def health():
    source = active_source()
    if source == CREATIO_MOCK:
        healthy, message = creatio.health_check()
    else:
        healthy, message = True, "Synthetic demo data ready"
    return {"source": source, "healthy": healthy, "message": message}
