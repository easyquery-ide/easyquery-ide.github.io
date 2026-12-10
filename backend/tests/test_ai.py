import json
from collections.abc import Callable

import httpx
import pytest

from easyquery import ai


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
