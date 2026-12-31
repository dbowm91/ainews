"""Regression tests for cycle 9 service and infrastructure fixes."""

from __future__ import annotations

import importlib
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from schemas.source import SourceConfig


def test_circuit_open_error_is_retryable_and_continues_fallback():
    import services.search as search_service
    from services.circuit_breaker import CircuitOpenError
    from services.search.base import SearchResult
    from services.search.evidence import SearchOutcome, SearchStatus

    class OpenProvider:
        provider_id = "primary"

        def search_detailed(self, query, max_results, timeout_seconds):
            raise CircuitOpenError("open")

    class BackupProvider:
        provider_id = "backup"

        def search_detailed(self, query, max_results, timeout_seconds):
            return SearchOutcome(
                [SearchResult("B", "https://b.example/", "snippet", source="backup")],
                SearchStatus.OK,
            )

    config = SimpleNamespace(
        providers=[SimpleNamespace(id="primary", enabled=True), SimpleNamespace(id="backup", enabled=True)],
        default_provider="primary",
        runtime_fallback_providers=["backup"],
        runtime_deadline_seconds=1,
    )
    providers = {"primary": OpenProvider(), "backup": BackupProvider()}
    breaker = MagicMock()
    breaker.can_execute.return_value = True
    with patch.object(search_service, "_load_search_config", return_value=config), patch.object(
        search_service, "get_search_provider", side_effect=providers.__getitem__,
    ), patch.object(search_service, "get_breaker", return_value=breaker), patch.object(
        search_service, "_SEARCH_SLOTS", threading.BoundedSemaphore(8),
    ):
        outcome = search_service.search_web_detailed("query")

    assert outcome.status is SearchStatus.PARTIAL
    assert outcome.provider_attempts == ("primary", "backup")
    assert outcome.fallback_used is True
    assert "CircuitOpenError" in outcome.provider_failures
    assert outcome.failure_details[0].retryable is True


def test_searxng_records_breaker_for_configured_provider_id(monkeypatch):
    from services.search.searxng import SearXNGSearchProvider

    breaker = MagicMock()
    breaker.can_execute.return_value = True
    get_breaker = MagicMock(return_value=breaker)
    monkeypatch.setattr("services.search.get_breaker", get_breaker)
    monkeypatch.setattr("services.url.validate_url_safe", lambda *a, **k: "url")
    monkeypatch.setattr("services.search.session.get_session", MagicMock(side_effect=ConnectionError("down")))

    provider = SearXNGSearchProvider("custom-searxng", {"host": "http://localhost:8888"})
    assert provider.search("query") == []
    get_breaker.assert_any_call("search:custom-searxng")
    assert all(call.args[0] != "search_searxng" for call in get_breaker.call_args_list)
    breaker.record_failure.assert_called_once()


@pytest.mark.parametrize("allow_private", [True, False])
def test_searxng_passes_private_host_permission(monkeypatch, allow_private):
    from services.search.searxng import SearXNGSearchProvider

    validate = MagicMock(return_value="url")
    session = MagicMock()
    response = MagicMock()
    response.json.return_value = {"results": []}
    session.get.return_value = response
    monkeypatch.setattr("services.url.validate_url_safe", validate)
    monkeypatch.setattr("services.search.session.get_session", MagicMock(return_value=session))

    provider = SearXNGSearchProvider(
        "searxng", {"host": "http://localhost:8888", "allow_private": allow_private},
    )
    assert provider.search("query") == []
    assert validate.call_args.kwargs["allow_private"] is allow_private
    assert session.get.call_args.kwargs["allow_private"] is allow_private


def test_searxng_default_host_reaches_health_check_with_private_permission(monkeypatch):
    from services.search.searxng import SearXNGSearchProvider

    validate = MagicMock(return_value="url")
    session = MagicMock()
    response = MagicMock(ok=True)
    session.get.return_value = response
    monkeypatch.setattr("services.url.validate_url_safe", validate)
    monkeypatch.setattr("services.search.session.get_session", MagicMock(return_value=session))

    provider = SearXNGSearchProvider("searxng", {})
    result = provider.health_check()
    assert result["status"] == "ok"
    assert validate.call_args.kwargs["allow_private"] is True
    assert session.get.call_args.kwargs["allow_private"] is True


def test_api_pagination_disabled_fetches_one_page(monkeypatch):
    from adapters.api import APIAdapter

    monkeypatch.setattr("adapters.api.validate_url_safe", lambda *a, **k: "url")
    config = SourceConfig(
        id="api", name="API", type="api",
        config={
            "list_url": "https://api.example.com/items?page=1",
            "list_method": "json_array",
            "max_items": 50,
            "pagination": {
                "enabled": False, "type": "next_link",
                "next_link_selector": "$.next", "max_pages": 3,
            },
        },
    )
    adapter = APIAdapter(config)
    adapter._session = MagicMock()
    response = MagicMock()
    response.json.return_value = {"items": [{"id": 1}], "next": "https://api.example.com/items?page=2"}
    adapter._session.get.return_value = response

    adapter.fetch()
    assert adapter._session.get.call_count == 1


def test_cache_leader_publishes_completion_when_loader_fails():
    from services.cache import ResponseCache

    redis = MagicMock()
    redis.get.return_value = None
    redis.set.return_value = True
    redis.publish = MagicMock()
    cache = ResponseCache(redis)

    def failing_loader():
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        cache.get_or_set("key", failing_loader, ttl=60)

    channel = f"done:{cache._make_key('key')}"
    redis.publish.assert_called_once_with(channel, "1")
    redis.delete.assert_called_once_with(f"lock:{cache._make_key('key')}")


def test_cache_waiter_stops_waiting_when_leader_releases_lock():
    from services.cache import ResponseCache

    class EmptyPubSub:
        def subscribe(self, channel):
            pass

        def get_message(self, timeout=None):
            return None

        def unsubscribe(self, channel):
            pass

        def close(self):
            pass

    redis = MagicMock()
    redis.get.return_value = None
    redis.set.return_value = False
    redis.exists.return_value = False
    redis.pubsub.return_value = EmptyPubSub()
    cache = ResponseCache(redis)
    loader = MagicMock(return_value="fallback")

    started = time.monotonic()
    assert cache.get_or_set("key", loader, ttl=60) == "fallback"
    assert time.monotonic() - started < 2
    loader.assert_called_once()
    redis.exists.assert_called_once()


def test_safe_fetch_unknown_charset_falls_back_to_utf8(monkeypatch):
    import services.safe_fetch as safe_fetch

    def fake_hop(current_url, selected_ip, timeout, limits, start, state):
        state.content_type = "text/html; charset=x-unknown-charset"
        return safe_fetch._HopResult(
            status=200, body="caf\u00e9".encode("utf-8"), final_url=current_url,
            headers={"Content-Type": state.content_type}, next_url=None,
        )

    monkeypatch.setattr(safe_fetch, "_resolve_hop", lambda url, state: (url, ["93.184.216.34"]))
    monkeypatch.setattr(safe_fetch, "_fetch_single_hop", fake_hop)
    result = safe_fetch._fetch_following_redirects(
        "https://example.org/", safe_fetch.SafeFetchLimits(
            max_redirects=1, max_bytes=1000, connect_timeout=1.0,
            read_timeout=1.0, total_timeout=10.0,
        ),
        time.monotonic(), safe_fetch._FetchState(),
    )
    assert result.text == "caf\u00e9"


def test_content_extractor_preserves_paywall_in_readability_fallback(monkeypatch):
    import services.content_extractor as extractor

    html = "<html><body>subscribe to continue</body></html>"

    class FakeDocument:
        def __init__(self, downloaded):
            self.downloaded = downloaded

        def summary(self):
            return "<div>" + ("word " * 200) + "</div>"

        def title(self):
            return "Title"

    monkeypatch.setattr(extractor, "_fetch_with_timeout", lambda url, timeout: (html, url))
    monkeypatch.setattr(extractor.trafilatura, "bare_extraction", lambda *a, **k: None)
    monkeypatch.setattr(extractor, "Document", FakeDocument)

    result = extractor.extract_article("https://example.org/paywall")
    assert result.status is extractor.ExtractionStatus.PAYWALL
    assert result.text


def test_existing_external_ids_include_items_older_than_30_days(app, create_source, create_article):
    from extensions import db
    from services.crawling import get_existing_external_ids

    with app.app_context():
        source = create_source()
        old = create_article(source=source, external_id="old-ext")
        old.created_at = datetime.now(timezone.utc) - timedelta(days=60)
        db.session.commit()
        assert get_existing_external_ids(source) == {"old-ext"}


def test_rss_scrape_fallback_honors_max_items():
    from adapters.rss import _scrape_feed_fallback

    html = "<html><body>" + "".join(
        f"<article><title>T{i}</title><link>https://example.org/{i}</link></article>"
        for i in range(5)
    ) + "</body></html>"
    session = MagicMock()
    response = MagicMock()
    response.content = html.encode("utf-8")
    session.get.return_value = response

    items = _scrape_feed_fallback("https://example.org/feed", session, max_items=2)
    assert len(items) == 2


def test_crawl_source_reraises_transient_errors_without_penalizing_source(app, create_source, monkeypatch):
    from extensions import db
    from models import Source
    from tasks.crawl import crawl_source

    redis = MagicMock()
    redis.register_script.return_value = lambda keys, args: 2
    monkeypatch.setattr("extensions.get_redis", lambda: redis)
    monkeypatch.setattr("services.pipeline_cancellation.is_pipeline_run_cancelled", lambda _run_id: False)

    with app.app_context():
        source = create_source(source_key="src_transient")
        db.session.commit()
        cfg = {
            "id": "src_transient", "name": "Transient", "type": "rss",
            "config": {"feed_url": "https://example.org/feed"}, "schedule_minutes": 5,
        }
        adapter = MagicMock()
        adapter.adapter_config = None
        adapter.fetch_and_parse.side_effect = ConnectionError("temporary outage")
        monkeypatch.setattr("adapters.base.get_adapter_class", lambda _t: lambda _c: adapter)
        source_id = source.id
        with pytest.raises(ConnectionError):
            crawl_source.__wrapped__(cfg, 1)
        refreshed = db.session.get(Source, source_id)
        assert refreshed is not None
        assert refreshed.consecutive_failures == 0


def test_crawl_source_rejects_invalid_task_signature(app):
    from tasks.crawl import crawl_source

    cfg = {
        "id": "src_sig", "name": "Signed", "type": "rss",
        "config": {"feed_url": "https://example.org/feed"}, "schedule_minutes": 5,
    }
    crawl_source.push_request(args=(cfg, 1), kwargs={"_signature": "0" * 64, "task_name": "crawl_source"})
    try:
        with app.app_context(), pytest.raises(ValueError, match="Invalid task signature"):
            crawl_source.run(cfg, 1, _signature="0" * 64, task_name="crawl_source")
    finally:
        crawl_source.pop_request()


def _run_redirect_servers():
    captured = {}

    class FinalHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            captured["path"] = self.path
            captured["headers"] = dict(self.headers.items())
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    final_server = HTTPServer(("127.0.0.1", 0), FinalHandler)
    final_port = final_server.server_address[1]
    threading.Thread(target=final_server.serve_forever, daemon=True).start()

    class RedirectHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            captured["first_headers"] = dict(self.headers.items())
            self.send_response(302)
            self.send_header("Location", f"http://other.invalid:{final_port}/final?x=1")
            self.send_header("Set-Cookie", "old=1; Path=/")
            self.end_headers()

        def log_message(self, *args):
            pass

    redirect_server = HTTPServer(("127.0.0.1", 0), RedirectHandler)
    threading.Thread(target=redirect_server.serve_forever, daemon=True).start()
    return redirect_server, final_server, final_port, captured


@pytest.mark.parametrize("module_name", ["adapters.session", "services.search.session"])
def test_session_pins_redirect_hops_and_scopes_credentials(module_name, monkeypatch):
    redirect_server, final_server, final_port, captured = _run_redirect_servers()
    module = importlib.import_module(module_name)
    validated = []
    resolved = []

    def fake_validate(url, **kwargs):
        validated.append((url, kwargs))
        return url

    def fake_resolve(hostname, **kwargs):
        resolved.append((hostname, kwargs))
        return ["127.0.0.1"]

    monkeypatch.setattr(module, "validate_url_safe", fake_validate)
    monkeypatch.setattr(module, "_resolve_and_check", fake_resolve)
    session = module.SSRFSafeSession()
    session.trust_env = False
    try:
        response = session.get(
            f"http://pinned.invalid:{redirect_server.server_address[1]}/start",
            headers={"Authorization": "Bearer secret", "Cookie": "a=1", "X-Test": "yes"},
            timeout=2,
        )
        assert response.status_code == 200
        assert response.text == "ok"
    finally:
        session.close()
        redirect_server.shutdown()
        final_server.shutdown()
        redirect_server.server_close()
        final_server.server_close()

    assert len(validated) == 2
    assert resolved[0][0] == "pinned.invalid"
    assert resolved[1][0] == "other.invalid"
    headers = {k.lower(): v for k, v in captured["headers"].items()}
    assert headers["host"] == f"other.invalid:{final_port}"
    assert headers["x-test"] == "yes"
    assert "authorization" not in headers
    assert "cookie" not in headers
    assert captured["path"] == "/final?x=1"
