import json

import httpx
import pytest

from app.core.config import settings
from app.services import agent, provider


@pytest.mark.parametrize("greeting", ["hi", "Hi", "ok", "  hi  "])
def test_short_messages_reach_copilot_with_scope(client, headers, monkeypatch, greeting):
    observed = {}

    async def answer(user, question, context):
        observed.update(question=question, context=context)
        return "Hello. I can help review the visible workspace."

    monkeypatch.setattr(agent, "copilot", answer)
    r = client.post(
        "/api/v1/copilot", headers=headers, json={"question": greeting, "currency": "USD"}
    )
    assert r.status_code == 200, r.text
    assert observed["question"] == greeting.strip()
    assert observed["context"]["selected_currency"] == "USD"


@pytest.mark.parametrize("message", ["", "   ", "a" * 3001])
def test_blank_or_oversized_messages_are_rejected_without_ai(client, headers, monkeypatch, message):
    async def forbidden(*args):
        raise AssertionError("Invalid input must not invoke AI")

    monkeypatch.setattr(agent, "copilot", forbidden)
    assert (
        client.post("/api/v1/copilot", headers=headers, json={"question": message}).status_code
        == 422
    )


@pytest.mark.asyncio
async def test_copilot_requires_workspace_tool_before_answer(client, monkeypatch):
    calls = []

    async def model(*args, **kwargs):
        calls.append((args, kwargs))
        if len(calls) == 1:
            return {
                "output": [
                    {
                        "type": "function_call",
                        "name": "read_workspace",
                        "call_id": "scope-read",
                        "arguments": "{}",
                    }
                ]
            }
        assert json.loads(args[3][-1]["output"]) == {"selected_currency": "USD", "invoices": []}
        return {
            "output": [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": "Hello. No invoices are visible in the USD workspace.",
                        }
                    ],
                }
            ]
        }

    monkeypatch.setattr(provider, "call", model)
    answer = await agent.copilot(
        {"id": "admin"}, "hi", {"selected_currency": "USD", "invoices": []}
    )
    assert answer.startswith("Hello.")
    assert [kwargs["require_tool"] for _, kwargs in calls] == [True, False]


@pytest.mark.asyncio
async def test_copilot_does_not_return_silent_empty_success(client, monkeypatch):
    calls = 0

    async def model(*args, **kwargs):
        nonlocal calls
        calls += 1
        return (
            {
                "output": [
                    {
                        "type": "function_call",
                        "name": "read_workspace",
                        "call_id": "read",
                        "arguments": "{}",
                    }
                ]
            }
            if calls == 1
            else {"output": []}
        )

    monkeypatch.setattr(provider, "call", model)
    with pytest.raises(ValueError, match="no answer"):
        await agent.copilot({"id": "admin"}, "hi", {})


@pytest.mark.asyncio
async def test_provider_sends_required_tool_choice(client, monkeypatch):
    settings._test_secrets["AZURE_OPENAI_API_KEY"] = "UNIT-TEST-KEY"
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://unit.services.ai.azure.com/openai/v1")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "unit-model")
    seen = []

    def respond(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"status": "completed", "output": []})

    original = httpx.AsyncClient
    monkeypatch.setattr(
        provider.httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs),
    )
    messages = [
        {"role": "developer", "content": "Read the workspace first."},
        {"role": "user", "content": "hi"},
    ]
    await provider.call(
        "admin",
        None,
        "copilot",
        messages,
        [
            {
                "type": "function",
                "name": "read_workspace",
                "parameters": {"type": "object", "properties": {}},
            }
        ],
        require_tool=True,
    )
    assert seen[0]["input"] == messages
    assert seen[0]["tool_choice"] == "required"
    assert seen[0]["parallel_tool_calls"] is False
