import logging
import time
from typing import Any, Iterator, Optional, cast

import httpx
from schemas.common import resolve_env_vars
from services.circuit_breaker import circuit_protected
from services.llm.base import (
    BaseLLMProvider,
    LLMResponse,
    ToolCall,
    ToolCallingResponse,
    ToolDefinition,
    register_provider,
)
from services.llm.errors import make_error_handler
from services.llm.httpx_transport import create_httpx_client

from schemas.llm import AnthropicConfig

logger = logging.getLogger(__name__)

_HTTPX_LIMITS = httpx.Limits(max_connections=100, max_keepalive_connections=20)


def _handle_anthropic_error(e: Exception) -> Exception:
    """Convert Anthropic SDK exceptions to our custom exceptions."""
    from anthropic import (
        APIConnectionError,
        APITimeoutError,
        AuthenticationError,
        RateLimitError,
    )

    return make_error_handler(
        "Anthropic",
        rate_limit_exc=(RateLimitError,),
        auth_exc=AuthenticationError,
        timeout_exc=(APITimeoutError, APIConnectionError),
    )(e)


@register_provider("anthropic")
class AnthropicProvider(BaseLLMProvider):
    def __init__(self, provider_id: str, config: dict):
        super().__init__(provider_id, resolve_env_vars(config))
        cfg = AnthropicConfig(**self.config)
        self.default_model = cfg.model
        self.max_tokens = cfg.max_tokens
        self._api_key = cfg.api_key
        self._timeout = cfg.timeout_seconds
        self.retry_attempts = cfg.retry_attempts

    def _create_client(self):
        from anthropic import Anthropic

        http_client = create_httpx_client(limits=_HTTPX_LIMITS, timeout=self._timeout)
        return Anthropic(
            api_key=self._api_key,
            timeout=self._timeout,
            max_retries=0,
            http_client=http_client,
        )

    @circuit_protected("llm_anthropic")
    def _do_chat(
        self,
        messages: list[dict[str, str]],
        model: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = 0.0,
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> LLMResponse:
        model = model or self.default_model
        call_kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if system:
            call_kwargs["system"] = system
        t0 = time.monotonic()
        try:
            resp = self.client.messages.create(**call_kwargs)
        except (KeyboardInterrupt, SystemExit):
            raise
        except (ImportError, httpx.HTTPError, ConnectionError,
                TimeoutError, ValueError, Exception) as e:
            raise _handle_anthropic_error(e) from e
        latency_ms = (time.monotonic() - t0) * 1000
        if not resp.content:
            raise RuntimeError(f"Anthropic returned empty content for model {model}")
        input_toks = resp.usage.input_tokens if resp.usage else 0
        output_toks = resp.usage.output_tokens if resp.usage else 0
        cached_toks = getattr(resp.usage, "cacheMetrics", None)
        if cached_toks:
            cached_toks = getattr(cached_toks, "input_tokens", 0) or 0
        else:
            cached_toks = 0
        return LLMResponse(
            text=resp.content[0].text,
            model=model,
            tokens_used=input_toks + output_toks,
            input_tokens=input_toks,
            output_tokens=output_toks,
            cached_tokens=cached_toks,
            latency_ms=latency_ms,
        )

    def chat(
        self,
        messages: list[dict[str, str]],
        model: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = 0.0,
        max_tokens: int = 4096,
        stage: str = "",
        **kwargs: Any,
    ) -> LLMResponse:
        response = cast(LLMResponse, self._retry_with_backoff(
            self._do_chat, model,
            messages=messages, system=system, temperature=temperature, max_tokens=max_tokens,
            failure_stage=stage, **kwargs,
        ))
        self._record_success(
            response.model or model or self.default_model,
            tokens_used=response.tokens_used,
            stage=stage,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            cached_tokens=response.cached_tokens,
            latency_ms=response.latency_ms,
        )
        return response

    def chat_streaming(
        self,
        messages: list[dict[str, str]],
        model: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 2048,
        **kwargs: Any,
    ) -> Iterator[str]:
        stream_model = model or self.default_model
        return self._dispatch_stream(
            lambda: self._do_chat_streaming(
                messages, model=model, system=system, temperature=temperature,
                max_tokens=max_tokens, **kwargs,
            ),
            stream_model,
        )

    @circuit_protected("llm_anthropic")
    def _do_chat_streaming(
        self,
        messages: list[dict[str, str]],
        model: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 2048,
        **kwargs: Any,
    ) -> Iterator[str]:
        model = model or self.default_model
        call_kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True,
        }
        if system:
            call_kwargs["system"] = system
        try:
            with self.client.messages.stream(**call_kwargs) as stream:
                for text in stream.text_stream:
                    yield text
        except (KeyboardInterrupt, SystemExit):
            raise
        except (ImportError, httpx.HTTPError, ConnectionError,
                TimeoutError, ValueError, Exception) as e:
            raise _handle_anthropic_error(e) from e

    @circuit_protected("llm_anthropic")
    def _do_chat_with_schema(
        self,
        messages: list[dict[str, str]],
        response_model,
        system: Optional[str],
        temperature: float,
        max_tokens: int,
        schema: dict,
        model: Optional[str] = None,
        stage: str = "",
    ) -> str:
        model = model or self.default_model
        call_kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "output_format": {"type": "json_schema", "schema": schema},
        }
        if system:
            call_kwargs["system"] = system
        try:
            resp = self.client.messages.create(**call_kwargs)
        except (KeyboardInterrupt, SystemExit):
            raise
        except (ImportError, httpx.HTTPError, ConnectionError,
                TimeoutError, ValueError, Exception) as e:
            raise _handle_anthropic_error(e) from e
        usage = resp.usage if resp.usage else None
        cache_metrics = getattr(usage, "cacheMetrics", None) if usage else None
        self._record_token_usage(
            model,
            stage=stage,
            input_tokens=getattr(usage, "input_tokens", 0) if usage else 0,
            output_tokens=getattr(usage, "output_tokens", 0) if usage else 0,
            cached_tokens=getattr(cache_metrics, "input_tokens", 0) if cache_metrics else 0,
        )
        if not resp.content:
            raise RuntimeError(f"Anthropic returned empty content for model {model}")
        return str(resp.content[0].text)

    def _chat_with_schema(
        self,
        messages: list[dict[str, str]],
        response_model,
        system: Optional[str],
        temperature: float,
        max_tokens: int,
        schema: dict,
        model: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        stage: str = "",
    ) -> str:
        return cast(str, self._retry_with_backoff(
            self._do_chat_with_schema, model,
            messages=messages, response_model=response_model, system=system,
            temperature=temperature, max_tokens=max_tokens, schema=schema,
            stage=stage, failure_stage=stage,
        ))

    @circuit_protected("llm_anthropic")
    def _do_call_api_with_tools(
        self,
        model: str,
        messages: list[dict],
        tools: list[ToolDefinition],
        tool_choice: Optional[str],
        temperature: float,
        max_tokens: int,
    ) -> tuple[Any, Any]:
        call_kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if tools:
            call_kwargs["tools"] = [
                {
                    "name": t.name,
                    "description": t.description,
                    "input_schema": t.parameters,
                }
                for t in tools
            ]
        try:
            resp = self.client.messages.create(**call_kwargs)
        except (KeyboardInterrupt, SystemExit):
            raise
        except (ImportError, httpx.HTTPError, ConnectionError,
                TimeoutError, ValueError, Exception) as e:
            raise _handle_anthropic_error(e) from e
        if not resp.content:
            raise RuntimeError(f"Anthropic returned empty content for model {model}")
        return resp, resp

    def _call_api_with_tools(
        self,
        model: str,
        messages: list[dict],
        tools: list[ToolDefinition],
        tool_choice: Optional[str],
        temperature: float,
        max_tokens: int,
    ) -> tuple[Any, Any]:
        return cast(tuple[Any, Any], self._retry_with_backoff(
            self._do_call_api_with_tools, model, model,
            messages=messages, tools=tools, tool_choice=tool_choice,
            temperature=temperature, max_tokens=max_tokens,
        ))

    def _extract_text_and_tool_calls(
        self, response: Any,
    ) -> tuple[str, list[ToolCall]]:
        text_content = ""
        tool_calls = []
        for block in response.content:
            if block.type == "text":
                text_content += block.text
            elif block.type == "tool_use":
                tool_calls.append(
                    ToolCall(
                        id=block.id,
                        name=block.name,
                        arguments=block.input,
                    ),
                )
        return text_content, tool_calls

    def _format_tool_result(self, tool_call: ToolCall, result_content: str) -> dict:
        return {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tool_call.id,
                    "content": result_content,
                },
            ],
        }

    def chat_with_tools(
        self,
        messages: list[dict[str, str]],
        tools: list[ToolDefinition],
        tool_choice: Optional[str],
        model: Optional[str],
        system: Optional[str],
        temperature: float,
        max_tokens: int,
        max_iterations: int = 5,
    ) -> ToolCallingResponse:
        return super().chat_with_tools(
            messages, tools, tool_choice, model, system, temperature, max_tokens, max_iterations,
        )

    def health_check(self) -> dict[str, Any]:
        try:
            # Anthropic has no lightweight model-list endpoint suitable for
            # credential checks. Route the inference probe through the same
            # provider dispatcher as pipeline calls.
            self.chat(
                messages=[{"role": "user", "content": "ping"}],
                model=self.default_model,
                max_tokens=10,
            )
            return {
                "provider": self.provider_id,
                "status": "ok",
                "model": self.default_model,
            }
        except (KeyboardInterrupt, SystemExit):
            raise
        except (ImportError, httpx.HTTPError, ConnectionError,
                TimeoutError, ValueError, Exception) as e:  # noqa: BLE001 - APIError is base for all Anthropic SDK errors
            converted = _handle_anthropic_error(e)
            return {"provider": self.provider_id, "status": f"error: {converted}"}

