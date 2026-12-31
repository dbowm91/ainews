"""Regression tests for SQLite FTS article indexing."""

from extensions import db
from models import Article
from services.search.sqlite_fts import SQLiteFTSProvider, _article_fts_fields


def test_article_fts_fields_prefers_final_article_json():
    article = Article(
        original_title="Fallback title",
        final_article='{"headline": "Final headline", "tldr": "Final tldr", "body": "Final body"}',
        draft_article='{"headline": "Draft headline", "tldr": "Draft tldr", "body": "Draft body"}',
    )
    assert _article_fts_fields(article) == ("Final headline", "Final tldr", "Final body")


def test_article_fts_fields_falls_back_to_draft_and_title():
    article = Article(
        original_title="Fallback title",
        final_article="not-json",
        draft_article='{"headline": "Draft headline", "tldr": "Draft tldr"}',
    )
    assert _article_fts_fields(article) == ("Draft headline", "Draft tldr", "")
    bare = Article(original_title="Only title")
    assert _article_fts_fields(bare) == ("Only title", "", "")


def test_index_article_handles_real_article_without_attribute_error(app, create_article):
    with app.app_context():
        article = create_article(original_title="Indexed article")
        db.session.commit()
        SQLiteFTSProvider().index_article(article)
