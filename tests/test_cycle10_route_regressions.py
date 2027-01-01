"""Regression tests for cycle 10 route and web defects."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "templates"
FORM_RE = re.compile(r"<form\b[^>]*\bhx-post\b[^>]*>", re.S)
HIDDEN_CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def _hidden_csrf_token(html: bytes | str) -> str:
    text = html.decode() if isinstance(html, bytes) else html
    match = HIDDEN_CSRF_RE.search(text)
    assert match, "no hidden csrf_token input in response"
    return match.group(1)


def _reset_csrf_g() -> None:
    """Drop the per-request CSRF cache because tests reuse one app context."""
    from flask import g

    g.pop("csrf_token", None)


def _enable_newsletter(app) -> None:
    from extensions import db
    from models import NewsletterDeliveryConfig, NewsletterProfile

    with app.app_context():
        db.session.add_all([
            NewsletterProfile(
                key="main", scope="unified", title="AInews", enabled=True, email_enabled=True
            ),
            NewsletterDeliveryConfig(id=1, email_enabled=True),
        ])
        db.session.commit()


class TestCachedPublicCsrf:
    def test_cached_index_rebinds_csrf_token_per_session(self, app, monkeypatch):
        from services.cache import reset_response_cache

        _enable_newsletter(app)
        app.config["RESPONSE_CACHE_ENABLED"] = True
        app.config["WTF_CSRF_ENABLED"] = True
        reset_response_cache()
        from services.cache import get_response_cache

        get_response_cache().invalidate_prefix("pub:index")
        monkeypatch.setattr("services.email.send_verification_email", lambda *a, **k: None)
        try:
            client_a = app.test_client()
            client_b = app.test_client()

            first = client_a.get("/")
            assert first.status_code == 200
            token_a = _hidden_csrf_token(first.data)
            assert "__AINEWS_CSRF_TOKEN__" not in first.get_data(as_text=True)

            _reset_csrf_g()
            cached = client_b.get("/")
            assert cached.status_code == 200
            body = cached.get_data(as_text=True)
            assert "__AINEWS_CSRF_TOKEN__" not in body
            token_b = _hidden_csrf_token(cached.data)
            assert token_b != token_a

            submitted = client_b.post(
                "/subscribe",
                data={
                    "email": "cache-visitor@example.com",
                    "newsletter_type": "main",
                    "csrf_token": token_b,
                },
            )
            assert submitted.status_code == 302
        finally:
            reset_response_cache()

    def test_plain_subscribe_form_carries_and_accepts_hidden_csrf(self, app):
        from services.cache import reset_response_cache

        _enable_newsletter(app)
        app.config["WTF_CSRF_ENABLED"] = True
        client = app.test_client()
        page = client.get("/")
        assert page.status_code == 200
        token = _hidden_csrf_token(page.data)

        missing = client.post(
            "/subscribe",
            data={"email": "no-token@example.com", "newsletter_type": "main"},
        )
        assert missing.status_code == 400

        accepted = client.post(
            "/subscribe",
            data={
                "email": "plain-form@example.com",
                "newsletter_type": "main",
                "csrf_token": token,
            },
        )
        assert accepted.status_code == 302
        reset_response_cache()


class TestAdminFormCsrf:
    def test_admin_hx_post_forms_have_hidden_csrf_inputs(self):
        missing: list[str] = []
        for path in sorted((TEMPLATES / "admin").rglob("*.html")):
            text = path.read_text()
            for match in FORM_RE.finditer(text):
                end = text.find("</form>", match.end())
                block = text[match.start(): end + 7 if end != -1 else len(text)]
                if 'name="csrf_token"' not in block:
                    line = text[:match.start()].count("\n") + 1
                    missing.append(f"{path.relative_to(ROOT)}:{line}")
        assert missing == []


class TestTaskStatusSerialization:
    def test_failed_task_returns_json_safe_result(self, auth_client, monkeypatch):
        class FakeResult:
            status = "FAILURE"
            result = ValueError("boom")
            info = None

            def __init__(self, *args, **kwargs):
                pass

            def ready(self):
                return True

        monkeypatch.setattr("celery.result.AsyncResult", FakeResult)

        resp = auth_client.get("/api/v1/task/abc123")

        assert resp.status_code == 200
        payload = resp.get_json()["data"]
        assert payload["status"] == "FAILURE"
        assert payload["result"]["type"] == "ValueError"
        assert "boom" in payload["result"]["message"]


class TestPipelineTriggerInference:
    def test_omitted_stage_maps_article_status(self, auth_client, app, create_article, monkeypatch):
        from extensions import db

        calls: list[tuple] = []

        class StubTask:
            def apply_async(self, *args, **kwargs):
                calls.append((args, kwargs))

        monkeypatch.setattr("tasks.select.select_article", StubTask())
        with app.app_context():
            article = create_article(pipeline_status="pending")
            db.session.commit()
            article_id = article.id

            resp = auth_client.post(f"/api/v1/articles/{article_id}/pipeline", json={})

            assert resp.status_code == 200
            assert resp.get_json()["data"]["stage"] == "select"
            assert calls

    def test_unmappable_status_returns_400(self, auth_client, app, create_article):
        from extensions import db

        with app.app_context():
            article = create_article(pipeline_status="done")
            db.session.commit()
            article_id = article.id

            resp = auth_client.post(f"/api/v1/articles/{article_id}/pipeline", json={})

            assert resp.status_code == 400
            assert "done" in resp.get_json()["error"]


class TestArticleUpdateValidation:
    @pytest.mark.parametrize(
        "payload",
        [
            {"pipeline_status": ["done"]},
            {"title": {"a": 1}},
            {"impact_score": "high"},
            {"impact_score": True},
            {"pipeline_status": "not-a-status"},
        ],
    )
    def test_malformed_payloads_return_400(self, auth_client, app, create_article, payload):
        from extensions import db

        with app.app_context():
            article = create_article()
            db.session.commit()
            article_id = article.id

            resp = auth_client.put(f"/api/v1/articles/{article_id}", json=payload)

            assert resp.status_code == 400, resp.get_data(as_text=True)

    def test_valid_payload_persists(self, auth_client, app, create_article):
        from extensions import db
        from models import Article

        with app.app_context():
            article = create_article(original_title="Old")
            db.session.commit()
            article_id = article.id

            resp = auth_client.put(
                f"/api/v1/articles/{article_id}",
                json={"title": "New", "impact_score": 42, "pipeline_status": "review"},
            )

            assert resp.status_code == 200
            db.session.expire_all()
            stored = db.session.get(Article, article_id)
            assert stored.original_title == "New"
            assert stored.impact_score == 42


class TestUnsubscribeCsrfStatus:
    def test_invalid_csrf_returns_400(self, app, client):
        app.config["WTF_CSRF_ENABLED"] = True

        resp = client.post("/unsubscribe/" + "a" * 43, data={"csrf_token": "bad"})

        assert resp.status_code == 400
        assert resp.get_data(as_text=True) == "Invalid CSRF token"


class TestTaskStatusRetrySerialization:
    def test_retry_task_with_exception_info_returns_json_safe_result(self, auth_client, monkeypatch):
        class FakeResult:
            status = "RETRY"
            result = None
            info = ValueError("retry boom")

            def __init__(self, *args, **kwargs):
                pass

            def ready(self):
                return False

        monkeypatch.setattr("celery.result.AsyncResult", FakeResult)

        resp = auth_client.get("/api/v1/task/retry123")

        assert resp.status_code == 200
        payload = resp.get_json()["data"]
        assert payload["status"] == "RETRY"
        assert payload["result"]["type"] == "ValueError"
        assert payload["result"]["message"] == "retry boom"


class TestPipelineTriggerExplicitStage:
    def test_explicit_stage_is_queued(self, auth_client, app, create_article, monkeypatch):
        from extensions import db

        calls: list[tuple] = []

        class StubTask:
            def apply_async(self, *args, **kwargs):
                calls.append((args, kwargs))

        monkeypatch.setattr("tasks.research.research_article", StubTask())
        with app.app_context():
            article = create_article(pipeline_status="pending")
            db.session.commit()
            article_id = article.id

            resp = auth_client.post(
                f"/api/v1/articles/{article_id}/pipeline", json={"stage": "research"}
            )

            assert resp.status_code == 200
            assert resp.get_json()["data"]["stage"] == "research"
            assert calls


class TestArticleUpdateCommitFailure:
    def test_commit_sql_error_does_not_leak_sql(self, auth_client, app, create_article, monkeypatch):
        from sqlalchemy.exc import SQLAlchemyError

        from extensions import db

        with app.app_context():
            article = create_article()
            db.session.commit()
            article_id = article.id

            def _raise_commit():
                raise SQLAlchemyError("SELECT secret FROM api_keys WHERE token = 'abc'")

            with monkeypatch.context() as m:
                m.setattr("extensions.db.session.commit", _raise_commit)
                resp = auth_client.put(f"/api/v1/articles/{article_id}", json={"title": "Changed"})

            assert resp.status_code == 500
            payload = resp.get_json()
            assert payload["error"] == "Failed to update article"
            body = resp.get_data(as_text=True)
            assert "SELECT secret" not in body
            assert "api_keys" not in body


class TestUnsubscribeCsrfGoodToken:
    def test_missing_csrf_returns_400(self, app, client):
        app.config["WTF_CSRF_ENABLED"] = True

        resp = client.post("/unsubscribe/" + "a" * 43, data={})

        assert resp.status_code == 400
        assert resp.get_data(as_text=True) == "Invalid CSRF token"

    def test_good_token_passes_csrf_check(self, app):
        _enable_newsletter(app)
        app.config["WTF_CSRF_ENABLED"] = True
        client = app.test_client()
        page = client.get("/")
        assert page.status_code == 200
        token = _hidden_csrf_token(page.data)

        resp = client.post("/unsubscribe/" + "a" * 43, data={"csrf_token": token})

        assert resp.status_code == 200
        assert "not found" in resp.get_data(as_text=True)

