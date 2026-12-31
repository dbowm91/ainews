"""Tests for services/cache.py (ResponseCache)."""

import time
from unittest.mock import MagicMock

import pytest
import redis.exceptions


@pytest.fixture
def redis_client():
    """Create a mock Redis client with in-memory store."""
    store = {}
    client = MagicMock()
    pipe_mock = MagicMock()

    def get(key):
        return store.get(key)

    def setex(key, ttl, value):
        store[key] = value

    def delete(*keys):
        for k in keys:
            store.pop(k, None)

    def scan(cursor=0, match=None, count=100):
        import fnmatch

        matched = [k for k in store if fnmatch.fnmatch(k, match)] if match else []
        return 0, matched

    def pipe_delete(key):
        store.pop(key, None)

    pipe_mock.delete = MagicMock(side_effect=pipe_delete)
    pipe_mock.execute = MagicMock(return_value=[])

    client.get = MagicMock(side_effect=get)
    client.setex = MagicMock(side_effect=setex)
    client.delete = MagicMock(side_effect=delete)
    client.scan = MagicMock(side_effect=scan)
    client.pipeline = MagicMock(return_value=pipe_mock)
    client._store = store
    return client


class TestResponseCacheGet:
    def test_get_empty(self, redis_client):
        from services.cache import ResponseCache

        cache = ResponseCache(redis_client)
        assert cache.get("nonexistent") is None

    def test_get_hit_redis(self, redis_client):
        from services.cache import ResponseCache

        cache = ResponseCache(redis_client)
        cache.set("key1", {"data": "value"}, ttl=120)
        cache._memory.clear()
        assert cache.get("key1") == {"data": "value"}

    def test_get_hit_memory(self, redis_client):
        from services.cache import ResponseCache

        cache = ResponseCache(redis_client)
        cache.set("key1", "hello", ttl=120)
        assert cache.get("key1") == "hello"
        assert cache._hits == 1

    def test_get_expired_memory_falls_through(self, redis_client):
        from services.cache import ResponseCache

        cache = ResponseCache(redis_client)
        cache.set("key1", "value", ttl=120)
        full_key = cache._make_key("key1")
        cache._memory[full_key] = (
            time.monotonic() - 1,
            time.monotonic() - 1,
            '"stale"',
        )
        assert cache.get("key1") == "value"

    def test_l1_hit_does_not_reset_redis_ttl(self, redis_client):
        from services.cache import ResponseCache

        cache = ResponseCache(redis_client)
        cache.set("feed", "xml", ttl=600)
        assert cache.get("feed") == "xml"
        redis_client.setex.assert_called_once_with(cache._make_key("feed"), 600, '"xml"')
        redis_client.expire.assert_not_called()


class TestResponseCacheSet:
    def test_set_and_get_roundtrip(self, redis_client):
        from services.cache import ResponseCache

        cache = ResponseCache(redis_client)
        cache.set("mykey", [1, 2, 3], ttl=60)
        assert cache.get("mykey") == [1, 2, 3]

    def test_set_writes_to_redis(self, redis_client):
        from services.cache import ResponseCache

        cache = ResponseCache(redis_client)
        cache.set("k", "v", ttl=30)
        redis_client.setex.assert_called_once()


class TestResponseCacheGetOrSet:
    def test_returns_cached(self, redis_client):
        from services.cache import ResponseCache

        cache = ResponseCache(redis_client)
        cache.set("k", "cached", ttl=120)
        loader = MagicMock(return_value="fresh")
        result = cache.get_or_set("k", loader, ttl=120)
        assert result == "cached"
        loader.assert_not_called()

    def test_calls_loader_on_miss(self, redis_client):
        from services.cache import ResponseCache

        cache = ResponseCache(redis_client)
        loader = MagicMock(return_value="computed")
        result = cache.get_or_set("k", loader, ttl=120)
        assert result == "computed"
        loader.assert_called_once()


class TestResponseCacheInvalidate:
    def test_invalidate_specific(self, redis_client):
        from services.cache import ResponseCache

        cache = ResponseCache(redis_client)
        cache.set("k1", "v1", ttl=120)
        cache.set("k2", "v2", ttl=120)
        cache.invalidate("k1")
        assert cache.get("k1") is None
        assert cache.get("k2") == "v2"

    def test_invalidate_prefix(self, redis_client):
        from services.cache import ResponseCache

        cache = ResponseCache(redis_client)
        cache.set("rss:all:url1", "xml1", ttl=120)
        cache.set("rss:topic:url2", "xml2", ttl=120)
        cache.set("other:key", "v", ttl=120)
        cache.invalidate_prefix("rss:")
        assert cache.get("rss:all:url1") is None
        assert cache.get("rss:topic:url2") is None
        assert cache.get("other:key") == "v"

    def test_invalidate_uses_memory_lock(self, redis_client):
        import threading

        from services.cache import ResponseCache

        class RecordingLock:
            def __init__(self):
                self._lock = threading.Lock()
                self.entered = False

            def __enter__(self):
                self.entered = True
                return self._lock.__enter__()

            def __exit__(self, *exc):
                return self._lock.__exit__(*exc)

        cache = ResponseCache(redis_client)
        cache.set("k1", "v1", ttl=120)
        recording = RecordingLock()
        cache._memory_lock = recording
        cache.invalidate("k1")
        assert recording.entered is True
        assert cache.get("k1") is None


class TestResponseCacheStats:
    def test_stats_empty(self, redis_client):
        from services.cache import ResponseCache

        cache = ResponseCache(redis_client)
        stats = cache.get_stats()
        assert stats["hits"] == 0
        assert stats["misses"] == 0

    def test_stats_with_activity(self, redis_client):
        from services.cache import ResponseCache

        cache = ResponseCache(redis_client)
        cache.set("k", "v", ttl=120)
        cache.get("k")
        cache.get("missing")
        stats = cache.get_stats()
        assert stats["hits"] == 1
        assert stats["misses"] == 1
        assert stats["hit_rate"] == 0.5


class TestResponseCacheRedisError:
    def test_get_redis_error_returns_none(self):
        bad_redis = MagicMock()
        bad_redis.get.side_effect = redis.exceptions.ConnectionError("down")
        from services.cache import ResponseCache

        cache = ResponseCache(bad_redis)
        assert cache.get("k") is None

    def test_set_redis_error_does_not_raise(self):
        bad_redis = MagicMock()
        bad_redis.setex.side_effect = redis.exceptions.ConnectionError("down")
        from services.cache import ResponseCache

        cache = ResponseCache(bad_redis)
        cache.set("k", "v", ttl=120)


class TestResponseCacheKeyHashing:
    def test_long_key_is_hashed(self, redis_client):
        import hashlib

        from services.cache import ResponseCache

        cache = ResponseCache(redis_client)
        long_key = "x" * 300
        cache.set(long_key, "val", ttl=120)
        hashed = hashlib.sha256(long_key.encode()).hexdigest()
        assert f"ainews:cache:{hashed}" in cache._memory


class _FakePubSub:
    def __init__(self, on_message=None):
        self._messages = []
        self._on_message = on_message

    def subscribe(self, channel):
        self._messages.append({"type": "subscribe", "channel": channel})
        if self._on_message is not None:
            self._messages.append({"type": "message", "channel": channel, "data": b"1"})

    def get_message(self, timeout=None):
        if not self._messages:
            return None
        message = self._messages.pop(0)
        if message["type"] == "message" and self._on_message is not None:
            self._on_message()
        return message

    def unsubscribe(self, channel):
        pass

    def close(self):
        pass


class TestResponseCacheFollower:
    def test_subscribe_confirmation_does_not_return_none(self):
        import json

        from services.cache import ResponseCache

        store = {}
        redis = MagicMock()
        redis.get.side_effect = store.get
        redis.set.return_value = False
        cache = ResponseCache(redis)
        full_key = cache._make_key("shared")

        def deliver():
            store[full_key] = json.dumps("leader-value")

        redis.pubsub.return_value = _FakePubSub(deliver)
        loader = MagicMock(return_value="fallback")
        result = cache.get_or_set("shared", loader, ttl=1)
        assert result == "leader-value"
        loader.assert_not_called()

    def test_timeout_falls_back_to_loader(self):
        from services.cache import ResponseCache

        redis = MagicMock()
        redis.get.return_value = None
        redis.set.return_value = False
        redis.pubsub.return_value = _FakePubSub()
        cache = ResponseCache(redis)
        loader = MagicMock(return_value="fallback")
        result = cache.get_or_set("shared", loader, ttl=0.01)
        assert result == "fallback"
        loader.assert_called_once()


def test_invalidate_publication_cache_clears_public_keys(monkeypatch):
    from services import publication

    class _PrefixCache:
        def __init__(self):
            self.keys = {
                "pub:article_detail:v2:view:page:abc123",
                "pub:related:v2:42:limit:5",
                "pub:index:v2:view:page:page:1",
                "articles:list:page:1",
                "topic_note:ai:none",
            }

        def invalidate_prefix(self, prefix):
            self.keys = {key for key in self.keys if not key.startswith(prefix)}

    cache = _PrefixCache()
    monkeypatch.setattr("services.cache.get_response_cache", lambda: cache)
    publication.invalidate_publication_cache()
    assert cache.keys == {"topic_note:ai:none"}
