"""Teams Workflows morning brief: an Adaptive Card 1.4, its in-app preview and the webhook post.

The webhook URL is a credential (it carries its own signature). It is read from Key Vault,
never logged, never returned by the API and never included in error messages.
"""

import asyncio
import json
import logging
from urllib.parse import urlparse

import httpx

from app.core.config import settings
from app.services import collections

ALLOWED_HOST_SUFFIXES = (".logic.azure.com", ".powerplatform.com", ".powerautomate.com")
MAX_BYTES = 28_000
TIMEOUT_SECONDS = 10
RETRY_DELAY_SECONDS = 1.0
TITLE = "FinPilot Collect · Morning brief"
BUTTON = "Review and approve"

# httpx logs every request URL at INFO level; the Teams URL must never reach a log.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class TeamsError(Exception):
    """A plain-English Teams failure. It never contains the webhook URL."""


def webhook_url(strict=False):
    """The webhook from Key Vault ("" when unset). A vault outage never fails a run."""
    try:
        value = str(settings.get("TEAMS_WEBHOOK_URL") or "").strip()
    except Exception:
        if strict:
            raise TeamsError("The Teams webhook could not be read from Key Vault.") from None
        return ""
    return "" if value == "__UNCONFIGURED__" else value


def configured():
    return bool(webhook_url())


def auto_post_enabled():
    return str(settings.get("TEAMS_AUTO_POST", "1") or "1").strip() != "0"


def check_url(url):
    """Allow only HTTPS Teams Workflows (Logic Apps / Power Automate) webhook hosts."""
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:
        raise TeamsError("The Teams webhook address is not a valid URL.") from None
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or port not in (None, 443)
        or not host.endswith(ALLOWED_HOST_SUFFIXES)
    ):
        raise TeamsError(
            "The Teams webhook must be an HTTPS Teams Workflows address "
            "(logic.azure.com, powerplatform.com or powerautomate.com)."
        )
    return url


def preview(run):
    """The card content as plain data, shown in the app when Teams is not configured."""
    tiles, receipt = run["tiles"], run["receipt"]
    facts = [
        {"label": "Cash matched", "value": tiles["cash_matched_display"]},
        {"label": "Chases stopped", "value": str(tiles["chases_stopped"])},
        {"label": "Follow-ups ready", "value": str(tiles["follow_ups"])},
        {"label": "Needs a person", "value": str(tiles["needs_person"])},
        {"label": "Emails read", "value": str(tiles["emails_read"])},
    ]
    by_manager = {}
    for customer in run["customers"]:
        if customer["step"] in collections.DRAFT_STEPS:
            by_manager.setdefault(customer["account_manager"], []).append(
                f"{customer['customer_name']} ({customer['step_label']})"
            )
    follow_ups = [
        collections.clip(f"{manager}: {', '.join(names)}", 400)
        for manager, names in by_manager.items()
    ] or ["No follow-ups today."]
    needs = [
        collections.clip(f"{item['title']} ({item['owner']})", 300)
        for item in run["needs_person"][:5]
    ]
    if len(run["needs_person"]) > 5:
        needs.append(f"and {len(run['needs_person']) - 5} more in the app")
    sections = [{"heading": "Follow-ups ready", "lines": follow_ups}]
    if needs:
        sections.append({"heading": "Needs a person", "lines": needs})
    cost = collections.usd(receipt["cost_usd"], 2)
    footer = (
        f"{collections.plural(receipt['calls'], 'model call')} · "
        f"{receipt['total_tokens']:,} tokens · ${cost} · {round(receipt['elapsed_seconds'])} s"
    )
    return {
        "title": TITLE,
        "subtitle": run["today_display"],
        "facts": facts,
        "sections": sections,
        "footer": footer,
        "button": BUTTON,
    }


def card(content, app_url):
    """Adaptive Card 1.4 built from a preview structure."""
    body = [
        {
            "type": "TextBlock",
            "text": content["title"],
            "size": "Large",
            "weight": "Bolder",
            "wrap": True,
        },
        {
            "type": "TextBlock",
            "text": content["subtitle"],
            "isSubtle": True,
            "spacing": "None",
            "wrap": True,
        },
        {
            "type": "FactSet",
            "facts": [{"title": f["label"], "value": f["value"]} for f in content["facts"]],
        },
    ]
    for section in content["sections"]:
        body.append(
            {
                "type": "TextBlock",
                "text": section["heading"],
                "weight": "Bolder",
                "spacing": "Medium",
                "wrap": True,
            }
        )
        body.extend(
            {"type": "TextBlock", "text": f"• {line}", "spacing": "Small", "wrap": True}
            for line in section["lines"]
        )
    body.append(
        {
            "type": "TextBlock",
            "text": content["footer"],
            "isSubtle": True,
            "size": "Small",
            "spacing": "Medium",
            "wrap": True,
        }
    )
    return {
        "type": "AdaptiveCard",
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "version": "1.4",
        "msteams": {"width": "Full"},
        "body": body,
        "actions": [
            {"type": "Action.OpenUrl", "title": content["button"], "url": f"{app_url}/#review"}
        ],
    }


def message(adaptive_card):
    return {
        "type": "message",
        "attachments": [
            {
                "contentType": "application/vnd.microsoft.card.adaptive",
                "contentUrl": None,
                "content": adaptive_card,
            }
        ],
    }


def size(payload):
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def build_message(content, app_url):
    """The Workflows payload, trimmed line by line until it is under the 28 KB limit."""
    content = json.loads(json.dumps(content))
    payload = message(card(content, app_url))
    while size(payload) > MAX_BYTES:
        longest = max(content["sections"], key=lambda s: len(s["lines"]), default=None)
        if not longest or not longest["lines"]:
            raise TeamsError("The morning brief is too large for a Teams message.")
        longest["lines"].pop()
        payload = message(card(content, app_url))
    return payload


async def post(payload):
    """POST to the configured webhook: 10 s timeout and one retry on 429 or 5xx."""
    url = webhook_url(strict=True)
    if not url:
        raise TeamsError("Teams is not configured.")
    check_url(url)
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(data) > MAX_BYTES:
        raise TeamsError("The morning brief is too large for a Teams message.")
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
        for attempt in range(2):
            try:
                response = await client.post(
                    url, content=data, headers={"Content-Type": "application/json"}
                )
            except httpx.TimeoutException:
                raise TeamsError("Teams did not answer within 10 seconds.") from None
            except httpx.HTTPError:
                raise TeamsError("Teams could not be reached.") from None
            if response.is_success:
                return response.status_code
            status = response.status_code
            if attempt == 0 and (status == 429 or status >= 500):
                try:
                    wait = float(response.headers.get("Retry-After", RETRY_DELAY_SECONDS))
                except ValueError:
                    wait = RETRY_DELAY_SECONDS
                await asyncio.sleep(max(0.0, min(wait, 5.0)))
                continue
            raise TeamsError(f"Teams did not accept the morning brief (HTTP {status}).")
    raise TeamsError("Teams did not accept the morning brief.")
