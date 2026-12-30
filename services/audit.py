"""Audit logging for admin actions, written to logs and the AuditLog table."""

import logging
from typing import Any, Optional

from flask import request
from sqlalchemy.exc import SQLAlchemyError

logger = logging.getLogger(__name__)

VALID_CATEGORIES = frozenset(["auth", "article", "pipeline", "webhook", "config", "subscriber"])


def log_admin_action(
    action: str,
    target_type: Optional[str] = None,
    target_id: Optional[int] = None,
    details: Optional[dict[str, Any]] = None,
    user: str = "admin",
    category: Optional[str] = None,
) -> None:
    """Record an admin action to structured logs and the AuditLog table.

    An unknown category is dropped rather than failing the write.
    """
    if category and category not in VALID_CATEGORIES:
        category = None

    msg = "Audit: [%s] %s" % (user, action)
    if target_type:
        msg += f" on {target_type}"
    if target_id:
        msg += f" #{target_id}"

    ctx = {
        "audit": True,
        "action": action,
        "user": user,
    }
    if target_type:
        ctx["target_type"] = target_type
    if target_id:
        ctx["target_id"] = target_id
    if details:
        ctx["details"] = details
    if category:
        ctx["category"] = category

    logger.info(msg, extra=ctx)

    ip_address = None
    try:
        if request:
            ip_address = request.remote_addr
    except RuntimeError:
        pass

    try:
        from extensions import db
        from models import AuditLog

        log_entry = AuditLog(
            action=action,
            category=category,
            target_type=target_type,
            target_id=target_id,
            user=user,
            details=details,
            ip_address=ip_address,
        )
        db.session.add(log_entry)
        db.session.commit()
    except (SQLAlchemyError, ImportError, RuntimeError):
        logger.warning("Failed to write audit log to database", exc_info=True)
