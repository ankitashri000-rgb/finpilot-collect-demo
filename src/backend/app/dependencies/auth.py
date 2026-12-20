"""Server-enforced identities; bearer tokens are hashed at rest and expire."""

import hashlib
import hmac
import json
import secrets
import time

from fastapi import Depends, HTTPException, Request

from app.core.config import default_token_limit, settings
from app.services import store


def password_hash(password):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 310000).hex()
    return f"{salt}${digest}"


def verify(password, encoded):
    if not encoded:
        return False
    salt, digest = encoded.split("$")
    actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 310000).hex()
    return hmac.compare_digest(actual, digest)


def bootstrap():
    secret = settings.get("BOOTSTRAP_ADMIN_PASSWORD", "")
    with store.connect() as db:
        if not db.execute("SELECT 1 FROM users LIMIT 1").fetchone() and len(secret) >= 16:
            user = {
                "id": "admin",
                "name": "Workspace Administrator",
                "email": settings.get("BOOTSTRAP_ADMIN_EMAIL", ""),
                "role": "admin",
                "token_limit": default_token_limit(),
                "active": True,
                "created_at": store.now(),
            }
            db.execute(
                "INSERT INTO users VALUES(?,?,?)",
                ("admin", json.dumps(user), password_hash(secret)),
            )
            store.audit(db, "system", "administrator.initialized", {"user": "admin"})


def login(username, password, address):
    key = hashlib.sha256(f"{address}:{username}".encode()).hexdigest()
    with store.connect() as db:
        attempt = db.execute("SELECT * FROM login_attempts WHERE key=?", (key,)).fetchone()
        if attempt and attempt["failures"] >= 5 and attempt["until"] > time.time():
            raise HTTPException(429, "Too many sign-in attempts. Try again in 15 minutes.")
        row = db.execute("SELECT * FROM users WHERE id=?", (username,)).fetchone()
        user = json.loads(row["payload"]) if row else None
        valid = (
            verify(password, row["password"])
            if row
            else verify(password, "0" * 32 + "$" + "0" * 64)
        )
        if not user or not user.get("active") or not valid:
            failures = (
                attempt["failures"] if attempt and attempt["until"] > time.time() else 0
            ) + 1
            db.execute(
                "INSERT OR REPLACE INTO login_attempts VALUES(?,?,?)",
                (key, failures, time.time() + 900),
            )
            db.commit()
            raise HTTPException(401, "Invalid username or password.")
        db.execute("DELETE FROM login_attempts WHERE key=?", (key,))
        token = secrets.token_urlsafe(48)
        db.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
        db.execute(
            "INSERT INTO sessions VALUES(?,?,?)",
            (hashlib.sha256(token.encode()).hexdigest(), username, time.time() + 8 * 3600),
        )
        store.audit(db, username, "session.login", {})
        return {"user": username, "role": user["role"], "token": token}


def get_current_user(request: Request):
    token = request.headers.get("Authorization", "").removeprefix("Bearer ") or request.cookies.get(
        "crh_session", ""
    )
    if not token:
        raise HTTPException(401, "Sign in required.")
    with store.connect() as db:
        row = db.execute(
            "SELECT u.payload FROM users u JOIN sessions s ON s.user_id=u.id WHERE s.token=? AND s.expires>?",
            (hashlib.sha256(token.encode()).hexdigest(), time.time()),
        ).fetchone()
    if not row:
        raise HTTPException(401, "Session expired. Sign in again.")
    user = json.loads(row["payload"])
    if not user.get("active"):
        raise HTTPException(401, "Account deactivated.")
    request.state.user = user
    return user


def require_admin(user=Depends(get_current_user)):
    if user["role"] != "admin":
        raise HTTPException(403, "Administrator access required.")
    return user


def require_operator(user=Depends(get_current_user)):
    if user["role"] not in {"admin", "controller", "collections"}:
        raise HTTPException(403, "Finance operator access required.")
    return user


def require_controller(user=Depends(get_current_user)):
    if user["role"] not in {"admin", "controller"}:
        raise HTTPException(403, "Controller approval required.")
    return user
