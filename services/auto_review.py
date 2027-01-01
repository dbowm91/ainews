"""Auto-review mode: publish eligible articles without waiting for a human.

is_auto_approve_enabled reads the cached switch and fails closed.
approve_article and publish_article are the single publish transition shared
by auto-approval and the admin approve action. auto_approve_queued drains
articles left in review when the switch is enabled. Editorial eligibility
holds always remain in review.
"""

from __future__ import annotations

import logging
logger = logging.getLogger(__name__)


def is_auto_approve_enabled() -> bool:
    """True when eligible articles can be published without human review."""
    try:
        from schemas.pipeline import load_pipeline_config

        return bool(load_pipeline_config().pipeline.review.auto_approve)
    except Exception as e:  # noqa: BLE001
        # A broken configuration must not silently switch a site into
        # publishing articles nobody reviewed. Failing closed here means the
        # articles wait for a human, which is the safe direction.
        logger.warning("Could not read the auto-approve setting: %s", e)
        return False


def _invalidate_public_cache(article) -> None:
    """Invalidate every cached public page that can show a published article.

    Missing a prefix leaves the article invisible on that page until expiry.
    """
    try:
        from services.publication import invalidate_publication_cache

        invalidate_publication_cache()
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to invalidate the article cache: %s", e)


def _invalidate_public_cache_after_commit() -> None:
    """Schedule public page eviction for when the caller's transaction commits."""
    try:
        from services.publication import invalidate_publication_cache_after_commit

        invalidate_publication_cache_after_commit()
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to schedule the article cache eviction: %s", e)


def mark_review_hold(article, *, stage: str | None = None, reason: str | None = None) -> None:
    """Record why an article is waiting in review so recovery cannot bypass it."""
    from constants import STAGE_STATUS_MAP

    metadata = dict(article.raw_metadata or {}) if isinstance(article.raw_metadata, dict) else {}
    status = str(getattr(article, "pipeline_status", "") or "")
    hold_stage = stage or STAGE_STATUS_MAP.get(status, status) or "review"
    metadata["review_hold"] = {
        "stage": hold_stage,
        "reason": str(reason or getattr(article, "last_error", None) or "review_gate")[:500],
    }
    article.raw_metadata = metadata


def clear_review_hold(article) -> None:
    """Remove a prior review hold once the article leaves the review queue."""
    metadata = dict(article.raw_metadata or {}) if isinstance(article.raw_metadata, dict) else {}
    if metadata.pop("review_hold", None) is not None:
        article.raw_metadata = metadata


def approve_article(article, *, reason: str = "manual", published_at=None) -> bool:
    """Approve an article in review using the shared publication transition.

    Returns False when the article was not in the review queue.
    """
    from constants import PipelineStatus

    if article.pipeline_status != PipelineStatus.REVIEW:
        return False

    return publish_article(article, reason=reason, published_at=published_at)


def publish_article(article, *, reason: str = "manual", published_at=None) -> bool:
    """Mark an article done and publicly visible after an eligibility check.

    The caller decides whether publication is allowed; sharing this transition
    with admin approval keeps both outcomes identical.
    """
    from constants import PipelineStatus

    from services.editorial_eligibility import require_eligible

    verdict = require_eligible(article)
    if not verdict.eligible:
        article.last_error = "Cannot publish final content: " + ", ".join(verdict.reason_codes)
        logger.warning(
            "Article %s has no publishable final content: %s",
            getattr(article, "id", "?"),
            ", ".join(verdict.reason_codes),
        )
        return False

    clear_review_hold(article)
    article.pipeline_status = PipelineStatus.DONE
    article.retry_count = 0
    article.last_error = None
    article.scheduled_publish_at = None
    # post_finalize_article claims the publication timestamp atomically and
    # dispatches irreversible effects only for the winning transition.

    finalized = (
        _post_finalize(article, published_at=published_at)
        if published_at is not None
        else _post_finalize(article)
    )
    if not finalized:
        try:
            from extensions import db

            db.session.refresh(article)
        except Exception:  # noqa: BLE001 - a concurrent winner may detach the row
            _invalidate_public_cache(article)
            return False
        _invalidate_public_cache(article)
        return article.pipeline_status == PipelineStatus.DONE and article.published_at is not None

    article.publicly_visible = True
    _invalidate_public_cache(article)
    try:
        from services.audit import log_admin_action

        log_admin_action(
            "article_approve",
            target_type="article",
            target_id=article.id,
            details={
                "original_title": getattr(article, "original_title", ""),
                "approved_by": reason,
            },
            category="article",
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to record the approval of article %s: %s", article.id, e)

    logger.info(
        "Article %s approved (%s): %s",
        article.id,
        reason,
        (getattr(article, "original_title", "") or "")[:50],
    )
    return True


def _post_finalize(article, *, published_at=None) -> bool:
    """Run post-publication side effects; failures are logged, never unpublish."""
    try:
        from services.pipeline_degradation import post_finalize_article

        if published_at is None:
            return bool(post_finalize_article(article))
        return bool(post_finalize_article(article, published_at=published_at))
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "Post-finalize work failed for article %s, continuing: %s",
            getattr(article, "id", "?"),
            e,
        )
        return False


def route_to_review(article) -> bool:
    """Route an article to review, or publish it when auto-review is on.

    Returns True when the article waits in review, False when it was already
    done or auto-review published it.
    """
    from constants import PipelineStatus

    # Re-routing a done article would pull it from the queue or, in auto-review
    # mode, publish it twice and rerun post-publication work.
    if article.pipeline_status == PipelineStatus.DONE:
        logger.info(
            "Article %s is already published, not routing to review",
            getattr(article, "id", "?"),
        )
        return False

    from constants import STAGE_STATUS_MAP

    from services.editorial_eligibility import require_eligible

    prior_status = str(article.pipeline_status or "")
    hold_stage = STAGE_STATUS_MAP.get(prior_status, prior_status or "review")
    verdict = require_eligible(article)
    if not verdict.eligible:
        article.last_error = "Cannot publish final content: " + ", ".join(verdict.reason_codes)
        article.pipeline_status = PipelineStatus.REVIEW
        mark_review_hold(
            article,
            stage=hold_stage,
            reason="eligibility:" + ",".join(verdict.reason_codes),
        )
        return True

    if is_auto_approve_enabled():
        if publish_article(article, reason="auto_review"):
            return False
        article.pipeline_status = PipelineStatus.REVIEW
        mark_review_hold(article, stage=hold_stage, reason=article.last_error or "auto_approval_failed")
        return True

    article.pipeline_status = PipelineStatus.REVIEW
    article.publicly_visible = False
    mark_review_hold(article, stage=hold_stage, reason=article.last_error or "manual_review")
    _invalidate_public_cache_after_commit()
    return True


def auto_approve_queued(limit: int = 100) -> int:
    """Publish queued articles with a valid final artifact; return the count.

    Articles without valid final content remain in review; deliberate stage
    holds are not resumed, while unmarked incomplete articles keep the bounded
    recovery path.
    """
    if not is_auto_approve_enabled():
        return 0

    from sqlalchemy.exc import SQLAlchemyError

    from constants import PipelineStatus
    from extensions import db
    from models import Article

    approved = 0
    recovered = 0
    try:
        queued = (
            Article.query.filter(Article.pipeline_status == PipelineStatus.REVIEW)
            .order_by(Article.updated_at.asc())
            .limit(limit)
            .all()
        )
    except SQLAlchemyError as e:
        logger.error("Could not read the review queue: %s", e)
        return 0

    for article in queued:
        try:
            if not (article.final_article or "").strip():
                metadata = (
                    article.raw_metadata
                    if isinstance(article.raw_metadata, dict)
                    else {}
                )
                if isinstance(metadata.get("review_hold"), dict):
                    continue
                from services.editorial_eligibility import require_eligible

                require_eligible(article)
                if _resume_incomplete_review_article(article):
                    recovered += 1
                continue
            did_approve = approve_article(article, reason="auto_review")
            db.session.commit()
            if did_approve:
                approved += 1
        except SQLAlchemyError:
            db.session.rollback()
            logger.error("Failed to auto-approve article %s", article.id)
            continue

    if approved:
        logger.info("Auto-review mode published %s article(s)", approved)
    if recovered:
        logger.info("Auto-review mode resumed %s incomplete article(s)", recovered)
    return approved


def _resume_incomplete_review_article(article) -> bool:
    """Resume recoverable pre-publication work instead of parking it in review."""
    from constants import PipelineStatus
    from extensions import db

    metadata = dict(article.raw_metadata or {}) if isinstance(article.raw_metadata, dict) else {}
    if isinstance(metadata.get("review_hold"), dict):
        return False
    attempts = int(metadata.get("incomplete_review_retries", 0) or 0)
    from services.pipeline_failure import _get_max_stage_retries

    maximum = _get_max_stage_retries()
    if attempts >= maximum:
        article.last_error = (
            f"Final article is still missing after {attempts} recovery attempts; "
            "manual retry is required"
        )
        db.session.commit()
        return False

    dossier = getattr(article, "editorial_dossier", None)
    dossier_verified = dossier is not None and dossier.status == "verified"
    if not dossier_verified:
        # A prior research attempt can leave a brief behind with an unverified
        # ledger; re-run research so retrieval refreshes and verifies the packet.
        if (article.extracted_text or "").strip():
            next_status = PipelineStatus.RESEARCHING
        else:
            article.last_error = (
                "Verified evidence dossier is unavailable and no extracted "
                "article text remains; manual retry is required"
            )
            db.session.commit()
            return False
    elif not (article.research_brief or "").strip():
        if (article.extracted_text or "").strip():
            next_status = PipelineStatus.RESEARCHING
        else:
            article.last_error = (
                "Final article is missing and no recoverable pipeline input remains"
            )
            db.session.commit()
            return False
    elif (article.draft_article or "").strip():
        next_status = PipelineStatus.EDITING
    else:
        next_status = PipelineStatus.WRITING

    attempts += 1
    metadata["incomplete_review_retries"] = attempts
    article.raw_metadata = metadata
    article.pipeline_status = next_status
    article.publicly_visible = False
    article.retry_count = attempts
    article.total_retries = (article.total_retries or 0) + 1
    article.last_error = (
        f"Retrying incomplete article at {next_status} (attempt {attempts}/{maximum})"
    )
    db.session.commit()

    from services.pipeline_utils import _dispatch_next

    _dispatch_next(article.id, next_status=next_status)
    logger.info(
        "Resuming incomplete article %s at %s (attempt %s/%s)",
        article.id,
        next_status,
        attempts,
        maximum,
    )
    return True
