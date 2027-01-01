from __future__ import annotations

import abc
import json
import logging
import threading
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Optional, Type, TypeVar

from pydantic import BaseModel, ValidationError

from constants import DEFAULT_LLM_TIMEOUT_SECONDS
from services.llm.errors import ProviderServerError, ProviderTimeoutError, RateLimitError
from services.llm.dispatcher import ProviderDispatcher
from services.llm.json_utils import extract_json
from utils.text import esc_xml_text
from services.provider_base import BaseProvider, ProviderManager
from services.tracing import get_current_trace_id

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


def _bounded_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(parsed, minimum), maximum)


def _bounded_float(value: Any, default: float, minimum: float, maximum: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return min(max(parsed, minimum), maximum)


def _usage_value(source: Any, key: str) -> Any:
    if isinstance(source, dict):
        return source.get(key)
    return getattr(source, key, None)


def _usage_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return max(0, int(value))


def _extract_token_usage(raw_response: Any) -> tuple[int, int, int, int]:
    """Return (tokens_used, input_tokens, output_tokens, cached_tokens)."""
    usage = _usage_value(raw_response, "usage")
    if usage is not None:
        input_raw = _usage_value(usage, "prompt_tokens")
        if input_raw is None:
            input_raw = _usage_value(usage, "input_tokens")
        output_raw = _usage_value(usage, "completion_tokens")
        if output_raw is None:
            output_raw = _usage_value(usage, "output_tokens")
        input_tokens = _usage_int(input_raw)
        output_tokens = _usage_int(output_raw)
        total_tokens = _usage_int(_usage_value(usage, "total_tokens"))
        if total_tokens == 0:
            total_tokens = input_tokens + output_tokens
        cached_tokens = _usage_int(_usage_value(usage, "cached_tokens"))
        if cached_tokens == 0:
            details = _usage_value(usage, "prompt_tokens_details")
            if details is not None:
                cached_tokens = _usage_int(
                    _usage_value(details, "cached_tokens")
                )
        return total_tokens, input_tokens, output_tokens, cached_tokens
    prompt_eval = _usage_value(raw_response, "prompt_eval_count")
    eval_count = _usage_value(raw_response, "eval_count")
    if prompt_eval is not None or eval_count is not None:
        input_tokens = _usage_int(prompt_eval)
        output_tokens = _usage_int(eval_count)
        return input_tokens + output_tokens, input_tokens, output_tokens, 0
    usage_metadata = _usage_value(raw_response, "usage_metadata")
    if usage_metadata is not None:
        input_tokens = _usage_int(
            _usage_value(usage_metadata, "prompt_token_count")
        )
        output_tokens = _usage_int(
            _usage_value(usage_metadata, "candidates_token_count")
        )
        total_tokens = _usage_int(
            _usage_value(usage_metadata, "total_token_count")
        )
        if total_tokens == 0:
            total_tokens = input_tokens + output_tokens
        cached_tokens = _usage_int(
            _usage_value(usage_metadata, "cached_content_token_count")
        )
        return total_tokens, input_tokens, output_tokens, cached_tokens
    return 0, 0, 0, 0


class BatchError(Exception):
    def __init__(self, errors: list[Optional[Exception]], results: list):
        self.errors = errors
        self.results = results
        failed = sum(1 for e in errors if e is not None)
        super().__init__(f"{failed}/{len(errors)} calls failed")


@dataclass
class LLMResponse:
    text: str
    model: str
    tokens_used: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    latency_ms: float = 0.0


@dataclass
class ToolDefinition:
    name: str
    description: str
    parameters: dict
    required: list[str] = field(default_factory=list)
    fn: Optional[Callable[..., Any]] = field(default=None, repr=False)


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class ToolResult:
    id: str
    name: str
    content: str


@dataclass
class ToolCallingResponse:
    text: str
    model: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    tokens_used: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    latency_ms: float = 0.0


class BaseLLMProvider(BaseProvider, abc.ABC):
    default_model: str = ""

    RETRY_BASE_DELAY = 5.0
    RETRY_MAX_DELAY = 180.0
    RETRY_MAX_ATTEMPTS = 3

    def __init__(self, provider_id: str, config: dict):
        super().__init__(provider_id, config)
        self._client = None
        self._client_lock = threading.Lock()
        self.retry_attempts = _bounded_int(config.get("retry_attempts"), 3, 1, 8)
        self.retry_base_delay_seconds = _bounded_float(
            config.get("retry_base_delay_seconds"), self.RETRY_BASE_DELAY, 1.0, 60.0,
        )
        self.retry_max_delay_seconds = _bounded_float(
            config.get("retry_max_delay_seconds"), self.RETRY_MAX_DELAY, 5.0, 600.0,
        )
        if self.retry_max_delay_seconds < self.retry_base_delay_seconds:
            self.retry_max_delay_seconds = self.retry_base_delay_seconds
        self.max_concurrent = _bounded_int(config.get("max_concurrent"), 1, 1, 64)
        self.dispatcher_wait_timeout_seconds = _bounded_int(
            config.get("dispatcher_wait_timeout_seconds"), 120, 1, 600,
        )
        self.dispatcher_slot_ttl_seconds = _bounded_int(
            config.get("timeout_seconds"), 120, 1, 600,
        ) + 60
        self.dispatcher = ProviderDispatcher(self)

    @property
    def client(self):
        if self._client is None:
            with self._client_lock:
                if self._client is None:
                    self._client = self._create_client()
        return self._client

    def _retry_with_backoff(
            self,
            func: Callable[..., T],
            model: str | None,
            *args: Any,
            failure_stage: str = "",
            **kwargs: Any,
        ) -> T:
        """Run ``func`` through the dispatcher's retry and backoff policy."""
        return self.dispatcher.call(
            func, model, *args, failure_stage=failure_stage, **kwargs,
        )

    def _dispatch_stream(
        self,
        operation: Callable[[], Iterator[str]],
        model: str | None,
        *,
        failure_stage: str = "",
    ) -> Iterator[str]:
        """Route a provider stream through the shared concurrency dispatcher."""
        return self.dispatcher.stream(operation, model, failure_stage=failure_stage)

    def _record_success(
        self,
        model: str,
        tokens_used: int = 0,
        stage: str = "",
        input_tokens: int = 0,
        output_tokens: int = 0,
        cached_tokens: int = 0,
        latency_ms: float = 0.0,
        article_id: int | None = None,
    ) -> None:
        from services.llm import record_provider_success
        record_provider_success(
            self.provider_id,
            model,
            tokens_used,
            stage,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=cached_tokens,
            latency_ms=latency_ms,
            article_id=article_id,
        )

    def _record_token_usage(
        self,
        model: str,
        *,
        stage: str = "",
        input_tokens: int = 0,
        output_tokens: int = 0,
        cached_tokens: int = 0,
    ) -> None:
        from services.llm import record_token_usage
        record_token_usage(
            self.provider_id,
            model,
            stage=stage,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=cached_tokens,
        )

    def _record_failure(self, model: str, stage: str = "", article_id: int | None = None) -> None:
        from services.llm import record_provider_failure
        record_provider_failure(self.provider_id, model, stage, article_id=article_id)

    @abc.abstractmethod
    def _create_client(self) -> Any:
        """Create and return the provider-specific client instance."""
        ...

    def close(self) -> None:
        """Close the cached SDK client and its HTTP transport, if created."""
        with self._client_lock:
            client = self._client
            self._client = None
        if client is None:
            return
        close = getattr(client, "close", None)
        if callable(close):
            close()
            return
        # Ollama's wrapper does not expose close(), but its documented
        # ``_client`` member is the HTTPX client it created.
        underlying_client = getattr(client, "_client", None)
        underlying_close = getattr(underlying_client, "close", None)
        if callable(underlying_close):
            underlying_close()

    @abc.abstractmethod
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
        """Basic chat completion, returns raw text."""
        ...

    @abc.abstractmethod
    def chat_streaming(
        self,
        messages: list[dict[str, str]],
        model: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 2048,
        **kwargs: Any,
    ) -> Iterator[str]:
        """Stream chat completion, yielding text chunks as they arrive."""
        ...

    def chat_structured(
        self,
        messages: list[dict[str, str]],
        response_model: Type[T],
        model: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = 0.0,
        max_tokens: int = 4096,
        max_validation_retries: int = 2,
        stage: str = "",
        reasoning_effort: Optional[str] = None,
    ) -> T:
        """Return the response validated against ``response_model``.

        Sends the JSON schema derived from ``response_model``. On validation
        failure it retries once with the error and expected schema when
        ``max_validation_retries > 0``, otherwise it raises. ``stage`` labels
        tracing metrics and ``reasoning_effort`` is passed only to providers
        that support it.
        """
        from services.metrics import get_metrics

        trace_id = get_current_trace_id()
        schema = response_model.model_json_schema()
        logger.info(
            "TraceID=%s: LLM call to %s (model=%s, stage=%s) - structured output: %s",
            trace_id,
            self.provider_id,
            model or self.default_model,
            stage,
            response_model.__name__,
        )
        t0 = time.monotonic()
        resp = self._chat_with_schema(
            messages, response_model, system, temperature, max_tokens, schema,
            model=model, reasoning_effort=reasoning_effort, stage=stage,
        )
        latency_ms = (time.monotonic() - t0) * 1000
        try:
            resp = extract_json(resp)
            result = response_model.model_validate_json(resp)
            self._record_success(model or self.default_model, stage=stage, latency_ms=latency_ms)
            logger.info(
                "TraceID=%s: LLM call succeeded for %s (model=%s, stage=%s)",
                trace_id,
                response_model.__name__,
                model or self.default_model,
                stage,
            )
            return result
        except (KeyboardInterrupt, SystemExit):
            raise
        except (ValidationError, json.JSONDecodeError, ImportError,
                ValueError, AttributeError) as e:
            logger.warning(
                "TraceID=%s: Validation failed for %s: %s. Raw response: %s",
                trace_id,
                response_model.__name__,
                e,
                resp[:500] if resp else "(empty)",
            )
            get_metrics().counter_inc(
                "llm.validation_failures",
                labels={"model": model or self.default_model, "provider": self.provider_id},
            )
            if max_validation_retries > 0:
                get_metrics().counter_inc(
                    "llm.validation_retries",
                    labels={"model": self.default_model, "provider": self.provider_id},
                )
                import json as json_mod
                schema_json = json_mod.dumps(schema, indent=2)
                retry_messages = list(messages)
                retry_messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"Your previous response failed validation: {e}.\n\n"
                            f"Expected JSON format (Pydantic schema):\n{schema_json}\n\n"
                            f"Please respond with valid JSON matching this schema exactly."
                        ),
                    },
                )
                resp = self._chat_with_schema(
                    retry_messages,
                    response_model,
                    system,
                    temperature,
                    max_tokens,
                    schema,
                    model=model,
                    reasoning_effort=reasoning_effort,
                    stage=stage,
                )
                resp = extract_json(resp)
                result = response_model.model_validate_json(resp)
                self._record_success(model or self.default_model, stage=stage, latency_ms=latency_ms)
                return result
            raise

    def chat_structured_batch(
        self,
        requests: list[dict],
        response_model: Type[T],
        model: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = 0.0,
        max_tokens: int = 4096,
        max_validation_retries: int = 2,
        stage: str = "",
        max_workers: int = 4,
        timeout: float = DEFAULT_LLM_TIMEOUT_SECONDS,
    ) -> list[T]:
        """Run structured chat requests on a bounded thread pool.

        ``timeout`` is retained for compatibility; the configured HTTP provider
        timeout is authoritative because a future cannot cancel a running
        synchronous request. Raises ``BatchError`` if any call fails.
        """
        results: list[Optional[T]] = [None] * len(requests)
        errors: list[Optional[Exception]] = [None] * len(requests)

        def _call_one(index: int, req: dict) -> None:
            try:
                msgs = req.get("messages", [])
                sys_prompt = req.get("system") or system
                result = self.chat_structured(
                    messages=msgs,
                    response_model=response_model,
                    model=model,
                    system=sys_prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    max_validation_retries=max_validation_retries,
                    stage=stage,
                )
                results[index] = result
            except (ValidationError, json.JSONDecodeError, ImportError,
                    ValueError, AttributeError, RateLimitError,
                    ProviderTimeoutError, ProviderServerError) as e:
                errors[index] = e
            except (KeyboardInterrupt, SystemExit):
                raise

        executor = ThreadPoolExecutor(max_workers=max_workers)
        try:
            futures = [
                executor.submit(_call_one, i, req)
                for i, req in enumerate(requests)
            ]
            for i, future in enumerate(futures):
                try:
                    future.result()
                except (CancelledError, RuntimeError) as e:
                    if errors[i] is None:
                        errors[i] = e
        finally:
            executor.shutdown(wait=True, cancel_futures=True)

        if any(e is not None for e in errors):
            raise BatchError(errors, results)
        return [r for r in results if r is not None]

    @abc.abstractmethod
    def _chat_with_schema(
        self,
        messages: list[dict[str, str]],
        response_model: Any,
        system: Optional[str],
        temperature: float,
        max_tokens: int,
        schema: dict,
        model: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        stage: str = "",
    ) -> str:
        """Provider-specific schema-guided chat, returns raw JSON string."""
        ...

    @abc.abstractmethod
    def _call_api_with_tools(
        self,
        model: str,
        messages: list[dict],
        tools: list[ToolDefinition],
        tool_choice: Optional[str],
        temperature: float,
        max_tokens: int,
    ) -> tuple[Any, Any]:
        """Make the provider-specific tool-calling call.

        Returns ``(response, raw_response)``; the raw response supplies usage.
        """
        ...

    @abc.abstractmethod
    def _extract_text_and_tool_calls(
        self, response: Any,
    ) -> tuple[str, list[ToolCall]]:
        """Return (text_content, tool_calls) from the provider response."""
        ...

    @abc.abstractmethod
    def _format_tool_result(
        self, tool_call: ToolCall, result_content: str,
    ) -> dict:
        """Return the provider-specific message dict for a tool result."""
        ...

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
        """Run the tool-calling loop up to ``max_iterations`` rounds."""
        model = model or self.default_model
        all_messages = self._build_messages(messages, system)

        tool_call_map: dict[str, tuple[str, Callable]] = {}
        for tool in tools:
            if hasattr(tool, "fn") and callable(tool.fn):
                tool_call_map[tool.name] = (tool.name, tool.fn)

        accumulated_text: list[str] = []
        total_tokens = 0
        total_input_tokens = 0
        total_output_tokens = 0
        total_cached_tokens = 0
        total_latency_ms = 0.0
        iteration = 0
        while iteration < max_iterations:
            iteration += 1

            started = time.monotonic()
            response, raw_response = self._call_api_with_tools(
                model=model,
                messages=all_messages,
                tools=tools,
                tool_choice=tool_choice,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            latency_ms = (time.monotonic() - started) * 1000
            tokens_used, input_tokens, output_tokens, cached_tokens = (
                _extract_token_usage(raw_response)
            )
            total_tokens += tokens_used
            total_input_tokens += input_tokens
            total_output_tokens += output_tokens
            total_cached_tokens += cached_tokens
            total_latency_ms += latency_ms

            text_content, tool_calls_found = self._extract_text_and_tool_calls(response)
            self._record_success(
                model,
                tokens_used=tokens_used,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_tokens=cached_tokens,
                latency_ms=latency_ms,
            )

            if text_content:
                all_messages.append({"role": "assistant", "content": text_content})
                accumulated_text.append(text_content)

            if not tool_calls_found:
                return ToolCallingResponse(
                    text=text_content,
                    model=model,
                    tool_calls=[],
                    tokens_used=total_tokens,
                    input_tokens=total_input_tokens,
                    output_tokens=total_output_tokens,
                    cached_tokens=total_cached_tokens,
                    latency_ms=total_latency_ms,
                )

            for tc in tool_calls_found:
                fn_name = tc.name
                fn_args = tc.arguments
                if isinstance(fn_args, str):
                    import json

                    try:
                        fn_args = json.loads(fn_args)
                    except json.JSONDecodeError:
                        fn_args = {}

                result_content = ""
                if fn_name in tool_call_map:
                    try:
                        _, fn = tool_call_map[fn_name]
                        result_content = esc_xml_text(str(fn(**fn_args)))
                    except (KeyboardInterrupt, SystemExit):
                        raise
                    except Exception as e:  # noqa: BLE001 - return tool errors to model
                        result_content = esc_xml_text(f"Error: {e}")
                else:
                    result_content = esc_xml_text(f"Unknown tool: {fn_name}")

                all_messages.append(
                    {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {
                                    "name": tc.name,
                                    "arguments": (
                                        tc.arguments
                                        if isinstance(tc.arguments, str)
                                        else tc.arguments
                                    ),
                                },
                            },
                        ],
                    },
                )

                tool_result_msg = self._format_tool_result(tc, result_content)
                all_messages.append(tool_result_msg)

        return ToolCallingResponse(
            text="\n".join(accumulated_text),
            model=model,
            tool_calls=[],
            tokens_used=total_tokens,
            input_tokens=total_input_tokens,
            output_tokens=total_output_tokens,
            cached_tokens=total_cached_tokens,
            latency_ms=total_latency_ms,
        )

    def _build_messages(
        self, messages: list[dict], system: Optional[str],
    ) -> list[dict]:
        """Build message list with optional system prompt prepended."""
        result = []
        if system:
            result.append({"role": "system", "content": system})
        result.extend(messages)
        return result


# Shared provider manager for LLM providers
_manager = ProviderManager("llm", retire_on_clear=True)

# Backward-compatible module-level exports
_PROVIDER_REGISTRY = _manager._registry
register_provider = _manager.register


def get_provider_class(provider_type: str) -> type[BaseLLMProvider]:
    return _manager.get_class(provider_type)  # type: ignore[return-value]
