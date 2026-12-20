import hashlib
import json
import uuid

from fastapi import HTTPException

from app.models.ledger import ARInvoice, BankCredit, InvoiceStatus, MatchStatus
from app.services import store
from app.services.proposal_validator import DeterministicMatchingEngine


def create_run(invoices, banks, remittances, user_id):
    if len({i.invoice_number for i in invoices}) != len(invoices):
        raise HTTPException(422, "Invoice numbers must be unique within an import.")
    if len({b.transaction_id for b in banks}) != len(banks):
        raise HTTPException(422, "Duplicate bank references in upload.")
    currencies = {i.currency for i in invoices} | {b.currency for b in banks}
    if len(currencies) > 1:
        raise HTTPException(
            422,
            "Process one currency per reconciliation run. Cross-currency matching is not supported.",
        )
    payload = {
        "invoices": [i.model_dump(mode="json") for i in invoices],
        "bank_credits": [b.model_dump(mode="json") for b in banks],
        "remittances": [r.model_dump(mode="json") for r in remittances],
    }
    # Aging changes with the date; preserve the legacy zero value in the identity hash.
    # Reopening the same feeds tomorrow must not create a second reconciliation.
    fingerprint_payload = {
        **payload,
        "invoices": [{**i, "days_overdue": 0} for i in payload["invoices"]],
    }
    fingerprint = hashlib.sha256(
        json.dumps(fingerprint_payload, sort_keys=True).encode()
    ).hexdigest()
    run_id = "RUN-" + fingerprint[:20]
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute("SELECT payload FROM runs WHERE id=?", (run_id,)).fetchone()
        if existing:
            return json.loads(existing["payload"])
        for bank in banks:
            if db.execute("SELECT 1 FROM banks WHERE id=?", (bank.transaction_id,)).fetchone():
                raise HTTPException(
                    409,
                    f"Bank reference {bank.transaction_id} is already recorded. Resolve its existing proposal instead of importing it again.",
                )
        for inv in invoices:
            row = db.execute(
                "SELECT payload FROM invoices WHERE id=?", (inv.invoice_number,)
            ).fetchone()
            reserved = db.execute(
                "SELECT 1 FROM reservations WHERE invoice_id=?", (inv.invoice_number,)
            ).fetchone()
            if row:
                old = json.loads(row["payload"])
                if old.get("status") == "Settled" or reserved:
                    raise HTTPException(
                        409,
                        f"Invoice {inv.invoice_number} is settled or reserved by an existing proposal.",
                    )
                if old["customer_id"] != inv.customer_id or old["currency"] != inv.currency:
                    raise HTTPException(
                        409,
                        f"Invoice identity changed: {inv.invoice_number}. Review the source data.",
                    )
                if old.get("status") == "Disputed":
                    inv.status = InvoiceStatus.DISPUTED
            db.execute(
                "INSERT OR REPLACE INTO invoices VALUES(?,?)",
                (inv.invoice_number, inv.model_dump_json()),
            )
        for rem in remittances:
            db.execute(
                "INSERT OR REPLACE INTO remittances VALUES(?,?)",
                (rem.advice_id, rem.model_dump_json()),
            )
            if rem.has_dispute:
                for inv in invoices:
                    if (
                        inv.invoice_number in rem.invoice_numbers
                        or inv.customer_name.casefold() == rem.customer_name.casefold()
                    ):
                        dispute = {
                            "id": "DIS-" + uuid.uuid4().hex[:12],
                            "invoice_id": inv.invoice_number,
                            "customer_name": inv.customer_name,
                            "reason": rem.dispute_reason or "Customer dispute",
                            "state": "open",
                            "created_at": store.now(),
                            "created_by": user_id,
                            "remote_sync": "not_synced",
                        }
                        db.execute(
                            "INSERT INTO disputes VALUES(?,?,?,?)",
                            (dispute["id"], inv.invoice_number, "open", json.dumps(dispute)),
                        )
                        inv.status = InvoiceStatus.DISPUTED
                        db.execute(
                            "UPDATE invoices SET payload=? WHERE id=?",
                            (inv.model_dump_json(), inv.invoice_number),
                        )
        summary = DeterministicMatchingEngine.reconcile_batch(invoices, banks, remittances)
        output = summary.model_dump(mode="json")
        output.update(
            id=run_id,
            created_at=store.now(),
            created_by=user_id,
            currency=next(iter(currencies), "INR"),
            fingerprint=fingerprint,
        )
        for bank in banks:
            db.execute(
                "INSERT INTO banks VALUES(?,?)", (bank.transaction_id, bank.model_dump_json())
            )
        for proposal in output["proposals"]:
            state = (
                "dispute"
                if proposal["status"] == MatchStatus.DISPUTE_HOLD
                else "suspense"
                if proposal["status"] == MatchStatus.SUSPENSE
                else "pending"
            )
            proposal.update(state=state, run_id=run_id, created_at=output["created_at"])
            db.execute(
                "INSERT INTO proposals VALUES(?,?,?,?)",
                (proposal["proposal_id"], run_id, state, json.dumps(proposal)),
            )
            if state == "pending":
                for inv_id in proposal["applied_invoices"]:
                    db.execute(
                        "INSERT INTO reservations VALUES(?,?)", (inv_id, proposal["proposal_id"])
                    )
        db.execute(
            "INSERT INTO runs VALUES(?,?,?,?)",
            (run_id, output["created_at"], user_id, json.dumps(output)),
        )
        store.audit(
            db,
            user_id,
            "reconciliation.created",
            {"run_id": run_id, "invoices": len(invoices), "banks": len(banks)},
        )
        return output


def csv_models(bank_csv, invoice_csv):
    import csv
    import io

    inv_rows = list(csv.DictReader(io.StringIO(invoice_csv.strip())))
    bank_rows = list(csv.DictReader(io.StringIO(bank_csv.strip())))
    if not inv_rows or not {"invoice_id", "customer", "open_amount", "due_date"}.issubset(
        inv_rows[0]
    ):
        raise ValueError(
            "Invoice CSV requires invoice_id, customer, open_amount and due_date columns."
        )
    if not bank_rows or not {"ref", "payer", "amount", "date"}.issubset(bank_rows[0]):
        raise ValueError("Bank CSV requires ref, payer, amount and date columns.")
    invoices = [
        ARInvoice(
            invoice_number=r["invoice_id"],
            customer_id=r.get("customer_id")
            or "NAME-" + hashlib.sha256(r["customer"].strip().casefold().encode()).hexdigest()[:16],
            customer_name=r["customer"],
            amount_inr=r["open_amount"],
            due_date=r["due_date"],
            currency=r.get("currency") or "INR",
            account_manager=r.get("account_manager") or "Finance Team",
            netsuite_id=r.get("netsuite_id") or None,
            tds_rate=r.get("tds_rate") or None,
            tds_section=r.get("tds_section") or None,
        )
        for r in inv_rows
    ]
    banks = [
        BankCredit(
            transaction_id=r["ref"],
            credit_date=r["date"],
            amount_inr=r["amount"],
            raw_narration=r["payer"],
            utr_reference=r.get("utr_reference") or None,
            currency=r.get("currency") or "INR",
            customer_id=r.get("customer_id") or None,
        )
        for r in bank_rows
    ]
    return invoices, banks


def proposal(db, proposal_id):
    row = db.execute("SELECT payload FROM proposals WHERE id=?", (proposal_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Proposal not found.")
    return json.loads(row["payload"])


def save_proposal(db, p):
    db.execute(
        "UPDATE proposals SET state=?,payload=? WHERE id=?",
        (p["state"], json.dumps(p), p["proposal_id"]),
    )


def invoice(db, invoice_id):
    row = db.execute("SELECT payload FROM invoices WHERE id=?", (invoice_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Invoice not found.")
    return json.loads(row["payload"])


def ensure_clear(db, p):
    if not p["applied_invoices"] or p["status"] in {MatchStatus.DISPUTE_HOLD, MatchStatus.SUSPENSE}:
        raise HTTPException(409, "Resolve the dispute or suspense allocation before approval.")
    for inv_id in p["applied_invoices"]:
        inv = invoice(db, inv_id)
        if (
            inv["status"] in {"Disputed", "Settled"}
            or db.execute(
                "SELECT 1 FROM disputes WHERE invoice_id=? AND state='open'", (inv_id,)
            ).fetchone()
        ):
            raise HTTPException(409, "An invoice is settled or has an active dispute.")
        reserved = db.execute(
            "SELECT proposal_id FROM reservations WHERE invoice_id=?", (inv_id,)
        ).fetchone()
        if not reserved or reserved["proposal_id"] != p["proposal_id"]:
            raise HTTPException(409, "Invoice reservation no longer belongs to this proposal.")


def transition(proposal_id, action, user_id, note=""):
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        p = proposal(db, proposal_id)
        if action == "approve":
            if p["state"] == "approved":
                return p
            if p["state"] != "pending":
                raise HTTPException(409, "Only pending proposals can be approved.")
            ensure_clear(db, p)
            p.update(state="approved", approved=True, approved_by=user_id, approved_at=store.now())
        elif action == "reject":
            if p["state"] not in {"pending", "approved", "suspense", "dispute"}:
                raise HTTPException(409, "This proposal cannot be rejected.")
            if not note.strip():
                raise HTTPException(422, "A rejection reason is required.")
            p.update(state="rejected", approved=False, review_note=note)
            db.execute("DELETE FROM reservations WHERE proposal_id=?", (proposal_id,))
        else:
            raise HTTPException(422, "Unknown action.")
        save_proposal(db, p)
        store.audit(db, user_id, "proposal." + action, {"proposal_id": proposal_id, "note": note})
        return p


def post(proposal_id, user_id):
    from app.services import netsuite

    # Commit the claim before the external call. A timeout keeps reservations and requires review.
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        p = proposal(db, proposal_id)
        if p["state"] == "posted":
            return p
        if p["state"] != "approved":
            raise HTTPException(409, "Proposal must be approved and not already posting.")
        ensure_clear(db, p)
        invoices = [invoice(db, i) for i in p["applied_invoices"]]
        try:
            netsuite.validate_post(p, invoices)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        p.update(state="posting", posting_started_at=store.now())
        save_proposal(db, p)
        store.audit(db, user_id, "posting.started", {"proposal_id": proposal_id})
    try:
        result = netsuite.post_proposal(p, invoices)
    except Exception as exc:
        with store.connect() as db:
            p.update(state="posting_failed", posting_error=str(exc))
            save_proposal(db, p)
            store.audit(
                db, user_id, "posting.failed", {"proposal_id": proposal_id, "error": str(exc)}
            )
        raise HTTPException(502, str(exc)) from exc
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        p.update(state="posted", posted_by=user_id, posted_at=store.now(), **result)
        save_proposal(db, p)
        for inv in invoices:
            inv.update(status="Settled", payment_id=result["ns_id"])
            db.execute(
                "UPDATE invoices SET payload=? WHERE id=?", (json.dumps(inv), inv["invoice_number"])
            )
        store.audit(db, user_id, "posting.confirmed", {"proposal_id": proposal_id, **result})
    return p
