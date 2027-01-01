"""Integration tests for the edit pipeline stage."""

import json
from unittest.mock import MagicMock, patch


def _valid_draft():
    return json.dumps({
        "headline": "Draft Title",
        "tldr": "Draft summary.",
        "body": "Draft body with enough detail.",
        "key_points": [],
        "citations": [],
        "original_attribution": {"source": "Test Source"},
    })


class TestEditStage:
    def _make_edited_article_json(self):
        return json.dumps(
            {
                "headline": "Edited Headline",
                "tldr": "Edited summary.",
                "why_it_matters": "Improved explanation.",
                "body": "Polished article body.",
                "key_points": ["Refined point 1", "Refined point 2"],
                "what_to_watch": "Updated watch item.",
                "citations": [],
                "original_attribution": {
                    "source": "https://example.com",
                    "author": "Test Author",
                },
                "tags": ["ai", "security"],
            }
        )

    def test_edit_populates_final_article(
        self, app, create_article, setup_pipeline_mocks
    ):
        with app.app_context():
            article = create_article(pipeline_status="editing")
            article.draft_article = json.dumps(
                {"headline": "Draft", "body": "Draft body"}
            )

            from tasks.pipeline import run_stage

            edited = self._make_edited_article_json()
            work_result = {
                "article_id": article.id,
                "final_article": edited,
            }
            work_fn = MagicMock(return_value=work_result)

            result = run_stage("editor", article.id, work_fn, MagicMock())

            assert result == work_result
            work_fn.assert_called_once()

    def test_edit_degrades_invalid_fallback_to_review(self, app, create_article):
        """An ineligible fallback waits in review instead of stranding as done."""
        with app.app_context():
            draft = json.dumps({"headline": "Draft Title", "body": "Draft body"})
            article = create_article(pipeline_status="editing")
            article.draft_article = draft

            from services.pipeline_degradation import degrade_stage as _degrade_and_advance

            with patch("extensions.db"):
                _degrade_and_advance(article, "edit")

            assert article.pipeline_status == "review"
            assert article.publicly_visible is False
            assert article.final_article == draft
            assert article.original_ai_article == draft
            assert article.last_error.startswith("Cannot publish final content:")
            assert article.raw_metadata["review_hold"]["stage"] == "edit"

    def test_edit_resets_retry_state_on_degrade(self, app, create_article):
        with app.app_context():
            article = create_article(pipeline_status="editing")
            article.draft_article = _valid_draft()
            article.retry_count = 5
            article.last_error = "edit: some error"

            from services.pipeline_degradation import degrade_stage as _degrade_and_advance

            with patch("extensions.db"):
                _degrade_and_advance(article, "edit")

            assert article.retry_count == 0
            assert article.last_error is None

    def test_edit_degrade_accepts_status_name(self, app, create_article):
        with app.app_context():
            article = create_article(pipeline_status="editing")
            article.draft_article = _valid_draft()

            from services.pipeline_degradation import degrade_stage as _degrade_and_advance

            with patch("extensions.db"):
                _degrade_and_advance(article, "editing")

            assert article.pipeline_status == "done"
            assert article.publicly_visible is False

    def test_edit_routes_to_review_below_threshold(self, app, create_article):
        with app.app_context():
            article = create_article(pipeline_status="editing", impact_score=10)
            article.draft_article = '{"headline": "Test"}'

            with patch("services.pipeline_degradation._should_route_to_review", return_value=True):
                from services.pipeline_degradation import degrade_stage as _degrade_and_advance

                with patch("extensions.db"):
                    _degrade_and_advance(article, "edit")

            assert article.pipeline_status == "review"


    def test_degrade_to_review_logs_formatted_message_without_raising(self, app, create_article):
        with app.app_context():
            from extensions import db
            from models import PipelineLog, PipelineRun
            from services.pipeline_degradation import degrade_stage

            run = PipelineRun(task_id="degrade-review-log", run_type="crawl", status="running")
            article = create_article(
                pipeline_status="editing", original_title="Degraded review title",
            )
            article.degradation_count = 1
            article.draft_article = '{"headline": "Draft"}'
            db.session.add(run)
            db.session.commit()

            with patch("services.pipeline_degradation._should_route_to_review", return_value=True):
                degrade_stage(article, "edit", run_id=run.id)

            logs = PipelineLog.query.filter_by(article_id=article.id).all()
            assert any(
                "Degraded to review" in log.message
                and "Degraded review title" in log.message
                and "%s" not in log.message
                for log in logs
            )

    def test_held_degraded_draft_log_includes_title(self, app, create_article):
        with app.app_context():
            from extensions import db
            from models import PipelineLog, PipelineRun
            from services.pipeline_degradation import degrade_stage

            run = PipelineRun(task_id="degrade-held-log", run_type="crawl", status="running")
            article = create_article(
                pipeline_status="editing", original_title="Held degraded title",
            )
            article.draft_article = '{"headline": "Draft"}'
            db.session.add(run)
            db.session.commit()

            with (
                patch("services.pipeline_degradation._should_route_to_review", return_value=False),
                patch("services.pipeline_degradation.post_finalize_article", return_value=False),
            ):
                degrade_stage(article, "edit", run_id=run.id)

            logs = PipelineLog.query.filter_by(article_id=article.id).all()
            assert any(
                "held for editorial review" in log.message
                and "Held degraded title" in log.message
                and "%s" not in log.message
                for log in logs
            )

    def test_published_degraded_draft_log_says_published(self, app, create_article):
        with app.app_context():
            from extensions import db
            from models import PipelineLog, PipelineRun
            from services.pipeline_degradation import degrade_stage

            run = PipelineRun(task_id="degrade-published-log", run_type="crawl", status="running")
            article = create_article(
                pipeline_status="editing", original_title="Published degraded title",
            )
            article.draft_article = _valid_draft()
            db.session.add(run)
            db.session.commit()

            with (
                patch("services.pipeline_degradation._should_route_to_review", return_value=False),
                patch("services.pipeline_degradation.post_finalize_article", return_value=True),
            ):
                degrade_stage(article, "edit", run_id=run.id)

            logs = PipelineLog.query.filter_by(article_id=article.id).all()
            assert any(
                "published" in log.message.lower()
                and "Published degraded title" in log.message
                and "%s" not in log.message
                for log in logs
            )
            assert not any("held for editorial review" in log.message for log in logs)

    def test_stage_degrade_log_includes_title_without_placeholder(self, app, create_article):
        with app.app_context():
            from extensions import db
            from models import PipelineLog, PipelineRun
            from services.pipeline_degradation import degrade_stage

            run = PipelineRun(task_id="degrade-write-log", run_type="crawl", status="running")
            article = create_article(
                pipeline_status="writing", original_title="Write degraded title",
            )
            db.session.add(run)
            db.session.commit()

            with patch("services.pipeline_degradation._dispatch_next") as mock_dispatch:
                degrade_stage(article, "write", run_id=run.id)

            logs = PipelineLog.query.filter_by(article_id=article.id).all()
            assert any(
                "minimal draft" in log.message
                and "Write degraded title" in log.message
                and "%s" not in log.message
                for log in logs
            )
            mock_dispatch.assert_called_once()
