from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from models import Subscriber
from services.config_utils import get_config_with_default


def get_subscriber_stats(db) -> tuple[int, dict, int]:
    """Return (total_active, counts_by_newsletter_type, inactive_count)."""
    total_active = (
        db.session.scalar(
            select(func.count(Subscriber.id))
            .where(Subscriber.deleted_at.is_(None))
            .where(Subscriber.active.is_(True))
        )
        or 0
    )
    subs_by_type = dict(
        db.session.execute(
            select(Subscriber.newsletter_type, func.count(Subscriber.id))
            .where(Subscriber.deleted_at.is_(None))
            .where(Subscriber.active.is_(True))
            .group_by(Subscriber.newsletter_type)
        )
        .all()
    )
    inactive = (
        db.session.scalar(
            select(func.count(Subscriber.id))
            .where(Subscriber.deleted_at.is_(None))
            .where(Subscriber.active.is_(False))
        )
        or 0
    )
    return total_active, subs_by_type, inactive


def _get_max_bounces() -> int:
    """Return max bounce count from config, defaulting to 5."""
    return get_config_with_default("SUBSCRIBER_MAX_BOUNCES", 5)


def _get_inactivity_days() -> int:
    """Return inactivity threshold in days from config, defaulting to 180."""
    return get_config_with_default("SUBSCRIBER_INACTIVITY_DAYS", 180)


def cleanup_inactive_subscribers(db) -> tuple[int, int]:
    """Flag subscribers over the bounce limit or inactive too long.

    Returns (flagged_count, removed_count); this path only flags, so
    removed_count is always zero.
    """
    max_bounces = _get_max_bounces()
    inactivity_days = _get_inactivity_days()
    cutoff = datetime.now(timezone.utc) - timedelta(days=inactivity_days)

    flagged = 0
    removed = 0

    subscribers = (
        db.session.execute(
            select(Subscriber).where(
                Subscriber.deleted_at.is_(None),
                Subscriber.active.is_(True),
            )
        )
        .scalars()
        .all()
    )

    for sub in subscribers:
        should_flag = False

        if sub.bounce_count >= max_bounces:
            should_flag = True

        last_activity = sub.last_active_at or sub.subscribed_at
        if last_activity:
            if last_activity.tzinfo is None:
                last_activity = last_activity.replace(tzinfo=timezone.utc)
            else:
                last_activity = last_activity.astimezone(timezone.utc)
            if last_activity < cutoff:
                should_flag = True

        if should_flag:
            sub.active = False
            flagged += 1

    if flagged:
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise

    return flagged, removed


def record_bounce(subscriber_id: int, db) -> None:
    """Increment a subscriber's bounce count and commit; raise ValueError if missing."""
    subscriber = db.session.get(Subscriber, subscriber_id)
    if not subscriber:
        raise ValueError(f"Subscriber {subscriber_id} not found")

    subscriber.bounce_count += 1
    subscriber.last_bounce_at = datetime.now(timezone.utc)

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise


def update_last_active(subscriber_id: int, db) -> None:
    """Update last_active_at and commit; raise ValueError if subscriber is missing."""
    subscriber = db.session.get(Subscriber, subscriber_id)
    if not subscriber:
        raise ValueError(f"Subscriber {subscriber_id} not found")

    subscriber.last_active_at = datetime.now(timezone.utc)

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
