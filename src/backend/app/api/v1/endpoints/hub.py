import asyncio
import io
import json
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Body, Depends, File, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.config import default_token_limit
from app.dependencies.auth import (
    get_current_user,
    require_admin,
    require_controller,
    require_operator,
)
from app.dependencies.auth import (
    login as authenticate,
)
from app.models.ledger import aging_today, invoice_days_overdue
from app.services import agent, integrations, netsuite, store, workspace
from app.services.ingest import parse_feeds
from app.services.invoice_filters import InvoiceImportFilters, select_invoices

router = APIRouter()


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=200)


@router.post("/auth/login")
def login(body: Login, request: Request, response: Response):
    result = authenticate(
        body.username, body.password, request.client.host if request.client else "unknown"
    )
    response.set_cookie(
        "crh_session",
        result["token"],
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="strict",
        max_age=28800,
    )
    return result


@router.get("/auth/me")
def me(user=Depends(get_current_user)):
    return {k: v for k, v in user.items() if k != "password"}


@router.post("/auth/logout")
def logout(request: Request, response: Response, user=Depends(get_current_user)):
    import hashlib

    token = request.headers.get("Authorization", "").removeprefix("Bearer ") or request.cookies.get(
        "crh_session", ""
    )
    with store.connect() as db:
        db.execute(
            "DELETE FROM sessions WHERE token=?", (hashlib.sha256(token.encode()).hexdigest(),)
        )
    response.delete_cookie("crh_session")
    return {"success": True}


def portfolio(user, currency=None):
    as_of = aging_today()
    invoices = [
        {**i, "days_overdue": invoice_days_overdue(i["due_date"], i["status"], as_of)}
        for i in store.objects("invoices")
    ]
    if user["role"] == "sales_am":
        invoices = [
            i
            for i in invoices
            if i["account_manager"].casefold() in {user["id"].casefold(), user["name"].casefold()}
        ]
    if currency:
        invoices = [i for i in invoices if i["currency"] == currency]
    ids = {i["invoice_number"] for i in invoices}
    proposals = [
        p
        for p in store.objects("proposals")
        if (not currency or p["currency"] == currency)
        and (
            user["role"] != "sales_am"
            or (p["applied_invoices"] and set(p["applied_invoices"]) <= ids)
        )
    ]
    disputes = [d for d in store.objects("disputes") if d["invoice_id"] in ids]
    totals = {"outstanding": "0", "posted_cash": "0", "suspense": "0"}
    grouped = {}
    for code in {i["currency"] for i in invoices} | {p["currency"] for p in proposals}:
        grouped[code] = {
            "outstanding": str(
                sum(
                    (
                        Decimal(i["amount_inr"])
                        for i in invoices
                        if i["currency"] == code and i["status"] != "Settled"
                    ),
                    Decimal(0),
                )
            ),
            "posted_cash": str(
                sum(
                    (
                        Decimal(p["net_cash_applied_inr"])
                        for p in proposals
                        if p["currency"] == code and p["state"] == "posted"
                    ),
                    Decimal(0),
                )
            ),
            "suspense": str(
                sum(
                    (
                        Decimal(p["gross_matched_inr"])
                        for p in proposals
                        if p["currency"] == code and p["state"] == "suspense"
                    ),
                    Decimal(0),
                )
            ),
        }
    if currency:
        totals = grouped.get(currency, totals)
    return {
        "aging_as_of": as_of.isoformat(),
        "aging_timezone": "UTC",
        "invoices": invoices,
        "proposals": proposals,
        "disputes": disputes,
        "totals": totals,
        "currencies": grouped,
        "remittances": [r for r in store.objects("remittances") if set(r["invoice_numbers"]) & ids],
    }


@router.get("/workspace")
def get_workspace(currency: str | None = None, user=Depends(get_current_user)):
    data = portfolio(user, currency)
    with store.connect() as db:
        rows = db.execute(
            "SELECT * FROM jobs WHERE user_id=? ORDER BY created_at DESC LIMIT 20", (user["id"],)
        ).fetchall()
    for row in rows:
        payload = json.loads(row["payload"])
        if not currency or payload.get("currency") == currency:
            data["latest_job"] = {
                "job_id": row["id"],
                "state": row["state"],
                "briefing": payload.get("briefing"),
                "error": payload.get("error"),
            }
            break
    return data


class Feeds(BaseModel):
    arData: str = Field(default="", max_length=60000)
    bankData: str = Field(default="", max_length=60000)
    mailData: str = Field(default="", max_length=60000)


def check_budget(user):
    with store.connect() as db:
        used = db.execute(
            "SELECT COALESCE(SUM(total_tokens),0) FROM usage_events WHERE user_id=? AND substr(created_at,1,7)=?",
            (user["id"], store.now()[:7]),
        ).fetchone()[0]
        active = db.execute(
            "SELECT count(*) FROM jobs WHERE user_id=? AND state IN ('queued','running')",
            (user["id"],),
        ).fetchone()[0]
    if used + active * 20000 + 20000 > user.get("token_limit", default_token_limit()):
        raise HTTPException(429, "Monthly token budget is insufficient for another run.")
    if active:
        raise HTTPException(
            409, "Your reconciliation agent is already running. Wait for it to finish."
        )


@router.post("/reconcile/run", status_code=202)
async def start(body: Feeds, user=Depends(require_operator)):
    if not body.arData.strip():
        raise HTTPException(
            422,
            "Stage AR invoices first. Import from NetSuite, stage saved open invoices, or upload an invoice feed in Data Ingestion.",
        )
    if not body.bankData.strip():
        raise HTTPException(
            422,
            "Stage bank credit receipts before running reconciliation. You can use Copilot to review invoices without bank receipts.",
        )
    try:
        invoices, banks, messages = parse_feeds(body.arData, body.bankData, body.mailData)
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_context=False, include_url=False)[0]
        feed = "AR invoice" if exc.title == "ARInvoice" else "Bank credit"
        field = " ".join(str(part).replace("_", " ") for part in error["loc"])
        raise HTTPException(422, f"Check the {feed} feed: {field} — {error['msg']}.") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not banks:
        raise HTTPException(
            422, "Stage at least one bank credit receipt before running reconciliation."
        )
    check_budget(user)
    job_id = "AGENT-" + uuid.uuid4().hex[:16]
    with store.connect() as db:
        db.execute(
            "INSERT INTO jobs VALUES(?,?,?,?,?)",
            (
                job_id,
                user["id"],
                "queued",
                store.now(),
                json.dumps({"currency": invoices[0].currency}),
            ),
        )
        store.audit(db, user["id"], "agent.queued", {"job_id": job_id})
    task = asyncio.create_task(agent.reconcile(job_id, user["id"], invoices, banks, messages))
    # Retain task references and record interruption on the next process startup.
    from app.main import running_tasks

    running_tasks.add(task)
    task.add_done_callback(running_tasks.discard)
    return {"job_id": job_id, "state": "queued"}


@router.get("/reconcile/jobs/{job_id}")
def job(job_id: str, user=Depends(get_current_user)):
    with store.connect() as db:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row or (row["user_id"] != user["id"] and user["role"] != "admin"):
            raise HTTPException(404, "Run not found.")
        steps = [
            {"timestamp": r["created_at"], "tool": r["tool"], "details": json.loads(r["payload"])}
            for r in db.execute(
                "SELECT * FROM agent_steps WHERE job_id=? ORDER BY created_at", (job_id,)
            )
        ]
        usage = db.execute(
            "SELECT sum(input_tokens) AS input_tokens,sum(output_tokens) AS output_tokens,sum(total_tokens) AS total_tokens FROM usage_events WHERE run_id=?",
            (job_id,),
        ).fetchone()
    return dict(
        job_id=job_id,
        state=row["state"],
        **json.loads(row["payload"]),
        steps=steps,
        usage=dict(usage),
    )


class Approval(BaseModel):
    proposal_ids: list[str] = Field(min_length=1, max_length=100)
    post: bool = False
    confirm: bool = False


@router.post("/reconcile/approve-and-post")
def approve(body: Approval, user=Depends(require_controller)):
    if body.post and not body.confirm:
        raise HTTPException(422, "Explicit confirmation of the financial write is required.")
    results = []
    for proposal_id in body.proposal_ids:
        p = workspace.transition(proposal_id, "approve", user["id"])
        if body.post:
            p = workspace.post(proposal_id, user["id"])
        results.append(p)
    return {"proposals": results, "posted": body.post}


class Rejection(BaseModel):
    proposal_id: str
    note: str = Field(min_length=5, max_length=2000)


@router.post("/reconcile/reject")
def reject(body: Rejection, user=Depends(require_controller)):
    return workspace.transition(body.proposal_id, "reject", user["id"], body.note)


class TreasuryQuestion(BaseModel):
    delay_days: int = Field(default=3, ge=1, le=7)


@router.post("/treasury/briefing")
async def treasury_briefing(body: TreasuryQuestion, user=Depends(require_controller)):
    check_budget(user)
    try:
        return await agent.treasury_briefing(user, body.delay_days)
    except ValueError as exc:
        raise HTTPException(502, str(exc)) from exc


class Question(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=3000)
    customer_id: str | None = None
    currency: str | None = None


@router.post("/copilot")
async def chat(body: Question, user=Depends(get_current_user)):
    check_budget(user)
    context = portfolio(user, body.currency)
    context["selected_currency"] = body.currency
    context["customer_scope"] = body.customer_id
    if body.customer_id:
        context["invoices"] = [
            i for i in context["invoices"] if i["customer_id"] == body.customer_id
        ]
        ids = {i["invoice_number"] for i in context["invoices"]}
        for key in ["proposals", "disputes", "remittances"]:
            context[key] = [
                r
                for r in context[key]
                if r.get("invoice_id") in ids
                or set(r.get("applied_invoices", r.get("invoice_numbers", []))) & ids
            ]
        context.pop("totals", None)
        context.pop("currencies", None)
    if not body.customer_id:
        from app.api.v1.endpoints.payment_cases import analytics

        context["supplier_payment_analytics"] = analytics(user, body.currency)
    try:
        answer = await agent.copilot(user, body.question, context)
    except ValueError as exc:
        raise HTTPException(502, str(exc)) from exc
    with store.connect() as db:
        store.audit(db, user["id"], "copilot.answered", {"customer_id": body.customer_id})
    return {"answer": answer}


@router.get("/integrations")
def config(user=Depends(require_admin)):
    return integrations.public()


class IntegrationUpdate(BaseModel):
    values: dict[str, str | None]


@router.post("/integrations")
def save_config(body: IntegrationUpdate, user=Depends(require_admin)):
    try:
        result = integrations.update(body.values)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    with store.connect() as db:
        store.audit(db, user["id"], "integration.updated", {"fields": list(body.values)})
    return result


@router.post("/integrations/test")
async def test_config(user=Depends(require_admin)):
    response = await provider_test(user)
    return response


async def provider_test(user):
    from app.services import provider

    try:
        result = await provider.call(
            user["id"],
            None,
            "connection_test",
            [{"role": "user", "content": "Reply with the word connected."}],
        )
        return {
            "ai_connected": bool(provider.output_text(result)),
            "netsuite": netsuite.connection_status(),
        }
    except ValueError as exc:
        raise HTTPException(502, str(exc)) from exc


@router.post("/ingestion/netsuite")
def import_netsuite(
    body: Annotated[InvoiceImportFilters | None, Body()] = None,
    user=Depends(require_operator),
):
    body = body or InvoiceImportFilters()
    try:
        source_rows = netsuite.fetch_invoice_records()
        rows, matched_count = select_invoices(source_rows, body)
        from app.models.ledger import ARInvoice

        invs = [
            ARInvoice(
                invoice_number=r["invoice_number"],
                customer_id=str(r["customer_id"]),
                customer_name=r["customer_name"],
                amount_inr=r["open_amount"],
                due_date=r["due_date"],
                currency=r["currency"],
                netsuite_id=str(r["id"]) if r.get("source") != "quickstart" else None,
            )
            for r in rows
        ]
        if not body.preview:
            for currency in sorted({i.currency for i in invs}):
                workspace.create_run(
                    [i for i in invs if i.currency == currency], [], [], user["id"]
                )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            503, "NetSuite invoice import failed. Check the account and read permissions."
        ) from exc
    with store.connect() as db:
        store.audit(
            db,
            user["id"],
            "netsuite.previewed" if body.preview else "netsuite.imported",
            {
                "count": len(invs),
                "source": netsuite.read_source(),
                "filters": body.model_dump(mode="json"),
                "matched_count": matched_count,
                "scanned_count": len(source_rows),
            },
        )
    return {
        "invoices": [i.model_dump(mode="json") for i in invs],
        "count": len(invs),
        "source": netsuite.read_source(),
        "preview": body.preview,
        "matched_count": matched_count,
        "scanned_count": len(source_rows),
        "truncated": matched_count > len(invs),
        "filters": body.model_dump(mode="json"),
        "filter_scope": "Applied in the Hub after reading source pages, before ledger import.",
        "totals_by_currency": {
            code: str(sum((i.amount_inr for i in invs if i.currency == code), Decimal(0)))
            for code in sorted({i.currency for i in invs})
        },
    }


@router.post("/ingestion/parse")
async def parse_upload(file: UploadFile = File(...), user=Depends(require_operator)):
    data = await file.read(2_000_001)
    if len(data) > 2_000_000:
        raise HTTPException(413, "File exceeds 2 MB.")
    name = (file.filename or "").lower()
    if name.endswith(".xlsx"):
        import zipfile

        from openpyxl import load_workbook

        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if sum(i.file_size for i in z.infolist()) > 10_000_000:
                    raise ValueError("Expanded workbook is too large.")
            book = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
            sheet = book.active
            rows = sheet.iter_rows(values_only=True)
            headers = next(rows)
            output = []
            for index, row in enumerate(rows):
                if index >= 500:
                    raise ValueError("Workbook exceeds 500 records.")
                output.append(dict(zip([str(h) for h in headers], row, strict=False)))
            book.close()
            text = json.dumps(output, default=str)
        except Exception as exc:
            raise HTTPException(422, "Invalid or oversized Excel workbook.") from exc
    elif name.endswith((".json", ".csv", ".txt", ".eml")):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeError as exc:
            raise HTTPException(422, "Use a UTF-8 file.") from exc
    else:
        raise HTTPException(422, "Use JSON, CSV, TXT, EML or XLSX.")
    return {"text": text, "filename": file.filename}


@router.get("/audit")
def audit(user=Depends(require_controller)):
    with store.connect() as db:
        return [
            {
                "timestamp": r["created_at"],
                "user_id": r["user_id"],
                "action": r["action"],
                "details": json.loads(r["payload"]),
            }
            for r in db.execute("SELECT * FROM audit ORDER BY created_at DESC LIMIT 500")
        ]


@router.get("/usage")
def usage(user=Depends(get_current_user)):
    with store.connect() as db:
        rows = [
            dict(r)
            for r in db.execute(
                "SELECT * FROM usage_events WHERE user_id=? ORDER BY created_at DESC LIMIT 200",
                (user["id"],),
            )
        ]
    with store.connect() as db:
        month = [
            dict(r)
            for r in db.execute(
                "SELECT * FROM usage_events WHERE user_id=? AND substr(created_at,1,7)=?",
                (user["id"], store.now()[:7]),
            )
        ]
    inputs = sum(r["input_tokens"] or 0 for r in month)
    outputs = sum(r["output_tokens"] or 0 for r in month)
    a = integrations.settings.get("INPUT_PRICE_PER_MILLION")
    b = integrations.settings.get("OUTPUT_PRICE_PER_MILLION")
    cost = (
        str((Decimal(str(a)) * inputs + Decimal(str(b)) * outputs) / Decimal(1000000))
        if a is not None and b is not None
        else None
    )
    return {
        "input_tokens": inputs,
        "output_tokens": outputs,
        "total_tokens": sum(r["total_tokens"] or 0 for r in month),
        "cached_tokens": sum(r["cached_tokens"] or 0 for r in month),
        "unknown_usage_calls": sum(r["total_tokens"] is None for r in month),
        "requests": len(month),
        "token_limit": user.get("token_limit", default_token_limit()),
        "estimated_cost": cost,
        "cost_note": "Estimate using configured rates; verify Azure billing. Cached-token discounts are not modeled."
        if cost
        else "Pricing not configured; no cost estimate is shown.",
        "history": rows,
    }


@router.get("/sample")
def sample(user=Depends(require_operator)):
    root = Path(__file__).resolve().parents[6]
    # The explicitly labeled sample has no real ERP internal IDs.
    return json.loads((root / "prototype/sample_data/agent-demo.json").read_text())
