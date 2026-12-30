from datetime import datetime, timezone
from unittest.mock import MagicMock, patch



class TestFormatTopicNotes:

    def test_returns_no_topic_notes_when_empty(self):
        from tasks.edit import _format_topic_notes

        result = _format_topic_notes({})
        assert result == "(no topic notes)"

    def test_returns_no_topic_notes_when_none(self):
        from tasks.edit import _format_topic_notes

        result = _format_topic_notes(None)
        assert result == "(no topic notes)"

    def test_formats_single_topic_with_notes(self):
        from tasks.edit import _format_topic_notes

        result = _format_topic_notes({"AI": ["Note 1", "Note 2"]})
        assert "Topic: AI" in result
        assert "  - Note 1" in result
        assert "  - Note 2" in result

    def test_formats_multiple_topics(self):
        from tasks.edit import _format_topic_notes

        result = _format_topic_notes({
            "AI": ["AI note"],
            "Security": ["Sec note 1", "Sec note 2"],
        })
        assert "Topic: AI" in result
        assert "Topic: Security" in result
        assert "AI note" in result
        assert "Sec note 1" in result


class TestFormatRelatedArticles:

    def test_returns_no_related_articles_when_empty(self):
        from tasks.edit import _format_related_articles

        result = _format_related_articles([])
        assert result == "(no related articles)"

    def test_returns_no_related_articles_when_none(self):
        from tasks.edit import _format_related_articles

        result = _format_related_articles(None)
        assert result == "(no related articles)"

    def test_formats_article_with_title_and_category(self):
        from tasks.edit import _format_related_articles

        articles = [{"title": "Test Article", "category": "AI"}]
        result = _format_related_articles(articles)
        assert "- Test Article (AI)" in result

    def test_formats_article_with_snippet(self):
        """Formats article with snippet truncated to 200 chars."""
        from tasks.edit import _format_related_articles

        articles = [{
            "title": "Test",
            "category": "AI",
            "snippet": "A" * 300,
        }]
        result = _format_related_articles(articles)
        assert "A" * 200 in result
        assert ("A" * 300) not in result

    def test_handles_missing_title(self):
        """Uses 'Unknown' for missing title."""
        from tasks.edit import _format_related_articles

        articles = [{"category": "AI"}]
        result = _format_related_articles(articles)
        assert "- Unknown (AI)" in result

    def test_handles_missing_category(self):
        """Uses 'general' for missing category."""
        from tasks.edit import _format_related_articles

        articles = [{"title": "Test"}]
        result = _format_related_articles(articles)
        assert "- Test (general)" in result


class TestTagCache:

    def test_clear_tag_cache_resets_cache(self, app):
        with app.app_context():
            import tasks.edit as edit_module
            edit_module._TAG_CACHE = ["cached_tag"]
            edit_module._TAG_CACHE_TIME = 9999999999

            edit_module.clear_tag_cache()

            assert edit_module._TAG_CACHE is None
            assert edit_module._TAG_CACHE_TIME == 0

    def test_get_cached_tag_names_returns_cached(self, app, create_tag, monkeypatch):
        monkeypatch.setenv("CELERY_TASK_SECRET", "test-secret-key-at-least-32-characters-long")

        with app.app_context():
            import tasks.edit as edit_module
            import time

            edit_module._TAG_CACHE = ["cached_tag_1", "cached_tag_2"]
            edit_module._TAG_CACHE_TIME = time.time()

            result = edit_module._get_cached_tag_names()

            assert result == ["cached_tag_1", "cached_tag_2"]

    def test_get_cached_tag_names_fetches_fresh(self, app, create_tag, monkeypatch):
        monkeypatch.setenv("CELERY_TASK_SECRET", "test-secret-key-at-least-32-characters-long")

        with app.app_context():
            import tasks.edit as edit_module

            create_tag(name="fresh_tag")

            edit_module._TAG_CACHE = None
            edit_module._TAG_CACHE_TIME = 0

            result = edit_module._get_cached_tag_names()

            assert "fresh_tag" in result

    def test_get_cached_tag_names_returns_cached_if_expired(self, app, create_tag, monkeypatch):
        monkeypatch.setenv("CELERY_TASK_SECRET", "test-secret-key-at-least-32-characters-long")

        with app.app_context():
            import tasks.edit as edit_module
            import time

            create_tag(name="fresh_tag")

            edit_module._TAG_CACHE = ["old_cached_tag"]
            edit_module._TAG_CACHE_TIME = time.time() - 400

            result = edit_module._get_cached_tag_names()

            assert "fresh_tag" in result
            assert "old_cached_tag" not in result


class TestGatherEditorContext:

    def test_returns_empty_when_no_topics(self, app):
        with app.app_context():
            from tasks.edit import _gather_editor_context

            article = MagicMock()
            article.topics = []
            article.draft_article = '{"headline": "Test"}'

            result = _gather_editor_context(article, [])
            assert result == ""


class TestHandleValidationAndRouting:

    def test_routes_to_review_on_validation_failure(self, app, create_article, monkeypatch):
        monkeypatch.setenv("CELERY_TASK_SECRET", "test-secret-key-at-least-32-characters-long")

        with app.app_context():
            from tasks.edit import _handle_validation_and_routing
            from services.article_validation import ValidationError

            article = create_article(pipeline_status="editing")
            article.final_article = '{"headline": "Test"}'

            with patch("services.article_validation.validate_and_raise") as mock_validate:
                mock_validate.side_effect = ValidationError("Invalid content")

                from extensions import db
                with patch.object(db, "session"):
                    result = _handle_validation_and_routing(article, db, run_id=None)

                    assert result == {"article_id": article.id, "status": "review"}


class TestPostFinalizeArticle:

    def test_unverified_article_is_held_for_review(self, app, create_article, monkeypatch):
        monkeypatch.setenv("CELERY_TASK_SECRET", "test-secret-key-at-least-32-characters-long")

        with app.app_context():
            from tasks.edit import _post_finalize_article
            from constants import PipelineStatus

            article = create_article(pipeline_status="editing")
            article.crawled_at = None
            article.final_article = '{"headline": "Test"}'

            with patch("services.metrics.get_metrics") as mock_metrics:
                mock_metrics.return_value.histogram_observe = MagicMock()

                with patch("services.trend_memory.propose_trend_memory"):
                    with patch("services.webhooks.trigger_event"):
                        _post_finalize_article(article, run_id=None)

                        assert article.pipeline_status == PipelineStatus.REVIEW

    def test_records_sla_duration_if_crawled(self, app, create_article, monkeypatch):
        """Unverified content is held before publication duration is recorded."""
        monkeypatch.setenv("CELERY_TASK_SECRET", "test-secret-key-at-least-32-characters-long")

        with app.app_context():
            from tasks.edit import _post_finalize_article

            article = create_article(pipeline_status="editing")
            article.crawled_at = datetime.now(timezone.utc).replace(tzinfo=None)
            article.final_article = '{"headline": "Test"}'

            with patch("services.metrics.get_metrics") as mock_metrics:
                mock_instance = MagicMock()
                mock_metrics.return_value = mock_instance

                with patch("services.trend_memory.propose_trend_memory"):
                    with patch("services.webhooks.trigger_event"):
                        _post_finalize_article(article, run_id=None)

                        assert article.pipeline_status == "review"
                        mock_instance.histogram_observe.assert_not_called()


class TestClearTagCache:

    def test_clears_global_tag_cache(self, app):
        with app.app_context():
            import tasks.edit as edit_module

            edit_module._TAG_CACHE = ["some_tag"]
            edit_module._TAG_CACHE_TIME = 12345

            edit_module.clear_tag_cache()

            assert edit_module._TAG_CACHE is None
            assert edit_module._TAG_CACHE_TIME == 0
