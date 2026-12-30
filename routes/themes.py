"""Theme CSS delivery routes.

Serves pre-generated theme CSS from the startup-built registry.
"""
from __future__ import annotations

import logging

from flask import Blueprint, Response, abort, jsonify, request

from services.themes.loader import get_app_registry

logger = logging.getLogger(__name__)

themes_bp = Blueprint("themes", __name__)


@themes_bp.route("/assets/themes/<theme_id>.css")
def serve_theme_css(theme_id: str) -> Response:
    """Serve pre-generated CSS for a registered theme.

    Looks up the ID in the registry (never the filesystem) and returns 404 for
    unknown IDs so stale selections are detectable.
    """
    registry = get_app_registry()
    if registry is None:
        abort(503, description="Theme system not available")

    if "/" in theme_id or "\\" in theme_id or ".." in theme_id:
        abort(404, description="Invalid theme ID")

    registered = registry.get_exact(theme_id)
    if registered is None:
        abort(404, description=f"Theme '{theme_id}' not found")

    css = registered.css
    if not css:
        abort(404, description=f"Theme '{theme_id}' has no CSS output")

    response = Response(
        css,
        mimetype="text/css",
        headers={
            "Content-Type": "text/css; charset=utf-8",
            "Cache-Control": "public, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )
    response.set_etag(registered.content_digest)
    return response.make_conditional(request)


def _build_safe_metadata() -> dict | None:
    """Build safe theme metadata for browsers, or None without a registry.

    Excludes emergency themes; display names are plain validated strings that
    Jinja tojson and Flask jsonify serialize safely.
    """
    registry = get_app_registry()
    if registry is None:
        return None
    return {
        "defaults": {
            "dark": registry.default_dark_id,
            "light": registry.default_light_id,
        },
        "themes": {
            theme_id: {
                "name": theme.display_name,
                "appearance": theme.appearance,
                "css_url": f"/assets/themes/{theme_id}.css",
                "origin": theme.origin.kind,
            }
            for theme_id, theme in registry.themes.items()
            if theme.origin.kind != "emergency"
        },
    }


@themes_bp.app_context_processor
def inject_theme_metadata() -> dict:
    metadata = _build_safe_metadata()
    if metadata is None:
        return {}
    return {"theme_metadata": metadata}


@themes_bp.route("/api/v1/themes/metadata")
def theme_metadata() -> Response:
    """Return safe theme metadata as JSON; emergency themes are excluded."""
    metadata = _build_safe_metadata()
    if metadata is None:
        return jsonify({"error": "Theme system not available"}), 503

    response = jsonify(metadata)
    response.headers["Cache-Control"] = "public, max-age=60"
    return response
