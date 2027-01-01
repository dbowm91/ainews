"""Regression tests for cycle 17 confirmed defects."""

from __future__ import annotations

import json
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest


def _valid_final_article(headline: str = "Verified headline") -> str:
    return json.dumps(
        {
            "headline": headline,
            "tldr": "Verified summary",
            "why_it_matters": "Verified context",
            "body": "Verified body text.",
            "key_points": ["Verified point"],
            "what_to_watch": "Next update",
            "citations": [{"title": "Source", "url": "https://example.com/source"}],
            "original_attribution": {"source": "Test Source"},
            "tags": ["ai"],
        }
    )


def _passing_quality_report() -> MagicMock:
    report = MagicMock()
    report.passed = True
    report.needsreview = False
    report.overall_score = 0.9
    report.citation_score = 1.0
    report.claim_score = 1.0
    report.findings = []
    return report


def _silence_publication_side_effects(monkeypatch) -> None:
    monkeypatch.setattr(
        "services.pipeline_degradation._dispatch_trend_memory",
        lambda _article: None,
    )
    monkeypatch.setattr("services.webhooks.trigger_event", lambda *args, **kwargs: None)
    monkeypatch.setattr("tasks.embeddings.generate_article_embedding", MagicMock())
    monkeypatch.setattr(
        "services.tts.jobs.ensure_narration_job_for_published",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "services.tts.jobs.ensure_after_publication",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "services.auto_review._invalidate_public_cache",
        lambda _article: None,
    )


class TestEmbeddingBackfillPagination:
    def test_backfill_terminates_when_every_article_is_unembeddable(
        self, app, create_article, create_source, monkeypatch
    ):
        from extensions import db
        from models import Article

        source = create_source(source_key="cycle17_embed", name="Cycle 17 Embed")
        articles = [
            create_article(
                source=source,
                final_article=_valid_final_article(f"Unembeddable {index}"),
            )
            for index in range(3)
        ]
        article_ids = [article.id for article in articles]
        db.session.commit()
        attempted = []

        def _fail_to_embed(text):
            attempted.append(text)
            return None

        monkeypatch.setattr("tasks.embeddings.verify_task", lambda *args, **kwargs: True)
        monkeypatch.setattr("services.embeddings.generate_embedding", _fail_to_embed)

        from tasks.embeddings import backfill_embeddings

        result = backfill_embeddings.run(batch_size=2, delay_seconds=0)

        assert result == {"processed": 3, "updated": 0}
        assert len(attempted) == 3
        assert len(set(article_ids)) == 3
        db.session.expire_all()
        for article_id in article_ids:
            assert db.session.get(Article, article_id).embedding is None


class TestEditorRepairTags:
    def test_repair_assigns_tags_from_repaired_article(
        self, app, create_article, monkeypatch
    ):
        monkeypatch.setenv("CELERY_TASK_SECRET", "test-secret-key-at-least-32-characters-long")
        from extensions import db

        article = create_article(pipeline_status="editing")
        article.draft_article = json.dumps({"headline": "Draft", "body": "Draft body"})
        article.research_brief = json.dumps({"summary": "brief"})
        article.topics = []
        db.session.flush()

        original = MagicMock()
        original.model_dump_json.return_value = json.dumps(
            {"headline": "Original", "tldr": "T", "body": "Original body"},
        )
        original.tags = ["old-tag"]
        repaired = MagicMock()
        repaired.model_dump_json.return_value = json.dumps(
            {"headline": "Repaired", "tldr": "T", "body": "Repaired body"},
        )
        repaired.tags = ["new-tag"]

        provider = MagicMock()
        provider.chat_structured.side_effect = [original, repaired]

        from tasks.edit import _execute_editor_work

        with (
            patch("tasks.edit._get_cached_tag_names", return_value=["ai"]),
            patch("tasks.edit._gather_editor_context", return_value=""),
            patch("services.prompts.sliding_window_truncate", side_effect=lambda text, **kw: text),
            patch("schemas.pipeline.get_role_config") as mock_rc,
            patch("services.editor.build_editor_prompt_with_context", return_value="prompt"),
            patch("services.editor.get_editor_system_prompt", return_value="system"),
            patch(
                "services.editorial_evidence.build_verified_packet",
                return_value={"claims": [], "sources": []},
            ),
            patch("services.article.create_article_version"),
            patch("services.article.sanitize_final_article", side_effect=lambda value: value),
            patch(
                "services.editorial_evidence.audit_final_claims",
                side_effect=[
                    {
                        "status": "unverified",
                        "claims": [
                            {"claim": "Unsupported original claim", "status": "unverified"},
                        ],
                    },
                    {"status": "verified", "claims": []},
                ],
            ),
            patch(
                "services.editorial_audit.audit_final_artifact",
                side_effect=[
                    {"passed": False, "findings": []},
                    {"passed": True, "findings": []},
                ],
            ),
            patch("services.metrics.get_metrics", return_value=MagicMock()),
            patch("tasks.edit._handle_validation_and_routing", return_value=None),
            patch(
                "services.quality_report.build_quality_report",
                return_value=_passing_quality_report(),
            ),
            patch("services.quality_report.persist_quality_report"),
            patch("tasks.edit._post_finalize_article", return_value=True),
            patch("tasks.pipeline._assign_tags") as mock_assign_tags,
            patch("extensions.db") as mock_db,
        ):
            mock_rc.return_value = MagicMock(max_tags=3, temperature=0.7)
            mock_db.session.commit = MagicMock()

            result = _execute_editor_work(
                article, provider, "gpt-4", 4000, article.id, run_id=None,
            )

        assert result == {"article_id": article.id, "status": "done"}
        assert provider.chat_structured.call_count == 2
        assert mock_assign_tags.call_args.args[1] == ["new-tag"]
        assert "Repaired" in article.final_article


class TestAdminApiPublicationPolicy:
    def test_put_done_rejects_ineligible_article(
        self, auth_client, app, create_article
    ):
        from extensions import db
        from models import Article

        with app.app_context():
            article = create_article(pipeline_status="review", final_article="")
            article.publicly_visible = False
            db.session.commit()
            article_id = article.id

        response = auth_client.put(
            f"/api/v1/articles/{article_id}", json={"pipeline_status": "done"}
        )

        assert response.status_code == 409
        eligibility = response.get_json()["data"]["eligibility"]
        assert "FINAL_ARTICLE_MISSING" in eligibility["reason_codes"]
        with app.app_context():
            db.session.expire_all()
            stored = db.session.get(Article, article_id)
            assert stored.pipeline_status == "review"
            assert stored.publicly_visible is False

    def test_put_done_publishes_eligible_article(
        self, auth_client, app, create_article, monkeypatch
    ):
        from extensions import db
        from models import Article

        _silence_publication_side_effects(monkeypatch)
        monkeypatch.setattr(
            "routes.admin.api.articles.invalidate_publication_cache",
            lambda: None,
        )
        with app.app_context():
            article = create_article(
                pipeline_status="review",
                final_article=_valid_final_article(),
            )
            article.publicly_visible = False
            article.published_at = None
            db.session.commit()
            article_id = article.id

        response = auth_client.put(
            f"/api/v1/articles/{article_id}", json={"pipeline_status": "done"}
        )

        assert response.status_code == 200
        with app.app_context():
            db.session.expire_all()
            stored = db.session.get(Article, article_id)
            assert stored.pipeline_status == "done"
            assert stored.publicly_visible is True
            assert stored.published_at is not None

    def test_bulk_set_status_done_rejects_ineligible_article(
        self, auth_client, app, create_article
    ):
        from extensions import db
        from models import Article

        with app.app_context():
            article = create_article(pipeline_status="review", final_article="")
            article.publicly_visible = False
            db.session.commit()
            article_id = article.id

        response = auth_client.post(
            "/api/v1/articles/bulk",
            json={"article_ids": [article_id], "action": "set_status", "status": "done"},
        )

        assert response.status_code == 409
        failed = response.get_json()["data"]["failed"]
        assert failed[0]["id"] == article_id
        assert "FINAL_ARTICLE_MISSING" in failed[0]["reason_codes"]
        with app.app_context():
            db.session.expire_all()
            stored = db.session.get(Article, article_id)
            assert stored.pipeline_status == "review"
            assert stored.publicly_visible is False
            assert "Cannot publish final content" in stored.last_error

    def test_bulk_set_status_done_publishes_eligible_article(
        self, auth_client, app, create_article, monkeypatch
    ):
        from extensions import db
        from models import Article

        _silence_publication_side_effects(monkeypatch)
        monkeypatch.setattr(
            "routes.admin.api.articles.invalidate_publication_cache",
            lambda: None,
        )
        with app.app_context():
            article = create_article(
                pipeline_status="review",
                final_article=_valid_final_article(),
            )
            article.publicly_visible = False
            article.published_at = None
            db.session.commit()
            article_id = article.id

        response = auth_client.post(
            "/api/v1/articles/bulk",
            json={"article_ids": [article_id], "action": "set_status", "status": "done"},
        )

        assert response.status_code == 200
        with app.app_context():
            db.session.expire_all()
            stored = db.session.get(Article, article_id)
            assert stored.pipeline_status == "done"
            assert stored.publicly_visible is True
            assert stored.published_at is not None


class TestAdminArticleMutationState:
    def test_rollback_resets_to_review_and_invalidates_cache(
        self, auth_client, app, create_article, monkeypatch
    ):
        from extensions import db
        from models import Article, ArticleVersion

        _silence_publication_side_effects(monkeypatch)
        invalidations = []
        monkeypatch.setattr(
            "services.publication.invalidate_publication_cache",
            lambda: invalidations.append("called"),
        )
        with app.app_context():
            article = create_article(
                pipeline_status="done",
                final_article=_valid_final_article("Current headline"),
            )
            article.publicly_visible = True
            version = ArticleVersion(
                article_id=article.id,
                version_number=1,
                final_article=_valid_final_article("Restored headline"),
                original_ai_article=_valid_final_article("Restored headline"),
                change_reason="initial",
            )
            db.session.add(version)
            db.session.commit()
            article_id = article.id
            version_id = version.id

        response = auth_client.post(
            f"/admin/articles/{article_id}/versions/{version_id}/rollback"
        )

        assert response.status_code == 302
        assert invalidations
        with app.app_context():
            db.session.expire_all()
            stored = db.session.get(Article, article_id)
            assert stored.pipeline_status == "review"
            assert stored.publicly_visible is False
            assert "Restored headline" in stored.final_article

    def test_html_delete_invalidates_cache(self, auth_client, app, create_article, monkeypatch):
        from extensions import db
        from models import Article

        invalidations = []
        monkeypatch.setattr(
            "services.publication.invalidate_publication_cache",
            lambda: invalidations.append("called"),
        )
        with app.app_context():
            article = create_article(pipeline_status="done")
            db.session.commit()
            article_id = article.id

        response = auth_client.post(f"/admin/articles/{article_id}/delete")

        assert response.status_code == 302
        assert invalidations
        with app.app_context():
            assert db.session.get(Article, article_id) is None

    def test_html_reprocess_invalidates_cache(self, auth_client, app, create_article, monkeypatch):
        from extensions import db
        from models import Article
        from tasks.select import select_article

        invalidations = []
        monkeypatch.setattr(
            "services.publication.invalidate_publication_cache",
            lambda: invalidations.append("called"),
        )
        monkeypatch.setattr(select_article, "apply_async", lambda **kwargs: MagicMock(id="task-1"))
        redis_client = MagicMock()
        redis_client.scan_iter.return_value = []
        monkeypatch.setattr("extensions.get_redis", lambda: redis_client)
        with app.app_context():
            article = create_article(
                pipeline_status="done",
                final_article=_valid_final_article(),
            )
            db.session.commit()
            article_id = article.id

        response = auth_client.post(
            f"/admin/articles/{article_id}/reprocess", data={"from_stage": "select"}
        )

        assert response.status_code == 302
        assert invalidations
        with app.app_context():
            db.session.expire_all()
            stored = db.session.get(Article, article_id)
            assert stored.pipeline_status == "pending"
            assert stored.publicly_visible is False
            assert stored.final_article is None

    def test_html_retry_invalidates_cache(self, auth_client, app, create_article, monkeypatch):
        from extensions import db
        from models import Article

        invalidations = []
        monkeypatch.setattr(
            "services.publication.invalidate_publication_cache",
            lambda: invalidations.append("called"),
        )
        monkeypatch.setattr("services.pipeline_utils._dispatch_next", lambda *args, **kwargs: None)
        with app.app_context():
            article = create_article(pipeline_status="failed")
            article.last_error = "stage failed"
            db.session.commit()
            article_id = article.id

        response = auth_client.post(
            f"/admin/articles/{article_id}/retry", data={"csrf_token": "test"}
        )

        assert response.status_code == 302
        assert invalidations
        with app.app_context():
            db.session.expire_all()
            stored = db.session.get(Article, article_id)
            assert stored.pipeline_status == "pending"
            assert stored.publicly_visible is False

    def test_bulk_reprocess_clears_visibility_and_stale_ai_content(
        self, auth_client, app, create_article, monkeypatch
    ):
        from extensions import db
        from models import Article
        from tasks.select import select_article

        monkeypatch.setattr(select_article, "apply_async", lambda **kwargs: MagicMock(id="task-1"))
        redis_client = MagicMock()
        redis_client.scan_iter.return_value = []
        monkeypatch.setattr("extensions.get_redis", lambda: redis_client)
        with app.app_context():
            article = create_article(
                pipeline_status="done",
                final_article=_valid_final_article(),
            )
            article.publicly_visible = True
            article.original_ai_article = json.dumps({"headline": "Stale AI"})
            db.session.commit()
            article_id = article.id

        response = auth_client.post(
            "/api/v1/articles/bulk",
            json={"article_ids": [article_id], "action": "reprocess"},
        )

        assert response.status_code == 200
        with app.app_context():
            db.session.expire_all()
            stored = db.session.get(Article, article_id)
            assert stored.pipeline_status == "pending"
            assert stored.publicly_visible is False
            assert stored.final_article is None
            assert stored.original_ai_article is None


class TestRepublication:
    def test_publish_article_republishes_hidden_article_with_retained_timestamp(
        self, app, create_article, monkeypatch
    ):
        from extensions import db
        from models import Article
        from services.auto_review import publish_article

        _silence_publication_side_effects(monkeypatch)
        old_published_at = datetime(2026, 1, 1, 12, 0, 0)
        article = create_article(
            pipeline_status="done",
            final_article=_valid_final_article(),
            published_at=old_published_at,
        )
        article.publicly_visible = False
        db.session.commit()
        article_id = article.id

        assert publish_article(article, reason="admin") is True

        db.session.expire_all()
        stored = db.session.get(Article, article_id)
        assert stored.pipeline_status == "done"
        assert stored.publicly_visible is True
        assert stored.published_at == old_published_at


class TestSourceCacheInvalidation:
    def test_source_api_mutations_invalidate_publication_cache(
        self, auth_client, app, monkeypatch
    ):
        invalidations = []
        monkeypatch.setattr(
            "routes.admin.api.sources.invalidate_publication_cache",
            lambda: invalidations.append("called"),
        )

        response = auth_client.post(
            "/api/v1/sources",
            json={
                "source_key": "cycle17_src",
                "name": "Cycle 17 API Source",
                "source_type": "rss",
                "active": True,
            },
        )
        assert response.status_code == 201
        assert len(invalidations) == 1
        source_id = response.get_json()["data"]["id"]

        response = auth_client.put(
            f"/api/v1/sources/{source_id}", json={"name": "Cycle 17 Renamed"}
        )
        assert response.status_code == 200
        assert len(invalidations) == 2

        response = auth_client.patch(
            f"/api/v1/sources/{source_id}", json={"active": False}
        )
        assert response.status_code == 200
        assert len(invalidations) == 3

        response = auth_client.delete(f"/api/v1/sources/{source_id}")
        assert response.status_code == 200
        assert len(invalidations) == 4

    def test_html_source_mutations_invalidate_publication_cache(
        self, auth_client, app, create_source, monkeypatch
    ):
        from extensions import db

        invalidations = []
        monkeypatch.setattr(
            "services.publication.invalidate_publication_cache",
            lambda: invalidations.append("called"),
        )

        response = auth_client.post(
            "/admin/sources/add",
            data={"name": "Cycle 17 HTML Source", "source_type": "rss"},
        )
        assert response.status_code == 200
        assert len(invalidations) == 1

        with app.app_context():
            source = create_source(
                source_key="cycle17_html_toggle",
                name="Cycle 17 Toggle",
                source_type="rss",
            )
            db.session.commit()
            source_id = source.id

        response = auth_client.post(f"/admin/sources/{source_id}/disable")
        assert response.status_code == 200
        assert len(invalidations) == 2

        response = auth_client.post(f"/admin/sources/{source_id}/enable")
        assert response.status_code == 200
        assert len(invalidations) == 3


class TestReplayCacheInvalidationTiming:
    def test_replay_invalidates_only_after_commit_starts(
        self, app, create_article, monkeypatch
    ):
        from extensions import db
        from services import cache as cache_module
        from services.pipeline_replay import replay_article_stage

        events = []

        class _FakeCache:
            def invalidate_prefix(self, prefix):
                events.append("invalidate")

        monkeypatch.setattr(cache_module, "get_response_cache", lambda: _FakeCache())
        article = create_article(
            pipeline_status="done",
            final_article=_valid_final_article(),
        )
        article.publicly_visible = True
        db.session.commit()

        real_commit = db.session.commit

        def _recording_commit():
            events.append("commit_start")
            result = real_commit()
            events.append("commit_done")
            return result

        monkeypatch.setattr(db.session, "commit", _recording_commit)
        with patch("services.pipeline_replay._dispatch_stage_task", return_value="task-1"):
            replay_article_stage(
                article_id=article.id,
                stage="select",
                reason="cycle17",
                changed_by="test",
            )

        assert events.count("invalidate") == 2
        assert events.index("invalidate") > events.index("commit_start")

    def test_replay_skips_invalidation_when_commit_fails(
        self, app, create_article, monkeypatch
    ):
        from extensions import db
        from services import cache as cache_module
        from services.pipeline_replay import replay_article_stage

        calls = []

        class _FakeCache:
            def invalidate_prefix(self, prefix):
                calls.append(prefix)

        monkeypatch.setattr(cache_module, "get_response_cache", lambda: _FakeCache())
        article = create_article(
            pipeline_status="done",
            final_article=_valid_final_article(),
        )
        db.session.commit()

        def _failing_commit():
            raise RuntimeError("commit failed")

        monkeypatch.setattr(db.session, "commit", _failing_commit)
        with patch("services.pipeline_replay._dispatch_stage_task", return_value="task-1"):
            with pytest.raises(RuntimeError, match="commit failed"):
                replay_article_stage(
                    article_id=article.id,
                    stage="select",
                    reason="cycle17",
                    changed_by="test",
                )

        db.session.rollback()
        assert calls == []
