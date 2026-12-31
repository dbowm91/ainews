"""Regression tests for the admin pipeline API endpoints."""

from datetime import datetime, timedelta, timezone

from extensions import db
from models import Article


def test_backlog_serializes_real_articles_with_stuck_flag(auth_client, app, create_source):
    with app.app_context():
        source = create_source()
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        old = Article(
            source_id=source.id,
            original_title="Old backlog item",
            pipeline_status="researching",
            updated_at=now - timedelta(hours=3),
        )
        fresh = Article(
            source_id=source.id,
            original_title="Fresh backlog item",
            pipeline_status="writing",
            updated_at=now,
        )
        db.session.add_all([old, fresh])
        db.session.commit()
        old_id, fresh_id = old.id, fresh.id

    response = auth_client.get("/api/v1/pipeline/backlog")
    assert response.status_code == 200
    payload = response.get_json()["data"]
    assert payload["backlog_count"] == 2
    rows = {row["id"]: row for row in payload["articles"]}
    assert rows[old_id]["pipeline_status"] == "researching"
    assert rows[old_id]["is_stuck"] is True
    assert rows[fresh_id]["pipeline_status"] == "writing"
    assert rows[fresh_id]["is_stuck"] is False


def test_pipeline_sla_p95_selects_highest_of_two_samples(auth_client, app, create_source):
    with app.app_context():
        source = create_source()
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        slow = Article(
            source_id=source.id,
            original_title="Slow article",
            pipeline_status="done",
            crawled_at=now - timedelta(hours=4),
            selected_at=now - timedelta(hours=3),
            published_at=now - timedelta(hours=2),
        )
        fast = Article(
            source_id=source.id,
            original_title="Fast article",
            pipeline_status="done",
            crawled_at=now - timedelta(hours=2),
            selected_at=now - timedelta(hours=1),
            published_at=now - timedelta(minutes=30),
        )
        db.session.add_all([slow, fast])
        db.session.commit()

    response = auth_client.get("/api/v1/pipeline/sla?days=7")
    assert response.status_code == 200
    sla = response.get_json()["data"]["sla"]
    assert sla["crawl_to_publish_p95"] == 7200.0


def test_pipeline_stats_sums_labeled_degradation_counters(auth_client, app):
    from unittest.mock import patch

    from services.metrics import get_metrics

    with app.app_context():
        get_metrics().counter_inc(
            "pipeline.degradation",
            labels={"stage": "edit", "reason": "edit_stage_failed"},
        )
        get_metrics().counter_inc(
            "pipeline.degradation",
            labels={"stage": "write", "reason": "minimal draft"},
            value=2,
        )

    stats = {"stages": {"edit": {"success": 4, "failure": 0}}}
    with patch("services.pipeline_monitor.get_all_stages_stats", return_value=stats):
        response = auth_client.get("/api/v1/pipeline/stats")

    assert response.status_code == 200
    degradation = response.get_json()["data"]["degradation"]
    assert degradation["total_degradations"] == 3
    assert degradation["rate_percent"] == 75.0


def test_pipeline_stats_uses_flat_monitor_stage_shape(auth_client, app):
    from unittest.mock import patch

    from services.metrics import get_metrics

    with app.app_context():
        get_metrics().counter_inc(
            "pipeline.degradation",
            labels={"stage": "edit", "reason": "edit_stage_failed"},
        )
        get_metrics().counter_inc(
            "pipeline.degradation",
            labels={"stage": "write", "reason": "minimal draft"},
            value=2,
        )

    stats = {
        "crawl": {"success_count": 0, "failure_count": 0, "success_rate": None, "window_minutes": 15},
        "edit": {"success_count": 4, "failure_count": 0, "success_rate": 100.0, "window_minutes": 15},
    }
    with patch("services.pipeline_monitor.get_all_stages_stats", return_value=stats):
        response = auth_client.get("/api/v1/pipeline/stats")

    assert response.status_code == 200
    degradation = response.get_json()["data"]["degradation"]
    assert degradation["total_degradations"] == 3
    assert degradation["rate_percent"] == 75.0


def test_pipeline_sla_returns_e2e_duration_histogram(auth_client, app):
    from services.metrics import get_metrics

    with app.app_context():
        get_metrics().histogram_observe("pipeline.e2e_duration_seconds", 120.0)

    response = auth_client.get("/api/v1/pipeline/sla?days=7")
    assert response.status_code == 200
    histogram = response.get_json()["data"]["histogram"]
    assert histogram.get("count") == 1
