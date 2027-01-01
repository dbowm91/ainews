import json
import logging
from datetime import datetime, timezone
from typing import Any

from flask import Response

from routes import request_json_object
from routes.admin import admin_api_bp, require_auth
from routes.admin.api.utils import api_response
from routes.decorators import commit, csrf_for_session_auth
from services.audit import log_admin_action
from services.url import UnsafeURLError

logger = logging.getLogger(__name__)

KNOWN_WEBHOOK_EVENTS = frozenset({
    "article.published",
    "article.failed",
    "newsletter.sent",
    "newsletter.failed",
    "alert.critical",
})


def _mask_secret(secret: str) -> str:
    if len(secret) <= 8:
        return "***"
    return f"{secret[:4]}...{secret[-4:]}"


def _new_webhook_secret() -> tuple[str, str]:
    from services.webhooks import create_webhook_secret

    return create_webhook_secret()


def _get_webhook_secret(webhook: object) -> str:
    """Decrypt a webhook secret, returning legacy plaintext values unchanged."""
    secret: str = getattr(webhook, "secret", "") or ""
    if not secret:
        return ""
    from services.webhooks import WebhookSecretDecryptionError, decrypt_webhook_secret

    try:
        return decrypt_webhook_secret(secret, webhook_id=getattr(webhook, "id", None))
    except WebhookSecretDecryptionError:
        logger.warning(
            "Failed to decrypt webhook secret %s, using empty secret",
            getattr(webhook, "id", None),
        )
        return ""


def _masked_secret(webhook: object) -> str | None:
    secret = _get_webhook_secret(webhook)
    return _mask_secret(secret) if secret else None


def _validate_events(events: object, *, allow_empty: bool = False) -> tuple[list[str] | None, str | None]:
    if not isinstance(events, list) or (not events and not allow_empty):
        return None, "events must be a list" if allow_empty else "events must be a non-empty list"
    if any(not isinstance(event, str) for event in events):
        return None, "events must contain strings"
    invalid_events = [event for event in events if event not in KNOWN_WEBHOOK_EVENTS]
    if invalid_events:
        return None, f"unknown event types: {invalid_events}"
    return events, None


@admin_api_bp.route("/webhooks", methods=["GET"])
@require_auth
def list_webhooks() -> tuple[Response, int]:
    from models import Webhook

    webhooks = Webhook.query.order_by(Webhook.created_at.desc()).all()
    return api_response(
        data={
            "webhooks": [
                {
                    "id": w.id,
                    "name": w.name,
                    "url": w.url,
                    "secret_masked": _masked_secret(w),
                    "events": w.events or [],
                    "active": w.active,
                    "created_at": w.created_at.isoformat() if w.created_at else None,
                    "last_triggered_at": (
                        w.last_triggered_at.isoformat() if w.last_triggered_at else None
                    ),
                    "last_success_at": (
                        w.last_success_at.isoformat() if w.last_success_at else None
                    ),
                    "last_failure_at": (
                        w.last_failure_at.isoformat() if w.last_failure_at else None
                    ),
                    "failure_count": w.failure_count or 0,
                }
                for w in webhooks
            ],
        },
    )


@admin_api_bp.route("/webhooks", methods=["POST"])
@require_auth
@csrf_for_session_auth
def create_webhook() -> tuple[Response, int] | Response:
    from extensions import db
    from models import Webhook

    data = request_json_object()
    if not data:
        return api_response(error="Invalid JSON body", status=400)

    raw_name = data.get("name", "")
    raw_url = data.get("url", "")
    events = data.get("events", [])

    if not isinstance(raw_name, str) or not raw_name.strip():
        return api_response(error="name is required", status=400)
    if not isinstance(raw_url, str) or not raw_url.strip():
        return api_response(error="url is required", status=400)
    name = raw_name.strip()
    url = raw_url.strip()
    try:
        from services.url import validate_url_safe

        validate_url_safe(url)
    except (UnsafeURLError, ValueError) as e:
        logger.debug("Invalid webhook URL: %s", e)
        return api_response(error=f"Invalid URL: {e}", status=400)
    validated_events, events_error = _validate_events(events)
    if events_error:
        return api_response(error=events_error, status=400)
    events = validated_events

    plaintext_secret, stored_secret = _new_webhook_secret()
    webhook = Webhook(
        name=name,
        url=url,
        secret=stored_secret,
        events=events,
        active=True,
    )
    db.session.add(webhook)
    error = commit(db, "Failed to create webhook")
    if error:
        return error

    try:
        log_admin_action(
            "webhook_create",
            target_type="webhook",
            target_id=webhook.id,
            details={
                "name": webhook.name,
                "url": webhook.url,
                "events": webhook.events,
            },
            category="webhook",
        )
    except Exception:  # noqa: BLE001 - best-effort audit logging
        logger.warning("Audit logging failed for webhook_create")

    return api_response(
        data={
            "message": "Webhook created",
            "webhook": {
                "id": webhook.id,
                "name": webhook.name,
                "url": webhook.url,
                "secret": plaintext_secret,
                "events": webhook.events,
            },
        },
        status=201,
    )


@admin_api_bp.route("/webhooks/<int:webhook_id>", methods=["GET"])
@require_auth
def get_webhook(webhook_id: int) -> tuple[Response, int]:
    from extensions import db
    from models import Webhook

    webhook = db.get_or_404(Webhook, webhook_id)
    return api_response(
        data={
            "webhook": {
                "id": webhook.id,
                "name": webhook.name,
                "url": webhook.url,
                "secret_masked": _masked_secret(webhook),
                "events": webhook.events or [],
                "active": webhook.active,
                "created_at": webhook.created_at.isoformat()
                if webhook.created_at
                else None,
                "updated_at": webhook.updated_at.isoformat()
                if webhook.updated_at
                else None,
                "last_triggered_at": (
                    webhook.last_triggered_at.isoformat()
                    if webhook.last_triggered_at
                    else None
                ),
                "last_success_at": (
                    webhook.last_success_at.isoformat()
                    if webhook.last_success_at
                    else None
                ),
                "last_failure_at": (
                    webhook.last_failure_at.isoformat()
                    if webhook.last_failure_at
                    else None
                ),
                "failure_count": webhook.failure_count or 0,
                "last_error": webhook.last_error,
            },
        },
    )


def _apply_webhook_fields(webhook: Any, data: dict[str, Any]) -> Response | None:
    """Apply validated scalar fields from *data* to *webhook*."""
    if "name" in data:
        if not isinstance(data["name"], str) or not data["name"].strip():
            return api_response(error="name must be a non-empty string", status=400)
        webhook.name = data["name"].strip()
    if "url" in data:
        if not isinstance(data["url"], str) or not data["url"].strip():
            return api_response(error="url must be a non-empty string", status=400)
        new_url = data["url"].strip()
        try:
            from services.url import validate_url_safe

            validate_url_safe(new_url)
        except (UnsafeURLError, ValueError) as e:
            logger.debug("Invalid webhook URL update: %s", e)
            return api_response(error=f"Invalid URL: {e}", status=400)
        webhook.url = new_url
    if "events" in data:
        validated_events, events_error = _validate_events(data["events"], allow_empty=True)
        if events_error:
            return api_response(error=events_error, status=400)
        webhook.events = validated_events
    if "active" in data:
        if not isinstance(data["active"], bool):
            return api_response(error="active must be a boolean", status=400)
        webhook.active = data["active"]
    return None


@admin_api_bp.route("/webhooks/<int:webhook_id>", methods=["PUT", "PATCH"])
@require_auth
@csrf_for_session_auth
def update_webhook(webhook_id: int) -> tuple[Response, int] | Response:
    from extensions import db
    from models import Webhook

    webhook = db.get_or_404(Webhook, webhook_id)
    data = request_json_object()
    if not data:
        return api_response(error="Invalid JSON body", status=400)

    error_response = _apply_webhook_fields(webhook, data)
    if error_response is not None:
        return error_response
    if "regenerate_secret" in data and not isinstance(data["regenerate_secret"], bool):
        return api_response(error="regenerate_secret must be a boolean", status=400)
    regenerated_secret = None
    if data.get("regenerate_secret"):
        regenerated_secret, stored_secret = _new_webhook_secret()
        webhook.secret = stored_secret

    error = commit(db, "Failed to update webhook")
    if error:
        return error

    try:
        log_admin_action(
            "webhook_update",
            target_type="webhook",
            target_id=webhook.id,
            details={
                "name": webhook.name,
                "url": webhook.url,
                "events": webhook.events,
                "active": webhook.active,
            },
            category="webhook",
        )
    except Exception:  # noqa: BLE001 - best-effort audit logging
        logger.warning("Audit logging failed for webhook_update")

    if regenerated_secret is not None:
        return api_response(
            data={"webhook": {"id": webhook.id, "secret": regenerated_secret}},
            meta={"message": "Webhook updated"},
        )
    return api_response(meta={"message": "Webhook updated"})


@admin_api_bp.route("/webhooks/<int:webhook_id>", methods=["DELETE"])
@require_auth
@csrf_for_session_auth
def delete_webhook(webhook_id: int) -> tuple[Response, int] | Response:
    from extensions import db
    from models import Webhook

    webhook = db.get_or_404(Webhook, webhook_id)
    db.session.delete(webhook)
    error = commit(db, "Failed to delete webhook")
    if error:
        return error

    try:
        log_admin_action(
            "webhook_delete",
            target_type="webhook",
            target_id=webhook_id,
            details={"name": webhook.name},
            category="webhook",
        )
    except Exception:  # noqa: BLE001 - best-effort audit logging
        logger.warning("Audit logging failed for webhook_delete")

    return api_response(meta={"message": "Webhook deleted"})


@admin_api_bp.route("/webhooks/<int:webhook_id>/test", methods=["POST"])
@require_auth
@csrf_for_session_auth
def test_webhook(webhook_id: int) -> tuple[Response, int] | Response:
    from extensions import db
    from models import Webhook
    from tasks.webhook import dispatch_webhook_task

    webhook = db.get_or_404(Webhook, webhook_id)

    secret = _get_webhook_secret(webhook)
    dispatch_webhook_task.delay(
        webhook_id=webhook.id,
        name=webhook.name,
        url=webhook.url,
        secret=secret,
        event_type="test",
        event_data={"message": "This is a test webhook event"},
    )

    return api_response(meta={"message": "Test webhook queued for delivery"}, status=202)


@admin_api_bp.route("/webhooks/<int:webhook_id>/events", methods=["GET"])
@require_auth
def list_webhook_events(webhook_id: int) -> tuple[Response, int] | str:
    from flask import request

    from extensions import db
    from models import Webhook, WebhookEvent

    _ = db.get_or_404(Webhook, webhook_id)

    events = (
        WebhookEvent.query.filter_by(webhook_id=webhook_id)
        .order_by(WebhookEvent.delivered_at.desc())
        .limit(100)
        .all()
    )

    # Return HTML for HTMX requests, JSON for API calls
    if request.headers.get("HX-Request"):
        from flask import render_template

        rendered: str = render_template("admin/partials/webhook_events.html", events=events)
        return rendered

    return api_response(
        data={
            "events": [
                {
                    "id": e.id,
                    "event_type": e.event_type,
                    "status_code": e.status_code,
                    "response_body": e.response_body,
                    "error_message": e.error_message,
                    "attempt_number": e.attempt_number,
                    "delivered_at": e.delivered_at.isoformat() if e.delivered_at else None,
                }
                for e in events
            ],
        },
    )


@admin_api_bp.route("/webhooks/events/<int:event_id>/resend", methods=["POST"])
@require_auth
@csrf_for_session_auth
def resend_webhook_event(event_id: int) -> tuple[Response, int] | Response:
    from extensions import db
    from models import Webhook, WebhookEvent
    from tasks.webhook import dispatch_webhook_task

    event = db.get_or_404(WebhookEvent, event_id)
    webhook = db.get_or_404(Webhook, event.webhook_id)

    if not webhook.active:
        return api_response(error="Webhook is inactive", status=400)

    secret = _get_webhook_secret(webhook)

    event_data = {}
    if event.payload:
        try:
            stored = json.loads(event.payload)
            if isinstance(stored, dict):
                event_data = stored.get("data", {})
        except (json.JSONDecodeError, TypeError) as e:
            logger.debug("Failed to parse webhook event payload: %s", e)

    dispatch_webhook_task.delay(
        webhook_id=webhook.id,
        name=webhook.name,
        url=webhook.url,
        secret=secret,
        event_type=event.event_type,
        event_data=event_data,
        idempotency_key=f"resend-{event.id}-{datetime.now(timezone.utc).isoformat()}",
    )

    return api_response(meta={"message": "Webhook resend queued for delivery"}, status=202)
