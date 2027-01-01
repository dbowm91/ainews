"""Regression coverage for cycle 13 defect fixes."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch


def test_semantic_trend_search_escapes_like_wildcards(app, monkeypatch):
    from extensions import db
    from models import TrendMemory
    from services.embeddings import serialize_embedding
    from services.trend_memory import semantic_search_trends

    db.create_all()
    embedding = serialize_embedding([1.0, 0.0])
    signals = [
        "alpha_beta literal signal",
        "alphaXbeta wildcard signal",
        "100% literal signal",
        "100 percent wildcard signal",
    ]
    db.session.add_all(
        [
            TrendMemory(
                topic="ai",
                signal=signal,
                importance=2,
                embedding=embedding,
                expires_at=None,
            )
            for signal in signals
        ]
    )
    db.session.commit()
    monkeypatch.setattr("services.trend_memory.generate_embedding", lambda _query: [1.0, 0.0])

    underscore_matches = semantic_search_trends("alpha_beta")
    assert {row["memory"].signal for row in underscore_matches} == {
        "alpha_beta literal signal"
    }
    percent_matches = semantic_search_trends("100%")
    assert {row["memory"].signal for row in percent_matches} == {"100% literal signal"}


def test_rss_feed_escapes_text_once():
    from services.rss import generate_rss_feed

    article = SimpleNamespace(
        original_title="AT&T headline",
        final_article=json.dumps({"headline": "AT&T <news>", "tldr": "A & B <tag>"}),
        public_id="p1",
        original_published_at=None,
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        category=None,
        original_author=None,
        summary="",
    )
    feed = generate_rss_feed([article], "A & B", "desc", site_url="https://example.com")
    assert "<title>AT&amp;T &lt;news&gt;</title>" in feed
    assert "<description>A &amp; B &lt;tag&gt;</description>" in feed
    assert "&amp;amp;" not in feed
    assert "&amp;lt;" not in feed


def test_rss_date_converts_aware_datetime_to_utc_and_rolls_over():
    from services.rss import _format_date

    dt = datetime(2026, 1, 1, 20, 0, tzinfo=timezone(timedelta(hours=-5)))
    assert _format_date(dt) == "Fri, 02 Jan 2026 01:00:00 GMT"


def test_sitemap_omits_ttl_element():
    from services.rss import generate_sitemap

    article = SimpleNamespace(
        public_id="public-1",
        created_at=datetime(2026, 1, 1),
    )
    with patch("schemas.topic.load_topics") as mock_load_topics:
        mock_load_topics.return_value.topics = {}
        sitemap = generate_sitemap([article], site_url="https://example.com")
    assert "https://example.com/article/public-1" in sitemap
    assert "<ttl" not in sitemap


def test_validate_final_article_rejects_non_string_fields():
    from services.article_validation import validate_final_article

    payloads = [
        {"headline": 123, "tldr": "Summary", "body": "Body"},
        {"headline": ["Title"], "tldr": "Summary", "body": "Body"},
        {"headline": "Title", "tldr": {"summary": "x"}, "body": "Body"},
        {"headline": "Title", "tldr": "Summary", "body": 5},
    ]
    for payload in payloads:
        is_valid, errors = validate_final_article(json.dumps(payload))
        assert is_valid is False
        assert any("must be a string" in error for error in errors)


def test_parse_article_headline_handles_non_object_json():
    from services.utils import parse_article_headline

    for raw in ("[]", "null", "5", '"text"'):
        article = SimpleNamespace(original_title="Fallback", final_article=raw, summary="")
        assert parse_article_headline(article) == ("Fallback", "")

    non_string = SimpleNamespace(
        original_title="Fallback",
        final_article=json.dumps({"headline": 123, "tldr": ["x"]}),
        summary="",
    )
    assert parse_article_headline(non_string) == ("Fallback", "")
    valid = SimpleNamespace(
        original_title="Fallback",
        final_article=json.dumps({"headline": "Headline", "tldr": "Summary"}),
        summary="",
    )
    assert parse_article_headline(valid) == ("Headline", "Summary")


def test_pagination_search_has_next_reflects_actual_next_page(app):
    from sqlalchemy import text

    from extensions import db
    from services.article import get_articles_paginated
    from tests.factories import create_article, create_source

    db.create_all()
    source = create_source(source_key="cycle13_page", name="Cycle13 page")
    articles = [
        create_article(
            source=source,
            original_title=f"needle result {index}",
            published_at=datetime.now(timezone.utc),
        )
        for index in range(20)
    ]
    db.session.commit()
    db.session.execute(text("DROP TABLE IF EXISTS articles_fts"))
    db.session.execute(text("CREATE VIRTUAL TABLE articles_fts USING fts5(headline, tldr, body)"))
    for article in articles:
        db.session.execute(
            text(
                "INSERT INTO articles_fts(rowid, headline, tldr, body) "
                "VALUES (:id, :headline, '', '')"
            ),
            {"id": article.id, "headline": article.original_title},
        )
    db.session.commit()

    items, has_next, _next_page = get_articles_paginated(
        query="needle", page=1, per_page=20, search_mode="fts"
    )
    assert len(items) == 20
    assert has_next is False

    extra = create_article(
        source=source,
        original_title="needle extra",
        published_at=datetime.now(timezone.utc),
    )
    db.session.commit()
    db.session.execute(
        text(
            "INSERT INTO articles_fts(rowid, headline, tldr, body) "
            "VALUES (:id, :headline, '', '')"
        ),
        {"id": extra.id, "headline": extra.original_title},
    )
    db.session.commit()

    items, has_next, _next_page = get_articles_paginated(
        query="needle", page=1, per_page=20, search_mode="fts"
    )
    assert len(items) == 20
    assert has_next is True


def test_sources_api_validates_feed_url_on_create_update_and_patch(app, auth_client, create_source):
    from extensions import db
    from models import Source

    db.create_all()
    create = auth_client.post(
        "/api/v1/sources",
        json={
            "source_key": "feed_guard",
            "name": "Feed Guard",
            "feed_url": "http://127.0.0.1/feed.xml",
            "source_type": "rss",
        },
    )
    assert create.status_code == 400
    assert Source.query.filter_by(source_key="feed_guard").first() is None

    source = create_source(source_key="feed_guard_update", name="Feed Guard Update")
    source_id = source.id
    db.session.commit()
    patch_response = auth_client.patch(
        f"/api/v1/sources/{source_id}",
        json={"feed_url": "http://127.0.0.1/feed.xml"},
    )
    assert patch_response.status_code == 400
    put_response = auth_client.put(
        f"/api/v1/sources/{source_id}",
        json={"feed_url": "http://127.0.0.1/feed.xml"},
    )
    assert put_response.status_code == 400
    db.session.expire_all()
    persisted = db.session.get(Source, source_id)
    assert persisted.feed_url in (None, "")


def test_agent_credential_label_requires_string(app, auth_client):
    from extensions import db

    db.create_all()
    for label in (None, 123, ["reader"], {"name": "reader"}):
        response = auth_client.post(
            "/api/v1/agent-credentials", json={"label": label}
        )
        assert response.status_code == 400
        assert "string" in response.get_json()["error"]

    valid = auth_client.post("/api/v1/agent-credentials", json={"label": "reader"})
    assert valid.status_code == 201


def test_serialize_public_article_handles_non_object_json(app, create_article, create_source):
    from extensions import db
    from services.publication import serialize_public_article

    db.create_all()
    source = create_source(source_key="cycle13_public", name="Cycle13 public")
    for index, raw in enumerate(("[]", "null", "5")):
        article = create_article(
            source=source,
            original_title=f"Fallback {index}",
            final_article=raw,
            published_at=datetime.now(timezone.utc),
        )
        db.session.commit()
        dto = serialize_public_article(article)
        assert dto["headline"] == f"Fallback {index}"


def test_editorial_text_handles_non_object_json():
    from services.newsletter_editions import _editorial_text

    article = SimpleNamespace(final_article="[]", original_title="Fallback", summary="Summary")
    headline, why, _paragraph = _editorial_text(article)
    assert headline == "Fallback"
    assert why == "Summary"


def test_quality_report_handles_non_object_json():
    from services.quality_report import (
        _parse_final_article,
        _parse_research_brief,
        build_quality_report,
    )

    parsed, findings = _parse_final_article("[]")
    assert parsed is None
    assert any(finding.code == "schema_error" for finding in findings)

    article = SimpleNamespace(
        final_article="[]",
        research_brief=None,
        citations=[],
        original_url=None,
    )
    result = build_quality_report(article)
    assert result.passed is False
    assert result.needsreview is True

    for raw in ("[]", "null", "5"):
        brief, brief_findings = _parse_research_brief(raw)
        assert brief is None
        assert any(finding.code == "research_brief_parse_error" for finding in brief_findings)


def test_editorial_audits_handle_non_object_json():
    from services.editorial_audit import audit_final_artifact
    from services.editorial_evidence import audit_final_claims

    dossier = SimpleNamespace(status="verified", payload={"sources": [], "claims": []})
    for raw in ("[]", "null", "5"):
        article = SimpleNamespace(final_article=raw, editorial_dossier=dossier)
        assert audit_final_artifact(article) == {
            "passed": False,
            "findings": ["FINAL_ARTICLE_INVALID"],
        }
        claim_result = audit_final_claims(
            SimpleNamespace(final_article=raw), None, "model"
        )
        assert claim_result == {
            "status": "unverified",
            "reason": "FINAL_ARTICLE_INVALID",
        }


def test_llm_quality_assessor_handles_non_object_and_null_metrics():
    from services.quality import LLMQualityAssessor

    assessor = LLMQualityAssessor()
    for text in ("[]", '{"groundedness": null}'):
        score = assessor._parse_response(text)
        assert score.groundedness == 0.5
        assert score.coherence == 0.5
        assert score.completeness == 0.5
        assert score.safety == 1.0


def test_admin_parse_final_article_handles_non_object_json():
    from routes.admin.articles import _parse_final_article

    for raw in ("[]", "null", "5", '"x"'):
        fa, original = _parse_final_article(SimpleNamespace(final_article=raw))
        assert fa == {}
        assert original is None

    parsed = {"headline": "Headline"}
    fa, original = _parse_final_article(
        SimpleNamespace(final_article=json.dumps(parsed))
    )
    assert fa == parsed
    assert original == parsed


def test_sanitize_final_article_and_parse_article_json_handle_non_object_json():
    from services.article import sanitize_final_article
    from services.article_parser import parse_article_json

    assert sanitize_final_article("5") == "5"
    assert json.loads(sanitize_final_article("[]")) == []

    article = SimpleNamespace(final_article="[]", summary=json.dumps({"tldr": "S"}))
    parse_article_json(article)
    assert article._fa is None
    assert article._summary == {"tldr": "S"}

    article = SimpleNamespace(final_article=json.dumps({"headline": "H"}), summary="5")
    parse_article_json(article)
    assert article._fa == {"headline": "H"}
    assert article._summary is None


def _stub_redis(value):
    class StubRedis:
        def __init__(self):
            self.deleted = []

        def get(self, key):
            return value

        def delete(self, key):
            self.deleted.append(key)
            return 1

        def setex(self, key, ttl, raw):
            return True

        def hincrby(self, *args):
            return 0

        def set(self, *args, **kwargs):
            return True

        def exists(self, key):
            return 0

    return StubRedis()


def test_response_cache_treats_corrupt_entry_as_miss():
    from services.cache import ResponseCache

    redis_client = _stub_redis(b"not-json")
    cache = ResponseCache(redis_client=redis_client)
    assert cache.get("key") is None
    assert redis_client.deleted == [cache._make_key("key")]
    assert cache._misses == 1


def test_config_cache_reloads_after_corrupt_or_non_object_payload():
    from services.config_cache import ConfigCache

    for raw in (b"not-json", b"[]", b"null", b"5"):
        cache = ConfigCache(_stub_redis(raw))
        assert cache.get("key", lambda: {"fresh": True}) == {"fresh": True}


def test_webhook_resend_handles_non_object_payload(app, auth_client, mock_celery_tasks):
    from extensions import db
    from models import Webhook, WebhookEvent

    db.create_all()
    webhook = Webhook(
        name="Cycle13 Probe",
        url="https://example.com/webhook",
        secret="secret",
        events=["article.published"],
        active=True,
    )
    db.session.add(webhook)
    db.session.flush()
    event = WebhookEvent(
        webhook_id=webhook.id,
        event_type="article.published",
        status_code=500,
        payload="[]",
    )
    db.session.add(event)
    db.session.commit()
    event_id = event.id
    response = auth_client.post(f"/api/v1/webhooks/events/{event_id}/resend")
    assert response.status_code == 202
