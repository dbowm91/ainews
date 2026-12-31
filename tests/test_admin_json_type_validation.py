"""Regression tests for strict JSON integer validation in admin routes."""

from datetime import datetime, timezone

from extensions import db
from models import NewsletterEdition, NewsletterProfile


def test_agent_credential_rejects_boolean_expiry_and_quota(auth_client):
    expiry = auth_client.post(
        "/api/v1/agent-credentials",
        json={"label": "bool-expiry", "expires_in_days": True},
    )
    assert expiry.status_code == 400
    quota = auth_client.post(
        "/api/v1/agent-credentials",
        json={"label": "bool-quota", "requests_per_hour": True},
    )
    assert quota.status_code == 400


def test_delivery_management_rejects_boolean_intent_id(auth_client, app):
    with app.app_context():
        profile = NewsletterProfile(key="ai", scope="category", category="ai", title="AI")
        db.session.add(profile)
        db.session.flush()
        edition = NewsletterEdition(
            profile_id=profile.id,
            profile_key="ai",
            profile_title="AI",
            policy_revision=1,
            occurrence_key="bool-intent-id",
            status="published",
            subject="Edition",
            published_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
        db.session.add(edition)
        db.session.commit()
        public_id = edition.public_id

    response = auth_client.post(
        f"/api/v1/newsletter-editions/{public_id}/deliveries",
        json={"action": "retry", "intent_ids": [True]},
    )
    assert response.status_code == 400


def test_restore_version_rejects_boolean_version_id(auth_client, app, create_article):
    with app.app_context():
        article = create_article()
        db.session.commit()
        article_id = article.id

    response = auth_client.post(
        f"/api/v1/articles/{article_id}/pipeline/restore-version",
        json={"version_id": True},
    )
    assert response.status_code == 400


def test_bulk_article_operations_reject_boolean_article_id(auth_client, app, create_article):
    with app.app_context():
        from extensions import db
        article = create_article()
        db.session.commit()
        article_id = article.id

    response = auth_client.post(
        "/api/v1/articles/bulk",
        json={"action": "delete", "article_ids": [True]},
    )
    assert response.status_code == 400
    with app.app_context():
        from models import Article
        assert db.session.get(Article, article_id) is not None
