"""Tests for admin login lockout behavior."""

import time
from unittest.mock import MagicMock, patch

import pytest
import redis.exceptions

from routes.admin import (
    _LOGIN_LOCKOUT_SECONDS,
    _LOGIN_MAX_ATTEMPTS,
    _cleanup_stale_entries,
    _clear_attempts,
    _is_locked_out,
    _is_locked_out_memory,
    _login_attempts_memory,
    _memory_lock,
    _record_failed_attempt,
    _record_failed_attempt_memory,
)


@pytest.fixture(autouse=True)
def _reset_attempts(mock_redis_with_eval):
    """Clear in-memory login attempts and Redis lockout data between tests."""
    mock_redis_with_eval._store.clear()
    with _memory_lock:
        _login_attempts_memory.clear()
    with patch("routes.admin._get_redis", return_value=mock_redis_with_eval):
        yield
    mock_redis_with_eval._store.clear()
    with _memory_lock:
        _login_attempts_memory.clear()


class TestMemoryFallback:
    def test_no_lockout_initially(self):
        assert not _is_locked_out_memory("1.2.3.4")

    def test_lockout_after_max_attempts(self):
        ip = "10.0.0.1"
        for _ in range(_LOGIN_MAX_ATTEMPTS):
            _record_failed_attempt_memory(ip)
        assert _is_locked_out_memory(ip)

    def test_no_lockout_below_max(self):
        ip = "10.0.0.2"
        for _ in range(_LOGIN_MAX_ATTEMPTS - 1):
            _record_failed_attempt_memory(ip)
        assert not _is_locked_out_memory(ip)

    def test_lockout_releases_after_timeout(self):
        ip = "10.0.0.3"
        for _ in range(_LOGIN_MAX_ATTEMPTS):
            _record_failed_attempt_memory(ip)
        assert _is_locked_out_memory(ip)

        # Simulate time passing by modifying the stored timestamp
        with _memory_lock:
            count, _ = _login_attempts_memory[ip]
            _login_attempts_memory[ip] = (
                count,
                time.monotonic() - _LOGIN_LOCKOUT_SECONDS - 1,
            )
        assert not _is_locked_out_memory(ip)

    def test_clear_attempts_resets(self):
        ip = "10.0.0.4"
        for _ in range(_LOGIN_MAX_ATTEMPTS):
            _record_failed_attempt_memory(ip)
        assert _is_locked_out_memory(ip)

        _clear_attempts(ip)
        assert not _is_locked_out_memory(ip)

    def test_different_ips_independent(self):
        ip1 = "10.0.0.5"
        ip2 = "10.0.0.6"
        for _ in range(_LOGIN_MAX_ATTEMPTS):
            _record_failed_attempt_memory(ip1)
        assert _is_locked_out_memory(ip1)
        assert not _is_locked_out_memory(ip2)

    def test_cleanup_stale_entries(self):
        ip = "10.0.0.7"
        _record_failed_attempt_memory(ip)
        with _memory_lock:
            count, _ = _login_attempts_memory[ip]
            _login_attempts_memory[ip] = (
                count,
                time.monotonic() - _LOGIN_LOCKOUT_SECONDS - 1,
            )
        _cleanup_stale_entries()
        assert ip not in _login_attempts_memory

    def test_cleanup_evicts_oldest_when_over_limit(self):
        for i in range(1005):
            ip = f"10.0.{i // 256}.{i % 256}"
            _record_failed_attempt_memory(ip)
        _cleanup_stale_entries()
        with _memory_lock:
            assert len(_login_attempts_memory) <= 1000


class TestRedisLockout:
    @patch("routes.admin._get_redis")
    def test_redis_lockout_check(self, mock_get_redis):
        mock_redis = MagicMock()
        mock_redis.hgetall.return_value = {b"count": str(_LOGIN_MAX_ATTEMPTS).encode()}
        mock_get_redis.return_value = mock_redis

        assert _is_locked_out("1.2.3.4")

    @patch("routes.admin._get_redis")
    def test_redis_no_lockout(self, mock_get_redis):
        mock_redis = MagicMock()
        mock_redis.hgetall.return_value = {}
        mock_get_redis.return_value = mock_redis

        assert not _is_locked_out("1.2.3.4")

    @patch("routes.admin._get_redis")
    def test_redis_falls_back_on_error(self, mock_get_redis):
        mock_redis = MagicMock()
        mock_redis.hgetall.side_effect = redis.exceptions.ConnectionError("down")
        mock_get_redis.return_value = mock_redis

        # Should fall back to memory (no attempts recorded, so not locked out)
        assert not _is_locked_out("1.2.3.4")

    @patch("routes.admin._get_redis")
    def test_record_attempt_redis(self, mock_get_redis):
        mock_redis = MagicMock()
        pipe_mock = MagicMock()
        mock_redis.pipeline.return_value = pipe_mock
        mock_get_redis.return_value = mock_redis

        _record_failed_attempt("1.2.3.4")
        pipe_mock.hincrby.assert_called_once()
        pipe_mock.hsetnx.assert_called_once()
        pipe_mock.expire.assert_called_once()
        pipe_mock.execute.assert_called_once()

    @patch("routes.admin._get_redis")
    def test_record_attempt_falls_back_on_error(self, mock_get_redis):
        mock_redis = MagicMock()
        mock_redis.pipeline.side_effect = redis.exceptions.ConnectionError("down")
        mock_get_redis.return_value = mock_redis

        _record_failed_attempt("1.2.3.4")
        with _memory_lock:
            assert "1.2.3.4" in _login_attempts_memory

    @patch("routes.admin._get_redis")
    def test_clear_attempts_both_redis_and_memory(self, mock_get_redis):
        mock_redis = MagicMock()
        mock_get_redis.return_value = mock_redis

        _record_failed_attempt_memory("1.2.3.4")
        _clear_attempts("1.2.3.4")

        mock_redis.delete.assert_called_once()
        with _memory_lock:
            assert "1.2.3.4" not in _login_attempts_memory


class TestLoginEndpoint:
    def test_login_page_get(self, client):
        response = client.get("/admin/login")
        assert response.status_code == 200

    def test_login_wrong_password(self, client, app):
        app.config["ADMIN_PASSWORD"] = "scrypt:dummy:hash:for:testing"
        with patch("routes.admin.auth._verify_password", return_value=False):
            response = client.post("/admin/login", data={"password": "wrong"})
        assert response.status_code == 200  # Re-renders login page with error

    def test_login_lockout_after_max_attempts(self, client, app, mock_redis_with_eval):
        app.config["ADMIN_PASSWORD"] = "scrypt:dummy:hash:for:testing"
        with patch("routes.admin.auth._verify_password", return_value=False):
            for _ in range(_LOGIN_MAX_ATTEMPTS):
                client.post("/admin/login", data={"password": "wrong"})
            response = client.post("/admin/login", data={"password": "wrong"})
        assert response.status_code == 429

    def test_successful_login_clears_attempts(self, client, app):
        app.config["ADMIN_PASSWORD"] = "scrypt:dummy:hash:for:testing"
        # Stay below the lockout threshold.
        with patch("routes.admin.auth._verify_password", return_value=False):
            for _ in range(2):
                client.post("/admin/login", data={"password": "wrong"})

        with patch("routes.admin.auth._verify_password", return_value=True):
            response = client.post(
                "/admin/login", data={"password": "correct"}, follow_redirects=False
            )
        assert response.status_code == 302

    def test_logout(self, client):
        with client.session_transaction() as sess:
            sess["admin"] = True
        response = client.post("/admin/logout", follow_redirects=False)
        assert response.status_code == 302


def test_process_admin_password_overrides_empty_shared_config(monkeypatch):
    """An empty shared-config placeholder must not disable env-configured admin auth."""
    import config as app_config
    from app import create_app

    password_hash = "scrypt:32768:8:1$test-salt$test-hash"
    monkeypatch.setenv("ADMIN_PASSWORD", password_hash)
    monkeypatch.setattr(app_config.TestingConfig, "ADMIN_PASSWORD", "")
    monkeypatch.setattr(
        app_config,
        "load_from_shared_loader",
        lambda: {"ADMIN_PASSWORD": "", "SESSION_COOKIE_SECURE": True},
    )

    app = create_app("testing")
    assert app.config["ADMIN_PASSWORD"] == password_hash
    assert app.config["SESSION_COOKIE_SECURE"] is False
    login_response = app.test_client().get("/admin/login")
    assert "Secure" not in login_response.headers.get("Set-Cookie", "")


class TestTwoFactorSetupQr:
    def test_setup_page_embeds_a_namespaced_svg_qr_code(self, auth_client):
        import base64
        import re
        import xml.etree.ElementTree as ET

        from extensions import db
        from models import AdminUser

        db.session.add(AdminUser(username="admin", password_hash="x"))
        db.session.commit()

        response = auth_client.get("/admin/setup-2fa")

        assert response.status_code == 200
        html = response.get_data(as_text=True)
        match = re.search(r'src="data:image/svg\+xml;base64,([^"]+)"', html)
        assert match, "setup page did not embed a data URI QR code"
        svg = base64.b64decode(match.group(1)).decode("utf-8")
        assert 'xmlns="http://www.w3.org/2000/svg"' in svg
        root = ET.fromstring(svg)
        assert root.tag == "{http://www.w3.org/2000/svg}svg"


class TestAdminLockoutAndSessions:
    def test_lockout_blocks_password_verification(self, client, app, mock_redis_with_eval):
        app.config["ADMIN_PASSWORD"] = "scrypt:dummy:hash:for:testing"
        with patch("routes.admin.auth._verify_password", return_value=False):
            for _ in range(_LOGIN_MAX_ATTEMPTS):
                client.post("/admin/login", data={"password": "wrong"})
        with patch("routes.admin.auth._verify_password", return_value=True) as verifier:
            response = client.post("/admin/login", data={"password": "correct"})
        assert response.status_code == 429
        verifier.assert_not_called()
        with client.session_transaction() as sess:
            assert "admin" not in sess

    def test_pending_2fa_login_clears_prior_session(self, client, app):
        from extensions import db
        from models import AdminUser

        app.config["ADMIN_PASSWORD"] = "scrypt:dummy:hash:for:testing"
        with app.app_context():
            db.session.add(
                AdminUser(username="admin", password_hash="x", totp_enabled=True, totp_secret="SECRET")
            )
            db.session.commit()
        with client.session_transaction() as sess:
            sess["stale"] = "value"
        with patch("routes.admin.auth._verify_password", return_value=True):
            response = client.post(
                "/admin/login", data={"password": "correct"}, headers={"User-Agent": "TestBrowser/1.0"}
            )
        assert response.status_code == 302
        with client.session_transaction() as sess:
            assert sess.get("partial_login") is True
            assert "stale" not in sess
            assert sess.get("ip")
            assert sess.get("user_agent") == "TestBrowser/1.0"

    def test_verify_2fa_preserves_ip_and_user_agent(self, client, app):
        from extensions import db
        from models import AdminUser

        with app.app_context():
            db.session.add(
                AdminUser(username="admin", password_hash="x", totp_enabled=True, totp_secret="SECRET")
            )
            db.session.commit()
        with client.session_transaction() as sess:
            sess["partial_login"] = True
            sess["ip"] = "203.0.113.7"
            sess["user_agent"] = "TestBrowser/1.0"
        with patch("routes.admin.auth.verify_token", return_value=True):
            response = client.post("/admin/verify-2fa", data={"token": "123456"})
        assert response.status_code == 302
        with client.session_transaction() as sess:
            assert sess["admin"] is True
            assert sess["ip"] == "203.0.113.7"
            assert sess["user_agent"] == "TestBrowser/1.0"

    def test_invalid_backup_code_error_is_not_overwritten(self, client, app):
        from extensions import db
        from models import AdminUser

        with app.app_context():
            db.session.add(
                AdminUser(
                    username="admin",
                    password_hash="x",
                    totp_enabled=True,
                    totp_secret="SECRET",
                    backup_codes=["code"],
                )
            )
            db.session.commit()
        with client.session_transaction() as sess:
            sess["partial_login"] = True
        with (
            patch("routes.admin.auth.verify_token", return_value=False),
            patch("routes.admin.auth.verify_backup_code", return_value=False),
        ):
            response = client.post(
                "/admin/verify-2fa", data={"token": "bad", "backup_code": "wrong"}
            )
        html = response.get_data(as_text=True)
        assert "Invalid backup code" in html
        assert "Invalid 2FA token" not in html

    def test_logout_clears_all_session_keys(self, client, app):
        with client.session_transaction() as sess:
            sess["admin"] = True
            sess["ip"] = "1.2.3.4"
            sess["user_agent"] = "TestBrowser/1.0"
            sess["partial_login"] = True
        response = client.post("/admin/logout")
        assert response.status_code == 302
        with client.session_transaction() as sess:
            assert dict(sess) == {}


class TestSafeRedirectUrl:
    def test_rejects_backslash_and_control_characters(self, app):
        from routes.admin.auth import _safe_redirect_url

        with app.test_request_context("/admin/login"):
            dashboard = _safe_redirect_url("")
            assert _safe_redirect_url("/admin/articles") == "/admin/articles"
            for target in ("/\\evil.com", "/\t/evil.com", "//evil.com", "https://evil.com", "admin"):
                assert _safe_redirect_url(target) == dashboard
