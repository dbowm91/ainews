"""Tests for tasks/crawl.py Celery tasks."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def _pipeline_run_not_cancelled(monkeypatch):
    """Keep crawl behavior tests focused on source locking and crawling."""
    monkeypatch.setattr("services.pipeline_cancellation.is_pipeline_run_cancelled", lambda _run_id: False)


def _make_task_self(task_id="task-123"):
    task = MagicMock()
    task.request.id = task_id
    task.retry = MagicMock(side_effect=Exception("retry called"))
    return task


def _call_crawl(cfg, run_id=1):
    from tasks.crawl import crawl_source

    return crawl_source.__wrapped__(cfg, run_id)


@pytest.mark.timeout(30)
class TestCrawlSource:
    @patch("extensions.get_redis")
    def test_skipped_when_locked(self, mock_get_redis, app):
        mock_redis = MagicMock()
        mock_script = MagicMock(return_value=0)
        mock_redis.register_script.return_value = mock_script
        mock_get_redis.return_value = mock_redis

        cfg = {
            "id": "src1",
            "name": "Source 1",
            "type": "rss",
            "config": {"feed_url": "https://example.com/feed"},
            "schedule_minutes": 5,
        }
        with app.app_context():
            result = _call_crawl(cfg)
        assert result["skipped"] is True
        assert result["reason"] == "locked"

    @patch("extensions.get_redis")
    def test_skipped_by_schedule(self, mock_get_redis, app, create_source):
        mock_redis = MagicMock()
        mock_redis.set.return_value = True
        mock_get_redis.return_value = mock_redis

        from datetime import datetime, timedelta, timezone

        with app.app_context():
            source = create_source(source_key="src_skip")
            source.last_crawled = datetime.now(timezone.utc) - timedelta(minutes=1)
            cfg = {
                "id": "src_skip",
                "name": "Skip Source",
                "type": "rss",
                "config": {"feed_url": "https://example.com/feed"},
                "schedule_minutes": 30,
            }
            result = _call_crawl(cfg)
        assert result["skipped"] is True

    @patch("tasks.extract.process_item")
    @patch("extensions.get_redis")
    def test_happy_path(self, mock_get_redis, mock_process_item, app, create_source):
        mock_redis = MagicMock()
        mock_redis.set.return_value = True
        mock_get_redis.return_value = mock_redis

        with app.app_context():
            from extensions import db

            source = create_source(source_key="src_happy")
            source.consecutive_failures = 2
            source.last_error = "prior failure"
            db.session.commit()
            cfg = {
                "id": "src_happy",
                "name": "Happy Source",
                "type": "rss",
                "config": {"feed_url": "https://example.com/feed"},
                "schedule_minutes": 5,
            }

            adapter_instance = MagicMock()
            item = SimpleNamespace(
                external_id="ext-1",
                title="Test",
                url="https://example.com",
                author="Author",
                published_at=None,
                text_content="text",
                raw_score=0,
                raw_metadata={},
                topics=["ai"],
            )
            adapter_instance.fetch_and_parse.return_value = [item]
            adapter_instance.match_topics = MagicMock()
            adapter_instance.adapter_config = None

            with patch(
                "adapters.base.get_adapter_class",
                return_value=lambda c: adapter_instance,
            ):
                result = _call_crawl(cfg)

            db.session.refresh(source)
            assert source.consecutive_successes == 1
            assert source.consecutive_failures == 0
            assert source.last_error is None
            assert source.last_success_at is not None

        assert result["source_id"] == "src_happy"
        assert result["fetched"] == 1
        assert result["new"] == 1
        mock_process_item.s.return_value.apply_async.assert_called_once()

    @patch("extensions.get_redis")
    def test_exception_handling(self, mock_get_redis, app):
        mock_redis = MagicMock()
        mock_redis.set.return_value = True
        mock_get_redis.return_value = mock_redis

        with app.app_context():
            from datetime import datetime, timezone

            from extensions import db
            from models import PipelineRun

            pr = PipelineRun(
                id=1,
                run_type="crawl",
                status="running",
                triggered_by="test",
                started_at=datetime.now(timezone.utc),
            )
            db.session.add(pr)
            db.session.commit()

            cfg = {
                "id": "src_err",
                "name": "Error Source",
                "type": "rss",
                "config": {"feed_url": "https://example.com/feed"},
                "schedule_minutes": 5,
            }
            with patch(
                "adapters.base.get_adapter_class",
                side_effect=RuntimeError("adapter init failed"),
            ):
                result = _call_crawl(cfg)

        assert result == {"source_id": "src_err", "error": "adapter init failed"}

    @patch("extensions.get_redis")
    def test_lock_held_by_different_task_skips(
        self, mock_get_redis, app, create_source
    ):
        mock_redis = MagicMock()
        mock_script = MagicMock(return_value=0)
        mock_redis.register_script.return_value = mock_script
        mock_get_redis.return_value = mock_redis

        with app.app_context():
            create_source(source_key="src_reacquire")
            cfg = {
                "id": "src_reacquire",
                "name": "Reacquire Source",
                "type": "rss",
                "config": {"feed_url": "https://example.com/feed"},
                "schedule_minutes": 5,
            }

            adapter_instance = MagicMock()
            adapter_instance.fetch_and_parse.return_value = []
            adapter_instance.adapter_config = None

            with patch(
                "adapters.base.get_adapter_class",
                return_value=lambda c: adapter_instance,
            ):
                result = _call_crawl(cfg)
        assert result["skipped"] is True
        assert result["reason"] == "locked"

    @patch("extensions.get_redis")
    def test_crawl_lock_ttl_outlives_task_time_limit(
        self, mock_get_redis, app, create_source
    ):
        captured = {}
        mock_redis = MagicMock()

        def register_script(_script):
            def script(keys, args):
                if len(args) == 2:
                    captured["keys"] = keys
                    captured["args"] = args
                return 2

            return script

        mock_redis.register_script.side_effect = register_script
        mock_get_redis.return_value = mock_redis

        with app.app_context():
            create_source(source_key="src_ttl")
            cfg = {
                "id": "src_ttl",
                "name": "TTL Source",
                "type": "rss",
                "config": {"feed_url": "https://example.com/feed"},
                "schedule_minutes": 5,
            }
            adapter_instance = MagicMock()
            adapter_instance.adapter_config = None
            with patch(
                "adapters.base.get_adapter_class",
                return_value=lambda c: adapter_instance,
            ), patch("services.crawling.should_skip_source", return_value=True):
                result = _call_crawl(cfg)

        assert result["skipped"] is True
        assert captured["keys"] == ["ainews:crawl_lock:src_ttl"]
        assert captured["args"][1] >= 360


class TestRunAllSources:
    @patch.dict("os.environ", {"CELERY_TASK_SECRET": "test-secret-key-at-least-32-chars-long"})
    @patch("services.crawling.create_pipeline_run")
    @patch("schemas.source.load_sources")
    def test_no_sources_configured(self, mock_load, mock_create_run, app):
        mock_run = MagicMock()
        mock_run.id = 1
        mock_create_run.return_value = mock_run
        mock_load.return_value = []

        from tasks.crawl import run_all_sources

        with app.app_context():
            result = run_all_sources.__wrapped__()
        assert result == []

    @patch("services.crawling.create_pipeline_run")
    @patch("schemas.source.load_sources")
    def test_load_sources_failure_retries(self, mock_load, mock_create_run, app):
        mock_run = MagicMock()
        mock_run.id = 1
        mock_create_run.return_value = mock_run
        mock_load.side_effect = Exception("yaml parse error")

        from tasks.crawl import run_all_sources

        with app.app_context():
            with pytest.raises(Exception):
                run_all_sources.__wrapped__()

    @patch("tasks.crawl.chord")
    @patch("services.crawling.create_pipeline_run")
    @patch("schemas.source.load_sources")
    def test_dispatches_sources(self, mock_load, mock_create_run, mock_chord, app):
        mock_run = MagicMock()
        mock_run.id = 1
        mock_create_run.return_value = mock_run

        source_cfg = MagicMock()
        source_cfg.model_dump.return_value = {"id": "s1", "name": "S1"}
        mock_load.return_value = [source_cfg]

        from tasks.crawl import run_all_sources

        with app.app_context():
            result = run_all_sources.__wrapped__()
        assert result["message"] == "Dispatched 1 sources for crawling"
        mock_chord.assert_called_once()

    @patch("tasks.crawl.chord")
    @patch("services.crawling.create_pipeline_run")
    @patch("schemas.source.load_sources")
    def test_timeout_error_handling(self, mock_load, mock_create_run, mock_chord, app):
        """With chord-based dispatch, run_all_sources returns immediately."""
        mock_run = MagicMock()
        mock_run.id = 1
        mock_run.status = "running"
        mock_create_run.return_value = mock_run

        source_cfg = MagicMock()
        source_cfg.model_dump.return_value = {"id": "s1", "name": "S1"}
        mock_load.return_value = [source_cfg]

        from extensions import db
        from models import PipelineRun
        from tasks.crawl import run_all_sources

        with app.app_context():
            from datetime import datetime, timezone

            pr = PipelineRun(
                id=1,
                run_type="crawl",
                status="running",
                triggered_by="scheduled",
                started_at=datetime.now(timezone.utc),
            )
            db.session.add(pr)
            db.session.commit()
            result = run_all_sources.__wrapped__()
        assert result["message"] == "Dispatched 1 sources for crawling"
        mock_chord.assert_called_once()

    def test_aggregate_marks_parent_run_failed_for_source_error(self, app):
        from datetime import datetime, timezone

        from extensions import db
        from models import PipelineRun
        from tasks.crawl import aggregate_crawl_results

        with app.app_context():
            run = PipelineRun(
                run_type="crawl",
                status="running",
                triggered_by="scheduled",
                started_at=datetime.now(timezone.utc),
            )
            db.session.add(run)
            db.session.commit()

            result = aggregate_crawl_results.__wrapped__(
                [{"source_id": "broken-source", "error": "fetch failed"}],
                run.id,
            )
            db.session.refresh(run)

            assert result["errors"] == 1
            assert run.status == "failed"
            assert run.finished_at is not None
