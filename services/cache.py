"""Redis-backed response cache with an in-process L1 fallback and LRU eviction."""

import hashlib
import json
import logging
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Optional

import redis.exceptions

logger = logging.getLogger(__name__)

_cache_instance: Optional["ResponseCache"] = None
_cache_scope: str = ""
_cache_lock = threading.Lock()

_L1_CACHE_MAXSIZE = 1000
_L1_CACHE_TTL = 5


def _get_l1_cache_maxsize() -> int:
    """Get L1 cache max size from Flask config, falling back to default."""
    from services.config_utils import get_config_with_default

    return get_config_with_default("L1_CACHE_MAXSIZE", _L1_CACHE_MAXSIZE)


def _get_l1_ttl() -> int:
    """Get the maximum lifetime of an in-process cache entry.

    The in-process layer must expire quickly so that an invalidation applied
    in another worker becomes visible here.
    """
    from services.config_utils import get_config_with_default

    return get_config_with_default("L1_CACHE_TTL", _L1_CACHE_TTL)


def scope_for_database(database_uri: str) -> str:
    """Return a short, stable identifier for a database URI.

    The identifier is part of every cache key, so two deployments that share
    a Redis instance (a developer machine and a staging box, for example)
    cannot read each other's cached documents. The URI is hashed rather than
    embedded, because it can contain credentials.
    """
    if not database_uri:
        return "default"
    return hashlib.sha256(database_uri.encode("utf-8")).hexdigest()[:12]


def set_cache_scope(scope: str) -> None:
    """Set the namespace scope used by cache instances created from now on.

    The application factory calls this once it knows which database it
    serves, so the scope does not depend on which request happens to create
    the cache singleton first.
    """
    global _cache_scope
    with _cache_lock:
        _cache_scope = scope


def current_cache_scope() -> str:
    """Return the cache namespace scope for the running application."""
    return _current_scope()


def _current_scope() -> str:
    """Return the active cache scope, falling back to the running app."""
    if _cache_scope:
        return _cache_scope
    try:
        from flask import current_app

        uri = current_app.config.get("SQLALCHEMY_DATABASE_URI", "") or ""
    except RuntimeError:
        uri = ""
    return scope_for_database(uri)


class ResponseCache:
    """Redis-backed cache with an in-memory L1 layer and LRU eviction.

    The key namespace is scoped to the database this process serves, so two
    deployments that share a Redis instance never read each other's documents.
    """

    _memory: OrderedDict[str, tuple[float, float, str]]

    def __init__(self, redis_client, prefix: str = "ainews:cache", scope: str = ""):
        self._redis = redis_client
        self.prefix = f"{prefix}:{scope}" if scope else prefix
        self._memory = OrderedDict()
        self._hits = 0
        self._misses = 0
        self._memory_lock = threading.Lock()

    def record_hit(self) -> None:
        """Record a cache hit, using Redis if available, else in-memory."""
        self._hits += 1
        try:
            self._redis.hincrby(f"{self.prefix}:stats", "hits", 1)
        except redis.exceptions.RedisError:
            pass

    def record_miss(self) -> None:
        """Record a cache miss, using Redis if available, else in-memory."""
        self._misses += 1
        try:
            self._redis.hincrby(f"{self.prefix}:stats", "misses", 1)
        except redis.exceptions.RedisError:
            pass

    def _evict_batch(self, batch: int = 5) -> None:
        """Remove expired entries from the head of the OrderedDict."""
        now = time.monotonic()
        with self._memory_lock:
            for _ in range(batch):
                if not self._memory:
                    break
                key, (exp, _, _) = next(iter(self._memory.items()))
                if now >= exp:
                    del self._memory[key]
                else:
                    break

    def _make_key(self, key: str) -> str:
        """Create a namespaced cache key. Hash long keys to avoid Redis key limits."""
        if len(key) > 200:
            key = hashlib.sha256(key.encode()).hexdigest()
        return f"{self.prefix}:{key}"

    def get(self, key: str) -> Any | None:
        """Get a cached value. Returns None on miss or error."""
        self._evict_batch()
        full_key = self._make_key(key)

        mem_entry = self._memory.get(full_key)
        if mem_entry is not None:
            expires_at, _, raw = mem_entry
            if time.monotonic() < expires_at:
                try:
                    value = json.loads(raw)
                except (json.JSONDecodeError, TypeError, ValueError):
                    with self._memory_lock:
                        self._memory.pop(full_key, None)
                    logger.warning("Discarding corrupt cache entry for %s", key)
                else:
                    with self._memory_lock:
                        self._memory[full_key] = (expires_at, time.monotonic(), raw)
                        self._memory.move_to_end(full_key)
                    self.record_hit()
                    return value
            else:
                with self._memory_lock:
                    self._memory.pop(full_key, None)

        try:
            cached = self._redis.get(full_key)
            if cached is not None:
                raw = cached.decode("utf-8") if isinstance(cached, bytes) else cached
                try:
                    value = json.loads(raw)
                except (json.JSONDecodeError, TypeError, ValueError):
                    logger.warning("Discarding corrupt cache entry for %s", key)
                    try:
                        self._redis.delete(full_key)
                    except redis.exceptions.RedisError:
                        pass
                else:
                    self.record_hit()
                    return value
        except redis.exceptions.RedisError as e:
            logger.warning("Cache read failed for %s: %s", key, e)

        self.record_miss()
        return None

    def set(self, key: str, value: Any, ttl: int = 120) -> None:
        """Cache *value* with TTL in seconds.

        The L1 entry expires within ``L1_CACHE_TTL`` even when Redis lives
        longer, so cross-worker invalidation stays visible within seconds.
        """
        full_key = self._make_key(key)
        raw = json.dumps(value)

        self._evict_batch()
        local_ttl = min(ttl, _get_l1_ttl())
        with self._memory_lock:
            if (
                len(self._memory) >= _get_l1_cache_maxsize()
                and full_key not in self._memory
            ):
                self._memory.popitem(last=False)
            self._memory[full_key] = (time.monotonic() + local_ttl, time.monotonic(), raw)

        try:
            self._redis.setex(full_key, ttl, raw)
        except redis.exceptions.RedisError as e:
            logger.warning("Cache write failed for %s: %s", key, e)

    def get_or_set(self, key: str, loader_fn: Callable[[], Any], ttl: int = 120) -> Any:
        """Get from cache or compute and cache. Uses per-key locking with pub/sub notification."""
        cached = self.get(key)
        if cached is not None:
            return cached

        full_key = self._make_key(key)
        lock_key = f"lock:{full_key}"
        done_channel = f"done:{full_key}"

        try:
            if self._redis.set(lock_key, "1", nx=True, ex=ttl):
                try:
                    cached = self.get(key)
                    if cached is not None:
                        return cached
                    value = loader_fn()
                    self.set(key, value, ttl)
                    return value
                finally:
                    try:
                        self._redis.publish(done_channel, "1")
                    except redis.exceptions.RedisError:
                        pass
                    try:
                        self._redis.delete(lock_key)
                    except redis.exceptions.RedisError:
                        pass
            else:
                pubsub = self._redis.pubsub()
                try:
                    pubsub.subscribe(done_channel)
                    cached = self.get(key)
                    if cached is not None:
                        return cached
                    deadline = time.monotonic() + ttl
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        if not self._redis.exists(lock_key):
                            break
                        message = pubsub.get_message(timeout=min(remaining, 1.0))
                        if message and message.get("type") == "message":
                            break
                    cached = self.get(key)
                    if cached is not None:
                        return cached
                finally:
                    pubsub.unsubscribe(done_channel)
                    pubsub.close()
                value = loader_fn()
                self.set(key, value, ttl)
                return value
        except redis.exceptions.RedisError as e:
            logger.warning("Failed to acquire cache lock for %s: %s", lock_key, e)
            value = loader_fn()
            self.set(key, value, ttl)
            return value

    def invalidate(self, key: str) -> None:
        """Remove a specific cache entry."""
        full_key = self._make_key(key)
        with self._memory_lock:
            self._memory.pop(full_key, None)
        try:
            self._redis.delete(full_key)
        except redis.exceptions.RedisError as e:
            logger.warning("Cache invalidate failed for %s: %s", key, e)

    def invalidate_prefix(self, prefix: str) -> None:
        """Invalidate all keys matching a prefix pattern."""
        pattern = f"{self._make_key(prefix)}*"
        with self._memory_lock:
            to_remove = [
                k for k in self._memory if k.startswith(self._make_key(prefix))
            ]
            for k in to_remove:
                del self._memory[k]
        try:
            cursor = 0
            while True:
                cursor, keys = self._redis.scan(cursor=cursor, match=pattern, count=100)
                if keys:
                    pipe = self._redis.pipeline()
                    for key in keys:
                        pipe.delete(key)
                    pipe.execute()
                if cursor == 0:
                    break
        except redis.exceptions.RedisError as e:
            logger.warning("Cache invalidate_prefix failed: %s", e)

    def get_stats(self) -> dict:
        """Return cache hit/miss statistics from Redis with in-memory fallback."""
        try:
            stats = self._redis.hgetall(f"{self.prefix}:stats")
            if not isinstance(stats, dict):
                raise TypeError("Invalid stats from Redis")
            # Redis may return bytes keys/values.
            hits_raw = stats.get(b"hits") or stats.get("hits")
            misses_raw = stats.get(b"misses") or stats.get("misses")
            hits = int(hits_raw.decode() if isinstance(hits_raw, bytes) else hits_raw or 0)
            misses = int(misses_raw.decode() if isinstance(misses_raw, bytes) else misses_raw or 0)
        except (redis.exceptions.RedisError, TypeError,
                ValueError, AttributeError):
            hits = self._hits
            misses = self._misses
        total = hits + misses
        return {
            "hits": hits,
            "misses": misses,
            "hit_rate": round(hits / total, 3) if total > 0 else 0,
            "memory_entries": len(self._memory),
        }


class NullResponseCache:
    """A response cache that stores nothing.

    Used when the application disables response caching. The testing
    configuration does, so that a test run never publishes rendered documents
    into a Redis instance that a development or production instance also
    uses.
    """

    prefix = "ainews:cache:disabled"

    def get(self, key: str) -> None:
        return None

    def set(self, key: str, value: Any, ttl: int = 120) -> None:
        return None

    def get_or_set(self, key: str, loader_fn: Callable[[], Any], ttl: int = 120) -> Any:
        return loader_fn()

    def invalidate(self, key: str) -> None:
        return None

    def invalidate_prefix(self, prefix: str) -> None:
        return None

    def get_stats(self) -> dict:
        return {"hits": 0, "misses": 0, "hit_rate": 0.0, "memory_entries": 0}


def get_response_cache() -> ResponseCache:
    """Get or create the singleton ResponseCache instance (thread-safe)."""
    global _cache_instance
    if _cache_instance is not None:
        return _cache_instance
    with _cache_lock:
        if _cache_instance is not None:
            return _cache_instance
        from extensions import get_redis
        from services.config_utils import get_config_with_default

        if not get_config_with_default(
            "RESPONSE_CACHE_ENABLED", True, log_missing=False
        ):
            return NullResponseCache()  # type: ignore[return-value]

        _cache_instance = ResponseCache(get_redis(), scope=_current_scope())
        return _cache_instance


def reset_response_cache() -> None:
    """Reset the singleton (for testing)."""
    global _cache_instance
    with _cache_lock:
        _cache_instance = None
