"""Shared, fail-closed read model for intentionally published articles."""
from __future__ import annotations

import json
import re
import threading
import weakref
from datetime import datetime, timezone
from typing import Any, cast

from sqlalchemy import event, func, select
from flask import current_app

from extensions import db
from models import Article, Tag


def apply_publication_state(article: Article, *, published_at: datetime | None = None) -> bool:
    """Set visibility and publication time from an article's current state.

    A completed status alone is insufficient: final content must also exist.
    Returns whether the article is publishable after applying the state.
    """
    publishable = bool(
        article.pipeline_status == "done"
        and article.final_article
        and article.final_article.strip()
    )
    article.publicly_visible = publishable
    if publishable and article.published_at is None:
        article.published_at = (published_at or datetime.now(timezone.utc)).astimezone(
            timezone.utc,
        ).replace(tzinfo=None)
    return publishable


def is_publicly_visible(article: Article) -> bool:
    """Only explicitly published, completed rows with final content are public."""
    return bool(article.publicly_visible and article.pipeline_status == "done" and article.final_article and article.final_article.strip())


def published_article_filters(model=Article):
    """SQLAlchemy predicates shared by every public article query."""
    return (
        model.publicly_visible.is_(True),
        model.pipeline_status == "done",
        model.final_article.is_not(None),
        func.trim(model.final_article) != "",
    )


def published_sql_predicate(alias: str) -> str:
    """Return the canonical publication guard for fixed-alias raw SQL queries."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", alias):
        raise ValueError("SQL table alias must be an identifier")
    return (f"{alias}.publicly_visible = 1 AND {alias}.pipeline_status = 'done' "
            f"AND {alias}.final_article IS NOT NULL AND length(trim({alias}.final_article)) > 0")


def published_article_query():
    return select(Article).where(*published_article_filters(Article))


def invalidate_publication_cache() -> None:
    """Evict cached public pages after visibility or content changes."""
    try:
        from services.cache import get_response_cache
        cache = get_response_cache()
        cache.invalidate_prefix("pub:")
        cache.invalidate_prefix("articles:list")
    except Exception:  # cache invalidation must not break publication
        import logging
        logging.getLogger(__name__).exception("Failed to invalidate public publication cache")


_PENDING_INVALIDATIONS: weakref.WeakSet[Any] = weakref.WeakSet()
_HOOKED_SESSIONS: weakref.WeakSet[Any] = weakref.WeakSet()
_INVALIDATION_LOCK = threading.Lock()


def _after_session_commit(session: Any) -> None:
    with _INVALIDATION_LOCK:
        pending = session in _PENDING_INVALIDATIONS
        _PENDING_INVALIDATIONS.discard(session)
    if pending:
        invalidate_publication_cache()


def _after_session_rollback(session: Any) -> None:
    with _INVALIDATION_LOCK:
        _PENDING_INVALIDATIONS.discard(session)


def invalidate_publication_cache_after_commit() -> None:
    """Evict cached public pages once the current transaction commits.

    Visibility changes are only readable after commit; evicting beforehand
    lets a concurrent request cache the old page for the full TTL.
    """
    try:
        from extensions import db

        session = db.session()
    except Exception:  # noqa: BLE001 - no application context or session available
        invalidate_publication_cache()
        return
    if session is None:
        invalidate_publication_cache()
        return
    with _INVALIDATION_LOCK:
        _PENDING_INVALIDATIONS.add(session)
        if session in _HOOKED_SESSIONS:
            return
        _HOOKED_SESSIONS.add(session)
    try:
        event.listen(session, "after_commit", _after_session_commit)
        event.listen(session, "after_rollback", _after_session_rollback)
    except Exception:  # noqa: BLE001 - fall back to immediate eviction
        with _INVALIDATION_LOCK:
            _PENDING_INVALIDATIONS.discard(session)
            _HOOKED_SESSIONS.discard(session)
        invalidate_publication_cache()


def _canonical_article_url(public_id: str) -> str:
    base = str(current_app.config.get("SITE_URL") or "http://localhost:5000").rstrip("/")
    return f"{base}/article/{public_id}"


def utc_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def serialize_public_article(article: Article) -> dict[str, Any]:
    """Return the allowlisted public DTO; never serialize ORM objects directly."""
    if not is_publicly_visible(article):
        raise ValueError("Article is not publicly visible")
    try:
        content = json.loads(article.final_article or "{}")
    except (TypeError, json.JSONDecodeError):
        content = {}
    if not isinstance(content, dict):
        content = {}
    tags = sorted({tag.name for tag in cast(list[Tag], article.tags) if tag.name})
    citations = [
        {"url": c.url, "title": c.title, "author": c.author}
        for c in sorted(cast(list[Any], article.citations), key=lambda item: item.position)
        if c.url and c.url.startswith(("http://", "https://"))
    ][:25]
    source = getattr(article, "source", None)
    result = {
        "public_id": article.public_id,
        "headline": str(content.get("headline") or article.original_title or "Untitled")[:512],
        "tldr": str(content.get("tldr") or article.summary or "")[:4000],
        "why_it_matters": str(content.get("why_it_matters") or "")[:4000],
        "body": str(content.get("body") or "")[:12000],
        "category": article.category,
        "tags": tags,
        "published_at": utc_iso(article.published_at or article.created_at),
        "canonical_url": _canonical_article_url(article.public_id),
        "original_url": article.original_url[:2048] if article.original_url else None,
        "source": ({"name": getattr(source, "name", None), "url": (source.url[:2048] if source.url else None)} if source else None),
        "citations": citations,
    }
    try:
        from services.tts.jobs import ready_audio_url
        audio_url = ready_audio_url(article, kind="article")
        if audio_url:
            result["audio"] = {"url": audio_url, "codec": "opus"}
    except Exception:  # noqa: BLE001 - optional audio metadata must not break public reads
        pass
    return result


def get_public_article(public_id: str) -> Article | None:
    article = db.session.scalar(published_article_query().where(Article.public_id == public_id))
    return cast(Article | None, article)
