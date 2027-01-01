import atexit
import logging
import os
import threading
from typing import Any, Tuple, cast

import redis.exceptions

import services.llm.anthropic
import services.llm.gemini
import services.llm.ollama
import services.llm.openai  # noqa: F401 - registers provider plugin
from schemas.llm import load_providers_config
from schemas.pipeline import get_role_config
from services.circuit_breaker import CircuitOpenError, get_breaker
from services.llm.base import BaseLLMProvider, _manager
from services.llm.errors import ProviderServerError, ProviderTimeoutError

logger = logging.getLogger(__name__)
atexit.register(_manager.close_all)

_LLM_FAILURE_THRESHOLD = int(os.environ.get("CIRCUIT_BREAKER_FAILURE_THRESHOLD", "5"))
_LLM_RECOVERY_TIMEOUT = 60.0

_providers_config_mtime: int | None = None
_providers_config_lock = threading.Lock()


def _get_providers_config_cached():
    global _providers_config_mtime
    from schemas.llm import default_providers_path

    config = load_providers_config()
    try:
        mtime = default_providers_path().stat().st_mtime_ns
    except OSError:
        mtime = None
    with _providers_config_lock:
        if _providers_config_mtime != mtime:
            if _providers_config_mtime is not None:
                _manager.clear_cache()
            _providers_config_mtime = mtime
    return config


def clear_provider_cache() -> None:
    """Drop all cached LLM provider instances."""
    global _providers_config_mtime
    _manager.clear_cache()
    _providers_config_mtime = None
    from services.config_cache import get_config_cache

    get_config_cache().invalidate_all()


def get_provider_by_id(provider_id: str) -> BaseLLMProvider:
    return cast(BaseLLMProvider, _manager.get_cached(provider_id, _get_providers_config_cached))


def get_provider_for_role(role: str) -> Tuple[BaseLLMProvider, str, int, str]:
    """Returns (provider, model, max_tokens, provider_id) for a pipeline role.

    Falls back to other enabled providers when the primary circuit is open OR
    on transient errors (RateLimitError, ProviderTimeoutError, ProviderServerError, ConnectionError).
    Raises CircuitOpenError only if ALL enabled providers have open circuits or fail.
    """
    for provider, model, max_tokens, provider_id in get_provider_chain(role):
        return provider, model, max_tokens, provider_id
    raise CircuitOpenError(f"All LLM providers failed for role: {role}")


def get_provider_chain(role: str):
    """Yield (provider, model, max_tokens, provider_id) tuples.

    Yields the primary provider first, then enabled fallbacks in configuration
    order, skipping providers whose circuit is open. A provider that cannot be
    constructed is skipped rather than fatal.
    """
    rc = get_role_config(role)
    breaker = get_breaker(
        f"llm:{rc.provider}:{rc.model}:{role}",
        failure_threshold=_LLM_FAILURE_THRESHOLD,
        recovery_timeout=_LLM_RECOVERY_TIMEOUT,
    )
    if breaker.is_available():
        try:
            provider = get_provider_by_id(rc.provider)
        except (ImportError, AttributeError, ValueError, KeyError, RuntimeError) as e:
            logger.error(
                "Primary LLM provider %r could not be created (%s); trying fallbacks",
                rc.provider,
                e,
            )
        else:
            yield provider, rc.model, rc.max_tokens, rc.provider
    else:
        logger.warning(
            "LLM provider %s/%s circuit open, trying fallbacks", rc.provider, rc.model,
        )

    config = _get_providers_config_cached()
    for pdef in config.providers:
        if pdef.id == rc.provider or not pdef.enabled:
            continue
        fallback_model = pdef.config.get("model", "")
        if not fallback_model:
            continue
        fallback_breaker = get_breaker(
            f"llm:{pdef.id}:{fallback_model}:{role}",
            failure_threshold=_LLM_FAILURE_THRESHOLD,
            recovery_timeout=_LLM_RECOVERY_TIMEOUT,
        )
        if not fallback_breaker.is_available():
            continue
        try:
            provider = get_provider_by_id(pdef.id)
        except (ImportError, AttributeError, ValueError, KeyError, RuntimeError) as e:
            logger.warning("Skipping LLM fallback provider %r: %s", pdef.id, e)
            continue
        logger.info("Falling back to LLM provider %s", pdef.id)
        yield (
            provider,
            fallback_model,
            pdef.config.get("max_tokens", rc.max_tokens),
            pdef.id,
        )


def _token_count(value: Any) -> int:
    """Return a non-negative token count, ignoring non-numeric values."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return max(0, int(value))


def record_token_usage(
    provider_id: str,
    model: str,
    stage: str = "",
    input_tokens: int = 0,
    output_tokens: int = 0,
    cached_tokens: int = 0,
    tokens_used: int = 0,
) -> None:
    """Record token usage counters for an LLM call."""
    from services.metrics import get_metrics

    input_count = _token_count(input_tokens)
    output_count = _token_count(output_tokens)
    cached_count = _token_count(cached_tokens)
    total_count = _token_count(tokens_used)
    labels = {"provider": provider_id, "model": model, "stage": stage, "status": "success"}
    metrics = get_metrics()

    if input_count > 0:
        metrics.counter_inc("llm.input_tokens", value=input_count, labels=labels)
    if output_count > 0:
        metrics.counter_inc("llm.output_tokens", value=output_count, labels=labels)
    if cached_count > 0:
        metrics.counter_inc("llm.cached_tokens", value=cached_count, labels=labels)
    if total_count > 0 and input_count == 0 and output_count == 0:
        metrics.counter_inc("llm.tokens", value=total_count, labels=labels)


def record_provider_success(
    provider_id: str,
    model: str,
    tokens_used: int = 0,
    stage: str = "",
    input_tokens: int = 0,
    output_tokens: int = 0,
    cached_tokens: int = 0,
    latency_ms: float = 0.0,
    article_id: int | None = None,
) -> None:
    """Record a successful LLM call for circuit breaker tracking."""
    from services.metrics import get_metrics

    breaker_key = f"llm:{provider_id}:{model}:{stage}" if stage else f"llm:{provider_id}:{model}"
    breaker = get_breaker(breaker_key)
    breaker.record_success()

    labels = {"provider": provider_id, "model": model, "stage": stage, "status": "success"}
    metrics = get_metrics()
    metrics.counter_inc("llm.calls", labels=labels)
    record_token_usage(
        provider_id,
        model,
        stage=stage,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=cached_tokens,
        tokens_used=tokens_used,
    )

    if isinstance(latency_ms, (int, float)) and not isinstance(latency_ms, bool) and latency_ms > 0:
        metrics.histogram_observe("llm.latency_ms", latency_ms, labels=labels)


def record_provider_failure(
    provider_id: str,
    model: str,
    stage: str = "",
    article_id: int | None = None,
) -> None:
    """Record a failed LLM call for circuit breaker tracking."""
    from services.metrics import get_metrics

    breaker_key = f"llm:{provider_id}:{model}:{stage}" if stage else f"llm:{provider_id}:{model}"
    breaker = get_breaker(breaker_key)
    breaker.record_failure()

    labels = {"provider": provider_id, "model": model, "stage": stage, "status": "failure"}
    get_metrics().counter_inc("llm.calls", labels=labels)


def get_provider() -> BaseLLMProvider:
    return cast(BaseLLMProvider, _manager.get_with_fallback(load_providers_config))


def get_provider_info() -> dict:
    from services.cache import get_response_cache
    cache = get_response_cache()

    def _fetch():
        provider = get_provider()
        return provider.health_check()

    try:
        return cast(dict[str, Any], cache.get_or_set("llm:provider:info", _fetch, ttl=300))
    except (KeyboardInterrupt, SystemExit):
        raise
    except (ImportError, redis.exceptions.RedisError, CircuitOpenError,
            ProviderServerError, ProviderTimeoutError,
            ConnectionError) as e:
        logger.debug("Cache fallback for provider info: %s", e)
        return cast(dict[str, Any], _fetch())
