"""Regression tests for cycle 9 route, cache, and session-binding fixes."""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch


def test_article_ids_rejects_malformed_numeric_filter(auth_client):
    assert auth_client.get("/api/v1/articles/ids?source_id=abc").status_code == 400
    assert auth_client.get("/api/v1/articles/ids?impact_min=abc").status_code == 400
    assert auth_client.get("/api/v1/articles/ids?impact_max=101").status_code == 400


def test_bulk_set_status_accepts_same_status(auth_client, create_article, app):
    from extensions import db

    with app.app_context():
        article_id = create_article(pipeline_status="pending").id
        db.session.commit()

    response = auth_client.post(
        "/api/v1/articles/bulk",
        json={"article_ids": [article_id], "action": "set_status", "status": "pending"},
    )
    assert response.status_code == 200


def test_quality_recent_filters_needs_review_false(auth_client, create_article, app):
    from extensions import db
    from models import QualityReport

    with app.app_context():
        article = create_article()
        db.session.add_all([
            QualityReport(
                article_id=article.id,
                stage="edit",
                overall_score=0.4,
                passed=False,
                needs_review=True,
                findings=[],
                meta={},
            ),
            QualityReport(
                article_id=article.id,
                stage="edit",
                overall_score=0.9,
                passed=True,
                needs_review=False,
                findings=[],
                meta={},
            ),
        ])
        db.session.commit()

    response = auth_client.get("/api/v1/quality/recent?needs_review=false")
    assert response.status_code == 200
    reports = response.get_json()["data"]["reports"]
    assert len(reports) == 1
    assert reports[0]["needs_review"] is False


def test_pipeline_backlog_reports_total_beyond_first_page(auth_client, app, create_source):
    from extensions import db
    from models import Article

    with app.app_context():
        source = create_source()
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        db.session.add_all([
            Article(
                source_id=source.id,
                original_title=f"Backlog item {index}",
                pipeline_status="pending",
                updated_at=now,
            )
            for index in range(105)
        ])
        db.session.commit()

    response = auth_client.get("/api/v1/pipeline/backlog")
    assert response.status_code == 200
    payload = response.get_json()["data"]
    assert payload["backlog_count"] == 105
    assert len(payload["articles"]) == 100


def test_dashboard_counts_running_runs_outside_recent_window(auth_client, app):
    from extensions import db
    from models import PipelineRun
    from routes.admin.dashboard import _compute_dashboard_stats

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with app.app_context():
        db.session.add_all([
            PipelineRun(
                task_id="old-running",
                run_type="crawl",
                status="running",
                started_at=now - timedelta(hours=1),
            ),
            PipelineRun(
                task_id="recent-running",
                run_type="crawl",
                status="running",
                started_at=now - timedelta(minutes=1),
            ),
            *[
                PipelineRun(
                    task_id=f"recent-done-{index}",
                    run_type="crawl",
                    status="completed",
                    started_at=now - timedelta(minutes=index + 2),
                    finished_at=now - timedelta(minutes=index + 2),
                )
                for index in range(4)
            ],
        ])
        db.session.commit()

        stats = _compute_dashboard_stats()

    assert stats["running_count"] == 2


def test_verify_does_not_confirm_inactive_subscriber(client, app, create_subscriber):
    from extensions import db
    from models import Subscriber

    token = secrets.token_urlsafe(32)
    with app.app_context():
        subscriber = create_subscriber(
            email="inactive-verify@example.com",
            active=False,
            confirmed_at=None,
            verification_token=token,
        )
        db.session.commit()
        subscriber_id = subscriber.id

    with patch("services.email.send_welcome_email") as send_welcome:
        response = client.get(f"/verify/{token}")

    assert response.status_code == 200
    with app.app_context():
        refreshed = db.session.get(Subscriber, subscriber_id)
        assert refreshed.confirmed_at is None
        assert refreshed.verification_token == token
    send_welcome.assert_not_called()


def test_api_session_binding_mismatch_returns_json_401(auth_client):
    with auth_client.session_transaction() as sess:
        sess["admin"] = True
        sess["ip"] = "203.0.113.9"

    response = auth_client.get(
        "/api/v1/webhooks",
        environ_base={"REMOTE_ADDR": "198.51.100.7"},
    )
    assert response.status_code == 401
    assert response.is_json


def test_admin_page_binding_mismatch_still_redirects(auth_client):
    with auth_client.session_transaction() as sess:
        sess["admin"] = True
        sess["user_agent"] = "OriginalBrowser/1.0"

    response = auth_client.get(
        "/admin/",
        headers={"User-Agent": "DifferentBrowser/2.0"},
    )
    assert response.status_code == 302
    assert "/admin/login" in response.headers["Location"]


def test_setup_2fa_enforces_session_binding(client, app):
    from extensions import db
    from models import AdminUser

    with app.app_context():
        db.session.add(AdminUser(username="admin", password_hash="x"))
        db.session.commit()
    with client.session_transaction() as sess:
        sess["admin"] = True
        sess["ip"] = "203.0.113.9"

    response = client.get(
        "/admin/setup-2fa",
        environ_base={"REMOTE_ADDR": "198.51.100.7"},
    )
    assert response.status_code == 302
    assert "/admin/login" in response.headers["Location"]
    with client.session_transaction() as sess:
        assert "admin" not in sess


def test_sitemap_cache_key_includes_site_url(app, monkeypatch):
    keys: list[tuple[str, str]] = []

    class _FakeCache:
        def get(self, key):
            keys.append(("get", key))
            return None

        def set(self, key, value, ttl=300):
            keys.append(("set", key))

    monkeypatch.setattr("services.cache.get_response_cache", lambda: _FakeCache())
    monkeypatch.setattr(
        "services.rss.generate_sitemap",
        lambda articles, site_url: f"<urlset>{site_url}</urlset>",
    )
    client = app.test_client()
    app.config["SITE_URL"] = "https://alpha.example"
    first = client.get("/sitemap.xml")
    app.config["SITE_URL"] = "https://beta.example"
    second = client.get("/sitemap.xml")

    assert b"https://alpha.example" in first.data
    assert b"https://beta.example" in second.data
    set_keys = [key for kind, key in keys if kind == "set"]
    assert len(set_keys) == 2
    assert set_keys[0] != set_keys[1]
    assert "https://alpha.example" in set_keys[0]


def test_public_cache_keys_are_scoped(app, monkeypatch):
    from routes import public

    cache = MagicMock()
    cache.get.return_value = []
    monkeypatch.setattr(public, "get_config_cache", lambda: cache)

    public._get_categories()
    categories_key = cache.get.call_args.args[0]
    assert categories_key.startswith("categories:")
    assert categories_key != "categories"

    public._get_topic_icons()
    topic_icons_key = cache.get.call_args.args[0]
    assert topic_icons_key.startswith("topic_icons:")
    assert topic_icons_key != "topic_icons"

    monkeypatch.setattr("services.cache.current_cache_scope", lambda: "dbscope")
    public._get_tag_cloud()
    assert cache.get.call_args.args[0] == "tag_cloud:dbscope"

    public._get_share_configs()
    assert cache.get.call_args.args[0] == "share_configs:dbscope"


def test_trend_patterns_cache_key_is_path_scoped(app, monkeypatch):
    from services import trend_detector

    cache = MagicMock()
    cache.get.return_value = {}
    monkeypatch.setattr("services.config_cache.get_config_cache", lambda: cache)

    trend_detector._load_patterns()

    key = cache.get.call_args.kwargs["key"]
    assert key.startswith("trend_patterns:")
    assert key != "trend_patterns"


def test_redis_password_helper_preserves_username_and_escapes_password():
    from services.config_cache import _with_redis_password

    assert _with_redis_password(
        "redis://alice:old@localhost:6379/1", "p@ss:w/rd",
    ) == "redis://alice:p%40ss%3Aw%2Frd@localhost:6379/1"
    assert _with_redis_password(
        "redis://[::1]:6380/2", "secret",
    ) == "redis://:secret@[::1]:6380/2"


def test_get_config_cache_applies_escaped_credentials(monkeypatch):
    import redis

    from services import config_cache as cc

    monkeypatch.setattr(cc, "_cache_instance", None)
    monkeypatch.setenv("CONFIG_CACHE_REDIS_URL", "redis://alice:old@redis.example:6380/3")
    monkeypatch.setenv("REDIS_PASSWORD", "p@ss:w/rd")
    captured = {}

    def fake_from_url(cls, url, **kwargs):
        captured["url"] = url
        return MagicMock()

    monkeypatch.setattr(redis.ConnectionPool, "from_url", classmethod(fake_from_url))
    try:
        cc.get_config_cache()
    finally:
        monkeypatch.setattr(cc, "_cache_instance", None)

    assert captured["url"] == "redis://alice:p%40ss%3Aw%2Frd@redis.example:6380/3"
