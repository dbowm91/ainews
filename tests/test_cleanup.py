"""Tests for periodic cleanup tasks."""

from datetime import datetime, timedelta, timezone


class TestCleanupOldPipelineLogs:
    def test_deletes_old_logs(self, app):
        """Logs older than 30 days are deleted."""
        with app.app_context():
            from extensions import db
            from models import PipelineLog, PipelineRun
            from tasks.cleanup import cleanup_old_pipeline_logs

            run = PipelineRun(
                run_type="crawl", status="completed", triggered_by="scheduled"
            )
            db.session.add(run)
            db.session.flush()

            old_time = datetime.now(timezone.utc) - timedelta(days=31)
            old_log = PipelineLog(
                run_id=run.id,
                stage="crawl",
                level="info",
                message="Old log entry",
            )
            old_log.created_at = old_time
            db.session.add(old_log)

            recent_log = PipelineLog(
                run_id=run.id,
                stage="crawl",
                level="info",
                message="Recent log entry",
            )
            db.session.add(recent_log)
            db.session.commit()

            result = cleanup_old_pipeline_logs()

            assert result == {"deleted": 1}
            remaining = PipelineLog.query.all()
            assert len(remaining) == 1
            assert remaining[0].message == "Recent log entry"

    def test_no_logs_deleted_when_all_recent(self, app):
        with app.app_context():
            from extensions import db
            from models import PipelineLog, PipelineRun
            from tasks.cleanup import cleanup_old_pipeline_logs

            run = PipelineRun(
                run_type="crawl", status="completed", triggered_by="scheduled"
            )
            db.session.add(run)
            db.session.flush()

            log = PipelineLog(
                run_id=run.id,
                stage="crawl",
                level="info",
                message="Fresh log",
            )
            db.session.add(log)
            db.session.commit()

            result = cleanup_old_pipeline_logs()

            assert result == {"deleted": 0}
            assert PipelineLog.query.count() == 1


class TestRecalculateImpactScores:
    def test_null_impact_score_is_treated_as_zero(self, app, create_article):
        with app.app_context():
            from sqlalchemy import update

            from extensions import db
            from models import Article, ArticleMetric
            from tasks.cleanup import recalculate_impact_scores

            article = create_article(original_title="Engagement story", impact_score=0)
            article.published_at = datetime.now(timezone.utc).replace(tzinfo=None)
            db.session.add(ArticleMetric(article_id=article.id, page_loads=10))
            db.session.commit()
            db.session.execute(
                update(Article).where(Article.id == article.id).values(impact_score=None),
            )
            db.session.commit()

            result = recalculate_impact_scores()

            assert result == {"updated": 1}
            db.session.expire_all()
            assert db.session.get(Article, article.id).impact_score == 2

    def test_invalidates_topic_and_tag_cache_keys(self, app, create_article, monkeypatch):
        with app.app_context():
            from extensions import db
            from models import ArticleMetric
            from tasks.cleanup import recalculate_impact_scores

            article = create_article(original_title="Impact cache story", impact_score=0)
            article.published_at = datetime.now(timezone.utc).replace(tzinfo=None)
            db.session.add(ArticleMetric(article_id=article.id, page_loads=10))
            db.session.commit()

            class _PrefixCache:
                def __init__(self):
                    self.keys = {
                        "pub:topic:v2:ai:page:1",
                        "pub:tag:v2:llm:page:1",
                        "pub:index:v2:view:page:1",
                        "articles:list:page:1",
                        "topic_note:ai:none",
                    }

                def invalidate_prefix(self, prefix):
                    self.keys = {key for key in self.keys if not key.startswith(prefix)}

            cache = _PrefixCache()
            monkeypatch.setattr("services.cache.get_response_cache", lambda: cache)

            result = recalculate_impact_scores()

            assert result == {"updated": 1}
            assert cache.keys == {"topic_note:ai:none"}
