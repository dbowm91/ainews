"""Shared helpers for route handlers."""

import logging
from contextlib import contextmanager
from dataclasses import dataclass
from functools import wraps
from typing import Any, Literal

from flask import Response, g, jsonify, redirect, request, session, url_for
from sqlalchemy.exc import SQLAlchemyError
from wtforms.validators import ValidationError

from logging_config import get_request_id

logger = logging.getLogger(__name__)


@dataclass
class AuthResult:
    ok: bool
    mode: Literal["session", "bearer"] | None = None
    response: Response | tuple[Response, int] | None = None


def _unauthenticated_response():
    if request.path.startswith("/api"):
        return jsonify({"error": "Unauthorized", "message": "Authentication required"}), 401
    return redirect(url_for("admin.login"))


def authenticate_request():
    """Check authentication for the current request.

    Returns None when authenticated, otherwise a 401 JSON response or a login
    redirect. Bearer tokens set ``g.auth_mode = "bearer"``; sessions set
    ``"session"`` and are cleared on IP or User-Agent mismatch.
    """
    from routes.admin import verify_api_token

    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[7:]
        if verify_api_token(token):
            g.auth_mode = "bearer"
            request_id = get_request_id()
            logger.info(
                "Admin API access via token: %s %s",
                request.method,
                request.path,
                extra={
                    "user": "api_token",
                    "ip": request.remote_addr,
                    "request_id": request_id,
                    "admin": True,
                },
            )
            return None
        return jsonify({"error": "Invalid API token"}), 401

    if not session.get("admin"):
        return _unauthenticated_response()
    stored_ip = session.get("ip")
    stored_user_agent = session.get("user_agent")
    current_ip = request.remote_addr or "unknown"
    current_user_agent = request.headers.get("User-Agent", "")
    if stored_ip and stored_ip != current_ip:
        session.pop("admin", None)
        logger.warning("Session hijacking detected: IP mismatch (%s vs %s)", stored_ip, current_ip)
        return _unauthenticated_response()
    if stored_user_agent and stored_user_agent != current_user_agent:
        session.pop("admin", None)
        logger.warning("Session hijacking detected: User-Agent mismatch")
        return _unauthenticated_response()
    request_id = get_request_id()
    logger.info(
        "Admin access: %s %s",
        request.method,
        request.path,
        extra={
            "user": "admin",
            "ip": request.remote_addr,
            "request_id": request_id,
            "admin": True,
        },
    )
    g.auth_mode = "session"
    return None


def require_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        auth_result = authenticate_request()
        if auth_result is not None:
            return auth_result
        return f(*args, **kwargs)

    return decorated


def _csrf_token_from_request():
    """Return the CSRF token from header, form field, or JSON body, or None.

    ``/api/v1`` blueprints are exempt from Flask-WTF's global CSRFProtect and
    rely on this decorator, so both header and form submissions must work.
    """
    from flask import current_app

    header_token = request.headers.get("X-CSRFToken")
    if header_token:
        return header_token

    field_name = current_app.config.get("WTF_CSRF_FIELD_NAME", "csrf_token")

    form_token = request.form.get(field_name)
    if form_token:
        return form_token

    if request.is_json:
        body = request.get_json(silent=True)
        if isinstance(body, dict):
            body_token = body.get(field_name)
            if isinstance(body_token, str) and body_token:
                return body_token

    return None


def wants_html() -> bool:
    """True for a plain form post that expects an HTML response.

    Only form-encoded, non-HTMX requests that do not ask for JSON qualify, so
    scripted form clients still receive JSON.
    """
    if request.headers.get("HX-Request"):
        return False
    if request.is_json:
        return False
    if request.mimetype not in (
        "application/x-www-form-urlencoded",
        "multipart/form-data",
    ):
        return False
    return "application/json" not in request.headers.get("Accept", "")


def validate_csrf_token(f):
    """Validate the CSRF token on a mutating endpoint.

    Accepts the token from the header or form field and respects
    WTF_CSRF_ENABLED = False.
    """
    from flask import current_app
    from flask_wtf.csrf import CSRFError, validate_csrf
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_app.config.get("WTF_CSRF_ENABLED", True):
            return f(*args, **kwargs)
        token = _csrf_token_from_request()
        if not token:
            return jsonify({"error": "CSRF token missing"}), 400
        try:
            validate_csrf(token)
        except (CSRFError, ValidationError):
            return jsonify({"error": "CSRF token invalid"}), 400
        return f(*args, **kwargs)
    return decorated


def csrf_for_session_auth(f):
    """Validate CSRF for session-authenticated requests.

    Skips CSRF for verified bearer tokens (browsers never attach them
    automatically) and returns 401 when ``g.auth_mode`` is unset.
    Respects WTF_CSRF_ENABLED = False.
    """
    from flask import current_app
    from flask_wtf.csrf import CSRFError, validate_csrf

    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_app.config.get("WTF_CSRF_ENABLED", True):
            return f(*args, **kwargs)

        mode = getattr(g, "auth_mode", None)
        if mode == "bearer":
            return f(*args, **kwargs)
        if mode != "session":
            return jsonify({"error": "Authentication required before CSRF validation"}), 401

        token = _csrf_token_from_request()
        if not token:
            return jsonify({"error": "CSRF token missing"}), 400
        try:
            validate_csrf(token)
        except (CSRFError, ValidationError):
            return jsonify({"error": "CSRF token invalid"}), 400
        return f(*args, **kwargs)

    return decorated


def commit(db: Any, error_message: str = "Operation failed") -> tuple[Response, int] | None:
    """Commit the session, rolling back on SQLAlchemyError.

    Returns None on success or a 500 JSON error response tuple on failure.
    """
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        return jsonify({"error": error_message}), 500
    return None


@contextmanager
def commit_or_rollback():
    """Commit inside the block, rolling back and re-raising on SQLAlchemyError.

    Use when the caller controls the error response format or needs a Celery
    task to re-raise for retry.
    """
    from extensions import db

    try:
        yield
    except SQLAlchemyError:
        db.session.rollback()
        raise
