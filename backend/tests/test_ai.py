import json
from collections.abc import Callable

import httpx
import pytest
from fastapi import HTTPException, Request

from easyquery import ai, shared_ai


@pytest.mark.parametrize(
    ("provider", "expected_host", "response", "truncated"),
    [
        (
            "openai",
            "api.openai.com",
            {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]},
            False,
        ),
        (
            "anthropic",
            "api.anthropic.com",
            {"content": [{"type": "text", "text": "ok"}], "stop_reason": "max_tokens"},
            True,
        ),
        (
            "gemini",
            "generativelanguage.googleapis.com",
            {"candidates": [{"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}]},
            False,
        ),
    ],
)
def test_ai_provider_sends_only_explicit_context(
    provider: ai.Provider,
    expected_host: str,
    response: dict[str, object],
    truncated: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=response)

    client = httpx.Client
    monkeypatch.setattr(
        ai.httpx,
        "Client",
        lambda **kwargs: client(transport=httpx.MockTransport(handle), **kwargs),
    )
    messages: list[ai.Message] = [{"role": "user", "content": "explain this"}]
    assert ai.complete(provider, "test-model", "fake-test-key", messages, "SELECT 1") == (
        "ok",
        truncated,
    )
    assert seen[0].url.host == expected_host
    assert "fake-test-key" not in str(seen[0].url)
    body = json.loads(seen[0].content)
    assert "SELECT 1" in json.dumps(body)
    assert "fake-test-key" not in json.dumps(body)
    assert messages == [{"role": "user", "content": "explain this"}]


@pytest.mark.parametrize(
    "response",
    [httpx.Response(401), httpx.Response(200, content=b"not json"), httpx.Response(200, json={})],
)
def test_ai_provider_failures_are_sanitized(
    response: httpx.Response, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = httpx.Client
    factory: Callable[..., httpx.Client] = lambda **kwargs: client(
        transport=httpx.MockTransport(lambda request: response), **kwargs
    )
    monkeypatch.setattr(ai.httpx, "Client", factory)
    with pytest.raises(ai.AiProviderError) as error:
        ai.complete("openai", "model", "fake-test-key", [{"role": "user", "content": "hi"}], None)
    assert "fake-test-key" not in str(error.value)


def test_ai_rejects_model_path_injection() -> None:
    with pytest.raises(ValueError, match="model"):
        ai.complete(
            "gemini", "../private", "fake-test-key", [{"role": "user", "content": "hi"}], None
        )


@pytest.mark.parametrize(
    ("status", "expected"),
    [(400, "provider settings"), (401, "sign in again"), (409, "budget"), (429, "Too many")],
)
def test_shared_ai_sanitizes_upstream_errors(
    status: int, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = Request(
        {"type": "http", "state": {"odn_ticket": "ticket", "odn_verifier": "verifier"}}
    )
    monkeypatch.setattr(shared_ai, "odn_config", lambda: ("https://odn.example", "service-secret"))
    client = httpx.Client
    monkeypatch.setattr(
        shared_ai.httpx,
        "Client",
        lambda **kwargs: client(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(status, json={"detail": "synthetic-provider-secret"})
            ),
            **kwargs,
        ),
    )
    with pytest.raises(HTTPException) as error:
        shared_ai.forward(request, "chat", {})
    assert error.value.status_code == status
    assert expected in error.value.detail
    assert "synthetic-provider-secret" not in error.value.detail
