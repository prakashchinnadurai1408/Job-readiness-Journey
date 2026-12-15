"""LiteLLM gateway client: task routing, schema request, safe parsing, config switch."""

import json

import httpx
import pytest

from backend.ai import configuration
from backend.ai.client import GatewayClient, ProviderError
from backend.ai.contracts import OUTPUTS
from backend.ai.registry import get_prompt


def _reply(content="{}", finish="stop", model_group="gemini-3.8-flash", status=200):
    body = {
        "choices": [{"message": {"content": content}, "finish_reason": finish}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 3},
    }
    return httpx.Response(
        status, json=body, headers={"x-litellm-model-group": model_group}
    )


def test_every_prompt_has_a_gateway_task():
    assert set(GatewayClient.TASKS) == set(OUTPUTS)
    assert all(task.startswith("pl/jr-") for task in GatewayClient.TASKS.values())


def test_request_sends_task_schema_and_key_only():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return _reply('{"ok": true}')

    client = GatewayClient(
        "http://gw:4000/v1/", "svc-key", httpx.MockTransport(handler)
    )
    result = client.complete(get_prompt("P5"), {"x": 1})
    assert seen["url"] == "http://gw:4000/v1/chat/completions"
    assert seen["auth"] == "Bearer svc-key"
    assert seen["body"]["model"] == "pl/jr-narrative"
    assert seen["body"]["response_format"]["type"] == "json_schema"
    assert json.loads(seen["body"]["messages"][1]["content"]) == {"x": 1}
    assert (result.text, result.model, result.input_tokens, result.output_tokens) == (
        '{"ok": true}',
        "gemini-3.8-flash",
        12,
        3,
    )


def test_unsafe_model_header_falls_back_to_task_name():
    client = GatewayClient(
        "http://gw/v1",
        "k",
        httpx.MockTransport(lambda r: _reply(model_group="bad model/<script>")),
    )
    assert client.complete(get_prompt("P1"), {}).model == "pl-jr-role-rationale"


def test_truncated_output_is_never_accepted():
    client = GatewayClient(
        "http://gw/v1",
        "k",
        httpx.MockTransport(lambda r: _reply('{"partial"', finish="length")),
    )
    assert client.complete(get_prompt("P2"), {}).text == ""


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, json={"error": "secret detail"}),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, text="not json"),
    ],
)
def test_gateway_failures_are_sanitized(response):
    client = GatewayClient("http://gw/v1", "k", httpx.MockTransport(lambda r: response))
    with pytest.raises(ProviderError) as error:
        client.complete(get_prompt("P3"), {})
    assert "secret" not in str(error.value)


def test_gateway_overrides_direct_providers(monkeypatch):
    enabled = configuration.LLMConfig(
        enabled=True,
        primary=configuration.ProviderConfig(
            provider="gemini", model="gemini-2.5-flash", credential_ref="GEMINI_API_KEY"
        ),
    )
    monkeypatch.setattr(configuration, "load_config", lambda db: enabled)
    monkeypatch.setenv("GEMINI_API_KEY", "direct-key-must-not-be-used")
    monkeypatch.setenv("LLM_GATEWAY_URL", "http://gw/v1")
    monkeypatch.setenv("LLM_GATEWAY_KEY", "svc-key")
    assert isinstance(configuration.configured_client(None), GatewayClient)
    monkeypatch.setenv("LLM_GATEWAY_KEY", "")
    with pytest.raises(ValueError):
        configuration.configured_client(None)


def test_disabled_ai_stays_disabled_with_gateway(monkeypatch):
    disabled = configuration.LLMConfig(
        enabled=False,
        primary=configuration.ProviderConfig(
            provider="gemini", model="gemini-2.5-flash", credential_ref="GEMINI_API_KEY"
        ),
    )
    monkeypatch.setattr(configuration, "load_config", lambda db: disabled)
    monkeypatch.setenv("LLM_GATEWAY_URL", "http://gw/v1")
    monkeypatch.setenv("LLM_GATEWAY_KEY", "svc-key")
    with pytest.raises(ValueError):
        configuration.configured_client(None)
