"""Regression tests for cycle 11 confirmed defects."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests
from pydantic import ValidationError
from typer.testing import CliRunner

from tests.cli_json import parse_cli_json

runner = CliRunner()


class TestSanitizeHtmlHardening:
    def test_attribute_quote_breakout_is_escaped(self):
        from utils.text import sanitize_html

        result = sanitize_html('<div title="&quot; onmouseover=&quot;alert(1)">x</div>')

        assert 'onmouseover="' not in result
        assert "&quot; onmouseover=&quot;" in result

    def test_encoded_text_is_re_escaped(self):
        from utils.text import sanitize_html

        result = sanitize_html("&lt;script&gt;alert(1)&lt;/script&gt;")

        assert "<script>" not in result
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in result

    def test_control_character_scheme_is_rejected(self):
        from utils.text import sanitize_html

        result = sanitize_html('<a href="java&#10;script:alert(1)">link</a>')

        assert "href" not in result
        assert "javascript" not in result.lower()

    def test_arbitrary_event_handler_is_stripped(self):
        from utils.text import sanitize_html

        result = sanitize_html('<div ontoggle="alert(1)">x</div>')

        assert "ontoggle" not in result
        assert "x" in result


class TestPinnedHttpRedirectAndHost:
    @staticmethod
    def _redirect_request(url: str, redirect_url: str, status_code: int = 302):
        from utils.pinned_http import prepare_redirect_request

        req = requests.Request(
            "GET", url,
            headers={"Authorization": "Bearer secret", "Cookie": "sid=old"},
        ).prepare()
        resp = requests.Response()
        resp.status_code = status_code
        resp.url = url
        resp.headers["Location"] = redirect_url
        resp.cookies.set("fresh", "1")
        prepared = prepare_redirect_request(req, resp, redirect_url)
        return prepared

    def test_scheme_downgrade_strips_credentials_and_cookies(self):
        prepared = self._redirect_request(
            "https://example.com/a", "http://example.com/b",
        )

        assert "Authorization" not in prepared.headers
        assert "Cookie" not in prepared.headers

    def test_port_change_strips_credentials_and_cookies(self):
        prepared = self._redirect_request(
            "https://example.com:8443/a", "https://example.com:9443/b",
        )

        assert "Authorization" not in prepared.headers
        assert "Cookie" not in prepared.headers

    def test_same_origin_preserves_credentials(self):
        prepared = self._redirect_request(
            "https://example.com/a", "https://example.com:443/b",
        )

        assert prepared.headers["Authorization"] == "Bearer secret"
        assert "sid=old" in prepared.headers["Cookie"]

    def test_ipv6_host_header_is_bracketed(self):
        from utils.pinned_http import PinnedIPAdapter

        adapter = PinnedIPAdapter(
            pinned_ip="2001:4860:4860::8888",
            original_host="2001:4860:4860::8888",
            original_port=None,
            scheme="https",
        )
        assert adapter._host_header() == "[2001:4860:4860::8888]"

        adapter_port = PinnedIPAdapter(
            pinned_ip="2001:4860:4860::8888",
            original_host="2001:4860:4860::8888",
            original_port=8443,
            scheme="https",
        )
        assert adapter_port._host_header() == "[2001:4860:4860::8888]:8443"


class TestParseDate:
    def test_iso_numeric_offset_is_preserved(self):
        from utils.datetime import parse_date

        parsed = parse_date("2024-01-15T10:30:00+02:00")

        assert parsed is not None
        assert parsed.utcoffset() == timedelta(hours=2)

    def test_lowercase_z_is_utc(self):
        from utils.datetime import parse_date

        parsed = parse_date("2024-01-15T10:30:00z")

        assert parsed == datetime(2024, 1, 15, 10, 30, tzinfo=timezone.utc)

    def test_naive_email_date_is_normalized_to_utc(self):
        from utils.datetime import parse_date

        parsed = parse_date("Mon, 15 Jan 2024 10:30:00")

        assert parsed is not None
        assert parsed.tzinfo is not None
        assert parsed.utcoffset() == timedelta(0)


class TestEscapePromptData:
    def test_nested_lists_and_dicts_are_escaped(self):
        from utils.text import escape_prompt_data

        data = {"a": [["<script>"]], "b": {"c": [["</tag>"]]}}
        result = escape_prompt_data(data)

        assert result["a"] == [["&lt;script&gt;"]]
        assert result["b"]["c"] == [["&lt;/tag&gt;"]]
        assert data["a"] == [["<script>"]]


class TestRedisConfiguration:
    def test_limiter_uri_applies_password_and_ssl(self, monkeypatch):
        from extensions import _get_limiter_storage_uri

        monkeypatch.setenv("CELERY_BROKER_URL", "redis://alice@redis.example:6380/0")
        monkeypatch.setenv("REDIS_PASSWORD", "p@ss:w/rd")
        monkeypatch.setenv("REDIS_SSL", "true")

        assert _get_limiter_storage_uri() == (
            "rediss://alice:p%40ss%3Aw%2Frd@redis.example:6380/15"
        )

    def test_limiter_uri_brackets_ipv6_host(self, monkeypatch):
        from extensions import _get_limiter_storage_uri

        monkeypatch.setenv("CELERY_BROKER_URL", "redis://[::1]:6379/0")
        monkeypatch.setenv("REDIS_PASSWORD", "secret")
        monkeypatch.delenv("REDIS_SSL", raising=False)

        assert _get_limiter_storage_uri() == "redis://:secret@[::1]:6379/15"

    def test_get_redis_builds_ssl_pool_with_credentials(self, monkeypatch):
        import redis

        from extensions import get_redis, reset_redis

        monkeypatch.setenv("CELERY_BROKER_URL", "redis://alice@redis.example:6380/0")
        monkeypatch.setenv("REDIS_PASSWORD", "p@ss:w/rd")
        monkeypatch.setenv("REDIS_SSL", "true")
        captured = {}
        original_from_url = redis.ConnectionPool.from_url

        def capture(cls, url, **kwargs):
            captured["url"] = url
            captured["kwargs"] = kwargs
            captured["pool"] = original_from_url(url, **kwargs)
            return captured["pool"]

        reset_redis()
        monkeypatch.setattr(redis.ConnectionPool, "from_url", classmethod(capture))
        try:
            get_redis()
            assert captured["url"] == (
                "rediss://alice:p%40ss%3Aw%2Frd@redis.example:6380/0"
            )
            assert "ssl" not in captured["kwargs"]
            assert captured["pool"].make_connection() is not None
        finally:
            reset_redis()

    def test_config_cache_rediss_and_empty_url_fallback(self, monkeypatch):
        import redis

        from services import config_cache as cc

        monkeypatch.setattr(cc, "_cache_instance", None)
        monkeypatch.setenv("CONFIG_CACHE_REDIS_URL", "")
        monkeypatch.setenv("CELERY_BROKER_URL", "rediss://cache.example:6380/0")
        monkeypatch.delenv("REDIS_PASSWORD", raising=False)
        monkeypatch.delenv("CONFIG_CACHE_REDIS_PASSWORD", raising=False)
        monkeypatch.delenv("REDIS_SSL", raising=False)
        captured = {}
        original_from_url = redis.ConnectionPool.from_url

        def capture(cls, url, **kwargs):
            captured["url"] = url
            captured["kwargs"] = kwargs
            captured["pool"] = original_from_url(url, **kwargs)
            return captured["pool"]

        monkeypatch.setattr(redis.ConnectionPool, "from_url", classmethod(capture))
        try:
            cc.get_config_cache()
            assert captured["url"] == "rediss://cache.example:6380/1"
            assert "ssl" not in captured["kwargs"]
            assert captured["pool"].make_connection() is not None
        finally:
            monkeypatch.setattr(cc, "_cache_instance", None)

    def test_config_cache_applies_ssl_and_password(self, monkeypatch):
        import redis

        from services import config_cache as cc

        monkeypatch.setattr(cc, "_cache_instance", None)
        monkeypatch.setenv("CONFIG_CACHE_REDIS_URL", "redis://cache.example:6380/3")
        monkeypatch.setenv("REDIS_PASSWORD", "s@cret")
        monkeypatch.setenv("REDIS_SSL", "true")
        captured = {}
        original_from_url = redis.ConnectionPool.from_url

        def capture(cls, url, **kwargs):
            captured["url"] = url
            captured["kwargs"] = kwargs
            captured["pool"] = original_from_url(url, **kwargs)
            return captured["pool"]

        monkeypatch.setattr(redis.ConnectionPool, "from_url", classmethod(capture))
        try:
            cc.get_config_cache()
            assert captured["url"] == "rediss://:s%40cret@cache.example:6380/3"
            assert "ssl" not in captured["kwargs"]
            assert captured["pool"].make_connection() is not None
        finally:
            monkeypatch.setattr(cc, "_cache_instance", None)


def test_process_item_task_accepts_raw_scores_outside_unit_interval():
    from schemas.tasks import ProcessItemTask

    for score in (42.5, 1.5, 0.0):
        item = ProcessItemTask(
            source_key="api", source_name="API", source_type="api",
            title="Title", raw_score=score,
        )
        assert item.raw_score == score


def _api_adapter(monkeypatch, **overrides):
    from adapters.api import APIAdapter
    from schemas.source import SourceConfig

    config = {
        "list_url": "https://api.example.com/items",
        "list_method": "json_array",
        "max_items": 10,
        "request_timeout": 5,
        "user_agent": "TestBot/1.0",
        "pagination": {"type": "none"},
        **overrides,
    }
    adapter = APIAdapter(
        SourceConfig(id="api", name="API", type="api", config=config),
    )
    adapter._session = MagicMock()
    return adapter


def _json_response(data):
    response = MagicMock()
    response.json.return_value = data
    response.ok = True
    response.raise_for_status = MagicMock()
    return response


class TestApiAdapterFixes:
    def test_list_request_sends_configured_auth_headers(self, monkeypatch):
        adapter = _api_adapter(
            monkeypatch, api_key="secret", auth_header="X-Api-Key",
        )
        adapter._session.get.return_value = _json_response([{"id": 1, "title": "A"}])
        monkeypatch.setattr("adapters.api.validate_url_safe", lambda *a, **k: "url")

        assert adapter.fetch() == [{"id": 1, "title": "A"}]
        headers = adapter._session.get.call_args.kwargs["headers"]
        assert headers["X-Api-Key"] == "Bearer secret"

    def test_list_request_uses_default_bearer_header(self, monkeypatch):
        adapter = _api_adapter(monkeypatch, api_key="secret")
        adapter._session.get.return_value = _json_response([])
        monkeypatch.setattr("adapters.api.validate_url_safe", lambda *a, **k: "url")

        adapter.fetch()
        headers = adapter._session.get.call_args.kwargs["headers"]
        assert headers["Authorization"] == "Bearer secret"

    def test_naive_iso_timestamp_is_normalized_to_utc(self, monkeypatch):
        adapter = _api_adapter(
            monkeypatch,
            fields={"published_at": "$.date", "published_at_format": "iso"},
        )
        raw = {"id": 1, "title": "T", "date": "2026-01-01T12:00:00", "score": 5}

        item = adapter.parse_item(raw)

        assert item is not None
        assert item.published_at is not None
        assert item.published_at.tzinfo is not None
        assert "velocity" in item.raw_metadata

    def test_lowercase_z_iso_timestamp_is_utc(self, monkeypatch):
        adapter = _api_adapter(
            monkeypatch,
            fields={"published_at": "$.date", "published_at_format": "iso"},
        )
        raw = {"id": 1, "title": "T", "date": "2026-01-01T12:00:00z"}

        item = adapter.parse_item(raw)

        assert item.published_at.utcoffset() == timedelta(0)

    def test_relative_next_link_is_resolved(self, monkeypatch):
        adapter = _api_adapter(monkeypatch)
        adapter._current_url = "https://api.example.com/items?page=1"
        pagination = SimpleNamespace(type="next_link", next_link_selector="$.next")

        assert adapter._get_next_url({"next": "?page=2"}, pagination, 1) == (
            "https://api.example.com/items?page=2"
        )

    def test_unsafe_next_link_stops_pagination(self, monkeypatch):
        from utils.url import UnsafeURLError

        response = MagicMock()
        response.ok = True
        response.raise_for_status = MagicMock()
        response.json.return_value = {
            "items": [{"id": 1, "title": "A"}],
            "next": "https://unsafe.example/page2",
        }
        adapter = _api_adapter(
            monkeypatch,
            list_method="json_object_items",
            list_items_path="$.items",
            pagination={
                "enabled": True, "type": "next_link",
                "next_link_selector": "$.next", "max_pages": 3,
            },
        )
        adapter._session.get.return_value = response

        def validate(url):
            if "unsafe.example" in url:
                raise UnsafeURLError("blocked")
            return url

        monkeypatch.setattr("adapters.api.validate_url_safe", validate)
        assert adapter.fetch() == [{"id": 1, "title": "A"}]
        assert adapter._session.get.call_count == 1

    def test_unsafe_item_url_returns_none(self, monkeypatch):
        from utils.url import UnsafeURLError

        adapter = _api_adapter(
            monkeypatch, item_url="https://unsafe.example/items/{id}",
        )

        def validate(url):
            if "unsafe.example" in url:
                raise UnsafeURLError("blocked")
            return url

        monkeypatch.setattr("adapters.api.validate_url_safe", validate)
        assert adapter._fetch_item(1) is None


class TestCrawlAdapterLifecycle:
    @staticmethod
    def _run_crawl(app, monkeypatch, adapter):
        from tasks.crawl import crawl_source

        monkeypatch.setattr(
            "services.pipeline_cancellation.is_pipeline_run_cancelled",
            lambda _run_id: False,
        )
        cfg = {
            "id": "src_close",
            "name": "Close Source",
            "type": "rss",
            "config": {"feed_url": "https://example.com/feed"},
            "schedule_minutes": 5,
        }
        with app.app_context():
            from extensions import db
            from tests.factories import create_source

            create_source(source_key="src_close")
            db.session.commit()
            with (
                patch("extensions.get_redis") as get_redis,
                patch("adapters.base.get_adapter_class", return_value=lambda _cfg: adapter),
            ):
                get_redis.return_value.register_script.return_value = MagicMock(
                    return_value=2,
                )
                return crawl_source.__wrapped__(cfg, 1)

    def test_adapter_closed_on_success(self, app, monkeypatch):
        adapter = MagicMock()
        adapter.adapter_config = None
        adapter.fetch_and_parse.return_value = []

        result = self._run_crawl(app, monkeypatch, adapter)

        assert result["source_id"] == "src_close"
        adapter.close.assert_called_once()

    def test_adapter_closed_on_fetch_error(self, app, monkeypatch):
        adapter = MagicMock()
        adapter.adapter_config = None
        adapter.fetch_and_parse.side_effect = RuntimeError("fetch failed")

        result = self._run_crawl(app, monkeypatch, adapter)

        assert result == {"source_id": "src_close", "error": "fetch failed"}
        adapter.close.assert_called_once()

    def test_adapter_close_error_does_not_mask_result(self, app, monkeypatch):
        adapter = MagicMock()
        adapter.adapter_config = None
        adapter.fetch_and_parse.return_value = []
        adapter.close.side_effect = RuntimeError("close failed")

        result = self._run_crawl(app, monkeypatch, adapter)

        assert result["source_id"] == "src_close"


class TestWebAdapterFixes:
    @staticmethod
    def _web_adapter(monkeypatch):
        from adapters.web import WebAdapter
        from schemas.source import SourceConfig

        config = {
            "base_url": "https://example.com",
            "listing_url": "https://example.com/list",
            "listing": {
                "card_selector": "article",
                "link_selector": "a",
                "pagination": {
                    "enabled": True, "type": "next_link",
                    "next_link_selector": "a.next", "max_pages": 3,
                },
            },
            "article": {},
        }
        return WebAdapter(
            SourceConfig(id="web", name="Web", type="web", config=config),
        )

    def test_unsafe_listing_next_link_stops_pagination(self, monkeypatch):
        from bs4 import BeautifulSoup
        from utils.url import UnsafeURLError

        adapter = self._web_adapter(monkeypatch)
        first = BeautifulSoup(
            '<article><a href="/a1">A1</a></article>'
            '<a class="next" href="/page2">Next</a>',
            "lxml",
        )

        def fake_polite(url):
            if url.endswith("/page2"):
                raise UnsafeURLError("blocked")
            return first

        monkeypatch.setattr(adapter, "_polite_get", fake_polite)
        assert adapter._scrape_listing("https://example.com/list") == [
            "https://example.com/a1",
        ]

    def test_web_config_rejects_negative_and_inverted_delays(self):
        from schemas.source import WebConfig

        base = {
            "base_url": "https://example.com",
            "listing_url": "https://example.com/list",
            "listing": {"card_selector": "article", "link_selector": "a"},
            "article": {},
        }
        with pytest.raises(ValidationError):
            WebConfig(**base, request_delay_min=-1.0)
        with pytest.raises(ValidationError):
            WebConfig(**base, request_delay_max=-0.1)
        with pytest.raises(ValidationError):
            WebConfig(**base, request_delay_min=3.0, request_delay_max=1.0)
        valid = WebConfig(**base, request_delay_min=0.0, request_delay_max=0.0)
        assert valid.request_delay_min == 0.0


class TestSearchBreakerAccounting:
    class _Provider:
        provider_id = "cand"

        def __init__(self, outcome=None, error=None, delay=0.0):
            self.outcome = outcome
            self.error = error
            self.delay = delay

        def search_detailed(self, query, limit, timeout_seconds=None):
            if self.delay:
                time.sleep(self.delay)
            if self.error is not None:
                raise self.error
            return self.outcome

    @staticmethod
    def _breaker(threshold=1):
        from services.circuit_breaker import CircuitBreaker

        return CircuitBreaker(
            "search:cand",
            failure_threshold=threshold,
            recovery_timeout=60.0,
            half_open_max_calls=1,
        )

    def _attempt(self, monkeypatch, breaker, provider, remaining=5.0):
        from services import search

        monkeypatch.setattr(search, "_SEARCH_SLOTS", threading.BoundedSemaphore(8))
        monkeypatch.setattr(search, "get_breaker", lambda _name: breaker)
        monkeypatch.setattr(search, "get_search_provider", lambda _pid: provider)
        return search._run_provider_attempt("cand", "query", 3, remaining)

    def test_half_open_success_closes_breaker(self, monkeypatch):
        from services.circuit_breaker import State
        from services.search.base import SearchResult
        from services.search.evidence import SearchOutcome, SearchStatus

        breaker = self._breaker()
        breaker.record_failure()
        breaker._opened_at -= 61
        assert breaker.state is State.HALF_OPEN
        provider = self._Provider(
            outcome=SearchOutcome(
                [SearchResult("A", "https://example.com/a", "s")], SearchStatus.OK,
            ),
        )

        outcome = self._attempt(monkeypatch, breaker, provider)

        assert outcome.status is SearchStatus.OK
        assert breaker.state is State.CLOSED
        assert breaker._half_open_calls == 0
        assert breaker.can_execute() is True

    def test_half_open_failure_reopens_breaker(self, monkeypatch):
        from services.circuit_breaker import State
        from services.search.evidence import SearchStatus

        breaker = self._breaker()
        breaker.record_failure()
        breaker._opened_at -= 61
        assert breaker.state is State.HALF_OPEN
        provider = self._Provider(error=ConnectionError("down"))

        outcome = self._attempt(monkeypatch, breaker, provider)

        assert outcome.status is SearchStatus.FAILED
        assert breaker.state is State.OPEN
        assert breaker._half_open_calls == 0
        assert breaker.can_execute() is False

    def test_closed_state_failures_open_breaker(self, monkeypatch):
        from services.circuit_breaker import State
        from services.search.evidence import SearchStatus

        breaker = self._breaker(threshold=2)
        provider = self._Provider(error=ValueError("invalid payload"))

        first = self._attempt(monkeypatch, breaker, provider)
        assert first.status is SearchStatus.FAILED
        assert breaker.state is State.CLOSED

        second = self._attempt(monkeypatch, breaker, provider)
        assert second.status is SearchStatus.FAILED
        assert breaker.state is State.OPEN

    def test_deadline_timeout_reopens_half_open_breaker(self, monkeypatch):
        from services.circuit_breaker import State
        from services.search.evidence import SearchStatus

        breaker = self._breaker()
        breaker.record_failure()
        breaker._opened_at -= 61
        assert breaker.state is State.HALF_OPEN
        provider = self._Provider(delay=0.05)

        outcome = self._attempt(monkeypatch, breaker, provider, remaining=0.01)

        assert outcome.status is SearchStatus.FAILED
        assert outcome.deadline_exceeded is True
        assert breaker.state is State.OPEN


class TestPipelineBreakerAccounting:
    @staticmethod
    def _providers():
        return [(object(), "m", 100, "prov")]

    @staticmethod
    def _breaker(threshold=1):
        from services.circuit_breaker import CircuitBreaker

        return CircuitBreaker(
            "llm:prov:m:writer",
            failure_threshold=threshold,
            recovery_timeout=60.0,
            half_open_max_calls=1,
        )

    def test_non_transient_failure_reopens_half_open_breaker(self):
        from services.circuit_breaker import State
        from tasks.pipeline import _try_stage_work

        breaker = self._breaker()
        breaker.record_failure()
        breaker._opened_at -= 61
        assert breaker.state is State.HALF_OPEN

        def work(_article, _provider, _model, _max_tokens):
            raise ValueError("provider validation failure")

        with patch("tasks.pipeline.get_breaker", return_value=breaker):
            with pytest.raises(ValueError):
                _try_stage_work(
                    "writer", work, object(), providers=self._providers(),
                )

        assert breaker.state is State.OPEN
        assert breaker._half_open_calls == 0
        assert breaker.can_execute() is False

    def test_success_without_provider_recording_closes_half_open_breaker(self):
        from services.circuit_breaker import State
        from tasks.pipeline import _try_stage_work

        breaker = self._breaker()
        breaker.record_failure()
        breaker._opened_at -= 61
        assert breaker.state is State.HALF_OPEN

        def work(_article, _provider, _model, _max_tokens):
            return {"article_id": 1, "ok": True}

        with patch("tasks.pipeline.get_breaker", return_value=breaker):
            result = _try_stage_work(
                "writer", work, object(), providers=self._providers(),
            )

        assert result == ({"article_id": 1, "ok": True}, "prov", "m")
        assert breaker.state is State.CLOSED

    def test_closed_state_non_transient_failures_open_breaker(self):
        from services.circuit_breaker import State
        from tasks.pipeline import _try_stage_work

        breaker = self._breaker(threshold=2)

        def work(_article, _provider, _model, _max_tokens):
            raise ValueError("invalid response")

        with patch("tasks.pipeline.get_breaker", return_value=breaker):
            for _ in range(2):
                with pytest.raises(ValueError):
                    _try_stage_work(
                        "writer", work, object(), providers=self._providers(),
                    )

        assert breaker.state is State.OPEN

    @pytest.mark.parametrize(
        "error",
        [
            __import__("services.llm.errors", fromlist=["ProviderServerError"]).ProviderServerError("down"),
            __import__("services.llm.errors", fromlist=["AuthError"]).AuthError("bad key"),
        ],
    )
    def test_dispatcher_recorded_errors_are_not_double_recorded(self, error):
        from tasks.pipeline import _try_stage_work

        breaker = MagicMock()
        breaker.can_execute.return_value = True

        def work(_article, _provider, _model, _max_tokens):
            raise error

        with patch("tasks.pipeline.get_breaker", return_value=breaker):
            with pytest.raises(type(error)):
                _try_stage_work(
                    "writer", work, object(), providers=self._providers(),
                )

        breaker.record_failure.assert_not_called()


class TestOnboardJsonExit:
    def test_interactive_failure_exits_config_error(self):
        from ainews_cli import exit_codes
        from ainews_cli.main import app

        failed = SimpleNamespace(
            success=False, stage="configure_admin", message="boom", error_code="E",
        )
        with patch("ainews_cli.onboard.OnboardingService") as service_cls:
            service_cls.return_value.resume.return_value = [failed]
            result = runner.invoke(app, ["--json", "onboard"])

        assert result.exit_code == exit_codes.CONFIG_ERROR
        data = parse_cli_json(result)
        assert data["status"] == "error"
        assert data["failed_stage"] == "configure_admin"

    def test_config_file_failure_exits_config_error(self, tmp_path):
        from ainews_cli import exit_codes
        from ainews_cli.main import app

        bootstrap = tmp_path / "bootstrap.yaml"
        bootstrap.write_text(
            """
version: 1
deployment:
  profile: docker-local
admin:
  username: admin
  password_env: ADMIN_PASSWORD
provider:
  type: ollama
  id: ollama-local
  base_url: http://localhost:11434/v1
  default_model: auto
pipeline:
  profile: balanced
sources:
  profile: minimal
start: false
"""
        )
        failed = SimpleNamespace(
            success=False, stage="configure_provider", message="boom", error_code="E",
        )
        with patch("ainews_cli.onboard.OnboardingService") as service_cls:
            service_cls.return_value.resume.return_value = [failed]
            result = runner.invoke(
                app,
                ["--json", "onboard", "--config-file", str(bootstrap)],
            )

        assert result.exit_code == exit_codes.CONFIG_ERROR
        data = parse_cli_json(result)
        assert data["status"] == "error"
        assert data["failed_stage"] == "configure_provider"
        assert data["error_code"] == "E"
