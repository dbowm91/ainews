"""Regression coverage for LLM provider usage accounting."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import BaseModel


class _StructuredModel(BaseModel):
    name: str


def _make_provider(kind, monkeypatch):
    if kind == "openai":
        from services.llm.openai import OpenAIProvider

        return OpenAIProvider("openai-test", {
            "api_key": "sk-test",
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-4o-mini",
        })
    if kind == "anthropic":
        from services.llm.anthropic import AnthropicProvider

        return AnthropicProvider("anthropic-test", {
            "api_key": "sk-ant-test",
            "model": "claude-sonnet-4-5-20250929",
        })
    if kind == "gemini":
        from services.llm.gemini import GeminiProvider

        return GeminiProvider("gemini-test", {"api_key": "test-key", "model": "gemini-test"})
    monkeypatch.setattr("services.llm.ollama.validate_url_safe", lambda url, **_kw: url)
    from services.llm.ollama import OllamaProvider

    return OllamaProvider("ollama-test", {"model": "test-model", "host": "http://localhost:11434"})


def _configure_client(provider, kind, response):
    client = MagicMock()
    if kind == "openai":
        client.chat.completions.create.return_value = response
    elif kind == "anthropic":
        client.messages.create.return_value = response
    elif kind == "gemini":
        client.models.generate_content.return_value = response
    else:
        client.chat.return_value = response
    provider._client = client
    return client


def _structured_response(kind):
    if kind == "openai":
        message = SimpleNamespace(content='{"name": "ok"}', reasoning_content=None)
        choice = SimpleNamespace(message=message, finish_reason="stop")
        return SimpleNamespace(
            choices=[choice],
            usage=SimpleNamespace(prompt_tokens=11, completion_tokens=7, cached_tokens=3),
        )
    if kind == "anthropic":
        return SimpleNamespace(
            content=[SimpleNamespace(text='{"name": "ok"}')],
            usage=SimpleNamespace(input_tokens=11, output_tokens=7),
        )
    if kind == "gemini":
        return SimpleNamespace(
            text='{"name": "ok"}',
            usage_metadata=SimpleNamespace(prompt_token_count=11, candidates_token_count=7),
        )
    return {
        "message": {"content": '{"name": "ok"}'},
        "prompt_eval_count": 11,
        "eval_count": 7,
    }


def _chat_response(kind):
    if kind == "openai":
        message = SimpleNamespace(content="hello", reasoning_content=None)
        choice = SimpleNamespace(message=message, finish_reason="stop")
        return SimpleNamespace(
            choices=[choice],
            usage=SimpleNamespace(prompt_tokens=5, completion_tokens=4, cached_tokens=2),
        )
    if kind == "anthropic":
        return SimpleNamespace(
            content=[SimpleNamespace(text="hello")],
            usage=SimpleNamespace(input_tokens=5, output_tokens=4),
        )
    if kind == "gemini":
        return SimpleNamespace(
            text="hello",
            usage_metadata=SimpleNamespace(prompt_token_count=5, candidates_token_count=4),
        )
    return {
        "message": {"content": "hello"},
        "prompt_eval_count": 5,
        "eval_count": 4,
    }


def _counter_total(counters, name):
    return sum(
        value for key, value in counters.items()
        if key == name or key.startswith(f"{name}{{")
    )


@pytest.mark.parametrize("kind", ["openai", "anthropic", "gemini", "ollama"])
def test_chat_structured_records_provider_token_counters(kind, monkeypatch):
    from services.metrics import get_metrics

    provider = _make_provider(kind, monkeypatch)
    _configure_client(provider, kind, _structured_response(kind))

    result = provider.chat_structured(
        [{"role": "user", "content": "give me data"}],
        response_model=_StructuredModel,
        stage="writer",
    )

    assert result.name == "ok"
    counters = get_metrics().get_metrics()["counters"]
    assert _counter_total(counters, "llm.calls") == 1
    assert _counter_total(counters, "llm.input_tokens") == 11
    assert _counter_total(counters, "llm.output_tokens") == 7
    expected_cached = 3 if kind == "openai" else 0
    assert _counter_total(counters, "llm.cached_tokens") == expected_cached
    assert any("stage=writer" in key for key in counters if key.startswith("llm.input_tokens{"))


@pytest.mark.parametrize("kind", ["openai", "anthropic", "gemini", "ollama"])
def test_chat_records_provider_token_counters(kind, monkeypatch):
    from services.metrics import get_metrics

    provider = _make_provider(kind, monkeypatch)
    _configure_client(provider, kind, _chat_response(kind))

    result = provider.chat(
        [{"role": "user", "content": "hello"}],
        model=provider.default_model,
    )

    assert result.text == "hello"
    counters = get_metrics().get_metrics()["counters"]
    assert _counter_total(counters, "llm.calls") == 1
    assert _counter_total(counters, "llm.input_tokens") == 5
    assert _counter_total(counters, "llm.output_tokens") == 4
    expected_cached = 2 if kind == "openai" else 0
    assert _counter_total(counters, "llm.cached_tokens") == expected_cached


@pytest.mark.parametrize("kind", ["openai", "anthropic", "gemini", "ollama"])
def test_chat_structured_failure_records_stage_once(kind, monkeypatch):
    from services.llm.errors import ProviderServerError

    provider = _make_provider(kind, monkeypatch)
    provider.retry_attempts = 1
    failures = []
    monkeypatch.setattr(
        "services.llm.record_provider_failure",
        lambda *args, **kwargs: failures.append(args),
    )
    monkeypatch.setattr(
        provider,
        "_do_chat_with_schema",
        MagicMock(side_effect=ProviderServerError("upstream down")),
    )

    with pytest.raises(ProviderServerError):
        provider.chat_structured(
            [{"role": "user", "content": "give me data"}],
            response_model=_StructuredModel,
            stage="writer",
        )

    assert failures == [(provider.provider_id, provider.default_model, "writer")]


@pytest.mark.parametrize("kind", ["openai", "anthropic", "gemini", "ollama"])
def test_chat_failure_records_stage_once(kind, monkeypatch):
    from services.llm.errors import ProviderServerError

    provider = _make_provider(kind, monkeypatch)
    provider.retry_attempts = 1
    failures = []
    monkeypatch.setattr(
        "services.llm.record_provider_failure",
        lambda *args, **kwargs: failures.append(args),
    )
    monkeypatch.setattr(
        provider,
        "_do_chat",
        MagicMock(side_effect=ProviderServerError("upstream down")),
    )

    with pytest.raises(ProviderServerError):
        provider.chat([{"role": "user", "content": "hello"}], stage="selector")

    assert failures == [(provider.provider_id, provider.default_model, "selector")]
