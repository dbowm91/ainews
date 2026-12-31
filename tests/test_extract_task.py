"""Tests for tasks/extract.py process_item Celery task."""

from unittest.mock import MagicMock, patch

import pytest


def _call_process_item(**overrides):
    """Call process_item.__wrapped__ with default args."""
    from tasks.extract import process_item

    defaults = {
        "source_key": "src-1",
        "source_name": "Test Source",
        "source_type": "rss",
        "external_id": "ext-1",
        "title": "Test Article",
        "url": "https://example.com/article",
        "author": "Author",
        "published_at": None,
        "text_content": "Short text",
        "raw_score": 0,
        "raw_metadata": {},
        "topics": ["ai"],
        "min_content_length": None,
        "run_id": None,
    }
    defaults.update(overrides)
    return process_item.__wrapped__(**defaults)


class TestProcessItem:
    @patch("tasks.select.select_article")
    @patch("services.crawling.get_or_create_source")
    @patch("tasks.extract._find_duplicate_article")
    @patch("services.content_extractor.extract_article")
    def test_happy_path(
        self, mock_extract, mock_dedup, mock_get_source, mock_select, app
    ):
        """Happy path: extracts article, creates DB record, dispatches to select."""
        mock_dedup.return_value = None

        extraction = MagicMock()
        extraction.text = "Extracted long article text " * 20
        extraction.status.value = "success"
        mock_extract.return_value = extraction

        with app.app_context():
            from extensions import db
            from models import Source

            source = Source(
                source_key="src-1", name="Test Source", source_type="rss", feed_url=""
            )
            db.session.add(source)
            db.session.commit()
            mock_get_source.return_value = source

            result = _call_process_item(text_content="short", min_content_length=200)

        assert "article_id" in result
        assert result.get("duplicate") is not True
        mock_select.apply_async.assert_called_once()

    @patch("tasks.select.select_article")
    @patch("services.crawling.get_or_create_source")
    @patch("tasks.extract._find_duplicate_article")
    @patch("services.content_extractor.extract_article")
    def test_extraction_failure_uses_fallback(
        self, mock_extract, mock_dedup, mock_get_source, mock_select, app
    ):
        """When extraction fails, falls back to text_content or title."""
        mock_dedup.return_value = None
        mock_extract.side_effect = Exception("extraction failed")

        with app.app_context():
            from extensions import db
            from models import Source

            source = Source(
                source_key="src-1", name="Test Source", source_type="rss", feed_url=""
            )
            db.session.add(source)
            db.session.commit()
            mock_get_source.return_value = source

            result = _call_process_item(text_content="fallback text content")

        assert "article_id" in result
        mock_select.apply_async.assert_called_once()

    @patch("tasks.select.select_article")
    @patch("services.crawling.get_or_create_source")
    @patch("tasks.extract._find_duplicate_article")
    @patch("services.content_extractor.extract_article")
    def test_duplicate_returns_existing(
        self, mock_extract, mock_dedup, mock_get_source, mock_select, app
    ):
        """Duplicate article returns existing ID without creating new article."""
        mock_article = MagicMock()
        mock_article.id = 42
        mock_article.original_url = "https://example.com/other"
        mock_dedup.return_value = mock_article

        with app.app_context():
            result = _call_process_item()

        assert result["article_id"] == 42
        assert result["duplicate"] is True
        mock_select.apply_async.assert_not_called()

    @patch("tasks.select.select_article")
    @patch("services.crawling.get_or_create_source")
    @patch("tasks.extract._find_duplicate_article")
    def test_no_url_skips_extraction(
        self, mock_dedup, mock_get_source, mock_select, app
    ):
        """No URL means no extraction attempt — uses text_content directly."""
        mock_dedup.return_value = None

        with app.app_context():
            from extensions import db
            from models import Source

            source = Source(
                source_key="src-1", name="Test Source", source_type="rss", feed_url=""
            )
            db.session.add(source)
            db.session.commit()
            mock_get_source.return_value = source

            result = _call_process_item(url=None, text_content="text from feed")

        assert "article_id" in result
        mock_select.apply_async.assert_called_once()

    @patch("services.pipeline_cancellation.is_pipeline_run_cancelled", return_value=False)
    @patch("tasks.pipeline._dispatch_next")
    @patch("tasks.pipeline._log_pipeline")
    @patch("services.crawling.get_or_create_source")
    @patch("tasks.extract._find_duplicate_article")
    @patch("services.content_extractor.extract_article")
    def test_sufficient_text_does_not_log_extraction_failure(
        self, mock_extract, mock_dedup, mock_get_source, mock_log, mock_dispatch, mock_cancel, app
    ):
        mock_dedup.return_value = None

        with app.app_context():
            from extensions import db
            from models import Source

            source = Source(
                source_key="src-1", name="Test Source", source_type="rss", feed_url=""
            )
            db.session.add(source)
            db.session.commit()
            mock_get_source.return_value = source

            result = _call_process_item(
                text_content="x" * 100,
                min_content_length=50,
                run_id=123,
            )

        assert "article_id" in result
        mock_extract.assert_not_called()
        warning_calls = [
            call for call in mock_log.call_args_list
            if len(call.args) >= 3
            and call.args[1] == "extract"
            and call.args[2] == "warning"
        ]
        assert warning_calls == []

    def test_create_article_record_converts_published_at_to_utc(self, app):
        from datetime import datetime

        with app.app_context():
            from extensions import db
            from models import Source
            from schemas.tasks import ProcessItemTask
            from tasks.extract import _create_article_record

            source = Source(
                source_key="src-tz", name="TZ Source", source_type="rss", feed_url=""
            )
            db.session.add(source)
            db.session.commit()
            validated = ProcessItemTask(
                source_key="src-tz",
                source_name="TZ Source",
                source_type="rss",
                external_id="ext-tz",
                title="TZ Article",
                url="https://example.com/tz",
                published_at="2026-01-01T12:00:00+02:00",
                topics=["ai"],
            )

            article = _create_article_record(validated, source, "body", None)

            assert article.original_published_at == datetime(2026, 1, 1, 10, 0, 0)


class TestDedupMetric:
    def test_sqlalchemy_error_records_counter(self, monkeypatch):
        from types import SimpleNamespace

        from sqlalchemy.exc import SQLAlchemyError

        from services.metrics import MetricsCollector
        from tasks.extract import _find_duplicate_for_item

        collector = MetricsCollector()
        monkeypatch.setattr("services.metrics.get_metrics", lambda: collector)
        monkeypatch.setattr(
            "tasks.extract._find_duplicate_article",
            MagicMock(side_effect=SQLAlchemyError("database unavailable")),
        )
        validated = SimpleNamespace(
            url="https://example.com/article",
            title="Dedup metric",
            source_key="src-1",
        )

        result = _find_duplicate_for_item(validated, lambda value: value)

        assert result is None
        assert collector.get_metrics()["counters"][
            "pipeline.dedup_check_failed{source=src-1}"
        ] == 1


def test_extract_content_propagates_soft_time_limit(monkeypatch):
    from billiard.exceptions import SoftTimeLimitExceeded
    from tasks.extract import _extract_content_if_needed

    monkeypatch.setattr(
        "services.content_extractor.extract_article",
        MagicMock(side_effect=SoftTimeLimitExceeded()),
    )

    with pytest.raises(SoftTimeLimitExceeded):
        _extract_content_if_needed("https://example.com/article", "short", 200)
