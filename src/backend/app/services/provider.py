"""Actual Responses API function calling and authoritative provider token accounting."""

import json
import time
import uuid
from urllib.parse import urlparse

import httpx

from app.core.config import default_token_limit, settings
from app.services import store


def responses_url(endpoint):
    parsed = urlparse(endpoint.rstrip("/"))
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.port not in (None, 443)
        or not parsed.hostname.endswith((".openai.azure.com", ".services.ai.azure.com"))
    ):
        raise ValueError("Use an HTTPS Azure AI resource or project endpoint.")
    path = parsed.path.rstrip("/")
    if not path.endswith("/openai/v1"):
        if path and not path.startswith("/api/projects/"):
            raise ValueError("Use a resource/project endpoint or /openai/v1 base URL.")
        path += "/openai/v1"
    return f"https://{parsed.hostname}{path}/responses"


async def call(
    user_id,
    run_id,
    purpose,
    messages,
    tools=None,
    *,
    require_tool=False,
    parallel=False,
    max_output_tokens=3000,
):
    endpoint = settings.get("AZURE_OPENAI_ENDPOINT", "")
    key = settings.get("AZURE_OPENAI_API_KEY", "")
    model = settings.get("AZURE_OPENAI_DEPLOYMENT", "")
    if not all([endpoint, key, model]):
        raise ValueError("Configure Azure AI in Integrations before running the agent.")
    payload = {
        "model": model,
        "input": messages,
        "store": False,
        "max_output_tokens": max_output_tokens,
    }
    if tools:
        payload.update(
            tools=tools,
            tool_choice="required" if require_tool else "auto",
            parallel_tool_calls=bool(parallel),
        )
    # Conservative headroom: UTF-8 payload bytes plus output and protocol overhead.
    # The single-worker agent queue serializes reconciliation/Copilot workflows.
    with store.connect() as db:
        used = db.execute(
            "SELECT COALESCE(sum(total_tokens),0) FROM usage_events WHERE user_id=? AND substr(created_at,1,7)=?",
            (user_id, store.now()[:7]),
        ).fetchone()[0]
        row = db.execute("SELECT payload FROM users WHERE id=?", (user_id,)).fetchone()
        fallback = default_token_limit()
        limit = json.loads(row["payload"]).get("token_limit", fallback) if row else fallback
        if used + len(json.dumps(payload).encode("utf-8")) + 2048 + max_output_tokens > limit:
            store.audit(db, user_id, "ai.budget_denied", {"purpose": purpose, "run_id": run_id})
            db.commit()
            raise ValueError("The monthly token budget has insufficient headroom for this request.")
    started = time.monotonic()
    data = {}
    error = None
    try:
        async with httpx.AsyncClient(timeout=90) as client:
            response = await client.post(
                responses_url(endpoint), headers={"api-key": key}, json=payload
            )
        if response.status_code >= 400:
            raise ValueError(
                f"Azure AI request failed (HTTP {response.status_code}). Check the deployment and quota in Integrations."
            )
        data = response.json()
        if data.get("status") not in (None, "completed"):
            raise ValueError("The AI response was incomplete. Reduce the input size or retry.")
        return data
    except Exception as exc:
        error = "The model invocation failed."
        if isinstance(exc, ValueError):
            raise
        raise ValueError(
            "Azure AI is unavailable or timed out. No financial posting occurred."
        ) from exc
    finally:
        usage = data.get("usage") or {}
        input_tokens = usage.get("input_tokens")
        output_tokens = usage.get("output_tokens")
        total = usage.get("total_tokens")
        cached = (usage.get("input_tokens_details") or {}).get("cached_tokens")
        with store.connect() as db:
            db.execute(
                "INSERT INTO usage_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    uuid.uuid4().hex,
                    store.now(),
                    user_id,
                    run_id,
                    purpose,
                    model,
                    input_tokens,
                    output_tokens,
                    cached,
                    total,
                    int((time.monotonic() - started) * 1000),
                    error,
                    data.get("id"),
                ),
            )
            store.audit(
                db,
                user_id,
                "ai.invocation",
                {
                    "run_id": run_id,
                    "purpose": purpose,
                    "model": model,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "total_tokens": total,
                    "success": error is None,
                },
            )


def output_text(response):
    return "\n".join(
        p["text"]
        for item in response.get("output", [])
        if item.get("type") == "message"
        for p in item.get("content", [])
        if p.get("type") == "output_text" and isinstance(p.get("text"), str)
    )
