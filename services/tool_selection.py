"""Tool selection strategies for stage-aware tool filtering."""

from __future__ import annotations

from typing import Any, Protocol, Sequence

from services.llm.base import ToolDefinition


class ToolSelector(Protocol):
    """Protocol for tool selection strategies."""

    def select_tools(
        self,
        available_tools: Sequence[ToolDefinition],
        context: dict[str, Any] | None = None,
    ) -> list[ToolDefinition]:
        """Return the subset of ``available_tools`` selected for ``context``."""
        ...


class StageAwareToolSelector:
    """Select tools allowed by the configured stage tool names."""

    def __init__(self, tool_names: list[str] | None = None) -> None:
        self.tool_names = tool_names

    def select_tools(
        self,
        available_tools: Sequence[ToolDefinition],
        context: dict[str, Any] | None = None,
    ) -> list[ToolDefinition]:
        """Return tools in the configured allowlist, or all tools when unset."""
        if self.tool_names is None:
            return list(available_tools)

        tool_name_set = set(self.tool_names)
        return [t for t in available_tools if t.name in tool_name_set]


class KeywordToolSelector:
    """Select tools by matching query keywords through a keyword-to-tool map."""

    def __init__(
        self,
        keyword_map: dict[str, list[str]] | None = None,
        default_tools: list[str] | None = None,
    ) -> None:
        self.keyword_map = keyword_map or {}
        self.default_tools = default_tools or []

    def select_tools(
        self,
        available_tools: Sequence[ToolDefinition],
        context: dict[str, Any] | None = None,
    ) -> list[ToolDefinition]:
        """Return tools matched by query keywords, falling back to default tools."""
        if not context or "query" not in context:
            return self._get_default_tools(available_tools)

        query = context["query"].lower()
        matched_tools: set[str] = set()

        for keyword, tool_names in self.keyword_map.items():
            if keyword.lower() in query:
                matched_tools.update(tool_names)

        if not matched_tools:
            return self._get_default_tools(available_tools)

        return [t for t in available_tools if t.name in matched_tools]

    def _get_default_tools(
        self,
        available_tools: Sequence[ToolDefinition],
    ) -> list[ToolDefinition]:
        if not self.default_tools:
            return list(available_tools)
        return [t for t in available_tools if t.name in self.default_tools]
