import csv
import io
import json
from datetime import UTC, date, datetime

from app.models.ledger import ARInvoice, BankCredit


def records(text, keys):
    if not text or not text.strip():
        return []
    try:
        value = json.loads(text)
        if isinstance(value, dict):
            for key in keys:
                if key in value:
                    value = value[key]
                    break
        if not isinstance(value, list):
            raise ValueError("Expected a JSON array or a named feed array.")
        if any(not isinstance(row, dict) for row in value):
            raise ValueError("Each invoice or bank feed record must be a JSON object.")
        return value
    except json.JSONDecodeError:
        result = list(csv.DictReader(io.StringIO(text.strip().lstrip("\ufeff"))))
        if not result:
            raise ValueError("The feed contains no records.") from None
        return result


def parse_feeds(ar_text, bank_text, mail_text):
    invoices = []
    for row in records(ar_text, ["invoices", "netsuiteArAging"]):

        def get(*names, default=None, row=row):
            return next(
                (row[k] for k in names if row.get(k) is not None and row.get(k) != ""), default
            )

        name = get("customer_name", "customer")
        inv = ARInvoice(
            invoice_number=get("invoice_number", "invoiceNo", "invoice_id"),
            customer_id=str(
                get("customer_id", "netsuiteCustomerId", "netsuiteId", default=name or "")
            ),
            customer_name=name,
            amount_inr=get("amount_inr", "amountDue", "open_amount", "grossAmount", "amount"),
            due_date=str(get("due_date", "dueDate", default=date.today().isoformat()))[:10],
            currency=get("currency", default="INR"),
            account_manager=get("account_manager", "accountManager", "am", default="Finance Team"),
            netsuite_id=get("netsuite_id"),
            tds_rate=get("tds_rate"),
            tds_section=get("tds_section"),
            status="Disputed" if get("dispute", default=False) is True else "Open",
        )
        invoices.append(inv)
    currencies = {i.currency for i in invoices}
    if len(currencies) > 1:
        raise ValueError("Run reconciliation for one currency at a time.")
    banks = []
    for row in records(bank_text, ["bank_credits", "bankCreditReceipts"]):

        def get(*names, default=None, row=row):
            return next(
                (row[k] for k in names if row.get(k) is not None and row.get(k) != ""), default
            )

        banks.append(
            BankCredit(
                transaction_id=get("transaction_id", "txnId", "ref"),
                bank_name=get("bank_name", "bankAccount", default="Bank"),
                credit_date=str(
                    get("credit_date", "valueDate", "date", default=date.today().isoformat())
                )[:10],
                amount_inr=get("amount_inr", "depositCredit", "amount"),
                raw_narration=get(
                    "raw_narration", "narration", "payer", default="Unidentified receipt"
                ),
                utr_reference=get("utr_reference", "referenceNo"),
                currency=get("currency", default=next(iter(currencies), "INR")),
                customer_id=get("customer_id"),
            )
        )
    messages = parse_mailbox(mail_text)
    if not invoices:
        raise ValueError(
            "The AR feed has no invoices. Import from NetSuite, stage saved open invoices, or upload an invoice feed in Data Ingestion."
        )
    if len(invoices) > 200 or len(banks) > 200 or len(messages) > 30:
        raise ValueError("Pilot limit: 200 invoices, 200 credits and 30 messages per run.")
    if len({i.invoice_number for i in invoices}) != len(invoices):
        raise ValueError("Duplicate invoice numbers in feed.")
    if len({b.transaction_id for b in banks}) != len(banks):
        raise ValueError("Duplicate bank references in feed.")
    return invoices, banks, messages


def parse_mailbox(mail_text):
    messages = []
    if mail_text and mail_text.strip():
        try:
            raw = json.loads(mail_text)
        except json.JSONDecodeError:
            raw = [{"body": mail_text}]
        if isinstance(raw, dict):
            raw = raw.get("mailboxCommunications", raw.get("messages", [raw]))
        if not isinstance(raw, list):
            raise ValueError("Mailbox data must be a message array or email text.")
        for index, row in enumerate(raw):
            if isinstance(row, str):
                row = {"body": row}
            if not isinstance(row, dict):
                raise ValueError("Each mailbox record must be a message object or text.")
            messages.append(
                {
                    "source_id": str(
                        row.get("messageId") or row.get("advice_id") or f"MAIL-{index + 1}"
                    ),
                    "sender_email": row.get("from")
                    or row.get("sender_email")
                    or "unknown@example.invalid",
                    "received_at": row.get("received_at") or datetime.now(UTC).isoformat(),
                    "body": str(row.get("body") or row.get("text") or ""),
                    "subject": str(row.get("subject") or ""),
                }
            )
    return messages
