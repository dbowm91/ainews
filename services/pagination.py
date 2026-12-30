"""Pagination and LIKE-search fallback helpers for articles."""

import logging

from sqlalchemy.orm import Query

logger = logging.getLogger(__name__)


def paginate_query(
    query: Query,
    page: int,
    per_page: int,
) -> tuple[list, bool, int]:
    """Return (items, has_next, next_page) using one LIMIT+1 query."""
    rows = query.offset((page - 1) * per_page).limit(per_page + 1).all()
    has_next = len(rows) > per_page
    if has_next:
        rows = rows[:per_page]
    return rows, has_next, page + 1


def _escape_like_pattern(pattern: str) -> str:
    r"""Escape %, _, and \ so a value matches literally in LIKE."""
    return pattern.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
