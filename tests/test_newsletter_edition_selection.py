"""Regression tests for newsletter edition selection time handling."""

from datetime import datetime, timedelta, timezone

from extensions import db
from models import NewsletterEdition, NewsletterProfile
from services.newsletter_editions import select_articles


def test_select_articles_accepts_aware_now_with_published_edition(app):
    with app.app_context():
        profile = NewsletterProfile(key="main", scope="unified", title="AInews")
        db.session.add(profile)
        db.session.flush()
        published_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=48)
        db.session.add(NewsletterEdition(
            profile_id=profile.id,
            profile_key="main",
            profile_title="AInews",
            policy_revision=1,
            occurrence_key="aware-now-existing-edition",
            status="published",
            subject="Previous edition",
            published_at=published_at,
        ))
        db.session.commit()

        result = select_articles("main", now=datetime.now(timezone.utc))
        assert result == []


def test_select_articles_converts_non_utc_aware_now_to_utc(app):
    with app.app_context():
        now_utc = datetime(2026, 1, 2, 0, 0, tzinfo=timezone.utc)
        aware_plus_two = now_utc.astimezone(timezone(timedelta(hours=2)))
        from tests.factories import create_article

        article = create_article(
            original_title="Inside converted window",
            pipeline_status="done",
            published_at=datetime(2025, 12, 31, 13, 0),
        )
        db.session.commit()
        article_id = article.id

        selected = select_articles("main", now=aware_plus_two)
        assert [item.id for item in selected] == [article_id]
