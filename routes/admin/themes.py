"""Admin page for inspecting the theme registry."""

from __future__ import annotations

import logging
from collections import Counter

from flask import render_template

from routes.admin import admin_bp, require_auth

logger = logging.getLogger(__name__)


@admin_bp.route("/themes")
@require_auth
def themes() -> str:
    """Render the theme registry summary, palette swatches, and diagnostics."""
    from services.themes.errors import get_diagnostic_description
    from services.themes.loader import get_app_registry, get_diagnostics
    from services.themes.overview import build_registry_overview

    registry = get_app_registry()
    diagnostics_obj = get_diagnostics()
    overview = None
    theme_names: dict[str, str] = {}
    code_descriptions: dict[str, str] = {}
    registry_diagnostics: list[dict[str, str]] = []

    if registry is not None:
        overview = build_registry_overview(
            registry,
            diagnostics_obj,
            include_palette=True,
        )
        overview["themes"].sort(
            key=lambda entry: (1 if entry.get("emergency") else 0, entry["id"]),
        )
        for entry in overview["themes"]:
            counts = Counter(entry["warning_codes"])
            entry["warning_summary"] = sorted(
                counts.items(),
                key=lambda item: (-item[1], item[0]),
            )
        theme_names = {
            entry["id"]: entry["display_name"] for entry in overview["themes"]
        }
        codes = set(overview["diagnostics"]["codes"])
        for entry in overview["themes"]:
            codes.update(entry.get("warning_codes", []))
        entries = diagnostics_obj.diagnostics if diagnostics_obj else ()
        for diag in entries:
            codes.add(diag.code)
            registry_diagnostics.append(
                {
                    "severity": diag.severity.value,
                    "code": diag.code,
                    "description": get_diagnostic_description(diag.code),
                }
            )
        code_descriptions = {
            code: get_diagnostic_description(code) for code in sorted(codes)
        }

    return render_template(
        "admin/themes.html",
        overview=overview,
        theme_names=theme_names,
        code_descriptions=code_descriptions,
        registry_diagnostics=registry_diagnostics,
    )
