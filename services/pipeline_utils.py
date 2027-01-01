"""Shared pipeline utilities extracted to break circular imports."""

import threading

from celery.utils.log import get_task_logger
from sqlalchemy.exc import SQLAlchemyError

logger = get_task_logger(__name__)

_STAGE_TASKS = {
    "pending": ("tasks.select", "select_article"),
    "selecting": ("tasks.select", "select_article"),
    "selected": ("tasks.research", "research_article"),
    "researching": ("tasks.research", "research_article"),
    "writing": ("tasks.write", "write_article"),
    "written": ("tasks.edit", "edit_article"),
    "editing": ("tasks.edit", "edit_article"),
    # Review is an operator queue; automatic review-to-edit dispatch is disabled.
}

_task_fn_cache: dict[str, tuple] = {}
_task_fn_cache_lock = threading.Lock()


def clear_task_fn_cache() -> None:
    """Clear cached task functions so config reloads pick up fresh references."""
    _task_fn_cache.clear()


def _dispatch_next(
    article_id: int,
    run_id: int | None = None,
    next_status: str | None = None,
    article=None,
    request_id: str | None = None,
) -> None:
    """Dispatch the Celery task for the article's current or given status.

    Reads ``next_status`` first, falling back to ``article.pipeline_status``.
    """
    from services.logging_utils import get_task_request_id

    from services.pipeline_cancellation import is_pipeline_run_cancelled

    if is_pipeline_run_cancelled(run_id):
        logger.info("Not dispatching article %s: pipeline run %s was cancelled", article_id, run_id)
        return

    if request_id is None:
        request_id = get_task_request_id()

    status = next_status or (article.pipeline_status if article else None)
    if not status:
        return

    if status == "review":
        from services.auto_review import is_auto_approve_enabled

        if is_auto_approve_enabled():
            # Auto-approval already evaluated eligibility. A failed verdict leaves
            # the article in review, not published, so do not log it as published.
            logger.info(
                "Skipping review re-dispatch for article %s: auto-approval eligibility was already evaluated",
                article_id,
            )
            return

    with _task_fn_cache_lock:
        if status not in _task_fn_cache:
            module_path, task_name = _STAGE_TASKS.get(status, (None, None))
            if module_path:
                import importlib

                module = importlib.import_module(module_path)
                _task_fn_cache[status] = (module, task_name)
            else:
                return
        module, task_name = _task_fn_cache[status]
    task_fn = getattr(module, task_name)
    headers = {"request_id": request_id} if request_id else None
    task_fn.apply_async(args=[article_id], kwargs={"run_id": run_id}, headers=headers)


def _dispatch_for_status(article) -> None:
    """Re-dispatch the task matching the article's current pipeline status."""
    _dispatch_next(article.id, article=article)


def _log_pipeline(run_id, stage, level, message, *args, article_id=None):
    """Create a PipelineLog entry without committing outer transactions.

    Uses a nested transaction (savepoint) so a write failure does not roll back
    the caller's work; failures are logged and counted in a metric.
    """
    from extensions import db
    from models import PipelineLog
    from services.metrics import get_metrics

    if args:
        message = message % args

    metrics = get_metrics()
    savepoint = db.session.begin_nested()
    try:
        log = PipelineLog(
            run_id=run_id,
            article_id=article_id,
            stage=stage,
            level=level,
            message=message,
        )
        db.session.add(log)
        savepoint.commit()
    except (SQLAlchemyError, ImportError) as e:
        savepoint.rollback()
        logger.error("Failed to write pipeline log: %s", e)
        metrics.counter_inc(
            "pipeline.log_write_failed", labels={"stage": stage, "level": level},
        )
