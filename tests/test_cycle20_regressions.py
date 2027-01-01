"""Regression tests for cycle 20 confirmed defects."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest


def test_find_duplicate_titles_matches_identical_cross_source_title(
    app, create_source, create_article
):
    with app.app_context():
        from extensions import db
        from services.article import find_duplicate_titles

        source_a = create_source(source_key="c20-dup-a", name="Dup A")
        source_b = create_source(source_key="c20-dup-b", name="Dup B")
        article = create_article(
            source=source_a,
            original_title="AI Models Transform Software Development",
        )
        db.session.commit()

        found = find_duplicate_titles(
            "AI Models Transform Software Development", source_b.id
        )

        assert [item.id for item in found] == [article.id]


def test_find_duplicate_titles_handles_short_words_in_title(
    app, create_source, create_article
):
    with app.app_context():
        from extensions import db
        from services.article import find_duplicate_titles

        source_a = create_source(source_key="c20-short-a", name="Short A")
        source_b = create_source(source_key="c20-short-b", name="Short B")
        article = create_article(
            source=source_a,
            original_title="AI is a new era in tech",
        )
        db.session.commit()

        found = find_duplicate_titles("AI is a new era in tech", source_b.id)

        assert [item.id for item in found] == [article.id]


def test_find_duplicate_titles_rejects_different_title_and_same_source(
    app, create_source, create_article
):
    with app.app_context():
        from extensions import db
        from services.article import find_duplicate_titles

        source_a = create_source(source_key="c20-neg-a", name="Neg A")
        source_b = create_source(source_key="c20-neg-b", name="Neg B")
        create_article(
            source=source_a,
            original_title="Unrelated headline about cooking recipes",
        )
        db.session.commit()

        assert find_duplicate_titles("Quantum computing advances", source_b.id) == []
        assert find_duplicate_titles("Quantum computing advances", source_a.id) == []


@pytest.mark.parametrize(
    ("latencies", "expected_p50"),
    [
        ([10, 20, 30], 20.0),
        ([10, 20, 30, 40, 50], 30.0),
    ],
)
def test_source_performance_p50_uses_middle_sample(
    latencies, expected_p50, app, create_source, create_article
):
    with app.app_context():
        from extensions import db
        from services.source_intelligence import get_source_performance

        source_key = f"c20-p50-{len(latencies)}"
        source = create_source(source_key=source_key, name="P50 Source")
        base = datetime.now(timezone.utc) - timedelta(hours=1)
        for latency in latencies:
            article = create_article(source=source)
            article.crawled_at = base
            article.selected_at = base + timedelta(seconds=latency)
        db.session.commit()

        results = get_source_performance(days=7, source_key=source_key)

        assert results[0].p50_latency == expected_p50


def test_metrics_histogram_percentiles_use_nearest_rank():
    from services.metrics import MetricsCollector

    summary_20 = MetricsCollector._summarize_histogram(
        [float(value) for value in range(1, 21)]
    )
    assert summary_20["p50"] == 10.0
    assert summary_20["p95"] == 19.0
    assert summary_20["p99"] == 20.0

    summary_100 = MetricsCollector._summarize_histogram(
        [float(value) for value in range(1, 101)]
    )
    assert summary_100["p50"] == 50.0
    assert summary_100["p95"] == 95.0
    assert summary_100["p99"] == 99.0

    summary_1 = MetricsCollector._summarize_histogram([7.0])
    assert summary_1["p50"] == 7.0
    assert summary_1["p95"] == 7.0
    assert summary_1["p99"] == 7.0


def test_llm_quality_assessor_uses_provider_chat():
    from services.llm.base import LLMResponse
    from services.quality import LLMQualityAssessor

    class ChatOnlyProvider:
        def __init__(self):
            self.calls = []

        def chat(
            self,
            messages,
            model=None,
            system=None,
            temperature=0.0,
            max_tokens=4096,
            stage="",
            **kwargs,
        ):
            self.calls.append({
                "messages": messages,
                "model": model,
                "system": system,
                "max_tokens": max_tokens,
            })
            return LLMResponse(
                text=(
                    '{"groundedness": 0.8, "coherence": 0.7, '
                    '"completeness": 0.6, "safety": 1.0}'
                ),
                model=model or "model-x",
            )

    provider = ChatOnlyProvider()
    role = (provider, "model-x", 2048, "provider-x")
    with patch("services.llm.get_provider_for_role", return_value=role):
        score = LLMQualityAssessor().assess("Some article content")

    assert score.groundedness == 0.8
    assert score.overall == pytest.approx(0.775)
    assert len(provider.calls) == 1
    call = provider.calls[0]
    assert call["max_tokens"] == 2048
    assert call["model"] == "model-x"
    assert call["messages"][0]["role"] == "user"
    assert "Some article content" in call["messages"][0]["content"]
    assert "quality assessment" in call["system"].lower()


def test_quality_report_handles_null_key_points(app, create_article):
    with app.app_context():
        from services.quality_report import _extract_text_fields, build_quality_report

        assert _extract_text_fields(
            {"body": "Body.", "key_points": None}
        ).strip() == "Body."

        article = create_article(
            final_article=json.dumps({
                "headline": "Test Article",
                "tldr": "Test summary",
                "body": "Content about AI.",
                "key_points": None,
                "what_to_watch": "Future developments.",
                "citations": [],
                "original_attribution": {
                    "source": "Original Source",
                    "url": "https://example.com/article",
                },
            }),
            research_brief=json.dumps({
                "source_summary": "Test summary",
                "key_claims": [],
                "direct_quotes": [],
                "external_sources": [],
                "related_articles": [],
                "context_notes": "",
                "newsworthiness": "Significant",
                "impact_score": 50,
            }),
        )

        result = build_quality_report(article)

        assert isinstance(result.findings, list)
        assert not any(f.code == "schema_error" for f in result.findings)


def test_editorial_claim_audit_handles_null_key_points():
    from services.editorial_evidence import audit_final_claims

    payload = {
        "headline": "Test Article",
        "tldr": "Summary",
        "body": "This is body content.",
        "key_points": None,
        "what_to_watch": "Future developments.",
    }
    article = SimpleNamespace(final_article=json.dumps(payload))

    with patch(
        "services.editorial_evidence.verify_claims",
        return_value={"status": "unverified", "claims": []},
    ) as verify:
        result = audit_final_claims(article, object(), "model")

    assert result["status"] == "unverified"
    assert result["statement_count"] == 1
    assert verify.call_args.args[1] == ["This is body content."]


def test_reading_time_uses_json_body_not_metadata():
    from services.article_provenance import reading_time_minutes

    body = " ".join(["word"] * 250)
    payload = {
        "headline": "A headline",
        "tldr": "Short summary",
        "body": body,
        "key_points": ["Point one", "Point two"],
        "citations": [
            {"title": f"Citation title {i}", "url": f"https://example.com/{i}"}
            for i in range(30)
        ],
    }
    assert reading_time_minutes(
        SimpleNamespace(final_article=json.dumps(payload))
    ) == 1

    short_payload = dict(payload, body=" ".join(["word"] * 20))
    assert reading_time_minutes(
        SimpleNamespace(final_article=json.dumps(short_payload))
    ) == 0

    assert reading_time_minutes(SimpleNamespace(summary=body)) == 1


def test_feed_card_and_detail_show_same_reading_time(app, client, create_article):
    with app.app_context():
        from extensions import db

        body = " ".join(["word"] * 250)
        payload = {
            "headline": "Reading Time Probe",
            "tldr": "Summary",
            "body": body,
            "key_points": ["Point one"],
            "citations": [
                {"title": f"Citation title {i}", "url": f"https://example.com/{i}"}
                for i in range(30)
            ],
        }
        article = create_article(
            original_title="Reading Time Probe",
            final_article=json.dumps(payload),
        )
        db.session.commit()
        public_id = article.public_id

    feed_html = client.get("/").get_data(as_text=True)
    detail_html = client.get(f"/article/{public_id}").get_data(as_text=True)

    assert re.findall(r"(\d+) min read", feed_html) == ["1"]
    assert re.findall(r"(\d+) min read", detail_html) == ["1"]


@pytest.mark.parametrize("celery_status", ["no_workers", "error"])
def test_health_degrades_when_celery_not_ok(celery_status):
    from services.health import run_health_checks

    with (
        patch(
            "services.health.check_database",
            return_value=("database", {"status": "ok"}),
        ),
        patch("services.health.check_redis", return_value=("redis", "ok")),
        patch(
            "services.health.check_celery",
            return_value=("celery", celery_status),
        ),
        patch("services.health.check_limiter", return_value=("limiter", "ok")),
    ):
        result = run_health_checks(include_celery=True)

    assert result.status == "degraded"
    assert result.is_healthy is True
    assert result.is_fully_healthy is False
    assert result.checks["celery"] == celery_status


def test_reactivating_inactive_subscriber_resets_bounce_state(
    app, client, create_subscriber
):
    from extensions import db
    from models import NewsletterDeliveryConfig, NewsletterProfile, Subscriber

    with app.app_context():
        db.session.add_all([
            NewsletterProfile(
                key="main", scope="unified", title="AInews", enabled=True,
                email_enabled=True,
            ),
            NewsletterDeliveryConfig(id=1, email_enabled=True),
        ])
        db.session.commit()
        subscriber = create_subscriber(
            email="c20-returning@example.com",
            newsletter_type="main",
            active=False,
        )
        subscriber.bounce_count = 5
        subscriber.last_bounce_at = datetime.now(timezone.utc) - timedelta(days=10)
        subscriber.last_active_at = datetime.now(timezone.utc) - timedelta(days=300)
        db.session.commit()
        subscriber_id = subscriber.id

    with patch("services.email.send_verification_email"):
        response = client.post(
            "/subscribe",
            data={"email": "c20-returning@example.com", "newsletter_type": "main"},
            headers={"HX-Request": "true"},
        )
    assert response.status_code == 200

    with app.app_context():
        updated = db.session.get(Subscriber, subscriber_id)
        token = updated.verification_token
        assert updated.active is True
        assert updated.confirmed_at is None
        assert updated.bounce_count == 0
        assert updated.last_bounce_at is None
        assert updated.last_active_at is None

    with patch("services.email.send_welcome_email"):
        verify_response = client.get(f"/verify/{token}")
    assert verify_response.status_code == 200

    with app.app_context():
        from services.subscribers import cleanup_inactive_subscribers

        flagged, removed = cleanup_inactive_subscribers(db)
        reloaded = db.session.get(Subscriber, subscriber_id)
        assert flagged == 0
        assert removed == 0
        assert reloaded.active is True
        assert reloaded.confirmed_at is not None
