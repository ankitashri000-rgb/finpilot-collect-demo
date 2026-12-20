"""Teams Workflows morning brief: card, size, host allowlist, secrecy and failure handling."""

import json
import logging

import httpx
import pytest
from collect_support import run_and_wait

from app.core.config import settings
from app.services import store, teams

WEBHOOK = (
    "https://prod-42.westeurope.logic.azure.com:443/workflows/abc123/triggers/manual/paths/"
    "invoke?api-version=2016-06-01&sp=%2Ftriggers%2Fmanual%2Frun&sv=1.0&sig=TOP-SECRET-SIGNATURE"
)
REAL_ASYNC_CLIENT = httpx.AsyncClient


def mock_teams(monkeypatch, responses):
    """Route the Teams post through httpx.MockTransport; returns the captured requests."""
    seen = []
    original = REAL_ASYNC_CLIENT

    def handler(request):
        seen.append(request)
        result = responses[min(len(seen), len(responses)) - 1]
        if isinstance(result, Exception):
            raise result
        return httpx.Response(result)

    monkeypatch.setattr(
        teams.httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs),
    )
    monkeypatch.setattr(teams, "RETRY_DELAY_SECONDS", 0)
    return seen


def configure(url=WEBHOOK):
    settings._test_secrets["TEAMS_WEBHOOK_URL"] = url


def latest(client, headers):
    return client.get("/api/v1/collect/runs/latest", headers=headers).json()


@pytest.mark.parametrize(
    "url",
    [
        WEBHOOK,
        "https://prod-01.westeurope.logic.azure.com/workflows/x/triggers/manual/paths/invoke",
        "https://default1234.ab.environment.api.powerplatform.com:443/powerautomate/automations/x",
        "https://make.powerautomate.com/hooks/x",
    ],
)
def test_allowed_webhook_hosts(url):
    assert teams.check_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "http://prod-01.westeurope.logic.azure.com/workflows/x",
        "https://evil.example/prod.logic.azure.com/workflows",
        "https://logic.azure.com.evil.example/workflows",
        "https://user:secret@prod-01.westeurope.logic.azure.com/workflows",
        "https://prod-01.westeurope.logic.azure.com:8443/workflows",
        "https://outlook.office.com/webhook/legacy-connector",
        "not a url",
    ],
)
def test_other_webhook_hosts_are_refused(url):
    with pytest.raises(teams.TeamsError, match="HTTPS Teams Workflows address"):
        teams.check_url(url)


def test_card_is_adaptive_card_1_4_under_28_kb(client, headers, fake):
    run_and_wait(client, headers)
    preview = latest(client, headers)["teams"]["preview"]
    payload = teams.build_message(preview, "https://finpilot-collect.example")
    assert payload["type"] == "message"
    attachment = payload["attachments"][0]
    assert attachment["contentType"] == "application/vnd.microsoft.card.adaptive"
    assert attachment["contentUrl"] is None
    card = attachment["content"]
    assert card["type"] == "AdaptiveCard" and card["version"] == "1.4"
    texts = [block.get("text") for block in card["body"]]
    assert texts[:2] == [
        "FinPilot Collect · Morning brief",
        "Monday, 30 November 2026",
    ]
    facts = next(block for block in card["body"] if block["type"] == "FactSet")["facts"]
    assert facts[0] == {"title": "Cash matched", "value": "₹2,98,000.00"}
    assert [f["title"] for f in facts] == [
        "Cash matched",
        "Chases stopped",
        "Follow-ups ready",
        "Needs a person",
        "Emails read",
    ]
    assert "Follow-ups ready" in texts and "Needs a person" in texts
    assert "• Rajesh Verma: Meghna Pharma (Escalate), Coastal Foods (Firm reminder)" in texts
    assert texts[-1] == preview["footer"]
    assert card["actions"] == [
        {
            "type": "Action.OpenUrl",
            "title": "Review and approve",
            "url": "https://finpilot-collect.example/#review",
        }
    ]
    assert teams.size(payload) < 28_000


def test_large_cards_are_trimmed_below_the_teams_limit():
    preview = {
        "title": teams.TITLE,
        "subtitle": "Monday, 30 November 2026",
        "facts": [{"label": "Cash matched", "value": "₹2,98,000.00"}],
        "sections": [
            {"heading": "Follow-ups ready", "lines": ["Rajesh Verma: " + "Customer ₹ " * 25] * 300},
            {"heading": "Needs a person", "lines": ["x" * 290] * 5},
        ],
        "footer": "4 model calls · 46,200 tokens · $0.11 · 47 s",
        "button": teams.BUTTON,
    }
    payload = teams.build_message(preview, "https://app.example")
    assert teams.size(payload) <= 28_000
    assert len(preview["sections"][0]["lines"]) == 300  # the stored preview is untouched


def test_auto_post_and_the_url_is_never_logged(client, headers, fake, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    configure()
    monkeypatch.setenv("PUBLIC_APP_URL", "https://finpilot-collect.example/")
    seen = mock_teams(monkeypatch, [202])
    job = run_and_wait(client, headers)
    assert "Posted morning brief to Teams" in [s["title"] for s in job["steps"]]
    assert len(seen) == 1 and seen[0].method == "POST"
    assert seen[0].url.host == "prod-42.westeurope.logic.azure.com"
    assert seen[0].url.params["sig"] == "TOP-SECRET-SIGNATURE"
    assert seen[0].headers["content-type"] == "application/json"
    sent = json.loads(seen[0].content)
    card = sent["attachments"][0]["content"]
    assert card["actions"][0]["url"] == "https://finpilot-collect.example/#review"
    run = latest(client, headers)
    assert run["teams"]["configured"] is True and run["teams"]["posted"] is True
    assert run["teams"]["posted_at"].endswith("Z") and run["teams"]["error"] is None
    overview = client.get("/api/v1/collect/overview", headers=headers).json()
    assert overview["teams"] == {"configured": True}

    responses = [
        json.dumps(job),
        json.dumps(run),
        json.dumps(overview),
        client.get("/api/v1/collect/costs", headers=headers).text,
        client.get("/api/v1/integrations", headers=headers).text,
    ]
    with store.connect() as db:
        stored = [
            json.dumps([dict(r) for r in db.execute(f"SELECT * FROM {table}")])
            for table in ("audit", "agent_steps", "collect_runs", "jobs")
        ]
        actions = [r["action"] for r in db.execute("SELECT action FROM audit")]
    assert "teams.posted" in actions
    for text in [caplog.text, *responses, *stored]:
        assert "TOP-SECRET-SIGNATURE" not in text
        assert "prod-42.westeurope.logic.azure.com" not in text


def test_teams_failure_never_fails_the_run(client, headers, fake, monkeypatch):
    configure()
    seen = mock_teams(monkeypatch, [500, 503])
    job = run_and_wait(client, headers)
    assert len(seen) == 2  # one retry on 5xx
    warning = next(
        s for s in job["steps"] if s["title"] == "Could not post the morning brief to Teams"
    )
    assert warning["kind"] == "warning"
    assert warning["detail"] == "Teams did not accept the morning brief (HTTP 503)."
    run = latest(client, headers)
    assert run["teams"]["posted"] is False
    assert run["teams"]["error"] == "Teams did not accept the morning brief (HTTP 503)."
    with store.connect() as db:
        failed = db.execute("SELECT payload FROM audit WHERE action='teams.failed'").fetchone()
    assert json.loads(failed["payload"])["error"].startswith("Teams did not accept")

    seen = mock_teams(monkeypatch, [httpx.ConnectError("network down " + WEBHOOK)])
    job = run_and_wait(client, headers)
    assert latest(client, headers)["teams"]["error"] == "Teams could not be reached."
    assert WEBHOOK not in json.dumps(job)

    seen = mock_teams(monkeypatch, [400])
    run_and_wait(client, headers)
    assert len(seen) == 1  # no retry on 4xx other than 429
    assert latest(client, headers)["teams"]["error"] == (
        "Teams did not accept the morning brief (HTTP 400)."
    )


def test_key_vault_outage_for_the_webhook_never_fails_the_run(client, headers, fake, monkeypatch):
    original = settings.get

    def unavailable(name, default=None):
        if name == "TEAMS_WEBHOOK_URL":
            raise RuntimeError("The secure credential store is unavailable.")
        return original(name, default)

    monkeypatch.setattr(settings, "get", unavailable)
    run_and_wait(client, headers)
    run = latest(client, headers)
    assert run["teams"]["configured"] is False and run["teams"]["posted"] is False
    with pytest.raises(teams.TeamsError, match="could not be read from Key Vault"):
        teams.webhook_url(strict=True)


def test_refused_host_is_never_called(client, headers, fake, monkeypatch):
    configure("https://evil.example/hook?sig=TOP-SECRET-SIGNATURE")
    seen = mock_teams(monkeypatch, [202])
    run_and_wait(client, headers)
    assert seen == []
    error = latest(client, headers)["teams"]["error"]
    assert error.startswith("The Teams webhook must be an HTTPS Teams Workflows address")


def test_manual_post_with_retry_on_429(client, headers, fake, monkeypatch):
    run_and_wait(client, headers)
    run_id = latest(client, headers)["run_id"]
    path = f"/api/v1/collect/runs/{run_id}/teams"
    missing = client.post(path, headers=headers, json={})
    assert missing.status_code == 409
    assert "Teams is not configured" in missing.json()["detail"]

    configure()
    monkeypatch.setenv("TEAMS_AUTO_POST", "0")
    seen = mock_teams(monkeypatch, [429, 202])
    response = client.post(path, headers=headers, json={})
    assert response.status_code == 200, response.text
    status = response.json()["teams"]
    assert status["posted"] is True and status["error"] is None and len(seen) == 2
    assert status["preview"]["button"] == "Review and approve"
    assert latest(client, headers)["teams"]["posted"] is True
    assert (
        client.post(
            "/api/v1/collect/runs/COLLECT-missing/teams", headers=headers, json={}
        ).status_code
        == 404
    )

    seen = mock_teams(monkeypatch, [202])
    run_and_wait(client, headers)  # TEAMS_AUTO_POST=0: no automatic post
    assert seen == []
    assert latest(client, headers)["teams"]["posted"] is False
