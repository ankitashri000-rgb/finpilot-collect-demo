import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.v1.router import api_router
from app.dependencies.auth import bootstrap, get_current_user
from app.routers.settings import router as settings_router
from app.services import store

ROOT = Path(__file__).resolve().parents[3]
running_tasks = set()


@asynccontextmanager
async def lifespan(app):
    store.init()
    bootstrap()
    with store.connect() as db:
        for row in db.execute("SELECT * FROM jobs WHERE state IN ('queued','running')").fetchall():
            payload = json.loads(row["payload"])
            payload["error"] = (
                "Worker restarted before completion. Review the run and explicitly retry."
            )
            db.execute(
                "UPDATE jobs SET state='failed',payload=? WHERE id=?",
                (json.dumps(payload), row["id"]),
            )
        db.execute(
            "UPDATE payment_runs SET state='failed',completed_at=?,"
            "payload=json_set(payload,'$.error','Worker restarted. Retry this run.') "
            "WHERE state IN ('queued','running')",
            (store.now(),),
        )
    yield
    for task in running_tasks:
        task.cancel()


app = FastAPI(
    title="FinPilot Collect",
    version="3.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.middleware("http")
async def security(request: Request, call_next):
    if request.url.path.startswith("/api/") and request.url.path not in {
        "/api/v1/auth/login",
        "/api/v1/health",
    }:
        try:
            user = get_current_user(request)
            if (
                request.method in {"POST", "PATCH", "DELETE"}
                and user["role"] in {"view", "sales_am"}
                and request.url.path
                not in {
                    "/api/v1/copilot",
                    "/api/v1/auth/logout",
                    "/api/v1/settings/password",
                    "/api/v1/collect/ask",
                }
                # Account managers decide drafts; the endpoint checks it is their own account.
                and not (
                    user["role"] == "sales_am"
                    and request.method == "POST"
                    and request.url.path.startswith("/api/v1/collect/drafts/")
                    and request.url.path.endswith("/decision")
                    and request.url.path.count("/") == 6
                )
            ):
                raise HTTPException(403, "Read-only portfolio access.")
            origin = request.headers.get("Origin")
            if (
                request.method != "GET"
                and request.cookies.get("crh_session")
                and origin
                and origin.rstrip("/") != str(request.base_url).rstrip("/")
            ):
                raise HTTPException(403, "Request origin is not allowed.")
        except HTTPException as exc:
            return JSONResponse({"detail": exc.detail}, exc.status_code)
    try:
        if int(request.headers.get("content-length", "0")) > 2_100_000:
            return JSONResponse({"detail": "Request exceeds 2 MB."}, 413)
    except ValueError:
        return JSONResponse({"detail": "Invalid content length."}, 400)
    response = await call_next(request)
    response.headers.update(
        {
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "same-origin",
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
        }
    )
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    if request.url.path.startswith("/assets/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/api/v1/health")
def health():
    with store.connect() as db:
        db.execute("SELECT 1").fetchone()
    return {"status": "ok", "version": "3.0.0", "service": "finpilot-collect"}


app.include_router(api_router, prefix="/api/v1")
app.include_router(settings_router)
app.mount("/assets", StaticFiles(directory=ROOT / "prototype/assets"), name="assets")


@app.get("/")
def index():
    """FinPilot Collect: the morning collections agent."""
    return FileResponse(ROOT / "prototype/collect.html", headers={"Cache-Control": "no-store"})


@app.get("/workspace")
def classic_workspace():
    """The full FinPilot workspace (treasury, ledger, ingestion and payment review)."""
    return FileResponse(ROOT / "prototype/index.html", headers={"Cache-Control": "no-store"})
