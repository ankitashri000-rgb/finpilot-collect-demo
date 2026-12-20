"""Authenticated supplier-payment case workflow."""

import asyncio
import csv
import hashlib
import io
import json
import uuid
from datetime import date
from decimal import Decimal
from time import monotonic
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, ValidationError

from app.api.v1.endpoints.hub import check_budget
from app.dependencies.auth import require_controller, require_operator
from app.services import agent, store
from app.services import payment_cases as cases

router = APIRouter(prefix="/payment-cases")


class Version(BaseModel):
    version: int = Field(ge=0)


class Verification(Version):
    run_id: str


class Decision(Verification):
    action: Literal["hold", "approve"]
    reason: str = Field(min_length=5, max_length=1000, pattern=r"\S")


class Receipt(BaseModel):
    transaction_id: str = Field(min_length=1, max_length=80)
    reference: str
    customer: str
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    currency: Literal["INR"]
    value_date: date
    status: Literal["pending", "settled"]


def identifier():
    return uuid.uuid4().hex


def data(row):
    return {**dict(row), "payload": json.loads(row["payload"])}


def load_case(db, case_id, user, version=None):
    case, evidence = cases.analysis_context(db, case_id)
    if case is None or (user["role"] == "collections" and case["created_by"] != user["id"]):
        raise HTTPException(404, "Payment case not found.")
    if version is not None:
        if case["version"] != version:
            raise HTTPException(409, "The evidence changed. Refresh the case and retry.")
        if case["status"] == "approved":
            raise HTTPException(409, "This case already has a recorded approval.")
    return case, evidence


def add_evidence(db, case, kind, payload, user_id):
    version = case["version"] + 1
    evidence_id = identifier()
    status = case["status"]
    if kind in ("agreement", "invoice"):
        status = "draft"
    elif kind == "verified_terms":
        status = "verified"
    elif status == "hold":
        status = "verified"
    db.execute(
        "INSERT INTO payment_evidence VALUES(?,?,?,?,?,?,?)",
        (evidence_id, case["id"], version, kind, store.now(), user_id, json.dumps(payload)),
    )
    db.execute(
        "UPDATE payment_cases SET version=?,status=? WHERE id=?", (version, status, case["id"])
    )
    store.audit(
        db,
        user_id,
        "payment.evidence_added",
        {
            "case_id": case["id"],
            "evidence_id": evidence_id,
            "version": version,
            "kind": kind,
        },
    )
    return {"version": version, "evidence_id": evidence_id}


def latest_rows(db, table, case_id):
    order = "created_at" if table == "payment_runs" else "decided_at"
    return [
        data(row)
        for row in db.execute(
            f"SELECT * FROM {table} WHERE case_id=? ORDER BY {order},id", (case_id,)
        )
    ]


def add_provider_usage(db, run):
    run["provider_usage"] = [
        dict(row)
        for row in db.execute(
            "SELECT purpose,model,response_id,input_tokens,output_tokens,total_tokens,latency_ms,error "
            "FROM usage_events WHERE run_id=? ORDER BY created_at",
            (run["id"],),
        )
    ]
    return run


def detail(db, case_id, user, *, export=False):
    case, evidence = load_case(db, case_id, user)
    runs = latest_rows(db, "payment_runs", case_id)
    decisions = latest_rows(db, "payment_decisions", case_id)
    if export:
        for run in runs:
            add_provider_usage(db, run)
    return {
        "case": dict(case),
        "cash_snapshot": cases.DEMO,
        "evidence": [
            {key: value for key, value in row.items() if key != "units"} for row in evidence
        ],
        "runs": runs,
        "decisions": decisions,
    }


@router.post("", status_code=201)
def create(user=Depends(require_operator)):
    case_id = identifier()
    with store.connect() as db:
        db.execute(
            "INSERT INTO payment_cases VALUES(?,?,?,?,?)",
            (case_id, user["id"], store.now(), 0, "draft"),
        )
        store.audit(db, user["id"], "payment.case_created", {"case_id": case_id})
        return detail(db, case_id, user)


@router.get("")
def listing(user=Depends(require_operator)):
    with store.connect() as db:
        return [
            dict(row)
            for row in db.execute(
                "SELECT * FROM payment_cases WHERE (? != 'collections' OR created_by=?) "
                "ORDER BY created_at DESC LIMIT 50",
                (user["role"], user["id"]),
            )
        ]


@router.get("/{case_id}")
def get_case(case_id: str, user=Depends(require_operator)):
    with store.connect() as db:
        return detail(db, case_id, user)


@router.post("/{case_id}/documents")
async def upload(
    case_id: str,
    version: int = Form(...),
    kind: Literal["agreement", "invoice"] = Form(...),
    file: UploadFile = File(...),
    user=Depends(require_operator),
):
    with store.connect() as db:
        load_case(db, case_id, user, version)
    try:
        payload = await asyncio.to_thread(
            cases.read_document, file.filename or "", await file.read(2_000_001)
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        case, evidence = load_case(db, case_id, user, version)
        previous = cases.current(evidence, kind)
        if previous and previous["sha256"] == payload["sha256"]:
            return {"version": version, "evidence_id": previous["id"]}
        return add_evidence(db, case, kind, payload, user["id"])


async def run_agent(run_id, kind, user_id, evidence):
    trace = []
    with store.connect() as db:
        db.execute("UPDATE payment_runs SET state='running' WHERE id=?", (run_id,))

    def log(name, inputs, outputs, evidence_ids, started):
        trace.append(
            {
                "tool": name,
                "inputs": inputs,
                "outputs": outputs,
                "evidence_ids": evidence_ids,
                "status": "complete",
                "timestamp": store.now(),
                "duration_ms": round((monotonic() - started) * 1000, 2),
            }
        )
        with store.connect() as db:
            db.execute(
                "UPDATE payment_runs SET payload=? WHERE id=?",
                (json.dumps({"trace": trace}), run_id),
            )

    try:
        async with agent._slot:
            operation = cases.extract if kind == "extract" else cases.analyze
            result = await operation(user_id, run_id, evidence, log)
        state = "complete"
    except Exception as exc:
        state = "failed"
        result = {
            "error": str(exc)
            if isinstance(exc, ValueError)
            else "The agent run failed. Retry the run."
        }
    with store.connect() as db:
        db.execute(
            "UPDATE payment_runs SET state=?,completed_at=?,payload=? WHERE id=?",
            (state, store.now(), json.dumps({**result, "trace": trace}), run_id),
        )
        store.audit(db, user_id, f"payment.{kind}.{state}", {"run_id": run_id})


def start(case_id, version, kind, user):
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        _, evidence = load_case(db, case_id, user, version)
        existing = db.execute(
            "SELECT * FROM payment_runs WHERE case_id=? AND version=? AND kind=? "
            "AND state IN ('queued','running','complete') ORDER BY created_at DESC LIMIT 1",
            (case_id, version, kind),
        ).fetchone()
        if existing:
            return data(existing)
        if kind == "extract" and any(
            not cases.current(evidence, name) for name in ("agreement", "invoice")
        ):
            raise HTTPException(422, "Upload the agreement and invoice before extraction.")
        if kind == "analyze" and not verified_current(evidence):
            raise HTTPException(422, "Verify the extracted supplier terms before analysis.")
        check_budget(user)
        run_id = identifier()
        db.execute(
            "INSERT INTO payment_runs VALUES(?,?,?,?,?,?,?,?)",
            (run_id, case_id, version, kind, "queued", store.now(), None, "{}"),
        )
        row = db.execute("SELECT * FROM payment_runs WHERE id=?", (run_id,)).fetchone()
    from app.main import running_tasks

    task = asyncio.create_task(run_agent(run_id, kind, user["id"], evidence))
    running_tasks.add(task)
    task.add_done_callback(running_tasks.discard)
    return data(row)


def verified_current(evidence):
    verification = cases.current(evidence, "verified_terms")
    return verification and all(
        cases.current(evidence, kind)["id"] == verification["documents"][kind]
        for kind in ("agreement", "invoice")
    )


@router.post("/{case_id}/extract", status_code=202)
async def extract(case_id: str, body: Version, user=Depends(require_operator)):
    return start(case_id, body.version, "extract", user)


@router.post("/{case_id}/analyze", status_code=202)
async def analyze(case_id: str, body: Version, user=Depends(require_operator)):
    return start(case_id, body.version, "analyze", user)


def find_run(db, case_id, run_id):
    run = db.execute(
        "SELECT * FROM payment_runs WHERE case_id=? AND id=?", (case_id, run_id)
    ).fetchone()
    if run is None:
        raise HTTPException(404, "Case run not found.")
    return data(run)


@router.get("/{case_id}/runs/{run_id}")
def run_detail(case_id: str, run_id: str, user=Depends(require_operator)):
    with store.connect() as db:
        load_case(db, case_id, user)
        return find_run(db, case_id, run_id)


@router.post("/{case_id}/verify-terms")
def verify(case_id: str, body: Verification, user=Depends(require_operator)):
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        case, evidence = load_case(db, case_id, user, body.version)
        run = find_run(db, case_id, body.run_id)
        if run["version"] != body.version or run["kind"] != "extract" or run["state"] != "complete":
            raise HTTPException(409, "Select the current completed document extraction.")
        extracted = run["payload"]
        if not extracted["terms"]:
            raise HTTPException(422, "Resolve the cited evidence issues before verifying terms.")
        return add_evidence(
            db,
            case,
            "verified_terms",
            {
                "terms": extracted["terms"],
                "citations": extracted["citations"],
                "run_id": run["id"],
                "documents": {
                    kind: cases.current(evidence, kind)["id"] for kind in ("agreement", "invoice")
                },
            },
            user["id"],
        )


@router.post("/{case_id}/receipts")
async def receipt(
    case_id: str,
    version: int = Form(...),
    file: UploadFile = File(...),
    user=Depends(require_operator),
):
    raw = await file.read(16_001)
    try:
        if len(raw) > 16_000:
            raise ValueError
        rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
        if len(rows) != 1 or set(rows[0]) != set(Receipt.model_fields):
            raise ValueError
        record = Receipt.model_validate(rows[0])
    except (ValueError, ValidationError) as exc:
        raise HTTPException(422, "Upload a bank CSV with one valid receipt record.") from exc
    expected = cases.DEMO["forecast"]
    if (
        record.reference != expected["reference"]
        or record.customer != expected["customer"]
        or record.amount != Decimal(expected["amount"])
    ):
        raise HTTPException(
            422, "The bank record does not match the expected reference, customer or amount."
        )
    payload = record.model_dump(mode="json")
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        case, evidence = load_case(db, case_id, user, version)
        previous = cases.current(evidence, "receipt")
        if previous:
            if all(previous[key] == value for key, value in payload.items()):
                return {"version": version, "evidence_id": previous["id"]}
            if (
                previous["status"] == "settled"
                or record.status != "settled"
                or previous["transaction_id"] != record.transaction_id
            ):
                raise HTTPException(
                    409, "A conflicting bank receipt is already recorded for this case."
                )
        return add_evidence(
            db,
            case,
            "receipt",
            {
                **payload,
                "filename": file.filename,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "provenance": "Synthetic bank CSV",
            },
            user["id"],
        )


@router.post("/{case_id}/decisions")
def decide(case_id: str, body: Decision, user=Depends(require_controller)):
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        case, evidence = load_case(db, case_id, user, body.version)
        run = find_run(db, case_id, body.run_id)
        if (
            run["version"] != case["version"]
            or run["kind"] != "analyze"
            or run["state"] != "complete"
        ):
            raise HTTPException(
                409, "Run a fresh analysis against the current evidence before deciding."
            )
        calculation = cases.payment_projection(
            cases.current(evidence, "verified_terms")["terms"],
            cases.current(evidence, "receipt"),
        )
        if body.action == "approve" and not calculation["eligible"]:
            raise HTTPException(409, "Approval requires confirmed cash and the minimum buffer.")
        prior = db.execute(
            "SELECT * FROM payment_decisions WHERE run_id=? AND action=?",
            (body.run_id, body.action),
        ).fetchone()
        if prior:
            return data(prior)
        decision_id = identifier()
        db.execute(
            "INSERT INTO payment_decisions VALUES(?,?,?,?,?,?,?)",
            (
                decision_id,
                case_id,
                body.run_id,
                body.action,
                user["id"],
                store.now(),
                json.dumps({"reason": body.reason.strip(), "evidence_version": body.version}),
            ),
        )
        db.execute(
            "UPDATE payment_cases SET status=? WHERE id=?",
            ("approved" if body.action == "approve" else "hold", case_id),
        )
        store.audit(
            db,
            user["id"],
            f"payment.decision.{body.action}",
            {
                "case_id": case_id,
                "decision_id": decision_id,
                "run_id": body.run_id,
            },
        )
        return data(
            db.execute("SELECT * FROM payment_decisions WHERE id=?", (decision_id,)).fetchone()
        )


def extraction_csv(payload, headers):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)

    def write_row(values):
        cells = [str(value) if value is not None else "" for value in values]
        # Keep evidence quotations as text when opening the CSV in a spreadsheet.
        writer.writerow(
            [
                "'" + cell
                if cell.lstrip().startswith(("=", "+", "-", "@"))
                or cell.startswith(("\t", "\r", "\n"))
                else cell
                for cell in cells
            ]
        )

    writer.writerow(
        ("field", "value", "source_id", "location_type", "location", "source_quote", "issue")
    )
    for field, citation in payload.get("citations", {}).items():
        write_row(
            (
                field,
                *(
                    citation.get(key)
                    for key in ("value", "source_id", "location_type", "location", "quote")
                ),
                "",
            )
        )
    if terms := payload.get("terms"):
        write_row(("due_date", terms["due_date"], "", "", "", "", ""))
    for issue in payload.get("issues", []):
        write_row(("", "", "", "", "", "", issue))
    return Response(stream.getvalue().encode("utf-8-sig"), media_type="text/csv", headers=headers)


@router.get("/{case_id}/downloads/{kind}/{record_id}")
def download_step(
    case_id: str,
    kind: Literal["evidence", "runs", "decisions"],
    record_id: str,
    format: Literal["json", "csv"] = "json",
    user=Depends(require_operator),
):
    with store.connect() as db:
        _, evidence = load_case(db, case_id, user)
        if kind == "evidence":
            record = next((row for row in evidence if row["id"] == record_id), None)
            if not record:
                raise HTTPException(404, "Evidence not found in this case.")
            name = record["kind"]
        elif kind == "runs":
            record = find_run(db, case_id, record_id)
            if record["state"] in ("queued", "running"):
                raise HTTPException(409, "Download is available once the run finishes.")
            add_provider_usage(db, record)
            name = record["kind"]
        else:
            row = db.execute(
                "SELECT * FROM payment_decisions WHERE case_id=? AND id=?", (case_id, record_id)
            ).fetchone()
            if row is None:
                raise HTTPException(404, "Decision not found in this case.")
            record = data(row)
            record["analysis"] = add_provider_usage(db, find_run(db, case_id, row["run_id"]))
            name = record["action"]

        headers = {
            "Content-Disposition": (
                f'attachment; filename="finpilot-{case_id[:8]}-{name}-{record_id[:8]}.{format}"'
            ),
        }
        if format == "csv":
            if kind != "runs" or name != "extract" or record["state"] != "complete":
                raise HTTPException(422, "CSV is available for completed document extraction.")
            return extraction_csv(record["payload"], headers)
        return JSONResponse(
            {
                "schema_version": 1,
                "synthetic_case": True,
                "case_id": case_id,
                "exported_at": store.now(),
                "record": record,
            },
            headers=headers,
        )


@router.get("/{case_id}/export")
def export_case(case_id: str, user=Depends(require_operator)):
    with store.connect() as db:
        packet = detail(db, case_id, user, export=True)
        return JSONResponse(
            {"schema_version": 1, "synthetic_data": True, "exported_at": store.now(), **packet},
            headers={"Content-Disposition": f'attachment; filename="finpilot-{case_id}.json"'},
        )


def analytics(user, currency):
    if user["role"] not in ("admin", "controller", "collections") or currency not in (None, "INR"):
        return {}
    with store.connect() as db:
        rows = db.execute(
            "SELECT c.id,c.status,r.payload FROM payment_cases c JOIN payment_runs r "
            "ON r.case_id=c.id AND r.version=c.version WHERE r.kind='analyze' AND r.state='complete' "
            "AND (? != 'collections' OR c.created_by=?) ORDER BY c.created_at DESC LIMIT 30",
            (user["role"], user["id"]),
        )
        cases_with_results = [
            {
                "case_id": row["id"],
                "decision_status": row["status"],
                **json.loads(row["payload"])["calculation"],
            }
            for row in rows
        ]
    return {
        "upcoming_supplier_payments": sorted(cases_with_results, key=lambda row: row["due_date"])[
            :10
        ],
        "expected_collection": cases.DEMO["forecast"],
        "largest_cash_shortfall": max(
            cases_with_results,
            key=lambda row: Decimal(row["shortfall"]),
            default=None,
        ),
    }
