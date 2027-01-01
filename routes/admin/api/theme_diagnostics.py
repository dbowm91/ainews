"""Admin API endpoint for theme registry diagnostics."""

import logging
from typing import Any

from flask import Response

from routes.admin import admin_api_bp, require_auth
from routes.admin.api.utils import api_response

logger = logging.getLogger(__name__)


@admin_api_bp.route("/themes/diagnostics", methods=["GET"])
@require_auth
def themes_diagnostics() -> tuple[Response, int]:
    """Return theme registry health and per-theme diagnostic data for admins.

    Omits filesystem paths, CSS, and TOML content; includes aggregate counts.
    """
    from services.themes.loader import get_app_registry, get_diagnostics
    from services.themes.overview import build_registry_overview

    registry = get_app_registry()
    if registry is None:
        return api_response(
            error="Theme registry not available",
            status=503,
        )

    diagnostics_obj = get_diagnostics()
    data: dict[str, Any] = build_registry_overview(registry, diagnostics_obj)

    resp, status = api_response(data=data)
    resp.headers["Cache-Control"] = "no-store"
    return resp, status
