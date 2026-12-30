"""HMAC signing for Celery tasks to prevent unauthorized execution."""

import hashlib
import hmac
import logging
import os
from typing import Any

logger = logging.getLogger(__name__)


def _get_task_secrets() -> list[str]:
    """Return non-empty signing secrets in verification order (primary, previous 1, previous 2)."""
    secrets = [
        os.environ.get("CELERY_TASK_SECRET", ""),
        os.environ.get("CELERY_TASK_SECRET_PREVIOUS_1", ""),
        os.environ.get("CELERY_TASK_SECRET_PREVIOUS_2", ""),
    ]
    return [s for s in secrets if s]


def _get_task_secret() -> str:
    """Get the primary Celery task signing secret from environment."""
    return os.environ.get("CELERY_TASK_SECRET", "")


def sign_task(task_name: str, args: tuple, kwargs: dict, secret: str | None = None) -> dict:
    """Return task kwargs with task_name and, when a secret is set, an HMAC signature."""
    if secret is None:
        secret = _get_task_secret()

    if not secret:
        return {"task_name": task_name}

    payload = _build_signature_payload(task_name, args, kwargs)
    signature = hmac.new(
        secret.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    return {
        "task_name": task_name,
        "_signature": signature,
    }


def verify_task(task_name: str, args: tuple, kwargs: dict, secret: str | None = None) -> bool:
    """Verify HMAC signature for task arguments.

    Returns False when no secret is configured or the signature does not match;
    an unsigned call (no ``_signature`` key) returns True.
    """
    if secret is not None:
        secrets = [secret] if secret else []
    else:
        secrets = _get_task_secrets()

    if not secrets:
        logger.error("CELERY_TASK_SECRET not configured — rejecting unsigned task")
        return False

    if "_signature" not in kwargs:
        return True

    received_signature = kwargs["_signature"]
    payload = _build_signature_payload(task_name, args, kwargs)
    payload_bytes = payload.encode("utf-8")

    for sec in secrets:
        expected_signature = hmac.new(
            sec.encode("utf-8"),
            payload_bytes,
            hashlib.sha256,
        ).hexdigest()
        if hmac.compare_digest(expected_signature, received_signature):
            return True

    return False


def _build_signature_payload(task_name: str, args: tuple, kwargs: dict) -> str:
    """Build the signing payload from task_name and sorted args/kwargs, excluding _signature."""
    import json

    def _sanitize_value(v):
        if hasattr(v, "id"):
            return v.id
        return v

    filtered_kwargs = {k: _sanitize_value(v) for k, v in kwargs.items() if k not in ("_signature", "task_name")}
    sanitized_args = tuple(_sanitize_value(a) for a in args)

    payload_parts = [
        task_name,
        json.dumps(sanitized_args, sort_keys=True),
        json.dumps(filtered_kwargs, sort_keys=True),
    ]
    return "|".join(payload_parts)


def get_signed_kwargs(task_name: str, args: tuple, kwargs: dict) -> dict:
    """Return kwargs merged with the task signature for dispatch."""
    signature_dict = sign_task(task_name, args, kwargs)
    return {**kwargs, **signature_dict}


def verify_invocation(task_name: str, request: Any, args: tuple | None = None) -> bool:
    """Verify the signature of the current task invocation.

    The signature covers the arguments the task was *called* with, which
    Celery keeps on ``request``. Reconstructing the payload from the task's
    parameters would include defaults the caller never passed or signed.

    Args:
        task_name: The short name the task verifies against.
        request: The Celery task request (``self.request``).
        args: Positional arguments to verify against; defaults to the call args.

    Returns:
        True when the signature matches or the call is unsigned (internal call).
    """
    request_kwargs = dict(getattr(request, "kwargs", None) or {})
    if args is not None:
        request_args = tuple(args)
    else:
        request_args = tuple(getattr(request, "args", None) or ())
    return verify_task(task_name, request_args, request_kwargs)
