import threading
from typing import Any

_app_cache: dict[str, Any] = {}
_app_cache_lock = threading.Lock()


def clear_app_cache():
    """Clear cached Flask app instances. Call after config changes.

    Emptied in place: modules that imported ``_app_cache`` directly would
    keep a reference to a rebound dict and serve the stale application.
    """
    with _app_cache_lock:
        _app_cache.clear()
