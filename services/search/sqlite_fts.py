"""SQLite FTS5 implementation of the SearchProvider interface."""

import json
import logging

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from extensions import db
from services.search.base import SearchProvider, register_db_search_provider
from services.publication import published_sql_predicate

logger = logging.getLogger(__name__)


def _escape_fts5_string(query: str) -> str:
    """Escape double quotes for FTS5 queries by doubling them."""
    return query.replace('"', '""')


def _build_fts_query(query: str) -> str:
    """Build a phrase-safe FTS5 query, stripping special characters."""
    safe = (
        query.replace('"', "'")
        .replace("*", "")
        .replace(":", " ")
        .replace("(", " ")
        .replace(")", " ")
        .replace("-", " ")
        .replace("+", " ")
    )
    words = [w.strip() for w in safe.split() if w.strip()]
    if not words:
        return ""
    return " AND ".join(f'"{w}"' for w in words)


def _escape_like_pattern(pattern: str) -> str:
    r"""Escape special characters in LIKE patterns.

    Escapes %, _, and \ characters that have special meaning in SQL LIKE.
    """
    return pattern.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _parse_article_content(raw: str | None) -> dict:
    """Decode an article JSON payload, returning an empty mapping on failure."""
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _article_fts_fields(article) -> tuple[str, str, str]:
    """Extract FTS columns the same way the article triggers do."""
    final = _parse_article_content(getattr(article, "final_article", None))
    draft = _parse_article_content(getattr(article, "draft_article", None))
    headline = final.get("headline") or draft.get("headline") or getattr(article, "original_title", None) or ""
    tldr = final.get("tldr") or draft.get("tldr") or ""
    body = final.get("body") or draft.get("body") or ""
    return str(headline), str(tldr), str(body)


@register_db_search_provider("sqlite_fts")
class SQLiteFTSProvider(SearchProvider):
    """SQLite FTS5 implementation for article search."""

    def search(self, query: str, limit: int = 10, **kwargs) -> list[dict]:
        """Search published articles with FTS5; supports 'page', 'per_page' and 'category'."""
        page = kwargs.get("page", 1)
        per_page = kwargs.get("per_page", limit)
        category = kwargs.get("category")

        fts_query = _build_fts_query(query)
        if not fts_query:
            return []

        offset = (page - 1) * per_page

        if category:
            sql = text(f"""
                SELECT a.id, rank
                FROM articles_fts fts
                JOIN articles a ON a.id = fts.rowid
                WHERE articles_fts MATCH :query
                  AND {published_sql_predicate('a')}
                  AND a.category = :category
                ORDER BY rank
                LIMIT :limit OFFSET :offset
            """)
            params = {
                "query": fts_query,
                "category": category,
                "limit": per_page,
                "offset": offset,
            }
        else:
            sql = text(f"""
                SELECT a.id, rank
                FROM articles_fts fts
                JOIN articles a ON a.id = fts.rowid
                WHERE articles_fts MATCH :query
                  AND {published_sql_predicate('a')}
                ORDER BY rank
                LIMIT :limit OFFSET :offset
            """)
            params = {"query": fts_query, "limit": per_page, "offset": offset}

        result = db.session.execute(sql, params)
        return [{"id": r[0], "rank": r[1]} for r in result.fetchall()]

    def count(self, query: str, **kwargs) -> int:
        """Return the total number of published articles matching the query."""
        category = kwargs.get("category")
        fts_query = _build_fts_query(query)
        if not fts_query:
            return 0

        if category:
            sql = text(f"""
                SELECT COUNT(*)
                FROM articles_fts fts
                JOIN articles a ON a.id = fts.rowid
                WHERE articles_fts MATCH :query
                  AND {published_sql_predicate('a')}
                  AND a.category = :category
            """)
            params = {"query": fts_query, "category": category}
        else:
            sql = text(f"""
                SELECT COUNT(*)
                FROM articles_fts fts
                JOIN articles a ON a.id = fts.rowid
                WHERE articles_fts MATCH :query
                  AND {published_sql_predicate('a')}
            """)
            params = {"query": fts_query}

        total = db.session.execute(sql, params).scalar()
        return int(total or 0)

    def index_article(self, article) -> None:
        """Index or update an article in the FTS5 search index."""
        try:
            headline, tldr, body = _article_fts_fields(article)
            sql = text("""
                INSERT OR REPLACE INTO articles_fts(rowid, headline, tldr, body)
                VALUES (:rowid, :headline, :tldr, :body)
            """)
            db.session.execute(sql, {
                "rowid": article.id,
                "headline": headline,
                "tldr": tldr,
                "body": body,
            })
            db.session.commit()
        except (SQLAlchemyError, ImportError) as e:
            logger.warning("Failed to index article %s in FTS5: %s", article.id, e)
            db.session.rollback()

    def delete_article(self, article_id: int) -> None:
        """Remove an article from the FTS5 search index."""
        try:
            sql = text("DELETE FROM articles_fts WHERE rowid = :rowid")
            db.session.execute(sql, {"rowid": article_id})
            db.session.commit()
        except (SQLAlchemyError, ImportError) as e:
            logger.warning("Failed to delete article %s from FTS5: %s", article_id, e)
            db.session.rollback()

    def search_admin(
        self, query: str, limit: int = 1000, **kwargs
    ) -> list[int]:
        """Search the admin FTS table and return matching article IDs; supports 'url_search'."""
        from urllib.parse import urlparse

        def _query_looks_like_url(q_str):
            if not q_str:
                return False
            if q_str.startswith("http://") or q_str.startswith("https://"):
                return True
            try:
                parsed = urlparse(q_str)
            except ValueError:
                return False
            return bool(parsed.scheme and parsed.netloc)

        fts_results = None
        try:
            bounded_limit = max(0, int(limit))
        except (TypeError, ValueError):
            bounded_limit = 1000
        if bounded_limit == 0:
            return []
        try:
            fts_query = _build_fts_query(query)
            if fts_query:
                if _query_looks_like_url(query):
                    fts_query = f'original_url:"{_escape_fts5_string(query)}"'
                sql = text(
                    "SELECT rowid FROM articles_admin_fts "
                    "WHERE articles_admin_fts MATCH :q LIMIT :limit"
                )
                result = db.session.execute(
                    sql, {"q": fts_query, "limit": bounded_limit}
                ).fetchall()
                fts_results = [row[0] for row in result]
        except (SQLAlchemyError, ImportError):
            logger.debug("FTS5 admin search unavailable, falling back", exc_info=True)
            db.session.rollback()

        return fts_results if fts_results is not None else []

    def search_ilike_fallback(
        self, query: str, limit: int = 1000, **kwargs
    ) -> list[int]:
        """Fallback ILIKE search returning article IDs; supports 'url_search'."""
        from models import Article

        url_search = kwargs.get("url_search", False)
        escaped = _escape_like_pattern(query)

        if url_search:
            articles = (
                Article.query.with_entities(Article.id)
                .filter(Article.original_url.ilike(f"%{escaped}%", escape="\\"))
                .limit(limit)
                .all()
            )
        else:
            articles = (
                Article.query.with_entities(Article.id)
                .filter(Article.original_title.ilike(f"%{escaped}%", escape="\\"))
                .limit(limit)
                .all()
            )
        return [a.id for a in articles]
