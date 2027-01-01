"""Regression coverage for the pipeline production review handoffs."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from constants import PipelineStatus


def _valid_article_json():
    return json.dumps({
        "headline": "Verified article",
        "tldr": "Verified summary.",
        "body": "Verified body text.",
        "key_points": ["Verified point."],
        "citations": [{
            "title": "Verified Report",
            "url": "https://evidence.example/source",
        }],
        "original_attribution": {"source": "Test Source"},
    })


def test_review_status_has_no_automatic_editor_dispatch(monkeypatch):
    from services import auto_review, pipeline_utils

    monkeypatch.setattr(auto_review, "is_auto_approve_enabled", lambda: False)
    pipeline_utils.clear_task_fn_cache()
    with patch("importlib.import_module") as import_module:
        pipeline_utils._dispatch_next(12345, run_id=None, next_status="review")

    import_module.assert_not_called()


def test_deliberate_review_hold_is_recorded_and_not_resumed(
    app, create_article, monkeypatch,
):
    from extensions import db
    from models import Article
    from services import auto_review, pipeline_utils

    monkeypatch.setattr(auto_review, "is_auto_approve_enabled", lambda: False)
    with app.app_context():
        article = create_article(
            pipeline_status="editing",
            extracted_text="Recoverable source text",
        )
        assert auto_review.route_to_review(article) is True
        assert article.pipeline_status == PipelineStatus.REVIEW
        hold = article.raw_metadata["review_hold"]
        assert hold["stage"] == "edit"
        assert hold["reason"].startswith("eligibility:")
        db.session.commit()
        article_id = article.id

        monkeypatch.setattr(auto_review, "is_auto_approve_enabled", lambda: True)
        dispatched = []
        monkeypatch.setattr(
            pipeline_utils,
            "_dispatch_next",
            lambda *args, **kwargs: dispatched.append((args, kwargs)),
        )
        assert auto_review.auto_approve_queued() == 0

        db.session.expire_all()
        stored = db.session.get(Article, article_id)
        assert stored.pipeline_status == PipelineStatus.REVIEW
        assert "incomplete_review_retries" not in (stored.raw_metadata or {})
        assert dispatched == []


def test_publish_clears_review_hold(app, create_article, monkeypatch):
    from services import auto_review

    with app.app_context():
        article = create_article(
            pipeline_status=PipelineStatus.REVIEW,
            final_article=_valid_article_json(),
        )
        article.raw_metadata = {
            "review_hold": {"stage": "edit", "reason": "manual_review"},
        }
        monkeypatch.setattr(auto_review, "_post_finalize", lambda *args, **kwargs: True)
        monkeypatch.setattr(auto_review, "_invalidate_public_cache", lambda _article: None)
        monkeypatch.setattr("services.audit.log_admin_action", lambda *args, **kwargs: None)

        assert auto_review.approve_article(article) is True
        assert "review_hold" not in article.raw_metadata
        assert article.pipeline_status == PipelineStatus.DONE


def test_retrieval_defers_cache_writes_until_after_all_fetches(monkeypatch):
    from services import content_extractor, editorial_evidence
    from services.content_extractor import ExtractionResult, ExtractionStatus

    events = []
    story = (
        "A synthetic public bulletin describes a newly announced system and its release date. "
        "The bulletin states that the service becomes available next month to all users. "
    ) * 4

    def fake_extract(url):
        events.append(("fetch", url))
        return ExtractionResult(
            url, story, "Synthetic bulletin", None, ExtractionStatus.SUCCESS,
        )

    def fake_store(source, *, lookup_url=None):
        events.append(("store", source.canonical_url))

    monkeypatch.setattr(content_extractor, "extract_article", fake_extract)
    monkeypatch.setattr(editorial_evidence, "_store_cached_document", fake_store)
    leads = [
        SimpleNamespace(url="https://one.example/a", title="One", snippet="lead"),
        SimpleNamespace(url="https://two.example/b", title="Two", snippet="lead"),
    ]

    sources = editorial_evidence.retrieve_search_candidates(leads)

    assert len(sources) == 2
    assert [event[0] for event in events] == ["fetch", "fetch", "store", "store"]
    assert {event[1] for event in events if event[0] == "fetch"} == {
        "https://one.example/a", "https://two.example/b",
    }


def test_cache_write_failure_rolls_back_only_its_savepoint(monkeypatch):
    from services import editorial_evidence
    from services.editorial_evidence import EvidenceSource

    source = EvidenceSource(
        evidence_source_id="ev_cache",
        canonical_url="https://cache.example/report",
        url="https://cache.example/report",
        title="Cached report",
        publisher="cache.example",
        source_family="newsroom:cache_example",
        source_family_confidence="registry",
        source_type="secondary_reporting",
        retrieval_status="retrieved",
        acquired_at="2026-12-30T00:00:00+00:00",
        published_at=None,
        content_digest="a" * 64,
        excerpt="Synthetic cached excerpt.",
    )
    savepoint = MagicMock()
    fake_db = SimpleNamespace(session=MagicMock())
    fake_db.session.get_bind.return_value.dialect.name = "sqlite"
    fake_db.session.begin_nested.return_value = savepoint
    fake_db.session.execute.side_effect = RuntimeError("cache write failed")
    monkeypatch.setattr("extensions.db", fake_db)

    editorial_evidence._store_cached_document(source)

    savepoint.rollback.assert_called_once()
    savepoint.commit.assert_not_called()
    fake_db.session.rollback.assert_not_called()
    fake_db.session.commit.assert_not_called()


def test_research_follow_up_uses_unresolved_claims_and_commits_between_calls(
    app, create_article, monkeypatch,
):
    monkeypatch.setenv("CELERY_TASK_SECRET", "test-secret-key-at-least-32-characters-long")
    with app.app_context():
        from tasks.research import research_article

        article = create_article(pipeline_status="selected")
        events = []

        brief = MagicMock()
        brief.impact_score = 55
        brief.model_dump_json.return_value = '{"impact_score": 55}'
        claims = []
        for text in ("Verified claim", "Unresolved claim"):
            claim = MagicMock()
            claim.claim = text
            claims.append(claim)
        brief.key_claims = claims

        def fake_verify(_article, claim_texts, _provider, _model, **_kwargs):
            events.append(("verify", list(claim_texts)))
            if sum(1 for event in events if event[0] == "verify") == 1:
                return {
                    "status": "unverified",
                    "claims": [
                        {"claim": "Verified claim", "status": "primary_supported"},
                        {"claim": "Unresolved claim", "status": "unverified"},
                    ],
                }
            return {"status": "verified", "claims": []}

        def fake_follow_up(_article, claim_texts, *, provider_id=None):
            events.append(("follow_up", list(claim_texts)))
            return 1

        mock_db = MagicMock()
        mock_db.session.commit.side_effect = lambda: events.append(("commit", None))
        role_config = MagicMock(web_search=False, db_related_max=5)

        def run_work_inline(_stage, _article_id, work, task_self, **_kwargs):
            return work(article, MagicMock(), "test-model", 4096)

        with (
            patch("tasks.pipeline.run_stage", side_effect=run_work_inline),
            patch("schemas.pipeline.get_role_config", return_value=role_config),
            patch("tasks.pipeline._transition_article_status"),
            patch("tasks.research._perform_web_search_and_synthesis", return_value=([], "")),
            patch("tasks.research._get_related_and_context", return_value=([], "", "")),
            patch("tasks.research._generate_research_brief", return_value=brief),
            patch("tasks.research._perform_quality_assessment"),
            patch("tasks.research._handle_quality_gate_and_transition", return_value={"article_id": article.id}),
            patch("extensions.db", mock_db),
            patch("services.editorial_evidence.verify_claims", side_effect=fake_verify),
            patch("services.editorial_evidence.follow_up_research", side_effect=fake_follow_up),
        ):
            result = research_article.run(article.id)

        assert result == {"article_id": article.id}
        assert [event for event in events if event[0] == "verify"][0][1] == [
            "Verified claim", "Unresolved claim",
        ]
        follow_up_index = next(
            index for index, event in enumerate(events) if event[0] == "follow_up"
        )
        assert events[follow_up_index][1] == ["Unresolved claim"]
        assert events[follow_up_index - 1] == ("commit", None)
        assert events[follow_up_index + 1] == ("commit", None)
        verify_indices = [
            index for index, event in enumerate(events) if event[0] == "verify"
        ]
        assert events[verify_indices[1] - 1] == ("commit", None)


def test_truncate_draft_for_prompt_preserves_json_structure():
    from tasks.edit import _truncate_draft_for_prompt

    payload = {
        "headline": "Large draft",
        "tldr": "Summary",
        "body": "x" * 20000,
        "key_points": ["point " * 20],
        "citations": [{
            "title": "Verified Report",
            "url": "https://evidence.example/source",
        }],
        "original_attribution": {
            "source": "Discovery Source",
            "url": "https://feed.example/item",
        },
        "tags": ["ai"],
    }
    truncated = _truncate_draft_for_prompt(
        json.dumps(payload), max_chars=8000, model="test-model",
    )

    assert len(truncated) <= 8000
    parsed = json.loads(truncated)
    assert parsed["citations"] == payload["citations"]
    assert parsed["original_attribution"] == payload["original_attribution"]
    assert parsed["headline"] == "Large draft"
    assert len(parsed["body"]) < len(payload["body"])


def test_truncate_draft_for_prompt_keeps_text_fallback():
    from tasks.edit import _truncate_draft_for_prompt

    with patch("services.prompts.sliding_window_truncate", return_value="TRUNCATED") as truncate:
        result = _truncate_draft_for_prompt("not-json", max_chars=8000, model="test-model")

    assert result == "TRUNCATED"
    truncate.assert_called_once_with("not-json", max_chars=8000, model="test-model")


def test_truncate_draft_for_prompt_falls_back_when_metadata_exceeds_budget():
    from tasks.edit import _truncate_draft_for_prompt

    draft = json.dumps({
        "headline": "Draft",
        "body": "body " * 200,
        "citations": [{
            "title": "T" * 300,
            "url": "https://example.com/" + "p" * 900,
        }],
    })
    with patch("services.prompts.sliding_window_truncate", return_value="FALLBACK") as truncate:
        result = _truncate_draft_for_prompt(draft, max_chars=500, model="test-model")

    assert result == "FALLBACK"
    truncate.assert_called_once_with(draft, max_chars=500, model="test-model")


def test_unresolved_claim_texts_only_falls_back_without_ledger_claims():
    from tasks.research import _unresolved_claim_texts

    brief = SimpleNamespace(key_claims=[SimpleNamespace(claim="Brief claim")])
    assert _unresolved_claim_texts(
        brief,
        {"claims": [{"claim": "Verified claim", "status": "primary_supported"}]},
    ) == []
    assert _unresolved_claim_texts(brief, {"claims": []}) == ["Brief claim"]
    assert _unresolved_claim_texts(
        brief,
        {"claims": [
            {"claim": "Verified claim", "status": "corroborated"},
            {"claim": "Open claim", "status": "unverified"},
        ]},
    ) == ["Open claim"]


def test_admin_manual_retry_clears_review_hold(
    auth_client, app, create_article, monkeypatch,
):
    from extensions import db
    from models import Article

    monkeypatch.setattr(
        "services.publication.invalidate_publication_cache", lambda: None,
    )
    monkeypatch.setattr("services.pipeline_utils._dispatch_next", lambda *args, **kwargs: None)
    with app.app_context():
        article = create_article(
            pipeline_status="failed",
            extracted_text="Recoverable source text",
        )
        article.last_error = "Research did not produce a publishable final article"
        article.raw_metadata = {
            "review_hold": {"stage": "research", "reason": "manual_review"},
            "incomplete_review_retries": 2,
            "writer_evidence_research_retries": 1,
        }
        db.session.commit()
        article_id = article.id

    response = auth_client.post(
        f"/admin/articles/{article_id}/retry", data={"csrf_token": "test"},
    )

    assert response.status_code == 302
    with app.app_context():
        db.session.expire_all()
        stored = db.session.get(Article, article_id)
        assert stored.pipeline_status == "researching"
        assert "review_hold" not in (stored.raw_metadata or {})
        assert "incomplete_review_retries" not in (stored.raw_metadata or {})


def test_post_finalize_clears_review_hold(app, create_article):
    from extensions import db
    from models import Article
    from services.pipeline_degradation import post_finalize_article

    with app.app_context():
        article = create_article(
            pipeline_status="done",
            final_article=_valid_article_json(),
        )
        article.publicly_visible = False
        article.raw_metadata = {
            "review_hold": {"stage": "edit", "reason": "manual_review"},
        }
        db.session.commit()
        article_id = article.id
        with (
            patch("services.publication.invalidate_publication_cache"),
            patch("services.tts.jobs.ensure_narration_job_for_published"),
            patch("services.pipeline_degradation._dispatch_trend_memory"),
            patch("services.webhooks.trigger_event"),
            patch("tasks.embeddings.generate_article_embedding.delay"),
        ):
            assert post_finalize_article(article) is True

        db.session.expire_all()
        stored = db.session.get(Article, article_id)
        assert stored.published_at is not None
        assert stored.publicly_visible is True
        assert "review_hold" not in (stored.raw_metadata or {})


def test_finalize_routes_ineligible_fallback_to_review(app, create_article):
    from extensions import db
    from models import Article
    from tasks.pipeline import _finalize

    with app.app_context():
        article = create_article(
            pipeline_status="writing",
            draft_article=json.dumps({"headline": "Draft"}),
        )
        article_id = article.id
        with patch("services.pipeline_degradation.post_finalize_article") as post_finalize:
            _finalize(article_id)

        db.session.expire_all()
        stored = db.session.get(Article, article_id)
        assert stored.pipeline_status == PipelineStatus.REVIEW
        assert stored.last_error.startswith("Cannot publish final content:")
        assert isinstance(stored.raw_metadata.get("review_hold"), dict)
        post_finalize.assert_not_called()
