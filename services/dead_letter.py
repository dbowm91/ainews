"""Dead-letter handling for failed pipeline articles."""

import logging
from typing import Optional

from sqlalchemy.exc import SQLAlchemyError

from constants import PipelineStatus
from services.article_fallback import build_fallback_article_json

logger = logging.getLogger(__name__)


def dead_letter_article(
    article,
    reason: str,
    stage: Optional[str] = None,
    error_detail: Optional[str] = None,
) -> bool:
    """Mark an article failed, hide it, apply fallback content, and commit.

    Returns False and rolls back when the commit fails.
    """
    from extensions import db

    article.pipeline_status = PipelineStatus.FAILED
    article.publicly_visible = False
    article.retry_count = 0
    article.total_retries = 0
    article.last_error = _build_error_message(reason, stage, error_detail)

    _apply_dead_letter_fallback(article, reason)

    try:
        db.session.commit()
        logger.error(
            "Dead-lettered article %s: %s (stage=%s)",
            article.id,
            reason,
            stage or "unknown",
        )
        return True
    except SQLAlchemyError:
        db.session.rollback()
        logger.error("Failed to commit dead-letter for article %s", article.id)
        return False


def _build_error_message(
    reason: str,
    stage: Optional[str],
    error_detail: Optional[str],
) -> str:
    parts = [f"Dead-lettered: {reason}"]
    if stage:
        parts.append(f"stage={stage}")
    if error_detail:
        parts.append(f"detail={error_detail[:300]}")
    return " | ".join(parts)


def _apply_dead_letter_fallback(article, reason: str) -> None:
    if article.final_article:
        return

    from services.article import sanitize_final_article

    if article.draft_article:
        article.final_article = sanitize_final_article(article.draft_article)
        article.original_ai_article = article.draft_article
        return

    fallback = build_fallback_article_json(article)
    article.final_article = sanitize_final_article(fallback)
    article.original_ai_article = fallback


def get_dead_lettered_articles(limit: int = 50) -> list:
    """Return failed articles ordered by most recently updated."""
    from models import Article

    result: list = (
        Article.query.filter_by(pipeline_status=PipelineStatus.FAILED)
        .order_by(Article.updated_at.desc())
        .limit(limit)
        .all()
    )
    return result


def retry_dead_letter(article) -> bool:
    """Reset a failed article to pending and commit; False if the commit fails."""
    from extensions import db

    article.pipeline_status = PipelineStatus.PENDING
    article.publicly_visible = False
    article.retry_count = 0
    article.total_retries = 0
    article.last_error = None

    try:
        db.session.commit()
        logger.info("Requeued dead-lettered article %s for retry", article.id)
        return True
    except SQLAlchemyError:
        db.session.rollback()
        logger.error("Failed to requeue dead-lettered article %s", article.id)
        return False
