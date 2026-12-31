"""Tests for services/alerts.py - Alert rule evaluation."""

from contextlib import ExitStack
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, patch


class TestAlertDataclass:
    def test_alert_to_dict(self):
        from services.alerts import Alert
        alert = Alert(
            code="TEST_ALERT",
            severity="warning",
            title="Test Title",
            message="Test message",
            source="test_source",
            metadata={"key": "value"},
        )
        d = alert.to_dict()
        assert d["code"] == "TEST_ALERT"
        assert d["severity"] == "warning"
        assert d["title"] == "Test Title"
        assert d["message"] == "Test message"
        assert d["source"] == "test_source"
        assert d["metadata"] == {"key": "value"}
        assert "created_at" in d


class TestAlertThresholds:
    def test_default_values(self):
        from services.alerts import AlertThresholds
        t = AlertThresholds()
        assert t.pipeline_backlog == 50
        assert t.stuck_article_count == 10
        assert t.source_consecutive_failures == 5
        assert t.crawl_zero_articles_runs == 3
        assert t.crawl_zero_articles_hours == 24.0

    def test_custom_thresholds(self):
        from services.alerts import AlertThresholds
        t = AlertThresholds(pipeline_backlog=100, stuck_article_count=20)
        assert t.pipeline_backlog == 100
        assert t.stuck_article_count == 20


class TestCheckCeleryWorkers:
    def test_no_workers_returns_alert(self, app):
        with app.app_context():
            with patch("celery_app.celery_app.control.inspect") as mock_inspect:
                mock_inspect.return_value.ping.return_value = None
                from services.alerts import _check_celery_workers
                alert = _check_celery_workers()
                assert alert is not None
                assert alert.code == "CELERY_NO_WORKERS"
                assert alert.severity == "critical"
                assert alert.source == "celery"

    def test_workers_ok_returns_none(self, app):
        with app.app_context():
            with patch("celery_app.celery_app.control.inspect") as mock_inspect:
                mock_inspect.return_value.ping.return_value = {"worker1@host": {"ok": True}}
                from services.alerts import _check_celery_workers
                alert = _check_celery_workers()
                assert alert is None


class TestCheckRedis:
    def test_redis_unavailable_returns_alert(self, app):
        with app.app_context():
            with patch("extensions.get_redis") as mock_get_redis:
                mock_redis = MagicMock()
                mock_redis.ping.side_effect = Exception("Connection refused")
                mock_get_redis.return_value = mock_redis
                from services.alerts import _check_redis_available
                alert = _check_redis_available()
                assert alert is not None
                assert alert.code == "REDIS_UNAVAILABLE"
                assert alert.severity == "critical"

    def test_redis_ok_returns_none(self, app):
        with app.app_context():
            with patch("extensions.get_redis") as mock_get_redis:
                mock_redis = MagicMock()
                mock_redis.ping.return_value = True
                mock_get_redis.return_value = mock_redis
                from services.alerts import _check_redis_available
                alert = _check_redis_available()
                assert alert is None


class TestCheckCircuitBreaker:
    def test_circuit_open_returns_alert(self, app):
        with app.app_context():
            from services.alerts import _check_circuit_breaker_open
            from services.circuit_breaker import State
            with patch("services.circuit_breaker.get_breaker") as mock_get_breaker:
                mock_breaker = MagicMock()
                mock_breaker.state = State.OPEN
                mock_get_breaker.return_value = mock_breaker
                alert = _check_circuit_breaker_open()
                assert alert is not None
                assert alert.code == "CIRCUIT_BREAKER_OPEN"
                assert alert.severity == "critical"

    def test_circuit_closed_returns_none(self, app):
        with app.app_context():
            from services.alerts import _check_circuit_breaker_open
            from services.circuit_breaker import State
            with patch("services.circuit_breaker.get_breaker") as mock_get_breaker:
                mock_breaker = MagicMock()
                mock_breaker.state = State.CLOSED
                mock_get_breaker.return_value = mock_breaker
                alert = _check_circuit_breaker_open()
                assert alert is None

    def test_registered_open_llm_breaker_returns_alert(self, app, monkeypatch):
        with app.app_context():
            from services.alerts import _check_circuit_breaker_open

            monkeypatch.setattr(
                "services.circuit_breaker.get_all_breaker_status",
                lambda: [
                    {"name": "llm:openai:gpt-4o:writer", "state": "open"},
                    {"name": "llm:anthropic:claude:writer", "state": "closed"},
                ],
            )

            alert = _check_circuit_breaker_open()

            assert alert is not None
            assert alert.code == "CIRCUIT_BREAKER_OPEN"
            assert alert.metadata == {
                "provider": "llm:openai:gpt-4o:writer",
                "open_breakers": ["llm:openai:gpt-4o:writer"],
            }

    def test_registered_closed_breakers_do_not_create_legacy_breaker(self, app, monkeypatch):
        with app.app_context():
            from services.alerts import _check_circuit_breaker_open

            monkeypatch.setattr(
                "services.circuit_breaker.get_all_breaker_status",
                lambda: [{"name": "llm:openai:gpt-4o:writer", "state": "closed"}],
            )
            calls = []
            monkeypatch.setattr(
                "services.circuit_breaker.get_breaker",
                lambda *args, **kwargs: calls.append(args),
            )

            assert _check_circuit_breaker_open() is None
            assert calls == []


class TestCheckPipelineBacklog:
    def test_backlog_above_threshold_returns_warning(self, app):
        with app.app_context():
            from extensions import db
            from models import Article, Source
            source = Source(source_key="test", name="Test", source_type="rss", url="http://test.com")
            db.session.add(source)
            db.session.commit()
            for _i in range(55):
                article = Article(
                    source_id=source.id,
                    pipeline_status="pending",
                )
                db.session.add(article)
            db.session.commit()
            from services.alerts import _check_pipeline_backlog, AlertThresholds
            thresholds = AlertThresholds(pipeline_backlog=50)
            alert = _check_pipeline_backlog(thresholds)
            assert alert is not None
            assert alert.code == "PIPELINE_BACKLOG"
            assert alert.severity == "warning"

    def test_backlog_below_threshold_returns_none(self, app):
        with app.app_context():
            from extensions import db
            from models import Article, Source
            source = Source(source_key="test2", name="Test2", source_type="rss", url="http://test2.com")
            db.session.add(source)
            db.session.commit()
            for _i in range(5):
                article = Article(
                    source_id=source.id,
                    pipeline_status="pending",
                )
                db.session.add(article)
            db.session.commit()
            from services.alerts import _check_pipeline_backlog, AlertThresholds
            thresholds = AlertThresholds(pipeline_backlog=50)
            alert = _check_pipeline_backlog(thresholds)
            assert alert is None


class TestCheckStuckArticles:
    def test_stuck_articles_above_threshold_returns_warning(self, app):
        with app.app_context():
            from extensions import db
            from models import Article, Source
            source = Source(source_key="test3", name="Test3", source_type="rss", url="http://test3.com")
            db.session.add(source)
            db.session.commit()
            for _i in range(15):
                article = Article(
                    source_id=source.id,
                    pipeline_status="pending",
                    retry_count=5,
                )
                db.session.add(article)
            db.session.commit()
            from services.alerts import _check_stuck_articles, AlertThresholds
            thresholds = AlertThresholds(stuck_article_count=10)
            alert = _check_stuck_articles(thresholds)
            assert alert is not None
            assert alert.code == "STUCK_ARTICLES"
            assert alert.severity == "warning"

    def test_stuck_articles_below_threshold_returns_none(self, app):
        with app.app_context():
            from services.alerts import _check_stuck_articles, AlertThresholds
            thresholds = AlertThresholds(stuck_article_count=10)
            alert = _check_stuck_articles(thresholds)
            assert alert is None


class TestCheckSourceFailures:
    def test_sources_with_consecutive_failures_returns_warning(self, app):
        with app.app_context():
            from extensions import db
            from models import Source
            for i in range(6):
                source = Source(
                    source_key=f"fail{i}",
                    name=f"Fail{i}",
                    source_type="rss",
                    url=f"http://fail{i}.com",
                    consecutive_failures=5,
                    active=True,
                )
                db.session.add(source)
            db.session.commit()
            from services.alerts import _check_source_failures, AlertThresholds
            thresholds = AlertThresholds(source_consecutive_failures=5)
            alert = _check_source_failures(thresholds)
            assert alert is not None
            assert alert.code == "SOURCE_CONSECUTIVE_FAILURES"
            assert alert.severity == "warning"

    def test_sources_below_threshold_returns_none(self, app):
        with app.app_context():
            from services.alerts import _check_source_failures, AlertThresholds
            thresholds = AlertThresholds(source_consecutive_failures=5)
            alert = _check_source_failures(thresholds)
            assert alert is None


class TestCheckCrawlZeroArticles:
    def test_all_runs_zero_articles_returns_warning(self, app):
        with app.app_context():
            from extensions import db
            from models import PipelineRun
            now = datetime.now(timezone.utc)
            for i in range(3):
                run = PipelineRun(
                    run_type="crawl",
                    status="completed",
                    articles_fetched=0,
                    started_at=now - timedelta(minutes=i * 10),
                )
                db.session.add(run)
            db.session.commit()
            from services.alerts import _check_crawl_zero_articles, AlertThresholds
            thresholds = AlertThresholds(crawl_zero_articles_runs=3, crawl_zero_articles_hours=24)
            alert = _check_crawl_zero_articles(thresholds=thresholds)
            assert alert is not None
            assert alert.code == "CRAWL_ZERO_ARTICLES"
            assert alert.severity == "warning"

    def test_some_runs_with_articles_returns_none(self, app):
        with app.app_context():
            from extensions import db
            from models import PipelineRun
            now = datetime.now(timezone.utc)
            for i in range(3):
                run = PipelineRun(
                    run_type="crawl",
                    status="completed",
                    articles_fetched=5 if i == 0 else 0,
                    started_at=now - timedelta(minutes=i * 10),
                )
                db.session.add(run)
            db.session.commit()
            from services.alerts import _check_crawl_zero_articles, AlertThresholds
            thresholds = AlertThresholds(crawl_zero_articles_runs=3, crawl_zero_articles_hours=24)
            alert = _check_crawl_zero_articles(thresholds=thresholds)
            assert alert is None


class TestCheckQualityGateFailures:
    def test_failure_rate_above_threshold_returns_warning(self, app):
        with app.app_context():
            from extensions import db
            from models import QualityReport, Article, Source
            source = Source(source_key="qgtest", name="QGTest", source_type="rss", url="http://qgtest.com")
            db.session.add(source)
            db.session.commit()
            for _i in range(6):
                article = Article(source_id=source.id, pipeline_status="published")
                db.session.add(article)
            db.session.commit()
            articles = Article.query.all()
            for article in articles[:4]:
                report = QualityReport(
                    article_id=article.id,
                    stage="edit",
                    overall_score=0.3,
                    passed=False,
                    needs_review=True,
                    findings=[],
                    meta={},
                )
                db.session.add(report)
            for article in articles[4:]:
                report = QualityReport(
                    article_id=article.id,
                    stage="edit",
                    overall_score=0.9,
                    passed=True,
                    needs_review=False,
                    findings=[],
                    meta={},
                )
                db.session.add(report)
            db.session.commit()
            from services.alerts import _check_quality_gate_failures
            alert = _check_quality_gate_failures(window_hours=24, threshold=0.5)
            assert alert is not None
            assert alert.code == "QUALITY_GATE_FAILURE_RATE"
            assert alert.severity == "warning"

    def test_failure_rate_below_threshold_returns_none(self, app):
        with app.app_context():
            from services.alerts import _check_quality_gate_failures
            alert = _check_quality_gate_failures(window_hours=24, threshold=0.5)
            assert alert is None


class TestCheckNewsletterDeliveryFailures:
    def test_delivery_failure_rate_above_threshold_returns_warning(self, app):
        with app.app_context():
            from extensions import db
            from models import Newsletter
            now = datetime.now(timezone.utc)
            for i in range(4):
                newsletter = Newsletter(
                    newsletter_type="daily",
                    generated_at=now - timedelta(hours=i),
                    error_message=None if i % 2 == 0 else "SMTP timeout",
                )
                db.session.add(newsletter)
            db.session.commit()
            from services.alerts import _check_newsletter_delivery_failures
            alert = _check_newsletter_delivery_failures(window_hours=24, threshold=0.25)
            assert alert is not None
            assert alert.code == "NEWSLETTER_DELIVERY_FAILURES"
            assert alert.severity == "warning"

    def test_delivery_failure_rate_below_threshold_returns_none(self, app):
        with app.app_context():
            from services.alerts import _check_newsletter_delivery_failures
            alert = _check_newsletter_delivery_failures(window_hours=24, threshold=0.5)
            assert alert is None


class TestCheckEstimatedCost:
    def test_cost_above_threshold_returns_info_alert(self, app):
        with app.app_context():
            from services.alerts import _check_estimated_cost
            from services.metrics import get_metrics

            labels = {"provider": "openai", "model": "gpt-4o", "stage": "writer", "status": "success"}
            get_metrics().counter_inc("llm.input_tokens", value=2_000_000, labels=labels)
            get_metrics().counter_inc("llm.output_tokens", value=1_000_000, labels=labels)
            get_metrics().counter_inc("llm.calls", labels=labels)

            alert = _check_estimated_cost(window_hours=1, threshold=10.0)
            assert alert is not None
            assert alert.code == "ESTIMATED_COST_ABOVE_THRESHOLD"
            assert alert.severity == "info"
            assert alert.metadata["cost"] == 15.0

    def test_cost_below_threshold_returns_none(self, app):
        with app.app_context():
            from services.alerts import _check_estimated_cost
            from services.metrics import get_metrics

            labels = {"provider": "openai", "model": "gpt-4o", "stage": "writer", "status": "success"}
            get_metrics().counter_inc("llm.input_tokens", value=100_000, labels=labels)
            get_metrics().counter_inc("llm.calls", labels=labels)

            alert = _check_estimated_cost(window_hours=1, threshold=100.0)
            assert alert is None


class TestGetActiveAlerts:
    def test_returns_all_alerts(self, app):
        with app.app_context():
            from services.alerts import get_active_alerts
            with patch("services.alerts._check_celery_workers", return_value=None):
                with patch("services.alerts._check_redis_available", return_value=None):
                    with patch("services.alerts._check_circuit_breaker_open", return_value=None):
                        with patch("services.alerts._check_pipeline_backlog", return_value=None):
                            with patch("services.alerts._check_stuck_articles", return_value=None):
                                with patch("services.alerts._check_source_failures", return_value=None):
                                    with patch("services.alerts._check_crawl_zero_articles", return_value=None):
                                        with patch("services.alerts._check_quality_gate_failures", return_value=None):
                                            with patch("services.alerts._check_newsletter_delivery_failures", return_value=None):
                                                with patch("services.alerts._check_estimated_cost", return_value=None):
                                                    alerts = get_active_alerts()
            assert alerts == []

    def test_dispatches_thresholds_with_matching_check_signatures(self, app):
        with app.app_context():
            from services.alerts import AlertThresholds, get_active_alerts

            thresholds = AlertThresholds(
                crawl_zero_articles_runs=7,
                crawl_zero_articles_hours=12.0,
                quality_gate_failure_rate=0.2,
                newsletter_delivery_failure_rate=0.3,
                estimated_cost_window_hours=2.0,
                estimated_cost_threshold=55.0,
            )
            check_names = [
                "_check_celery_workers",
                "_check_redis_available",
                "_check_circuit_breaker_open",
                "_check_pipeline_backlog",
                "_check_stuck_articles",
                "_check_source_failures",
                "_check_crawl_zero_articles",
                "_check_quality_gate_failures",
                "_check_newsletter_delivery_failures",
                "_check_estimated_cost",
            ]
            with ExitStack() as stack:
                mocks = {
                    name: stack.enter_context(patch(f"services.alerts.{name}", return_value=None))
                    for name in check_names
                }
                assert get_active_alerts(thresholds=thresholds) == []

            mocks["_check_celery_workers"].assert_called_once_with()
            mocks["_check_redis_available"].assert_called_once_with()
            mocks["_check_circuit_breaker_open"].assert_called_once_with()
            mocks["_check_pipeline_backlog"].assert_called_once_with(thresholds)
            mocks["_check_stuck_articles"].assert_called_once_with(thresholds)
            mocks["_check_source_failures"].assert_called_once_with(thresholds)
            mocks["_check_crawl_zero_articles"].assert_called_once_with(
                runs=7, hours=12.0, thresholds=thresholds,
            )
            mocks["_check_quality_gate_failures"].assert_called_once_with(threshold=0.2)
            mocks["_check_newsletter_delivery_failures"].assert_called_once_with(threshold=0.3)
            mocks["_check_estimated_cost"].assert_called_once_with(
                window_hours=2.0, threshold=55.0,
            )


class TestDispatchAlerts:
    def test_no_alerts_does_not_dispatch(self, app):
        with app.app_context():
            from services.alerts import dispatch_alerts
            with patch("services.webhooks.trigger_event") as mock_trigger:
                dispatch_alerts([])
                mock_trigger.assert_not_called()

    def test_non_critical_alerts_do_not_dispatch(self, app):
        with app.app_context():
            from services.alerts import dispatch_alerts, Alert
            alerts = [
                Alert(code="WARN", severity="warning", title="Warn", message="Warn", source="test"),
            ]
            with patch("services.webhooks.trigger_event") as mock_trigger:
                dispatch_alerts(alerts)
                mock_trigger.assert_not_called()

    def test_critical_alerts_dispatch(self, app):
        with app.app_context():
            from services.alerts import dispatch_alerts, Alert
            alerts = [
                Alert(code="CRIT", severity="critical", title="Crit", message="Crit", source="test"),
            ]
            with patch("services.webhooks.trigger_event") as mock_trigger:
                dispatch_alerts(alerts)
                mock_trigger.assert_called_once()
                call_args = mock_trigger.call_args
                assert call_args[0][0] == "alert.critical"
                assert call_args[0][1]["critical_count"] == 1
