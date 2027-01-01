import inspect
import json
import logging
import os
import threading
import time
from typing import Any, Callable, Optional

import redis.exceptions
from pydantic import BaseModel

from utils.redis_url import with_redis_password, with_redis_ssl

logger = logging.getLogger(__name__)

_cache_instance: Optional["ConfigCache"] = None
_cache_lock = threading.Lock()
_MAX_MEMORY_ENTRIES = 500
_CACHE_DECODE_ERRORS = (
    json.JSONDecodeError,
    ImportError,
    TypeError,
    ValueError,
    AttributeError,
    KeyError,
)


def _serialize(value: Any) -> str:
    """Serialize a config value to JSON. Handles Pydantic models and plain objects."""
    if isinstance(value, BaseModel):
        return json.dumps(
            {
                "_type": "pydantic",
                "_class": f"{value.__class__.__module__}.{value.__class__.__qualname__}",
                "data": value.model_dump(),
            },
        )
    if isinstance(value, list) and value and isinstance(value[0], BaseModel):
        cls = value[0].__class__
        return json.dumps(
            {
                "_type": "pydantic_list",
                "_class": f"{cls.__module__}.{cls.__qualname__}",
                "data": [item.model_dump() for item in value],
            },
        )
    return json.dumps({"_type": "plain", "data": value})


def _deserialize(raw: str) -> Any:
    """Deserialize JSON to a config value. Reconstructs Pydantic models when possible."""
    wrapper = json.loads(raw)
    if not isinstance(wrapper, dict) or "data" not in wrapper:
        raise ValueError("Invalid config cache payload")
    data_type = wrapper.get("_type", "plain")
    data = wrapper["data"]

    if data_type == "pydantic":
        cls = _import_class(wrapper["_class"])
        return cls.model_validate(data)  # type: ignore[union-attr,attr-defined]

    if data_type == "pydantic_list":
        cls = _import_class(wrapper["_class"])
        return [cls.model_validate(item) for item in data]  # type: ignore[union-attr,attr-defined]

    return data


def _import_class(dotted_path: str) -> type:
    """Import a BaseModel class from a schemas.* path; reject other paths.

    The allowlist prevents arbitrary module imports from Redis data.
    """
    if not dotted_path.startswith("schemas."):
        raise ValueError(f"Class path not in allowlist: {dotted_path}")
    module_path, class_name = dotted_path.rsplit(".", 1)
    import importlib

    module = importlib.import_module(module_path)
    cls = getattr(module, class_name)
    if not (inspect.isclass(cls) and issubclass(cls, BaseModel)):
        raise ValueError(f"Class is not a Pydantic BaseModel: {dotted_path}")
    return cls


class ConfigCache:
    _memory: dict[str, tuple[float, Any]]

    def __init__(self, redis_client, prefix: str = "ainews:config"):
        self._redis = redis_client
        self.prefix = prefix
        self._memory = {}
        self._lock = threading.RLock()

    def _evict_stale(self) -> None:
        with self._lock:
            if len(self._memory) <= _MAX_MEMORY_ENTRIES:
                return
            now = time.monotonic()
            expired = [k for k, (exp, _) in self._memory.items() if now >= exp]
            for k in expired:
                del self._memory[k]
            if len(self._memory) > _MAX_MEMORY_ENTRIES:
                sorted_items = sorted(self._memory.items(), key=lambda x: x[1][0])
                for k, _ in sorted_items[: len(self._memory) - _MAX_MEMORY_ENTRIES]:
                    del self._memory[k]

    def _check_memory_cache(self, full_key, ttl):
        with self._lock:
            mem_entry = self._memory.get(full_key)
            if mem_entry is not None:
                expires_at, value = mem_entry
                if time.monotonic() < expires_at:
                    self._evict_stale()
                    return value
            return None

    def _read_redis_cache(self, full_key, ttl):
        try:
            cached = self._redis.get(full_key)
            if cached is not None:
                if isinstance(cached, bytes):
                    cached = cached.decode("utf-8")
                value = _deserialize(cached)
                with self._lock:
                    self._memory[full_key] = (time.monotonic() + ttl, value)
                return value
        except redis.exceptions.RedisError as e:
            logger.warning("Config cache read failed for %s: %s", full_key, e)
        except _CACHE_DECODE_ERRORS as e:
            logger.warning("Ignoring corrupt config cache entry for %s: %s", full_key, e)
        return None

    def _poll_for_cache(self, full_key, ttl):
        for _ in range(10):
            cached = self._redis.get(full_key)
            if cached is not None:
                try:
                    if isinstance(cached, bytes):
                        cached = cached.decode("utf-8")
                    value = _deserialize(cached)
                except _CACHE_DECODE_ERRORS as e:
                    logger.warning("Ignoring corrupt config cache entry for %s: %s", full_key, e)
                    return None
                with self._lock:
                    self._memory[full_key] = (time.monotonic() + ttl, value)
                return value
            if not self._redis.exists(f"lock:{full_key}"):
                break
            time.sleep(0.05)
        return None

    def _handle_cache_miss(self, full_key, key, loader_fn, ttl):
        full_lock_key = f"lock:{full_key}"
        try:
            if self._redis.set(full_lock_key, "1", nx=True, ex=10):
                try:
                    # Double-check Redis after lock
                    cached = self._redis.get(full_key)
                    if cached is not None:
                        try:
                            if isinstance(cached, bytes):
                                cached = cached.decode("utf-8")
                            value = _deserialize(cached)
                        except _CACHE_DECODE_ERRORS as e:
                            logger.warning("Ignoring corrupt config cache entry for %s: %s", full_key, e)
                        else:
                            with self._lock:
                                self._memory[full_key] = (time.monotonic() + ttl, value)
                            return value

                    value = loader_fn()
                    try:
                        self._redis.setex(full_key, ttl, _serialize(value))
                    except redis.exceptions.RedisError as e:
                        logger.warning("Config cache write failed for %s: %s", key, e)
                    with self._lock:
                        self._memory[full_key] = (time.monotonic() + ttl, value)
                        self._evict_stale()
                    return value
                finally:
                    try:
                        self._redis.delete(full_lock_key)
                    except redis.exceptions.RedisError:
                        pass
            else:
                value = self._poll_for_cache(full_key, ttl)
                if value is not None:
                    return value
                value = loader_fn()
                try:
                    self._redis.setex(full_key, ttl, _serialize(value))
                except redis.exceptions.RedisError as e:
                    logger.warning("Config cache write failed for %s: %s", key, e)
                with self._lock:
                    self._memory[full_key] = (time.monotonic() + ttl, value)
                    self._evict_stale()
                return value
        except redis.exceptions.RedisError as e:
            logger.warning("Config cache stampede protection failed for %s: %s", key, e)
            value = loader_fn()
            with self._lock:
                self._memory[full_key] = (time.monotonic() + ttl, value)
                self._evict_stale()
            return value

    def get(
        self,
        key: str,
        loader_fn: Callable[[], Any],
        ttl: int = 300,
    ) -> Any:
        full_key = f"{self.prefix}:{key}"

        val = self._check_memory_cache(full_key, ttl)
        if val is not None:
            return val

        with self._lock:
            val = self._check_memory_cache(full_key, ttl)
            if val is not None:
                return val

        val = self._read_redis_cache(full_key, ttl)
        if val is not None:
            return val

        return self._handle_cache_miss(full_key, key, loader_fn, ttl)

    def invalidate(self, key: str) -> None:
        full_key = f"{self.prefix}:{key}"
        with self._lock:
            self._memory.pop(full_key, None)
        try:
            self._redis.delete(full_key)
        except redis.exceptions.RedisError as e:
            logger.warning("Config cache invalidate failed for %s: %s", key, e)

    def invalidate_all(self) -> None:
        with self._lock:
            self._memory.clear()
        pattern = f"{self.prefix}:*"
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
            logger.warning("Config cache invalidate_all failed: %s", e)

    def invalidate_if_stale(self, key: str, config_path) -> None:
        """Invalidate cache entry if the config file has been modified since last load."""
        from pathlib import Path

        p = Path(config_path)
        if not p.exists():
            return
        mtime_key = f"{self.prefix}:{key}:mtime"
        try:
            cached_mtime_raw = self._redis.get(mtime_key)
            if cached_mtime_raw is not None:
                cached_mtime = float(
                    cached_mtime_raw.decode()
                    if isinstance(cached_mtime_raw, bytes)
                    else cached_mtime_raw,
                )
                current_mtime = p.stat().st_mtime
                if current_mtime > cached_mtime:
                    self.invalidate(key)
        except (redis.exceptions.RedisError, ValueError, OSError) as e:
            logger.warning("Staleness check failed for %s: %s", key, e)

    def _record_mtime(self, key: str, config_path) -> None:
        """Record the mtime of a config file after a successful load."""
        from pathlib import Path

        p = Path(config_path)
        if not p.exists():
            return
        mtime_key = f"{self.prefix}:{key}:mtime"
        try:
            self._redis.setex(mtime_key, 86400, str(p.stat().st_mtime))
        except (redis.exceptions.RedisError, OSError) as e:
            logger.warning("Failed to record mtime for %s: %s", key, e)


def _with_redis_password(url: str, password: str) -> str:
    """Return a Redis URL with the password embedded and percent-encoded."""
    return with_redis_password(url, password)


def get_config_cache() -> ConfigCache:
    """Return the ConfigCache singleton backed by its own Redis connection pool."""
    global _cache_instance
    if _cache_instance is not None:
        return _cache_instance
    with _cache_lock:
        if _cache_instance is not None:
            return _cache_instance
        import os as _os

        import redis

        configured_url = _os.environ.get("CONFIG_CACHE_REDIS_URL")
        if configured_url:
            url = configured_url
        else:
            broker_url = _os.environ.get("CELERY_BROKER_URL") or "redis://localhost:6379/1"
            url = broker_url.replace("/0", "/1").replace("/2", "/1")
        password = _os.environ.get("REDIS_PASSWORD") or _os.environ.get("CONFIG_CACHE_REDIS_PASSWORD")
        if password:
            url = _with_redis_password(url, password)

        redis_max_conn = int(os.environ.get("REDIS_MAX_CONNECTIONS", "20"))
        ssl_env = _os.environ.get("REDIS_SSL", "").lower()
        url = with_redis_ssl(url, ssl_env == "true")
        pool = redis.ConnectionPool.from_url(
            url,
            max_connections=redis_max_conn,
            socket_timeout=5,
        )
        client = redis.Redis(connection_pool=pool)
        _cache_instance = ConfigCache(client, prefix="ainews:config")
        return _cache_instance


def reset_config_cache() -> None:
    """Reset the singleton (for testing)."""
    global _cache_instance
    with _cache_lock:
        _cache_instance = None
