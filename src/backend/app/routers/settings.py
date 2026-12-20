import csv
import io
import json

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.dependencies.auth import get_current_user, password_hash, require_admin
from app.services import store

router = APIRouter(prefix="/api/v1/settings", tags=["Settings"])
VALID_ROLES = {"admin", "controller", "collections", "sales_am", "view"}


@router.get("/my-usage")
def my_usage(user=Depends(get_current_user)):
    from app.api.v1.endpoints.hub import usage

    return usage(user)


@router.get("/my-usage/export")
def usage_export(user=Depends(get_current_user)):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(
        ["timestamp", "purpose", "model", "input_tokens", "output_tokens", "total_tokens"]
    )
    with store.connect() as db:
        for row in db.execute(
            "SELECT * FROM usage_events WHERE user_id=? ORDER BY created_at DESC", (user["id"],)
        ):
            writer.writerow(
                [
                    row[k]
                    for k in [
                        "created_at",
                        "purpose",
                        "model",
                        "input_tokens",
                        "output_tokens",
                        "total_tokens",
                    ]
                ]
            )
    return Response(out.getvalue(), media_type="text/csv")


@router.get("/team")
def team(admin=Depends(require_admin)):
    users = []
    with store.connect() as db:
        for user in store.objects("users"):
            if not user.get("active"):
                continue
            row = db.execute(
                "SELECT count(*) AS calls,COALESCE(sum(total_tokens),0) AS tokens,max(created_at) AS last_active FROM usage_events WHERE user_id=? AND substr(created_at,1,7)=?",
                (user["id"], store.now()[:7]),
            ).fetchone()
            users.append(
                dict(
                    user,
                    usage={"api_requests_used": row["calls"], "llm_tokens_used": row["tokens"]},
                    last_active=row["last_active"],
                )
            )
    return {"users": users, "disclaimer": "Actual provider usage; roles enforced on every request."}


class UserCreate(BaseModel):
    id: str = Field(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9._@-]+$")
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=200)
    role: str
    password: str = Field(min_length=16, max_length=200)
    token_limit: int = Field(default=200000, ge=20000, le=2000000)


@router.post("/team")
def create(body: UserCreate, admin=Depends(require_admin)):
    if body.role not in VALID_ROLES:
        raise HTTPException(422, "Invalid role.")
    u = body.model_dump(exclude={"password"})
    u.update(active=True, created_at=store.now())
    with store.connect() as db:
        if db.execute("SELECT 1 FROM users WHERE id=?", (u["id"],)).fetchone():
            raise HTTPException(409, "User already exists.")
        db.execute(
            "INSERT INTO users VALUES(?,?,?)",
            (u["id"], json.dumps(u), password_hash(body.password)),
        )
        store.audit(db, admin["id"], "user.created", {"id": u["id"], "role": u["role"]})
    return {"success": True, "user": u}


class UserUpdate(BaseModel):
    role: str | None = None
    token_limit: int | None = Field(default=None, ge=1000, le=2000000)
    password: str | None = Field(default=None, min_length=16, max_length=200)


@router.patch("/team/{user_id}")
def update(user_id: str, body: UserUpdate, admin=Depends(require_admin)):
    if body.role and body.role not in VALID_ROLES:
        raise HTTPException(422, "Invalid role.")
    if body.role and user_id == admin["id"]:
        raise HTTPException(403, "Cannot change your own role.")
    with store.connect() as db:
        row = db.execute("SELECT payload FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            raise HTTPException(404, "User not found.")
        u = json.loads(row["payload"])
        u.update(body.model_dump(exclude_none=True, exclude={"password"}))
        db.execute("UPDATE users SET payload=? WHERE id=?", (json.dumps(u), user_id))
        if body.password:
            db.execute(
                "UPDATE users SET password=? WHERE id=?", (password_hash(body.password), user_id)
            )
            db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        store.audit(db, admin["id"], "user.updated", {"id": user_id})
    return {"success": True, "user": u}


@router.delete("/team/{user_id}")
def delete(user_id: str, admin=Depends(require_admin)):
    if user_id == admin["id"]:
        raise HTTPException(403, "Cannot deactivate yourself.")
    with store.connect() as db:
        row = db.execute("SELECT payload FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            raise HTTPException(404, "User not found.")
        u = json.loads(row["payload"])
        u["active"] = False
        db.execute("UPDATE users SET payload=? WHERE id=?", (json.dumps(u), user_id))
        db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        store.audit(db, admin["id"], "user.deactivated", {"id": user_id})
    return {"success": True}


class PasswordChange(BaseModel):
    current_password: str
    new_password: str = Field(min_length=16, max_length=200)


@router.post("/password")
def change_password(body: PasswordChange, user=Depends(get_current_user)):
    from app.dependencies.auth import verify

    with store.connect() as db:
        row = db.execute("SELECT password FROM users WHERE id=?", (user["id"],)).fetchone()
        if not verify(body.current_password, row["password"]):
            raise HTTPException(403, "Current password is incorrect.")
        db.execute(
            "UPDATE users SET password=? WHERE id=?", (password_hash(body.new_password), user["id"])
        )
        db.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
        store.audit(db, user["id"], "password.changed", {})
    return {"success": True, "message": "Password changed. Sign in again."}
