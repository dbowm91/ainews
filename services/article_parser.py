"""Parsing helpers for article final_article and summary JSON fields."""

import json
import logging

logger = logging.getLogger(__name__)


def parse_article_json(article) -> None:
    """Attach parsed _fa and _summary dicts to article in place."""
    fa_raw = getattr(article, "final_article", None)
    if fa_raw:
        try:
            parsed_fa = json.loads(fa_raw)
            article._fa = parsed_fa if isinstance(parsed_fa, dict) else None
        except (json.JSONDecodeError, TypeError):
            article._fa = None
    else:
        article._fa = None

    summary_raw = getattr(article, "summary", None)
    if summary_raw:
        try:
            parsed_summary = json.loads(summary_raw)
            article._summary = parsed_summary if isinstance(parsed_summary, dict) else None
        except (json.JSONDecodeError, TypeError):
            article._summary = None
    else:
        article._summary = None


def parse_articles(articles: list) -> list:
    """Batch-parse JSON for a list of articles."""
    for article in articles:
        parse_article_json(article)
    return articles
