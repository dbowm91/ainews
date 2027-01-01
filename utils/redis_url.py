"""Pure helpers for Redis connection URL construction."""

from __future__ import annotations

from urllib.parse import quote, urlparse, urlunparse


def with_redis_password(url: str, password: str) -> str:
    """Return a Redis URL with the password embedded and percent-encoded."""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if not host:
        return url
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    auth = f":{quote(password, safe='')}"
    if parsed.username:
        auth = f"{parsed.username}{auth}"
    netloc = f"{auth}@{host}"
    if parsed.port:
        netloc += f":{parsed.port}"
    return urlunparse(
        (parsed.scheme, netloc, parsed.path, parsed.params, parsed.query, parsed.fragment),
    )


def with_redis_ssl(url: str, enabled: bool) -> str:
    """Upgrade redis:// to rediss:// when Redis TLS is explicitly enabled."""
    if enabled and url.startswith("redis://"):
        return "rediss://" + url[len("redis://"):]
    return url
