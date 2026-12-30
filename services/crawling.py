"""Crawling service for source management and item processing."""

import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from extensions import db
from models import Article, PipelineRun, Source

if TYPE_CHECKING:
    # Intentional layer violation: adapters cannot be imported at runtime due to clean layering rules.
    # This is for type hints only to avoid circular dependencies.
    from adapters.base import RawItem

from schemas.source import SourceConfig

logger = logging.getLogger(__name__)

MAX_CONSECUTIVE_FAILURES = 10
HEALTHY_THRESHOLD = 3


def _get_max_consecutive_failures() -> int:
    """Get max consecutive failures from Flask config, falling back to default."""
    from services.config_utils import get_config_with_default

    return get_config_with_default("MAX_CONSECUTIVE_FAILURES", MAX_CONSECUTIVE_FAILURES)


def create_pipeline_run(task_id: str, triggered_by: str = "scheduled") -> PipelineRun:
    """Create a new crawl pipeline run record and return it."""
    run = PipelineRun(
        task_id=task_id,
        run_type="crawl",
        status="running",
        triggered_by=triggered_by,
    )
    db.session.add(run)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        raise
    return run


def should_skip_source(source: Source, schedule_minutes: int) -> bool:
    """Return True when the source was crawled less than schedule_minutes ago."""
    if source and source.last_crawled:
        last_crawled = source.last_crawled
        # SQLite returns timezone-naive values for DateTime columns even when
        # they were written as UTC-aware timestamps. Treat those values as UTC
        # before comparing with the aware UTC clock.
        if last_crawled.tzinfo is None:
            last_crawled = last_crawled.replace(tzinfo=timezone.utc)
        else:
            last_crawled = last_crawled.astimezone(timezone.utc)
        elapsed = (
            datetime.now(timezone.utc) - last_crawled
        ).total_seconds() / 60
        should_skip: bool = elapsed < schedule_minutes
        return should_skip
    return False


def get_existing_external_ids(source: Source) -> set[str]:
    """Return external IDs already ingested for the source in the last 30 days."""
    from datetime import datetime, timedelta, timezone

    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    existing = (
        Article.query.filter(
            Article.source_id == source.id,
            Article.created_at >= cutoff,
        )
        .with_entities(Article.external_id)
        .all()
    )
    return {r[0] for r in existing if r[0]}


def filter_new_items(items: list["RawItem"], existing_ids: set[str]) -> list["RawItem"]:
    """Return items whose external_id is not in existing_ids."""
    return [i for i in items if i.external_id not in existing_ids]


def filter_non_other_topics(items: list["RawItem"]) -> list["RawItem"]:
    """Drop items whose only topic is 'other'."""
    return [i for i in items if i.topics != ["other"]]


def get_or_create_source(
    source_key: str, name: str, source_type: str, url: str = "", feed_url: str = "",
) -> Source:
    """Return the Source for source_key, creating it and handling insert races."""
    source = Source.query.filter_by(source_key=source_key).first()
    if source:
        return source  # type: ignore[return-value,no-any-return]

    try:
        source = Source(
            source_key=source_key,
            name=name,
            url=url,
            feed_url=feed_url,
            source_type=source_type,
        )
        db.session.add(source)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        source = Source.query.filter_by(source_key=source_key).first()
        if not source:
            raise

    return source  # type: ignore[return-value,no-any-return]


def update_source_crawl_time(source: Optional[Source], cfg: SourceConfig) -> Source:
    """Create or update the source and record its current crawl time."""
    if not source:
        source = get_or_create_source(
            source_key=cfg.id,
            name=cfg.name,
            source_type=cfg.type,
            feed_url=cfg.config.get("feed_url", ""),
        )
    source.last_crawled = datetime.now(timezone.utc)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        raise
    return source


def update_pipeline_run_stats(
    run: PipelineRun,
    total_fetched: int,
    total_new: int,
    status: str = "completed",
    error_message: Optional[str] = None,
) -> None:
    """Record final fetch counts, status, and completion time on a pipeline run."""
    run.articles_fetched = total_fetched
    run.articles_processed = total_new
    run.status = status
    run.finished_at = datetime.now(timezone.utc)
    if error_message:
        run.error_message = error_message
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        raise


def record_crawl_success(source: Source) -> None:
    """Record a successful crawl for a source.

    Increments consecutive successes, resets consecutive failures. Source is
    re-enabled only after HEALTHY_THRESHOLD consecutive successes to prevent
    flapping between disabled and enabled states.
    """
    now = datetime.now(timezone.utc)
    source.consecutive_failures = 0
    source.consecutive_successes = (source.consecutive_successes or 0) + 1
    source.last_success_at = now
    source.last_error = None

    if source.disabled_at and source.consecutive_successes >= HEALTHY_THRESHOLD:
        source.disabled_at = None
        source.active = True
        logger.info(
            "Re-enabled source %s after %d consecutive successful crawls",
            source.source_key,
            source.consecutive_successes,
        )

    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        raise


def record_crawl_failure(source: Source, error_message: str) -> None:
    """Increment failures, reset successes, and auto-disable at the threshold."""
    source.consecutive_failures = (source.consecutive_failures or 0) + 1
    source.consecutive_successes = 0
    source.last_error = error_message[:2000] if error_message else None
    max_failures = _get_max_consecutive_failures()
    if source.consecutive_failures >= max_failures:
        source.disabled_at = datetime.now(timezone.utc)
        source.active = False
        logger.warning(
            "Auto-disabled source %s after %d consecutive failures",
            source.source_key,
            source.consecutive_failures,
        )
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        raise
