"""Pipeline rescue/replay service for manual article stage recovery.

Allows operators to re-run an article from a specific stage, inspect previous
outputs, and avoid manual DB surgery when the pipeline produces bad or stuck states.
"""

import logging
from typing import Any

from extensions import db
from models import Article, ArticleVersion, PipelineLog

logger = logging.getLogger(__name__)

VALID_REPLAY_STAGES = frozenset(["select", "research", "write", "edit"])

# Only clear fields the stage regenerates; citations are never cleared here.
STAGE_FIELD_CLEAR_MAP = {
    "select": [
        "selector_result",
        "research_brief",
        "draft_article",
        "final_article",
        "selected_at",
        "published_at",
    ],
    "research": [
        "research_brief",
        "draft_article",
        "final_article",
    ],
    "write": [
        "draft_article",
        "final_article",
    ],
    "edit": [
        "final_article",
    ],
}

PRE_STAGE_STATUS = {
    "select": "pending",
    "research": "selected",
    "write": "written",
    "edit": "written",
}


def get_article_pipeline_history(article_id: int) -> list[dict[str, Any]]:
    """Return an article's pipeline history, newest first (limited to 100 entries)."""
    logs = (
        PipelineLog.query.filter_by(article_id=article_id)
        .order_by(PipelineLog.created_at.desc(), PipelineLog.id.desc())
        .limit(100)
        .all()
    )

    return [
        {
            "id": log.id,
            "stage": log.stage,
            "level": log.level,
            "message": log.message,
            "status": log.status,
            "error": log.error,
            "meta": log.meta,
            "started_at": log.started_at.isoformat() if log.started_at else None,
            "completed_at": log.completed_at.isoformat() if log.completed_at else None,
            "created_at": log.created_at.isoformat() if log.created_at else None,
        }
        for log in logs
    ]


def replay_article_stage(
    article_id: int,
    stage: str,
    reason: str,
    provider_id: str | None = None,
    model: str | None = None,
    changed_by: str = "admin",
) -> dict[str, Any]:
    """Replay an article from ``stage`` and return task and cleared-field info.

    Snapshots the current version, clears downstream fields, sets the pre-stage
    status, and dispatches the stage task. Raises ValueError for unknown
    articles or stages.
    """
    if stage not in VALID_REPLAY_STAGES:
        raise ValueError(f"Invalid stage: {stage}. Must be one of: {', '.join(VALID_REPLAY_STAGES)}")

    article = db.session.get(Article, article_id)
    if not article:
        raise ValueError(f"Article {article_id} not found")

    _create_replay_version(article, stage, reason, changed_by)
    fields_cleared = _clear_stage_fields(article, stage)

    from constants import PipelineStatus
    article.pipeline_status = getattr(PipelineStatus, PRE_STAGE_STATUS[stage].upper())
    article.publicly_visible = False
    from services.publication import invalidate_publication_cache_after_commit
    invalidate_publication_cache_after_commit()

    article.last_error = None
    article.retry_count = 0

    db.session.commit()

    task_id = _dispatch_stage_task(article_id, stage, provider_id, model)

    logger.info(
        "Replay dispatched for article %s stage %s: cleared %s, task %s",
        article_id,
        stage,
        fields_cleared,
        task_id,
    )

    result = {
        "article_id": article_id,
        "stage": stage,
        "task_id": task_id,
        "reason": reason,
        "fields_cleared": fields_cleared,
        "new_status": article.pipeline_status,
    }

    if provider_id is not None or model is not None:
        result["warning"] = "provider/model override not yet implemented in replay"

    return result


def restore_article_version(
    article_id: int,
    version_id: int,
    changed_by: str = "admin",
) -> dict[str, Any]:
    """Restore an article to a previous version and return restored version info.

    Snapshots the current state first, then restores the final and AI article
    and resets the status to review. Raises ValueError if article or version is
    missing or mismatched.
    """
    article = db.session.get(Article, article_id)
    if not article:
        raise ValueError(f"Article {article_id} not found")

    version = db.session.get(ArticleVersion, version_id)
    if not version:
        raise ValueError(f"Version {version_id} not found")

    if version.article_id != article_id:
        raise ValueError(f"Version {version_id} does not belong to article {article_id}")

    _create_replay_version(
        article,
        "restore",
        f"restore_to_version_{version.version_number}",
        changed_by,
    )

    article.final_article = version.final_article
    article.original_ai_article = version.original_ai_article

    from constants import PipelineStatus
    article.pipeline_status = PipelineStatus.REVIEW
    article.publicly_visible = False

    db.session.commit()

    from services.publication import invalidate_publication_cache
    invalidate_publication_cache()

    logger.info(
        "Restored article %s to version %s",
        article_id,
        version.version_number,
    )

    return {
        "article_id": article_id,
        "restored_version_id": version_id,
        "restored_version_number": version.version_number,
        "new_status": article.pipeline_status,
    }


def _create_replay_version(
    article: Article,
    stage: str,
    reason: str,
    changed_by: str,
) -> None:
    """Create a version snapshot before replay or restore."""
    from sqlalchemy.exc import IntegrityError

    source_fields = {
        "pipeline_status": article.pipeline_status,
        "selector_result": article.selector_result,
        "research_brief": article.research_brief,
        "draft_article": article.draft_article,
        "final_article": article.final_article,
        "selected_at": article.selected_at.isoformat() if article.selected_at else None,
        "published_at": article.published_at.isoformat() if article.published_at else None,
        "replay_stage": stage,
    }

    max_retries = 2
    for attempt in range(max_retries):
        max_version = (
            db.session.scalar(
                db.select(db.func.max(ArticleVersion.version_number)).where(
                    ArticleVersion.article_id == article.id
                )
            )
            or 0
        )
        version = ArticleVersion(
            article_id=article.id,
            version_number=max_version + 1,
            final_article=article.final_article,
            original_ai_article=article.original_ai_article,
            source_fields=source_fields,
            change_reason=f"replay:{reason}",
            changed_by=changed_by,
        )
        try:
            with db.session.begin_nested():
                db.session.add(version)
                db.session.flush()
            return
        except IntegrityError:
            if attempt == max_retries - 1:
                logger.error(
                    "Failed to create version for article %s after %d retries",
                    article.id,
                    max_retries,
                )
                raise
            logger.debug("Version race for article %s, retrying", article.id)


def _clear_stage_fields(article: Article, stage: str) -> list[str]:
    """Clear downstream fields for the given stage."""
    fields_to_clear = STAGE_FIELD_CLEAR_MAP.get(stage, [])
    cleared = []

    for field in fields_to_clear:
        if hasattr(article, field):
            current_val = getattr(article, field)
            if current_val is not None:
                setattr(article, field, None)
                cleared.append(field)

    return cleared


def _dispatch_stage_task(
    article_id: int,
    stage: str,
    provider_id: str | None,
    model: str | None,
) -> str:
    """Dispatch the Celery task for the stage and return its task ID."""
    from tasks.select import select_article
    from tasks.research import research_article
    from tasks.write import write_article
    from tasks.edit import edit_article

    # Provider/model overrides are resolved by tasks at execution time.

    task_map = {
        "select": select_article,
        "research": research_article,
        "write": write_article,
        "edit": edit_article,
    }

    task_func = task_map.get(stage)
    if not task_func:
        raise ValueError(f"No task found for stage: {stage}")

    # Dispatch with no run_id for manual replay (creates fresh run context)
    result = task_func.apply_async(args=[article_id], kwargs={"run_id": None})
    return str(result.id)
