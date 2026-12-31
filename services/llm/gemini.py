import logging
import time
from typing import Any, Iterator, Optional, cast

import httpx
from schemas.common import resolve_env_vars
from services.circuit_breaker import circuit_protected
from services.llm.httpx_transport import create_eggfetch_transport
from services.llm.base import (
    BaseLLMProvider,
    LLMResponse,
    ToolCall,
    ToolCallingResponse,
    ToolDefinition,
    register_provider,
)
from services.llm.errors import make_error_handler

from schemas.llm import GeminiConfig

logger = logging.getLogger(__name__)


def _handle_gemini_error(e: Exception) -> Exception:
    """Convert Google Gemini SDK exceptions to our custom exceptions."""
    return make_error_handler("Gemini")(e)


@register_provider("gemini")
class GeminiProvider(BaseLLMProvider):
    def __init__(self, provider_id: str, config: dict):
        super().__init__(provider_id, resolve_env_vars(config))
        cfg = GeminiConfig(**self.config)
        self.default_model = cfg.model
        self.max_tokens = cfg.max_tokens
        self.timeout_seconds = cfg.timeout_seconds
        self.retry_attempts = cfg.retry_attempts

    def _create_client(self):
        from google import genai

        transport = create_eggfetch_transport(
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
        )

        return genai.Client(
            api_key=self.config.get("api_key"),
            # The application config is in seconds; Google GenAI expects ms.
            http_options={
                "timeout": self.timeout_seconds * 1000,
                "client_args": {
                    "transport": transport,
                    "limits": httpx.Limits(max_connections=100, max_keepalive_connections=20),
                },
            },
        )

    def _build_contents(
        self, messages: list[dict[str, str]], system: Optional[str],
    ) -> tuple[list[dict], Any]:
        """Build Gemini contents format with optional system instruction."""
        contents = []
        for msg in messages:
            role = "model" if msg["role"] == "assistant" else msg["role"]
            contents.append(
                {
                    "role": role,
                    "parts": [{"text": msg["content"]}],
                },
            )
        system_instruction = None
        if system:
            system_instruction = {"parts": [{"text": system}]}
        return contents, system_instruction

    @circuit_protected("llm_gemini")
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
        contents, system_instruction = self._build_contents(messages, system)
        t0 = time.monotonic()
        try:
            resp = self.client.models.generate_content(
                model=model,
                contents=contents,
                system_instruction=system_instruction,
                generation_config={
                    "temperature": temperature,
                    "max_output_tokens": max_tokens,
                },
            )
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as e:
            raise _handle_gemini_error(e) from e
        latency_ms = (time.monotonic() - t0) * 1000
        usage = resp.usage_metadata
        if usage:
            prompt_tokens = getattr(usage, "prompt_token_count", 0) or 0
            candidates_tokens = getattr(usage, "candidates_token_count", 0) or 0
            total_tokens = getattr(usage, "total_token_count", 0) or 0
        else:
            prompt_tokens = 0
            candidates_tokens = 0
            total_tokens = 0
        return LLMResponse(
            text=resp.text or "",
            model=model,
            tokens_used=total_tokens,
            input_tokens=prompt_tokens,
            output_tokens=candidates_tokens,
            cached_tokens=0,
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

    @circuit_protected("llm_gemini")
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
        contents, system_instruction = self._build_contents(messages, system)
        try:
            response = self.client.models.generate_content(
                model=model,
                contents=contents,
                system_instruction=system_instruction,
                generation_config={
                    "temperature": temperature,
                    "max_output_tokens": max_tokens,
                },
                stream=True,
            )
            for chunk in response:
                if chunk.text:
                    yield chunk.text
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as e:
            raise _handle_gemini_error(e) from e

    @circuit_protected("llm_gemini")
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
        contents, system_instruction = self._build_contents(messages, system)
        try:
            resp = self.client.models.generate_content(
                model=model,
                contents=contents,
                system_instruction=system_instruction,
                generation_config={
                    "temperature": temperature,
                    "max_output_tokens": max_tokens,
                    "response_mime_type": "application/json",
                    "response_schema": schema,
                },
            )
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as e:
            raise _handle_gemini_error(e) from e
        usage = getattr(resp, "usage_metadata", None)
        self._record_token_usage(
            model,
            stage=stage,
            input_tokens=getattr(usage, "prompt_token_count", 0) if usage else 0,
            output_tokens=getattr(usage, "candidates_token_count", 0) if usage else 0,
        )
        return resp.text or "{}"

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

    @circuit_protected("llm_gemini")
    def _do_call_api_with_tools(
        self,
        model: str,
        messages: list[dict],
        tools: list[ToolDefinition],
        tool_choice: Optional[str],
        temperature: float,
        max_tokens: int,
    ) -> tuple[Any, Any]:
        all_messages = list(messages)
        contents, system_instruction = self._build_contents(all_messages, None)
        call_kwargs: dict[str, Any] = {
            "model": model,
            "contents": contents,
            "generation_config": {
                "temperature": temperature,
                "max_output_tokens": max_tokens,
            },
        }
        if system_instruction:
            call_kwargs["system_instruction"] = system_instruction
        if tools:
            call_kwargs["tools"] = [
                {
                    "function_declarations": [
                        {
                            "name": tool.name,
                            "description": tool.description,
                            "parameters": tool.parameters,
                        }
                        for tool in tools
                    ],
                },
            ]
        try:
            resp = self.client.models.generate_content(**call_kwargs)
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as e:
            raise _handle_gemini_error(e) from e
        if not resp.candidates:
            raise RuntimeError(f"Gemini returned no candidates for model {model}")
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
        candidate = response.candidates[0]
        content_parts = candidate.content.parts
        text_content = ""
        tool_calls = []
        for part in content_parts:
            if hasattr(part, "text") and part.text:
                text_content += part.text
            if hasattr(part, "function_call") and part.function_call:
                fc = part.function_call
                fn_args = {}
                if hasattr(fc, "args") and fc.args:
                    fn_args = fc.args
                tool_calls.append(
                    ToolCall(
                        id=fc.id or "",
                        name=fc.name,
                        arguments=fn_args,
                    ),
                )
        return text_content, tool_calls

    def _format_tool_result(self, tool_call: ToolCall, result_content: str) -> dict:
        return {
            "role": "user",
            "parts": [
                {
                    "function_response": {
                        "id": tool_call.id,
                        "name": tool_call.name,
                        "response": {"result": result_content},
                    },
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
            result = self.client.models.list()
            return {
                "provider": self.provider_id,
                "status": "ok",
                "model": self.default_model,
                "available_models": [m.name for m in result.models[:10]],
            }
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as e:  # noqa: BLE001 - SDK error types vary across API versions
            converted = _handle_gemini_error(e)
            return {"provider": self.provider_id, "status": f"error: {converted}"}

