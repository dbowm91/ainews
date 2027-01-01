"""Tests for admin password verification and public/admin routes."""

import json


class TestPasswordVerification:
    def test_is_password_hash_scrypt(self):
        from routes.admin import _is_password_hash

        assert _is_password_hash("scrypt:32768:8:1$salt$hashvalue")
        assert _is_password_hash("scrypt:16384:8:1$abc$def")

    def test_is_password_hash_pbkdf2(self):
        from routes.admin import _is_password_hash

        assert _is_password_hash("pbkdf2:sha256:600000$salt$hashvalue")

    def test_is_password_hash_rejects_plaintext(self):
        from routes.admin import _is_password_hash

        assert not _is_password_hash("mysecretpassword")
        assert not _is_password_hash("changeme")
        assert not _is_password_hash("")
        assert not _is_password_hash("password123")

    def test_verify_password_hashed_correct(self):
        from werkzeug.security import generate_password_hash

        from routes.admin import _verify_password

        hashed = generate_password_hash("correctpassword")
        assert _verify_password(hashed, "correctpassword") is True

    def test_verify_password_hashed_wrong(self):
        from werkzeug.security import generate_password_hash

        from routes.admin import _verify_password

        hashed = generate_password_hash("correctpassword")
        assert _verify_password(hashed, "wrongpassword") is False

    def test_verify_password_plaintext_rejected(self):
        from routes.admin import _verify_password

        assert _verify_password("myplainpassword", "myplainpassword") is False
        assert _verify_password("myplainpassword", "wrongpassword") is False

    def test_verify_password_empty_stored(self):
        from routes.admin import _verify_password

        assert _verify_password("", "anypassword") is False

    def test_verify_password_hashed_empty_provided(self):
        from werkzeug.security import generate_password_hash

        from routes.admin import _verify_password

        hashed = generate_password_hash("correctpassword")
        assert _verify_password(hashed, "") is False


class TestPublicRoutes:
    def test_index_returns_200(self, client):
        resp = client.get("/")
        assert resp.status_code == 200

    def test_index_cache_separates_full_pages_and_htmx_fragments(self, client):
        """The HTML cache must not serve a full document into an HTMX target."""
        full = client.get("/")
        fragment = client.get("/", headers={"HX-Request": "true"})

        assert b"<!DOCTYPE html>" in full.data
        assert b"<!DOCTYPE html>" not in fragment.data
        assert b'class="feed-toolbar"' in fragment.data

    def test_index_article_cards_include_client_state_id(self, client, create_article):
        """Read and bookmark state can target the rendered article card."""
        from services.cache import get_response_cache

        article = create_article(original_title="Client state article")
        get_response_cache().invalidate_prefix("pub:index")

        response = client.get("/")

        assert f'data-article-id="{article.public_id}"'.encode() in response.data

    def test_article_detail_caches_rendered_html_without_error(self, app, client, create_article):
        """Rendered response bytes are converted to a cache-safe text value."""
        from services.cache import get_response_cache

        article = create_article(original_title="Cacheable public article")
        # Response caching is off in the testing configuration, so the cache
        # contract is exercised with caching explicitly enabled.
        from services.cache import reset_response_cache

        app.config["RESPONSE_CACHE_ENABLED"] = True
        reset_response_cache()
        cache = get_response_cache()
        cache.invalidate(f"pub:article_detail:v2:view:page:{article.public_id}")

        first = client.get(f"/article/{article.public_id}")
        second = client.get(f"/article/{article.public_id}")

        assert first.status_code == 200
        assert second.status_code == 200
        assert second.data == first.data
        cached_html = cache.get(f"pub:article_detail:v2:view:page:{article.public_id}")
        assert isinstance(cached_html, str)
        assert "__AINEWS_CSRF_TOKEN__" in cached_html
        assert "__AINEWS_CSRF_TOKEN__" not in first.data.decode()
        assert second.data == first.data
        reset_response_cache()

    def test_article_detail_tracks_page_loads_on_cache_hits(self, app, client, create_article):
        """Every rendered view counts, including responses served from cache."""
        from extensions import db
        from models import ArticleMetric
        from services.cache import get_response_cache, reset_response_cache

        article = create_article(original_title="Cached view article")
        article_id = article.id
        app.config["RESPONSE_CACHE_ENABLED"] = True
        reset_response_cache()
        cache = get_response_cache()
        cache.invalidate(f"pub:article_detail:v2:view:page:{article.public_id}")

        first = client.get(f"/article/{article.public_id}")
        second = client.get(f"/article/{article.public_id}")

        assert first.status_code == 200
        assert second.status_code == 200
        db.session.expire_all()
        metric = ArticleMetric.query.filter_by(article_id=article_id).one()
        assert metric.page_loads == 2
        reset_response_cache()

    def test_critical_css_import_targets_existing_static_asset(self, client):
        """The fallback palette comes from the app stylesheet, not the critical sheet.

        The inlined critical stylesheet is palette-free by contract so that the
        theme stylesheet, which is linked after it, is the only palette source
        that can win the cascade.
        """
        response = client.get("/")
        assert response.status_code == 200
        assert b"/static/css/variables.css" not in response.data
        assert client.get("/static/css/variables.css").status_code == 200
        stylesheet = client.get("/static/css/style.css")
        assert stylesheet.status_code == 200
        assert b"variables.css" in stylesheet.data

    def test_health_returns_ok(self, client):
        resp = client.get("/health")
        assert resp.status_code == 200
        data = json.loads(resp.data)
        # May be "ok" or "degraded" depending on DB
        assert data["status"] in ("ok", "degraded")

    def test_feed_returns_xml(self, client):
        resp = client.get("/feed")
        assert resp.status_code == 200
        assert "application/rss+xml" in resp.content_type

    def test_sitemap_returns_xml(self, client):
        resp = client.get("/sitemap.xml")
        assert resp.status_code == 200
        assert "application/xml" in resp.content_type

    def test_subscribe_validates_email(self, client):
        resp = client.post(
            "/subscribe", data={"email": "invalid", "newsletter_type": "main"}
        )
        # Without HX-Request header, invalid email returns redirect
        assert resp.status_code == 302

    def test_subscribe_validates_email_htmx(self, client):
        resp = client.post(
            "/subscribe",
            data={"email": "invalid", "newsletter_type": "main"},
            headers={"HX-Request": "true"},
        )
        assert resp.status_code == 200
        assert b"valid email" in resp.data

    def test_unsubscribe_renders(self, client):
        resp = client.get("/unsubscribe/nonexistent-token")
        assert resp.status_code == 200

    def test_subscribe_sends_verification_email(self, client, app, create_subscriber):
        """New subscription should send a verification email, not activate immediately."""
        from unittest.mock import patch
        from extensions import db
        from models import NewsletterDeliveryConfig, NewsletterProfile

        with app.app_context():
            db.session.add_all([
                NewsletterProfile(key="main", scope="unified", title="AInews", enabled=True, email_enabled=True),
                NewsletterDeliveryConfig(id=1, email_enabled=True),
            ])
            db.session.commit()
        with patch("services.email.send_verification_email") as mock_send:
            resp = client.post(
                "/subscribe",
                data={"email": "verify-test@example.com", "newsletter_type": "main"},
                headers={"HX-Request": "true"},
            )
            assert resp.status_code == 200
            assert b"Check your email" in resp.data
            mock_send.assert_called_once()

    def test_subscribe_already_verified_shows_already(
        self, client, app, create_subscriber
    ):
        """Subscribing with an already-verified email should show confirmation (no leak)."""
        from extensions import db
        from models import NewsletterDeliveryConfig, NewsletterProfile
        with app.app_context():
            db.session.add_all([
                NewsletterProfile(key="main", scope="unified", title="AInews", enabled=True, email_enabled=True),
                NewsletterDeliveryConfig(id=1, email_enabled=True),
            ])
            db.session.commit()
        create_subscriber(email="done@example.com", newsletter_type="main")
        resp = client.post(
            "/subscribe",
            data={"email": "done@example.com", "newsletter_type": "main"},
            headers={"HX-Request": "true"},
        )
        assert resp.status_code == 200
        assert b"Check your email" in resp.data

    def test_verify_valid_token(self, client, app, create_subscriber):
        import secrets

        from extensions import db
        from models import Subscriber

        with app.app_context():
            sub = create_subscriber(
                email="verify-me@example.com",
                confirmed_at=None,
                verification_token=secrets.token_urlsafe(32),
            )
            db.session.commit()
            token = sub.verification_token

        from unittest.mock import patch

        with patch("services.email.send_welcome_email"):
            resp = client.get(f"/verify/{token}")
            assert resp.status_code == 200
            assert b"confirmed" in resp.data or b"success" in resp.data.lower()

        with app.app_context():
            sub = Subscriber.query.filter_by(email="verify-me@example.com").first()
            assert sub.confirmed_at is not None
            assert sub.verification_token is None

    def test_verify_invalid_token(self, client):
        resp = client.get("/verify/nonexistent-token")
        assert resp.status_code == 200
        assert b"Invalid" in resp.data

    def test_verify_expired_token(self, client, app, create_subscriber):
        import secrets
        from datetime import datetime, timedelta, timezone

        from extensions import db

        with app.app_context():
            sub = create_subscriber(
                email="expired@example.com",
                confirmed_at=None,
                verification_token=secrets.token_urlsafe(32),
            )
            sub.subscribed_at = datetime.now(timezone.utc) - timedelta(hours=25)
            db.session.commit()
            token = sub.verification_token

        resp = client.get(f"/verify/{token}")
        assert resp.status_code == 200
        assert b"expired" in resp.data or b"Invalid" in resp.data

    def test_verify_null_subscribed_at_is_not_found(self, client, app, create_subscriber):
        import secrets

        from extensions import db
        from models import Subscriber

        with app.app_context():
            token = secrets.token_urlsafe(32)
            sub = create_subscriber(
                email="null-subscribed@example.com",
                confirmed_at=None,
                verification_token=token,
            )
            sub.subscribed_at = None
            db.session.commit()
            sub_id = sub.id

        resp = client.get(f"/verify/{token}")
        assert resp.status_code == 200
        assert b"Invalid" in resp.data or b"expired" in resp.data.lower()
        with app.app_context():
            assert db.session.get(Subscriber, sub_id).confirmed_at is None

    def test_resubscribe_unconfirmed_refreshes_verification_expiry(
        self, client, app, create_subscriber
    ):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch

        from extensions import db
        from models import NewsletterDeliveryConfig, NewsletterProfile, Subscriber

        with app.app_context():
            db.session.add_all([
                NewsletterProfile(
                    key="main", scope="unified", title="AInews", enabled=True, email_enabled=True
                ),
                NewsletterDeliveryConfig(id=1, email_enabled=True),
            ])
            db.session.commit()
            sub = create_subscriber(
                email="stale-link@example.com",
                newsletter_type="main",
                confirmed_at=None,
            )
            sub.subscribed_at = datetime.now(timezone.utc) - timedelta(hours=25)
            db.session.commit()
            old_token = sub.verification_token

        with patch("services.email.send_verification_email"):
            resp = client.post(
                "/subscribe",
                data={"email": "stale-link@example.com", "newsletter_type": "main"},
                headers={"HX-Request": "true"},
            )
        assert resp.status_code == 200

        with app.app_context():
            updated = Subscriber.query.filter_by(email="stale-link@example.com").first()
            assert updated.verification_token != old_token
            token = updated.verification_token

        with patch("services.email.send_welcome_email"):
            verify_resp = client.get(f"/verify/{token}")
        assert verify_resp.status_code == 200
        assert b"expired" not in verify_resp.data.lower()

        with app.app_context():
            confirmed = Subscriber.query.filter_by(email="stale-link@example.com").first()
            assert confirmed.confirmed_at is not None

    def test_reactivation_refreshes_verification_expiry(
        self, client, app, create_subscriber
    ):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch

        from extensions import db
        from models import NewsletterDeliveryConfig, NewsletterProfile, Subscriber

        with app.app_context():
            db.session.add_all([
                NewsletterProfile(
                    key="main", scope="unified", title="AInews", enabled=True, email_enabled=True
                ),
                NewsletterDeliveryConfig(id=1, email_enabled=True),
            ])
            db.session.commit()
            sub = create_subscriber(
                email="returning@example.com",
                newsletter_type="main",
                active=False,
            )
            sub.subscribed_at = datetime.now(timezone.utc) - timedelta(hours=25)
            db.session.commit()
            old_token = sub.verification_token

        with patch("services.email.send_verification_email"):
            resp = client.post(
                "/subscribe",
                data={"email": "returning@example.com", "newsletter_type": "main"},
                headers={"HX-Request": "true"},
            )
        assert resp.status_code == 200

        with app.app_context():
            updated = Subscriber.query.filter_by(email="returning@example.com").first()
            assert updated.active is True
            assert updated.confirmed_at is None
            assert updated.verification_token != old_token
            token = updated.verification_token

        with patch("services.email.send_welcome_email"):
            verify_resp = client.get(f"/verify/{token}")
        assert verify_resp.status_code == 200
        assert b"expired" not in verify_resp.data.lower()

        with app.app_context():
            confirmed = Subscriber.query.filter_by(email="returning@example.com").first()
            assert confirmed.confirmed_at is not None

    def test_nonexistent_article_returns_404(self, client):
        resp = client.get("/article/999999")
        assert resp.status_code == 404


class TestAdminRoutes:
    def test_login_page_renders(self, client):
        resp = client.get("/admin/login")
        assert resp.status_code == 200

    def test_login_rejects_wrong_password(self, client, app):
        app.config["ADMIN_PASSWORD"] = "scrypt:32768:8:1$testsalt$fakehashvalue"
        resp = client.post("/admin/login", data={"password": "wrongpassword"})
        assert resp.status_code == 200
        assert b"Invalid password" in resp.data

    def test_login_accepts_correct_hashed_password(self, client, app, hashed_password):
        app.config["ADMIN_PASSWORD"] = hashed_password
        resp = client.post(
            "/admin/login", data={"password": "testpass123"}, follow_redirects=False
        )
        assert resp.status_code == 302
        assert "/admin" in resp.location

    def test_login_rejects_plaintext_password(self, client, app):
        app.config["ADMIN_PASSWORD"] = "myplainpassword"
        resp = client.post("/admin/login", data={"password": "myplainpassword"})
        assert resp.status_code == 200
        assert b"Invalid password" in resp.data

    def test_admin_dashboard_requires_auth(self, client):
        resp = client.get("/admin/")
        assert resp.status_code == 302
        assert "/admin/login" in resp.location

    def test_admin_dashboard_accessible_after_login(self, client, app, hashed_password):
        app.config["ADMIN_PASSWORD"] = hashed_password
        client.post("/admin/login", data={"password": "testpass123"})
        resp = client.get("/admin/")
        assert resp.status_code == 200

    def test_logout_clears_session(self, client, app, hashed_password):
        app.config["ADMIN_PASSWORD"] = hashed_password
        client.post("/admin/login", data={"password": "testpass123"})
        resp = client.post("/admin/logout", follow_redirects=False)
        assert resp.status_code == 302
        resp = client.get("/admin/")
        assert resp.status_code == 302


class TestAdminArticles:
    def test_articles_page_requires_auth(self, client):
        resp = client.get("/admin/articles")
        assert resp.status_code == 302

    def test_articles_page_renders(self, client, app, hashed_password):
        app.config["ADMIN_PASSWORD"] = hashed_password
        client.post("/admin/login", data={"password": "testpass123"})
        resp = client.get("/admin/articles")
        assert resp.status_code == 200

    def test_delete_nonexistent_article_returns_404(self, client, app, hashed_password):
        app.config["ADMIN_PASSWORD"] = hashed_password
        client.post("/admin/login", data={"password": "testpass123"})
        resp = client.post("/admin/articles/999999/delete")
        assert resp.status_code == 404


class TestAdminHealth:
    def test_health_requires_auth(self, client):
        resp = client.get("/api/v1/health")
        assert resp.status_code == 401

    def test_health_returns_json(self, client, app, hashed_password):
        from extensions import db

        app.config["ADMIN_PASSWORD"] = hashed_password
        client.post("/admin/login", data={"password": "testpass123"})
        resp = client.get("/api/v1/health")
        assert resp.status_code == 200
        data = json.loads(resp.data)
        assert "data" in data
        inner = data["data"]
        assert "flask" in inner
        assert inner["flask"] == "ok"
        db.session.remove()


class TestRequestSizeLimit:
    def test_413_handler_returns_text(self, client, app):
        app.config["MAX_CONTENT_LENGTH"] = 100
        resp = client.post(
            "/subscribe",
            data={"email": "x" * 200},
        )
        assert resp.status_code == 413
