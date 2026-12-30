"""Redis utility functions with atomic operations."""

import logging
import weakref
from typing import Any

import redis.exceptions

logger = logging.getLogger(__name__)

_RELEASE_LOCK_SCRIPT = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""

_REFRESH_LOCK_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('expire', KEYS[1], tonumber(ARGV[2]))
else
    return 0
end
"""

# Cache compiled scripts per Redis client (weakref to avoid leaks)
_script_cache: weakref.WeakValueDictionary[int, Any] = weakref.WeakValueDictionary()


def acquire_lock(redis_client, lock_key: str, lock_value: str, ttl: int) -> bool:
    """Acquire a Redis lock with SET NX EX; return False if held or Redis fails."""
    try:
        acquired = redis_client.set(lock_key, lock_value, nx=True, ex=ttl)
        return bool(acquired)
    except redis.exceptions.RedisError:
        logger.warning("Failed to acquire lock %s", lock_key)
        return False


def release_lock(redis_client, lock_key: str, lock_value: str) -> bool:
    """Release the lock only if its value matches, atomically via Lua.

    Returns True when released and False when not held by us or Redis fails.
    """
    try:
        client_id = id(redis_client)
        script = _script_cache.get(client_id)
        if script is None:
            script = redis_client.register_script(_RELEASE_LOCK_SCRIPT)
            _script_cache[client_id] = script
        result = script(keys=[lock_key], args=[lock_value])
        return bool(result)
    except redis.exceptions.RedisError:
        logger.warning("Failed to release lock %s", lock_key)
        return False


def refresh_lock(redis_client, lock_key: str, lock_value: str, ttl: int) -> bool:
    """Refresh the lock TTL only if its value matches, atomically via Lua.

    Returns True when refreshed and False when not held by us or Redis fails.
    """
    try:
        client_id = id(redis_client)
        script = _script_cache.get(client_id)
        if script is None:
            script = redis_client.register_script(_REFRESH_LOCK_SCRIPT)
            _script_cache[client_id] = script
        result = script(keys=[lock_key], args=[lock_value, ttl])
        return bool(result)
    except redis.exceptions.RedisError:
        logger.warning("Failed to refresh lock %s", lock_key)
        return False
