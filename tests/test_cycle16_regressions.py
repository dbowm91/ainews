"""Regression tests for cycle 16 confirmed defects."""

from __future__ import annotations

import contextvars
import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock, patch

import pytest
import requests

from ainews_config.paths import PathProvenance, ResolvedPath, ResolvedPaths


@pytest.fixture
def backup_paths(tmp_path):
    config_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    state_dir = tmp_path / "state"
    backup_dir = tmp_path / "backups"
    app_dir = tmp_path / "app"
    for directory in (config_dir, data_dir, state_dir, backup_dir, app_dir):
        directory.mkdir(parents=True, exist_ok=True)

    env_file = config_dir / ".env"
    env_file.write_text("SECRET_KEY=test-secret-key-12345\nADMIN_PASSWORD=admin123\n")
    env_file.chmod(0o600)

    providers_file = config_dir / "providers.yaml"
    providers_file.write_text("providers:\n  ollama:\n    type: ollama\n    enabled: true\n")
    pipeline_file = config_dir / "pipeline.yaml"
    pipeline_file.write_text("pipeline:\n  selector:\n    provider: ollama\n")
    sources_file = config_dir / "sources.yaml"
    sources_file.write_text("sources: []\n")
    topics_file = config_dir / "topics.yaml"
    topics_file.write_text("topics: []\n")

    db_file = data_dir / "ainews.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        "CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) NOT NULL)"
    )
    conn.execute("INSERT INTO alembic_version (version_num) VALUES ('036')")
    conn.execute("CREATE TABLE IF NOT EXISTS articles (id INTEGER PRIMARY KEY, title TEXT)")
    conn.commit()
    conn.close()

    meta_file = config_dir / "install-metadata.json"
    meta_file.write_text(
        json.dumps(
            {
                "version": "1.4.0",
                "installed_at": "2026-07-15T00:00:00Z",
                "install_type": "development",
            }
        )
    )

    def _rp(path: Path) -> ResolvedPath:
        return ResolvedPath(
            path=path,
            provenance=PathProvenance.DEVELOPMENT,
            exists=path.exists(),
            is_writable=True,
        )

    return ResolvedPaths(
        app_dir=_rp(app_dir),
        config_dir=_rp(config_dir),
        data_dir=_rp(data_dir),
        state_dir=_rp(state_dir),
        backup_dir=_rp(backup_dir),
        env_file=_rp(env_file),
        providers_file=_rp(providers_file),
        pipeline_file=_rp(pipeline_file),
        sources_file=_rp(sources_file),
        topics_file=_rp(topics_file),
        database_file=_rp(db_file),
        install_metadata_file=_rp(meta_file),
        transaction_lock=_rp(state_dir / "transaction.lock"),
        transaction_staging=_rp(state_dir / "staging"),
    )


def _make_api_adapter(**config_overrides):
    from adapters.api import APIAdapter
    from schemas.source import SourceConfig

    config = {
        "list_url": "https://api.example.com/items",
        "list_method": "json_array",
        "max_items": 50,
        "request_timeout": 10,
        "user_agent": "TestBot/1.0",
        "pagination": {"type": "none"},
    }
    config.update(config_overrides)
    source = SourceConfig(
        id="cycle16_api",
        name="Cycle 16 API",
        type="api",
        enabled=True,
        schedule_minutes=30,
        config=config,
    )
    adapter = APIAdapter(source)
    adapter._session = MagicMock()
    return adapter


def _mock_api_response(json_data):
    response = MagicMock()
    response.json.return_value = json_data
    response.status_code = 200
    response.ok = True
    response.raise_for_status = MagicMock()
    return response


def _redirect_request(url, target, headers=None, cookies=None):
    from utils.pinned_http import prepare_redirect_request

    request = requests.Request("GET", url, headers=headers or {}).prepare()
    response = requests.Response()
    response.status_code = 302
    response.url = url
    response.headers["Location"] = target
    for name, value in (cookies or {}).items():
        response.cookies.set(name, value)
    return prepare_redirect_request(request, response, target)


class TestApiPaginationOrigin:
    def test_cross_origin_next_link_stops_without_sending_credentials(self):
        adapter = _make_api_adapter(
            list_method="json_object_items",
            list_items_path="$.items",
            api_key="SECRET",
            pagination={
                "enabled": True,
                "type": "next_link",
                "next_link_selector": "$.next",
                "max_pages": 3,
            },
        )
        adapter._session.get.return_value = _mock_api_response(
            {"items": [{"id": 1}], "next": "https://evil.example/steal"}
        )
        with patch("adapters.api.validate_url_safe"):
            items = adapter.fetch()
        assert items == [{"id": 1}]
        assert adapter._session.get.call_count == 1
        called = adapter._session.get.call_args
        assert called.args[0] == "https://api.example.com/items"
        assert called.kwargs["headers"]["Authorization"] == "Bearer SECRET"

    def test_same_origin_relative_next_link_is_followed(self):
        adapter = _make_api_adapter(
            list_method="json_object_items",
            list_items_path="$.items",
            pagination={
                "enabled": True,
                "type": "next_link",
                "next_link_selector": "$.next",
                "max_pages": 3,
            },
        )
        adapter._session.get.side_effect = [
            _mock_api_response({"items": [{"id": 1}], "next": "?page=2"}),
            _mock_api_response({"items": [{"id": 2}], "next": None}),
        ]
        with patch("adapters.api.validate_url_safe"):
            items = adapter.fetch()
        assert len(items) == 2
        urls = [call.args[0] for call in adapter._session.get.call_args_list]
        assert urls == [
            "https://api.example.com/items",
            "https://api.example.com/items?page=2",
        ]

    def test_default_port_matches_same_origin(self):
        adapter = _make_api_adapter(
            list_method="json_object_items",
            list_items_path="$.items",
            pagination={
                "enabled": True,
                "type": "next_link",
                "next_link_selector": "$.next",
                "max_pages": 3,
            },
        )
        adapter._session.get.side_effect = [
            _mock_api_response(
                {"items": [{"id": 1}], "next": "https://api.example.com:443/items?page=2"}
            ),
            _mock_api_response({"items": [{"id": 2}], "next": None}),
        ]
        with patch("adapters.api.validate_url_safe"):
            items = adapter.fetch()
        assert len(items) == 2
        assert adapter._session.get.call_count == 2


class TestRedirectHeaderScoping:
    def test_cross_host_strips_auth_like_headers_case_insensitively(self):
        prepared = _redirect_request(
            "https://api.example.com/a",
            "https://cdn.other.example/items",
            headers={
                "Authorization": "Bearer secret",
                "Proxy-Authorization": "Basic abc",
                "Cookie": "session=abc",
                "X-Api-Key": "Bearer SECRET",
                "X-Auth-Token": "token-value",
                "X-Session-Id": "sess",
                "X-Custom-Secret": "secret",
                "X-Signature": "sig",
                "X-Password": "pw",
                "X-Credential": "cred",
                "X-Bearer": "Bearer value",
                "X-Test": "yes",
            },
        )
        names = {key.lower() for key in prepared.headers}
        for header in (
            "authorization",
            "proxy-authorization",
            "cookie",
            "x-api-key",
            "x-auth-token",
            "x-session-id",
            "x-custom-secret",
            "x-signature",
            "x-password",
            "x-credential",
            "x-bearer",
        ):
            assert header not in names
        assert prepared.headers["X-Test"] == "yes"

    def test_same_origin_preserves_custom_auth_headers(self):
        prepared = _redirect_request(
            "https://api.example.com/a",
            "https://api.example.com/b",
            headers={"X-Api-Key": "Bearer SECRET", "Cookie": "sid=old"},
        )
        assert prepared.headers["X-Api-Key"] == "Bearer SECRET"
        assert "sid=old" in prepared.headers["Cookie"]


class TestRedirectCookieMerge:
    def test_same_origin_redirect_merges_new_cookies_with_existing_cookie(self):
        prepared = _redirect_request(
            "https://example.com/a",
            "https://example.com/b",
            headers={"Cookie": "session=abc"},
            cookies={"newcookie": "1"},
        )
        cookie = prepared.headers.get("Cookie", "")
        assert "session=abc" in cookie
        assert "newcookie=1" in cookie

    def test_new_cookie_value_overrides_same_name_old_value(self):
        prepared = _redirect_request(
            "https://example.com/a",
            "https://example.com/b",
            headers={"Cookie": "session=abc; keep=1"},
            cookies={"session": "new"},
        )
        assert prepared.headers.get("Cookie") == "session=new; keep=1"

    def test_cross_origin_redirect_still_drops_cookies(self):
        prepared = _redirect_request(
            "https://example.com/a",
            "https://other.example/b",
            headers={"Cookie": "session=abc"},
            cookies={"newcookie": "1"},
        )
        assert prepared.headers.get("Cookie") is None


class TestApiTimestampGuards:
    def test_parse_item_handles_infinite_and_huge_timestamps(self):
        adapter = _make_api_adapter()
        for value in ("inf", 1e20):
            item = adapter.parse_item({"id": 1, "title": "Hello", "time": value})
            assert item is not None
            assert item.published_at is None
        good = adapter.parse_item({"id": 2, "title": "Good", "time": 1700000000})
        assert good is not None
        assert good.published_at == datetime.fromtimestamp(1700000000, tz=timezone.utc)

    def test_fetch_and_parse_keeps_valid_items_when_timestamp_overflows(self):
        adapter = _make_api_adapter()
        adapter.fetch = MagicMock(
            return_value=[
                {"id": 1, "title": "Good One", "time": 1700000000},
                {"id": 2, "title": "Bad Time", "time": "inf"},
                {"id": 3, "title": "Good Two", "time": 1700000100},
            ]
        )
        items = adapter.fetch_and_parse()
        assert [item.external_id for item in items] == ["1", "2", "3"]
        assert items[1].published_at is None

    def test_base_fetch_and_parse_catches_overflow_error(self):
        adapter = _make_api_adapter()
        adapter.fetch = MagicMock(return_value=[{"id": 1, "title": "Bad"}])
        adapter.parse_item = MagicMock(side_effect=OverflowError("timestamp out of range"))
        assert adapter.fetch_and_parse() == []


class TestWebListingResolution:
    def _adapter(self, monkeypatch):
        from adapters.web import WebAdapter
        from schemas.source import SourceConfig

        config = {
            "base_url": "https://news.example.com",
            "listing_url": "https://news.example.com/blog/",
            "listing": {
                "card_selector": "article",
                "link_selector": "a",
                "pagination": {
                    "enabled": True,
                    "type": "next_link",
                    "next_link_selector": "a.next",
                    "max_pages": 3,
                },
            },
            "article": {},
        }
        return WebAdapter(
            SourceConfig(id="web", name="Web", type="web", config=config)
        )

    def test_relative_card_and_next_links_resolve_against_current_page(self, monkeypatch):
        from bs4 import BeautifulSoup

        adapter = self._adapter(monkeypatch)
        first = BeautifulSoup(
            '<article><a href="posts/first">First</a></article>'
            '<a class="next" href="?page=2">Next</a>',
            "lxml",
        )
        second = BeautifulSoup(
            '<article><a href="posts/second">Second</a></article>',
            "lxml",
        )
        requested = []

        def fake_polite(url):
            requested.append(url)
            if url == "https://news.example.com/blog/":
                return first
            if url == "https://news.example.com/blog/?page=2":
                return second
            raise AssertionError(f"unexpected URL: {url}")

        monkeypatch.setattr(adapter, "_polite_get", fake_polite)
        urls = adapter._scrape_listing("https://news.example.com/blog/")
        assert urls == [
            "https://news.example.com/blog/posts/first",
            "https://news.example.com/blog/posts/second",
        ]
        assert requested == [
            "https://news.example.com/blog/",
            "https://news.example.com/blog/?page=2",
        ]


class TestCppTopicPattern:
    def test_adapter_classifies_cpp_as_programming(self):
        from adapters.base import _classify_topics

        assert "programming" in _classify_topics("A story about C++")

    def test_trend_detector_classifies_cpp_as_programming(self):
        from services.trend_detector import classify

        assert "programming" in classify("C++ performance tips")


class TestToastStaticContract:
    def _source(self):
        root = Path(__file__).resolve().parent.parent
        return (root / "static" / "js" / "toast.js").read_text(encoding="utf-8")

    def test_htmx_error_handler_uses_existing_event_fields(self):
        source = self._source()
        assert "requestBody" not in source
        assert "detail.status" not in source
        assert "detail.statusText" not in source
        assert "data-hx" not in source
        assert "htmx.process" not in source
        assert "xhr.status" in source
        assert "xhr.statusText" in source
        assert "detail.pathInfo.requestPath" in source

    def test_retry_uses_htmx_ajax_with_request_values(self):
        source = self._source()
        assert "htmx.ajax(" in source
        assert "requestConfig.formData" in source
        assert "requestConfig.parameters" in source
        assert "target: detail.target" in source


class TestBackupRetentionOrdering:
    def _write_backup(self, backup_paths, name, total_size, age_days):
        directory = backup_paths.backup_dir.path / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "manifest.json").write_text(
            json.dumps({"backup_id": name, "total_size": total_size})
        )
        stamp = time.time() - age_days * 86400
        os.utime(directory, (stamp, stamp))

    def test_all_expired_backups_keep_newest_and_delete_older(self, backup_paths):
        from ainews_config.backup import prune_backups

        old = "2026-01-01T000000Z-1.4.0"
        new = "2026-06-01T000000Z-1.4.0"
        self._write_backup(backup_paths, old, 100, 200)
        self._write_backup(backup_paths, new, 100, 10)

        result = prune_backups(
            backup_paths, max_count=10, max_age_days=1, dry_run=True
        )
        assert result.kept == [new]
        assert result.deleted == [old]

    def test_total_bytes_budget_prefers_newer_candidates(self, backup_paths):
        from ainews_config.backup import prune_backups

        old = "2026-01-01T000000Z-1.4.0"
        mid = "2026-03-01T000000Z-1.4.0"
        new = "2026-06-01T000000Z-1.4.0"
        self._write_backup(backup_paths, old, 100, 300)
        self._write_backup(backup_paths, mid, 100, 200)
        self._write_backup(backup_paths, new, 100, 100)

        result = prune_backups(
            backup_paths,
            max_count=100,
            max_age_days=0,
            max_total_bytes=200,
            dry_run=True,
        )
        assert set(result.kept) == {mid, new}
        assert result.deleted == [old]


class TestRestoreLifecycleRecovery:
    def _prepare_backup(self, backup_paths, monkeypatch):
        from ainews_config.backup import create_backup

        monkeypatch.setattr(
            "ainews_config.backup._get_application_version", lambda: "1.4.0"
        )
        return create_backup(backup_paths)

    def test_lock_busy_does_not_stop_services(self, backup_paths, monkeypatch):
        import fcntl

        from ainews_config.backup import BackupError, restore_backup

        manifest = self._prepare_backup(backup_paths, monkeypatch)
        calls = []

        class Lifecycle:
            def stop_services(self):
                calls.append("stop")
                return True

            def start_services(self, timeout=120):
                calls.append("start")
                return True

            def check_health(self, timeout=10):
                calls.append("health")
                return True

        lock_path = backup_paths.state_dir.path / "restore.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with pytest.raises(BackupError) as exc_info:
                restore_backup(backup_paths, manifest.backup_id, lifecycle=Lifecycle())
            assert exc_info.value.code == "LOCK_BUSY"
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        assert calls == []

    def test_failure_after_stop_restarts_services(self, backup_paths, monkeypatch):
        from ainews_config.backup import RestoreError, restore_backup

        manifest = self._prepare_backup(backup_paths, monkeypatch)
        calls = []

        class Lifecycle:
            def stop_services(self):
                calls.append("stop")
                return True

            def start_services(self, timeout=120):
                calls.append("start")
                return True

            def check_health(self, timeout=10):
                calls.append("health")
                return True

        with patch(
            "ainews_config.backup._validate_staged_files",
            side_effect=RestoreError(message="staged invalid", code="RESTORE_FAILED"),
        ):
            with pytest.raises(RestoreError):
                restore_backup(backup_paths, manifest.backup_id, lifecycle=Lifecycle())
        assert calls == ["stop", "start"]

    def test_health_failure_with_failed_rollback_restarts_services(
        self, backup_paths, monkeypatch
    ):
        from ainews_config.backup import RestoreError, restore_backup

        manifest = self._prepare_backup(backup_paths, monkeypatch)
        calls = []

        class Lifecycle:
            def stop_services(self):
                calls.append("stop")
                return True

            def start_services(self, timeout=120):
                calls.append("start")
                return True

            def check_health(self, timeout=10):
                calls.append("health")
                return False

        with patch("ainews_config.backup._rollback_restore", return_value=False):
            with pytest.raises(RestoreError) as exc_info:
                restore_backup(backup_paths, manifest.backup_id, lifecycle=Lifecycle())
        assert exc_info.value.code == "HEALTH_CHECK_FAILED"
        assert calls[-1] == "start"
        assert "stop" in calls


def _create_memory_pair(app):
    from extensions import db
    from models import MemoryItem

    with app.app_context():
        db.create_all()
        first = MemoryItem(
            id=1,
            owner_category="ai",
            item_type="observation",
            text="First memory item.",
            importance=2,
            status="active",
            fingerprint="cycle16-memory-1",
        )
        second = MemoryItem(
            id=2,
            owner_category="ai",
            item_type="observation",
            text="Second memory item.",
            importance=2,
            status="active",
            fingerprint="cycle16-memory-2",
        )
        db.session.add_all([first, second])
        db.session.commit()
        return first.id, second.id


class TestAdminJsonValidation:
    @pytest.mark.parametrize("stage", [["select"], {"name": "select"}])
    def test_replay_rejects_non_string_stage(self, auth_client, app, create_article, stage):
        from extensions import db

        app.config["PROPAGATE_EXCEPTIONS"] = False
        with app.app_context():
            article = create_article(pipeline_status="done")
            db.session.commit()
            article_id = article.id
        response = auth_client.post(
            f"/api/v1/articles/{article_id}/pipeline/replay",
            json={"stage": stage},
        )
        assert response.status_code == 400
        assert "Invalid stage" in response.get_json()["error"]

    @pytest.mark.parametrize("stage", [["select"], {"name": "select"}])
    def test_trigger_rejects_non_string_stage(self, auth_client, app, create_article, stage):
        from extensions import db

        app.config["PROPAGATE_EXCEPTIONS"] = False
        with app.app_context():
            article = create_article(pipeline_status="done")
            db.session.commit()
            article_id = article.id
        response = auth_client.post(
            f"/api/v1/articles/{article_id}/pipeline",
            json={"stage": stage},
        )
        assert response.status_code == 400
        assert "Invalid stage" in response.get_json()["error"]

    @pytest.mark.parametrize("action", [["pin"], {"name": "pin"}])
    def test_memory_action_rejects_non_string_action(self, auth_client, app, action):
        app.config["PROPAGATE_EXCEPTIONS"] = False
        _first_id, second_id = _create_memory_pair(app)
        response = auth_client.post(
            f"/api/v1/memory/items/{second_id}/action", json={"action": action}
        )
        assert response.status_code == 400
        assert response.get_json()["error"] == "unsupported_action"

    def test_memory_action_rejects_boolean_successor_id(self, auth_client, app):
        from extensions import db
        from models import MemoryItem, MemoryLineage

        app.config["PROPAGATE_EXCEPTIONS"] = False
        first_id, second_id = _create_memory_pair(app)
        response = auth_client.post(
            f"/api/v1/memory/items/{second_id}/action",
            json={
                "action": "supersede",
                "reason": "superseded by newer evidence",
                "successor_id": True,
            },
        )
        assert response.status_code == 400
        assert response.get_json()["error"] == "valid_same_category_successor_required"
        with app.app_context():
            db.session.expire_all()
            assert db.session.get(MemoryItem, second_id).status == "active"
            assert db.session.query(MemoryLineage).count() == 0

        accepted = auth_client.post(
            f"/api/v1/memory/items/{second_id}/action",
            json={
                "action": "supersede",
                "reason": "superseded by newer evidence",
                "successor_id": first_id,
            },
        )
        assert accepted.status_code == 200

    @pytest.mark.parametrize(
        "payload",
        [
            {"batch_size": []},
            {"batch_size": "abc"},
            {"batch_size": True},
            {"offset": "abc"},
            {"offset": {"a": 1}},
            {"offset": True},
        ],
    )
    def test_backfill_preview_rejects_invalid_pagination(self, auth_client, app, payload):
        app.config["PROPAGATE_EXCEPTIONS"] = False
        response = auth_client.post("/api/v1/memory/backfill-preview", json=payload)
        assert response.status_code == 400
        assert response.get_json()["error"] == "invalid_pagination"

    def test_backfill_preview_accepts_integer_pagination(self, auth_client, app):
        from extensions import db

        with app.app_context():
            db.create_all()
        response = auth_client.post(
            "/api/v1/memory/backfill-preview", json={"batch_size": 10, "offset": 0}
        )
        assert response.status_code == 200

    def test_article_edit_form_handles_none_columns_when_omitted(self, monkeypatch):
        import routes.admin.articles as route

        monkeypatch.setattr(route, "_admin_categories", lambda: ["ai"])
        article = SimpleNamespace(
            category=None,
            pipeline_status=None,
            last_error=None,
            impact_score=40,
        )
        _fa, category, status = route._process_edit_form(
            article, {"headline": "Updated"}, {}
        )
        assert category == ""
        assert status == ""
        assert article.category is None
        assert article.pipeline_status is None

    def test_article_edit_form_preserves_explicit_empty_values(self, monkeypatch):
        import routes.admin.articles as route

        monkeypatch.setattr(route, "_admin_categories", lambda: ["ai"])
        article = SimpleNamespace(
            category="ai",
            pipeline_status="review",
            last_error=None,
            impact_score=40,
        )
        _fa, category, status = route._process_edit_form(
            article, {"headline": "Updated", "category": "", "pipeline_status": ""}, {}
        )
        assert category == ""
        assert status == ""
        assert article.category == "ai"
        assert article.pipeline_status == "review"


class TestCrawlTaskSourceFailure:
    def test_source_lookup_failure_returns_error_dict(self, app):
        from sqlalchemy.exc import SQLAlchemyError

        from models import Source
        from tasks.crawl import crawl_source

        mock_redis = MagicMock()
        mock_redis.register_script.return_value = MagicMock(return_value=2)
        release_lock = MagicMock()
        record_failure = MagicMock()
        cfg = {
            "id": "src_probe",
            "name": "Probe",
            "type": "rss",
            "config": {"feed_url": "https://example.com/feed"},
            "schedule_minutes": 5,
        }
        with app.app_context():
            with (
                patch("extensions.get_redis", return_value=mock_redis),
                patch(
                    "services.pipeline_cancellation.is_pipeline_run_cancelled",
                    lambda _run_id: False,
                ),
                patch.object(
                    Source,
                    "query",
                    new_callable=PropertyMock,
                    side_effect=SQLAlchemyError("db down"),
                ),
                patch("services.redis_utils.release_lock", release_lock),
                patch("services.crawling.record_crawl_failure", record_failure),
            ):
                result = crawl_source.__wrapped__(cfg, 1)
        assert result == {"source_id": "src_probe", "error": "db down"}
        record_failure.assert_not_called()
        release_lock.assert_called_once()


class TestSearchQueryLogging:
    def test_log_search_query_inserts_from_contextless_worker(self, app, monkeypatch):
        from extensions import db
        from models import SearchQuery
        from services import article as article_module

        captured = []

        class ContextlessExecutor:
            def submit(self, fn):
                def run():
                    try:
                        contextvars.Context().run(fn)
                    except Exception as exc:  # noqa: BLE001
                        captured.append(exc)

                worker = threading.Thread(target=run)
                worker.start()
                worker.join()

        monkeypatch.setattr(article_module, "_search_logger", ContextlessExecutor())
        with app.app_context():
            db.create_all()
            db.session.query(SearchQuery).delete()
            db.session.commit()
            article_module._log_search_query("cycle16 unique query", 7)
            db.session.expire_all()
            rows = (
                db.session.query(SearchQuery)
                .filter_by(query="cycle16 unique query")
                .all()
            )
        assert captured == []
        assert len(rows) == 1
        assert rows[0].results_count == 7

    def test_log_search_query_without_app_context_skips_submission(self, monkeypatch):
        from services import article as article_module

        submitted = []

        class RecordingExecutor:
            def submit(self, fn):
                submitted.append(fn)

        monkeypatch.setattr(article_module, "_search_logger", RecordingExecutor())
        contextvars.Context().run(article_module._log_search_query, "no context", 1)
        assert submitted == []


class TestSearchTotals:
    def test_fts_total_is_not_page_length(self, app):
        from sqlalchemy import text

        from extensions import db
        from services.search.hybrid import search_articles
        from tests.factories import create_article, create_source

        with app.app_context():
            db.create_all()
            source = create_source(source_key="cycle16_total", name="Total Probe")
            articles = [
                create_article(
                    source=source,
                    original_title=f"needle result {index}",
                    category="ai",
                    published_at=datetime.now(timezone.utc),
                )
                for index in range(3)
            ]
            other = create_article(
                source=source,
                original_title="needle other category",
                category="other",
                published_at=datetime.now(timezone.utc),
            )
            db.session.commit()
            db.session.execute(text("DROP TABLE IF EXISTS articles_fts"))
            db.session.execute(
                text("CREATE VIRTUAL TABLE articles_fts USING fts5(headline, tldr, body)")
            )
            for article in [*articles, other]:
                db.session.execute(
                    text(
                        "INSERT INTO articles_fts(rowid, headline, tldr, body) "
                        "VALUES (:id, :headline, '', '')"
                    ),
                    {"id": article.id, "headline": article.original_title},
                )
            db.session.commit()

            for page, expected_items in ((1, 2), (2, 1), (3, 0)):
                result = search_articles(
                    "needle", mode="fts", category="ai", page=page, per_page=2
                )
                assert result.total == 3
                assert len(result.items) == expected_items
            unfiltered = search_articles("needle", mode="fts", per_page=2)
            assert unfiltered.total == 4

    def test_hybrid_total_propagates_from_provider(self):
        from services.search.hybrid import search_articles

        provider = MagicMock()
        provider.hybrid_search_page.return_value = (
            [
                {
                    "id": 1,
                    "fts_rank": 0.5,
                    "vector_score": 0.0,
                    "combined_score": 0.3,
                }
            ],
            9,
        )
        with (
            patch("services.search.hybrid.SENTENCE_TRANSFORMERS_AVAILABLE", False),
            patch(
                "services.search.hybrid.get_db_search_provider",
                return_value=provider,
            ),
        ):
            result = search_articles("test", mode="hybrid", page=1, per_page=2)
        assert result.total == 9
        assert len(result.items) == 1
