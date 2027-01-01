"""Text utilities - pure helper functions with minimal dependencies."""

from __future__ import annotations

import re
from html import escape as html_escape
from html.parser import HTMLParser
from typing import Any

__all__ = [
    "esc_xml_text",
    "esc_xml_attr",
    "escape_prompt_data",
    "truncate",
    "sanitize_html",
    "extract_hashtags",
]


def esc_xml_text(text: str) -> str:
    """Escape text content for safe embedding in XML tags within LLM prompts."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def esc_xml_attr(text: str) -> str:
    """Escape a value for safe embedding in XML attributes within LLM prompts."""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("'", "&apos;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _escape_prompt_value(value: Any) -> Any:
    if isinstance(value, str):
        return esc_xml_text(value)
    if isinstance(value, dict):
        return escape_prompt_data(value)
    if isinstance(value, list):
        return [_escape_prompt_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_escape_prompt_value(item) for item in value)
    return value


def escape_prompt_data(data: dict[str, Any]) -> dict[str, Any]:
    """Escape all string values in prompt_data for safe XML embedding."""
    return {key: _escape_prompt_value(value) for key, value in data.items()}


def truncate(text: str, length: int, suffix: str = "...") -> str:
    """Truncate text to length, breaking on word boundaries."""
    if length < 0:
        raise ValueError("length must be non-negative")
    if not text:
        return ""
    if len(text) <= length:
        return text
    if length <= len(suffix):
        return suffix[:length]
    truncated = text[: length - len(suffix)]
    last_space = truncated.rfind(" ")
    if last_space > 0:
        truncated = truncated[:last_space]
    return truncated + suffix


_DANGEROUS_TAGS = frozenset({
    "script", "style", "iframe", "noscript", "object", "embed", "form",
})

_DANGEROUS_SCHEMES = ("javascript:", "vbscript:", "data:")
_CONTROL_WS_RE = re.compile(r"[\x00-\x20\x7f]+")
_ATTR_NAME_RE = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_.:-]*$")


class _TagStripper(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.result: list[str] = []
        self._skip_data = False
        self._skip_stack: list[str] = []

    def handle_data(self, data: str) -> None:
        if self._skip_data:
            return
        self.result.append(html_escape(data, quote=False))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _DANGEROUS_TAGS:
            self._skip_data = True
            self._skip_stack.append(tag)
            return

        filtered_attrs: list[tuple[str, str | None]] = []
        for name, value in attrs:
            name_lower = name.lower()
            if not _ATTR_NAME_RE.match(name_lower):
                continue
            if name_lower.startswith("on") and len(name_lower) > 2:
                continue
            if value:
                normalized = _CONTROL_WS_RE.sub("", value.lower())
                if any(pat in normalized for pat in _DANGEROUS_SCHEMES):
                    continue
                if "expression(" in normalized:
                    continue
            filtered_attrs.append((name_lower, value))

        if filtered_attrs:
            rendered = []
            for name, value in filtered_attrs:
                if value is None:
                    rendered.append(f" {name}")
                else:
                    escaped = html_escape(value, quote=True)
                    rendered.append(f' {name}="{escaped}"')
            self.result.append(f"<{tag}{''.join(rendered)}>")
        else:
            self.result.append(f"<{tag}>")

    def handle_endtag(self, tag: str) -> None:
        if tag in _DANGEROUS_TAGS:
            if self._skip_stack and self._skip_stack[-1] == tag:
                self._skip_stack.pop()
                if not self._skip_stack:
                    self._skip_data = False
            return
        self.result.append(f"</{tag}>")

    def handle_comment(self, data: str) -> None:
        pass

    def unknown_decl(self, data: str) -> None:
        pass


def sanitize_html(html: str) -> str:
    """Remove dangerous HTML tags and strip event handler attributes.

    Strips dangerous tags, event handler attributes, and script/data URIs.
    Preserves safe tags and attributes; malformed input fails closed as
    escaped text instead of returning unsanitized markup.
    """
    if not html:
        return ""

    parser = _TagStripper()
    try:
        parser.feed(html)
        parser.close()
    except (ValueError, TypeError, AttributeError):
        return html_escape(html, quote=False)
    return "".join(parser.result)


def extract_hashtags(text: str) -> list[str]:
    """Extract #hashtags from text."""
    if not text:
        return []
    pattern = r"#[a-zA-Z][a-zA-Z0-9_]*"
    return re.findall(pattern, text)
