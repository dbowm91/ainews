"""Regression tests for cycle 10 service defects (S1-S7)."""

from __future__ import annotations

import socket
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


class TestHalfOpenCircuitProbe:
    def test_provider_chain_reports_availability_without_consuming_probe(self):
        from services import llm
        from services.circuit_breaker import CircuitBreaker, State

        breaker = CircuitBreaker(
            "llm:primary:m1:write",
            failure_threshold=1,
            recovery_timeout=0.0,
            half_open_max_calls=1,
        )
        breaker.record_failure()

        provider = MagicMock()
        rc = SimpleNamespace(provider="primary", model="m1", max_tokens=2048)
        config = SimpleNamespace(providers=[])

        with (
            patch.object(llm, "get_role_config", return_value=rc),
            patch.object(llm, "get_breaker", return_value=breaker),
            patch.object(llm, "_get_providers_config_cached", return_value=config),
            patch.object(llm, "get_provider_by_id", return_value=provider),
        ):
            first = list(llm.get_provider_chain("write"))
            second = list(llm.get_provider_chain("write"))

        assert first == [(provider, "m1", 2048, "primary")]
        assert second == [(provider, "m1", 2048, "primary")]
        assert breaker.state is State.HALF_OPEN
        assert breaker._half_open_calls == 0
        assert breaker.is_available() is True
        assert breaker._half_open_calls == 0
        assert breaker.can_execute() is True
        assert breaker._half_open_calls == 1
        assert breaker.can_execute() is False
        breaker.record_success()
        assert breaker.state is State.CLOSED

    def test_run_stage_consumes_half_open_probe_in_work(self):
        from services.circuit_breaker import CircuitBreaker, State
        from tasks.pipeline import run_stage
        from tests.helpers.pipeline_mocks import setup_pipeline_mocks

        patches, mocks = setup_pipeline_mocks()
        try:
            breaker = CircuitBreaker(
                "llm:ollama:qwen3:8b:writer",
                failure_threshold=1,
                recovery_timeout=0.0,
                half_open_max_calls=1,
            )
            breaker.record_failure()

            observed_calls = []

            def _work(article, provider, model, max_tokens):
                observed_calls.append(breaker._half_open_calls)
                breaker.record_success()
                return {"article_id": 1, "ok": True}

            task_self = MagicMock()
            task_self.request.id = "task-1"
            with patch("tasks.pipeline.get_breaker", return_value=breaker):
                result = run_stage("writer", 1, _work, task_self)
        finally:
            for p in patches.values():
                p.stop()

        assert result == {"article_id": 1, "ok": True}
        assert observed_calls == [1]
        assert breaker.state is State.CLOSED


class TestRunStageProviderLease:
    def test_run_stage_leases_fallback_and_preserves_role_config(self):
        from schemas.pipeline import RoleConfig
        from services.limiter import ModelLimiter
        from services.llm.errors import ProviderServerError
        from tasks.pipeline import run_stage
        from tests.helpers.pipeline_mocks import setup_pipeline_mocks

        patches, mocks = setup_pipeline_mocks()
        try:
            base_rc = RoleConfig(
                provider="primary",
                model="base-model",
                concurrency=4,
                timeout_seconds=300,
            )
            mocks["get_role_config"].return_value = base_rc
            mocks["get_provider_chain"].return_value = [
                (MagicMock(), "primary-model", 1024, "primary-id"),
                (MagicMock(), "fallback-model", 2048, "fallback-id"),
            ]

            redis_mock = MagicMock()
            redis_mock.register_script.return_value = MagicMock(return_value=1)
            limiter = ModelLimiter(redis_mock)
            limiter._global_limit = lambda: 2

            acquired = []
            released = []
            real_acquire = limiter.acquire
            real_release = limiter.release

            def _acquire(provider_id, model, max_concurrent, timeout=300, global_max_concurrent=None):
                acquired.append((provider_id, model))
                return real_acquire(
                    provider_id, model, max_concurrent, timeout=timeout,
                    global_max_concurrent=global_max_concurrent,
                )

            def _release(provider_id, model, timeout=300):
                released.append((provider_id, model))
                return real_release(provider_id, model, timeout=timeout)

            limiter.acquire = _acquire
            limiter.release = _release
            mocks["get_limiter"].return_value = limiter

            calls = []

            def _work(article, provider, model, max_tokens):
                calls.append((model, max_tokens))
                if len(calls) == 1:
                    raise ProviderServerError("primary failed")
                return {"article_id": 1, "ok": True}

            mock_breaker = MagicMock()
            mock_breaker.can_execute.return_value = True
            task_self = MagicMock()
            task_self.request.id = "task-2"
            with patch("tasks.pipeline.get_breaker", return_value=mock_breaker):
                result = run_stage("writer", 1, _work, task_self)
        finally:
            for p in patches.values():
                p.stop()

        assert result == {"article_id": 1, "ok": True}
        assert calls == [("primary-model", 1024), ("fallback-model", 2048)]
        assert base_rc.provider == "primary"
        assert base_rc.model == "base-model"
        assert base_rc.concurrency == 4
        assert acquired == [
            ("primary-id", "primary-model"),
            ("fallback-id", "fallback-model"),
        ]
        assert set(released) == {
            ("primary-id", "primary-model"),
            ("fallback-id", "fallback-model"),
        }
        assert limiter._heartbeats == {}
        assert mocks["get_provider_chain"].call_count == 1


class TestPublicationCacheInvalidation:
    @staticmethod
    def _fake_cache(calls):
        from extensions import db

        class _FakeCache:
            def invalidate_prefix(self, prefix):
                calls.append((prefix, db.session().in_transaction()))

        return _FakeCache()

    def test_post_finalize_invalidates_after_commit(self, app, monkeypatch):
        from extensions import db
        from services import cache as cache_module
        from tests.factories import create_article

        calls = []
        monkeypatch.setattr(
            cache_module, "get_response_cache", lambda: self._fake_cache(calls),
        )
        monkeypatch.setattr(
            "services.editorial_eligibility.require_eligible",
            lambda article: SimpleNamespace(eligible=True, reason_codes=[]),
        )
        monkeypatch.setattr(
            "services.tts.jobs.ensure_narration_job_for_published",
            lambda *args, **kwargs: None,
        )
        monkeypatch.setattr("services.webhooks.trigger_event", lambda *a, **k: None)
        monkeypatch.setattr(
            "services.pipeline_degradation._dispatch_trend_memory",
            lambda article: None,
        )
        monkeypatch.setattr(
            "tasks.embeddings.generate_article_embedding", MagicMock(),
        )

        article = create_article(pipeline_status="done", published_at=None)
        db.session.commit()
        calls.clear()

        from services.pipeline_degradation import post_finalize_article

        assert post_finalize_article(article) is True
        assert calls == [("pub:", False), ("articles:list", False)]

    def test_route_to_review_defers_invalidation_until_commit(self, app, monkeypatch):
        from extensions import db
        from services import auto_review
        from services import cache as cache_module
        from tests.factories import create_article

        calls = []
        monkeypatch.setattr(
            cache_module, "get_response_cache", lambda: self._fake_cache(calls),
        )
        monkeypatch.setattr(
            "services.editorial_eligibility.require_eligible",
            lambda article: SimpleNamespace(eligible=True, reason_codes=[]),
        )

        article = create_article(pipeline_status="written")
        assert db.session().in_transaction() is True

        assert auto_review.route_to_review(article) is True
        assert article.pipeline_status == "review"
        assert calls == []

        db.session.commit()
        assert [prefix for prefix, _ in calls] == ["pub:", "articles:list"]

    def test_transition_article_status_defers_invalidation_until_commit(self, app, monkeypatch):
        from extensions import db
        from services import cache as cache_module
        from tasks.pipeline import _transition_article_status
        from tests.factories import create_article

        calls = []
        monkeypatch.setattr(
            cache_module, "get_response_cache", lambda: self._fake_cache(calls),
        )

        article = create_article(pipeline_status="editing")
        assert db.session().in_transaction() is True

        _transition_article_status(article, "failed")
        assert article.pipeline_status == "failed"
        assert calls == []

        db.session.commit()
        assert [prefix for prefix, _ in calls] == ["pub:", "articles:list"]


class TestSearchAttemptCapacity:
    def test_deadline_failure_does_not_consume_half_open_probe_or_slot(self, monkeypatch):
        from services import search
        from services.circuit_breaker import CircuitBreaker, State
        from services.search.base import SearchResult
        from services.search.evidence import SearchOutcome, SearchStatus

        breaker = CircuitBreaker(
            "search:cand",
            failure_threshold=1,
            recovery_timeout=0.0,
            half_open_max_calls=1,
        )
        breaker.record_failure()

        class _FakeProvider:
            provider_id = "cand"

            def __init__(self):
                self.calls = 0

            def search_detailed(self, query, limit, timeout_seconds=None):
                self.calls += 1
                return SearchOutcome(
                    [SearchResult(title="Result", url="https://example.com/a", snippet="s")],
                    SearchStatus.OK,
                )

        provider = _FakeProvider()
        slots = threading.BoundedSemaphore(8)
        for _ in range(8):
            assert slots.acquire(blocking=False)
        monkeypatch.setattr(search, "_SEARCH_SLOTS", slots)
        monkeypatch.setattr(search, "get_breaker", lambda name: breaker)
        monkeypatch.setattr(search, "get_search_provider", lambda provider_id: provider)

        first = search._run_provider_attempt("cand", "query", 3, 0.01)
        assert first.status is SearchStatus.FAILED
        assert first.deadline_exceeded is True
        assert provider.calls == 0
        assert breaker._state is State.OPEN
        assert breaker._half_open_calls == 0

        for _ in range(8):
            slots.release()

        second = search._run_provider_attempt("cand", "query", 3, 5.0)
        assert second.status is SearchStatus.OK
        assert provider.calls == 1
        assert breaker._state is State.CLOSED
        assert breaker._half_open_calls == 0
        assert breaker.can_execute() is True

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            held = []
            for _ in range(8):
                if slots.acquire(blocking=False):
                    held.append(True)
                else:
                    break
            for _ in held:
                slots.release()
            if len(held) == 8:
                break
            time.sleep(0.01)
        else:
            pytest.fail("search slot was not released after the provider attempt")


class TestPrivateEndpointResolution:
    def test_session_pinned_ip_forwards_allow_private(self):
        from adapters.session import SSRFSafeSession

        with (
            patch("adapters.session.validate_url_safe") as mock_validate,
            patch("adapters.session._resolve_and_check", return_value=["127.0.0.1"]) as mock_resolve,
        ):
            session = SSRFSafeSession()
            url = "http://localhost:8888/feed"
            assert session._resolve_pinned_ip(url, True) == "127.0.0.1"
            mock_validate.assert_called_once_with(url, allow_private=True)
            mock_resolve.assert_called_once_with("localhost", allow_private=True)

            mock_validate.reset_mock()
            mock_resolve.reset_mock()
            assert session._resolve_pinned_ip(url, False) == "127.0.0.1"
            mock_validate.assert_called_once_with(url, allow_private=False)
            mock_resolve.assert_called_once_with("localhost", allow_private=False)

    def test_allow_private_resolution_does_not_poison_default_cache(self, monkeypatch):
        import utils.url as url_module
        from utils.url import (
            UnsafeURLError,
            _resolve_and_check,
            clear_dns_cache,
            validate_url_safe,
        )

        dns_calls = []

        def _fake_getaddrinfo(host, port, *args, **kwargs):
            dns_calls.append(host)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]

        monkeypatch.setattr(url_module.socket, "getaddrinfo", _fake_getaddrinfo)
        clear_dns_cache()
        try:
            assert _resolve_and_check("localhost.test", allow_private=True) == ["127.0.0.1"]
            assert len(dns_calls) == 1
            with pytest.raises(UnsafeURLError):
                _resolve_and_check("localhost.test")
            assert len(dns_calls) == 2

            url = "http://localhost.test:8888/feed"
            assert validate_url_safe(url, allow_private=True) == url
            assert len(dns_calls) == 2
            with pytest.raises(UnsafeURLError):
                validate_url_safe(url)
            assert len(dns_calls) == 3
        finally:
            clear_dns_cache()


class _SlowItemsDict(dict):
    """Yield during the first items() pass to expose unlocked mutation."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.waited = False
        self.iteration_started = threading.Event()
        self.mutated = threading.Event()

    def items(self):
        for index, item in enumerate(super().items()):
            yield item
            if index == 0 and not self.waited:
                self.waited = True
                self.iteration_started.set()
                self.mutated.wait(timeout=0.2)


def _config_cache_reader(cache, stop, errors):
    reads = 0
    while not stop.is_set():
        try:
            value = cache._check_memory_cache("ainews:config:hot", 300)
        except Exception as exc:  # noqa: BLE001 - recorded as a test failure
            errors.append(exc)
            break
        if value != "hot-value":
            errors.append(f"unexpected value {value!r}")
            break
        reads += 1
    return reads


def _config_cache_writer(cache, events, errors):
    try:
        for round_no in range(10):
            with cache._lock:
                keys = []
                for i in range(520):
                    key = f"ainews:config:w{round_no}-{i}"
                    cache._memory[key] = (time.monotonic() + 2000, i)
                    keys.append(key)
                events.mutated.set()
                if round_no == 0:
                    time.sleep(0.05)
                for key in keys:
                    cache._memory.pop(key, None)
                time.sleep(0)
    except Exception as exc:  # noqa: BLE001 - recorded as a test failure
        errors.append(exc)


class TestConfigCacheLocking:
    def test_concurrent_eviction_keeps_hot_entry_consistent(self):
        from services.config_cache import ConfigCache

        cache = ConfigCache(MagicMock())
        slow = _SlowItemsDict()
        cache._memory = slow
        base = time.monotonic()
        slow["ainews:config:hot"] = (base + 1_000_000, "hot-value")
        for i in range(600):
            slow[f"ainews:config:k{i}"] = (base + 1000 + i, i)

        reader_errors = []
        writer_errors = []
        stop = threading.Event()
        reads = []
        reader = threading.Thread(
            target=lambda: reads.append(_config_cache_reader(cache, stop, reader_errors)),
        )
        writer = threading.Thread(
            target=_config_cache_writer, args=(cache, slow, writer_errors),
        )
        reader.start()
        assert slow.iteration_started.wait(timeout=2.0)
        writer.start()
        writer.join(timeout=10.0)
        stop.set()
        reader.join(timeout=10.0)

        assert not writer.is_alive()
        assert not reader.is_alive()
        assert writer_errors == []
        assert reader_errors == []
        assert reads and reads[0] > 0
        assert cache._check_memory_cache("ainews:config:hot", 300) == "hot-value"
