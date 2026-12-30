"""Utilities for admin API routes."""

from typing import Any

from flask import Response, jsonify


def api_response(
    data: Any = None,
    error: str | None = None,
    status: int = 200,
    meta: dict[str, Any] | None = None,
) -> tuple[Response, int]:
    """Return a JSON response envelope with ``data``, ``meta``, or ``error`` and the status."""
    payload: dict[str, Any] = {}
    if data is not None:
        payload["data"] = data
    if meta:
        payload["meta"] = meta
    if error:
        payload["error"] = error
    return jsonify(payload), status
