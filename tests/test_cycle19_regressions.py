"""Regression tests for cycle 19 confirmed defects."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest


def test_v1_webhook_secret_uses_later_fallback_key_after_wrong_key(app, monkeypatch):
    from cryptography.fernet import Fernet

    from services import webhooks

    primary = Fernet.generate_key().decode()
    wrong = Fernet.generate_key().decode()
    previous = Fernet.generate_key().decode()
    monkeypatch.setenv("WEBHOOK_SECRET_KEY", primary)
    monkeypatch.setenv("WEBHOOK_SECRET_KEY_PREVIOUS_1", wrong)
    monkeypatch.setenv("WEBHOOK_SECRET_KEY_PREVIOUS_2", previous)
    monkeypatch.setattr(webhooks, "_ENCRYPTION_KEY", None)
    monkeypatch.setattr(webhooks, "_FALLBACK_KEYS", [])

    token = Fernet(previous.encode()).encrypt(b"top-secret").decode()

    assert webhooks.decrypt_webhook_secret(f"v1:enc:{token}") == "top-secret"


@pytest.mark.parametrize("method", ["put", "patch"])
def test_source_api_enable_clears_failure_metadata(method, auth_client, app):
    from extensions import db
    from models import Source

    with app.app_context():
        source = Source(
            source_key=f"cycle19_enable_{method}",
            name="Cycle 19 Enable",
            source_type="rss",
            active=False,
            disabled_at=datetime.now(timezone.utc).replace(tzinfo=None),
            consecutive_failures=5,
            last_error="boom",
        )
        db.session.add(source)
        db.session.commit()
        source_id = source.id

    response = getattr(auth_client, method)(
        f"/api/v1/sources/{source_id}", json={"active": True}
    )
    assert response.status_code == 200

    with app.app_context():
        db.session.expire_all()
        stored = db.session.get(Source, source_id)
        assert stored.active is True
        assert stored.disabled_at is None
        assert stored.consecutive_failures == 0
        assert stored.last_error is None


@pytest.mark.parametrize("method", ["put", "patch"])
def test_source_api_disable_stamps_disabled_at(method, auth_client, app):
    from extensions import db
    from models import Source

    with app.app_context():
        source = Source(
            source_key=f"cycle19_disable_{method}",
            name="Cycle 19 Disable",
            source_type="rss",
            active=True,
        )
        db.session.add(source)
        db.session.commit()
        source_id = source.id

    response = getattr(auth_client, method)(
        f"/api/v1/sources/{source_id}", json={"active": False}
    )
    assert response.status_code == 200

    with app.app_context():
        db.session.expire_all()
        stored = db.session.get(Source, source_id)
        assert stored.active is False
        assert stored.disabled_at is not None


def test_source_api_enable_on_active_source_keeps_failure_count(auth_client, app):
    from extensions import db
    from models import Source

    with app.app_context():
        source = Source(
            source_key="cycle19_active",
            name="Cycle 19 Active",
            source_type="rss",
            active=True,
            consecutive_failures=2,
            last_error="transient",
        )
        db.session.add(source)
        db.session.commit()
        source_id = source.id

    response = auth_client.patch(f"/api/v1/sources/{source_id}", json={"active": True})
    assert response.status_code == 200

    with app.app_context():
        db.session.expire_all()
        stored = db.session.get(Source, source_id)
        assert stored.active is True
        assert stored.consecutive_failures == 2
        assert stored.last_error == "transient"


def test_webhook_api_accepts_alert_critical_event(auth_client, monkeypatch):
    from services import webhooks

    key = base64.urlsafe_b64encode(b"2" * 32).decode()
    monkeypatch.setenv("WEBHOOK_SECRET_KEY", key)
    monkeypatch.setattr(webhooks, "_ENCRYPTION_KEY", None)
    monkeypatch.setattr("services.url.validate_url_safe", lambda url: None)

    response = auth_client.post(
        "/api/v1/webhooks",
        json={
            "name": "Alert Webhook",
            "url": "https://example.com/hook",
            "events": ["alert.critical"],
        },
    )

    assert response.status_code == 201
    assert response.get_json()["data"]["webhook"]["events"] == ["alert.critical"]


def test_pipeline_sla_p50_uses_nearest_rank_for_even_samples(auth_client, app, create_source):
    from extensions import db
    from models import Article

    with app.app_context():
        source = create_source()
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        base = now - timedelta(hours=10)
        durations = [
            timedelta(hours=1),
            timedelta(hours=3),
            timedelta(hours=4),
            timedelta(hours=4, minutes=30),
        ]
        articles = [
            Article(
                source_id=source.id,
                original_title=f"Cycle 19 sample {index}",
                pipeline_status="done",
                crawled_at=base,
                published_at=base + duration,
            )
            for index, duration in enumerate(durations)
        ]
        db.session.add_all(articles)
        db.session.commit()

    response = auth_client.get("/api/v1/pipeline/sla?days=7")

    assert response.status_code == 200
    sla = response.get_json()["data"]["sla"]
    assert sla["crawl_to_publish_p50"] == 10800.0
    assert sla["crawl_to_publish_p95"] == 16200.0


def test_public_openapi_respects_api_enabled_policy(client, app):
    from extensions import db
    from models import AgentAccessConfig

    with app.app_context():
        db.session.query(AgentAccessConfig).delete()
        db.session.commit()

    app.config["PUBLIC_API_ENABLED"] = False
    disabled = client.get("/api/public/openapi.json")
    assert disabled.status_code == 404
    assert disabled.get_json()["error"]["code"] == "disabled"

    app.config["PUBLIC_API_ENABLED"] = True
    enabled = client.get("/api/public/openapi.json")
    assert enabled.status_code == 200
    assert enabled.get_json()["openapi"] == "3.1.0"


def test_summarize_context_cache_distinguishes_texts_with_shared_prefix(monkeypatch):
    from services import prompts

    class _Provider:
        default_model = "fake-model"

        def __init__(self):
            self.calls = 0

        def chat(self, **kwargs):
            self.calls += 1
            return SimpleNamespace(text=f"summary-{self.calls}")

    provider = _Provider()
    monkeypatch.setattr(
        "services.llm.get_provider_for_role",
        lambda role: (provider, "fake-model", 512, 0.0),
    )
    monkeypatch.setattr(prompts, "_summarize_cache", {})

    prefix = "A" * 600
    first = prefix + " first tail"
    second = prefix + " second tail"

    assert prompts.summarize_context(first) == "summary-1"
    assert prompts.summarize_context(second) == "summary-2"
    assert provider.calls == 2
    assert prompts.summarize_context(first) == "summary-1"
    assert provider.calls == 2


def test_sliding_window_truncate_handles_budget_not_larger_than_ellipsis():
    from services.prompts import sliding_window_truncate

    text = "x" * 200
    default_ellipsis = "\n\n[... truncated ...]\n\n"

    assert sliding_window_truncate(text, max_chars=20) == "x" * 20
    assert sliding_window_truncate(text, max_chars=0) == ""
    assert sliding_window_truncate(text, max_chars=-5) == ""
    assert sliding_window_truncate(
        text, max_chars=len(default_ellipsis)
    ) == text[: len(default_ellipsis)]
    assert sliding_window_truncate(
        text, max_chars=len(default_ellipsis) + 1
    ) == default_ellipsis
