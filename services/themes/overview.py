"""Read-only summaries of the theme registry for admin views."""

from __future__ import annotations

from typing import Any

from services.themes.colors import parse_hex_color
from services.themes.errors import ThemeParseError
from services.themes.registry import (
    EMERGENCY_RESERVED_ID,
    RegisteredTheme,
    RegistryDiagnostics,
    ThemeRegistry,
)

_PALETTE_FIELDS = (
    "bg_primary",
    "bg_secondary",
    "bg_tertiary",
    "border",
    "text_primary",
    "text_secondary",
    "accent",
    "accent_hover",
    "link",
    "success",
    "warning",
    "error",
)


def _safe_palette(theme_obj: object) -> dict[str, str]:
    """Return only validated hex palette values for display swatches."""
    palette: dict[str, str] = {}
    for field in _PALETTE_FIELDS:
        value = getattr(theme_obj, field, None)
        if not isinstance(value, str):
            continue
        try:
            parse_hex_color(value)
        except ThemeParseError:
            continue
        palette[field] = value
    return palette


def _theme_entry(theme: RegisteredTheme, override_set: set[str]) -> dict[str, Any]:
    issue_count = 0
    warning_codes: list[str] = []
    for diag in theme.warnings:
        if diag.severity.value in ("warning", "error"):
            issue_count += 1
            warning_codes.append(diag.code)

    entry: dict[str, Any] = {
        "id": theme.id,
        "display_name": theme.display_name,
        "appearance": theme.appearance,
        "origin": theme.origin.kind,
        "valid": all(w.severity.value != "error" for w in theme.warnings),
        "issue_count": issue_count,
        "warning_codes": warning_codes,
        "content_digest": theme.content_digest,
    }
    if theme.origin.kind == "emergency":
        entry["emergency"] = True
    if theme.id in override_set:
        entry["overrides_bundled"] = True
    return entry


def build_registry_overview(
    registry: ThemeRegistry,
    diagnostics_obj: RegistryDiagnostics | None = None,
    *,
    include_palette: bool = False,
) -> dict[str, Any]:
    """Summarize registry health without exposing paths, TOML, or CSS."""
    built_at = registry.built_at or (diagnostics_obj.built_at if diagnostics_obj else "")
    override_set = set(diagnostics_obj.overrides) if diagnostics_obj else set()
    code_counts: dict[str, int] = {}
    total_errors = 0
    total_warnings = 0

    themes_list: list[dict[str, Any]] = []
    for theme in registry.list_themes():
        entry = _theme_entry(theme, override_set)
        for diag in theme.warnings:
            if diag.severity.value in ("warning", "error"):
                code_counts[diag.code] = code_counts.get(diag.code, 0) + 1
            if diag.severity.value == "error":
                total_errors += 1
            elif diag.severity.value == "warning":
                total_warnings += 1
        if include_palette:
            entry["palette"] = _safe_palette(theme.theme)
        themes_list.append(entry)

    listed = registry.list_themes()
    return {
        "registry": {
            "theme_count_total": len([t for t in listed if t.origin.kind != "emergency"]),
            "theme_count_bundled": sum(1 for t in listed if t.origin.kind == "bundled"),
            "theme_count_custom": sum(1 for t in listed if t.origin.kind == "external"),
            "default_id": registry.default_id,
            "default_dark_id": registry.default_dark_id,
            "default_light_id": registry.default_light_id,
            "emergency_fallback_active": EMERGENCY_RESERVED_ID in registry.themes,
            "built_at": built_at,
        },
        "themes": themes_list,
        "diagnostics": {
            "errors": total_errors,
            "warnings": total_warnings,
            "codes": code_counts,
        },
    }
