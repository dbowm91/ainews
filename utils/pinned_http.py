"""HTTP connections pinned to a pre-validated IP without global state."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse

import requests
import requests.adapters
from requests.cookies import extract_cookies_to_jar
from requests.hooks import dispatch_hook
import urllib3.connection
import urllib3.connectionpool
import urllib3.poolmanager
import urllib3.util.connection

from utils.url import UnsafeURLError


class PinnedHTTPConnection(urllib3.connection.HTTPConnection):
    """HTTPConnection that TCP-connects to a pre-validated IP instead of resolving DNS."""

    def __init__(self, *args, pinned_ip: str = "", **kwargs):
        self._pinned_ip = pinned_ip
        super().__init__(*args, **kwargs)

    def _new_conn(self):
        conn = urllib3.util.connection.create_connection(
            (self._pinned_ip, self.port or (443 if self.scheme == "https" else 80)),
            self.timeout,
        )
        return conn


class PinnedHTTPSConnection(urllib3.connection.HTTPSConnection):
    """HTTPSConnection pinned to an IP; TLS uses the original hostname for SNI."""

    def __init__(self, *args, pinned_ip: str = "", **kwargs):
        self._pinned_ip = pinned_ip
        super().__init__(*args, **kwargs)

    def _new_conn(self):
        conn = urllib3.util.connection.create_connection(
            (self._pinned_ip, self.port or 443),
            self.timeout,
        )
        return conn


class PinnedHTTPConnectionPool(urllib3.connectionpool.HTTPConnectionPool):
    """Connection pool that uses PinnedHTTPConnection."""

    ConnectionCls = PinnedHTTPConnection

    def _new_conn(self):
        conn = self.ConnectionCls(
            host=self.host,
            port=self.port,
            timeout=self.timeout,
            pinned_ip=getattr(self, "pinned_ip", ""),
        )
        return conn


class PinnedHTTPSConnectionPool(urllib3.connectionpool.HTTPSConnectionPool):
    """Connection pool that uses PinnedHTTPSConnection."""

    ConnectionCls = PinnedHTTPSConnection

    def _new_conn(self):
        conn = self.ConnectionCls(
            host=self.host,
            port=self.port,
            timeout=self.timeout,
            pinned_ip=getattr(self, "pinned_ip", ""),
        )
        return conn


class PinnedPoolManager(urllib3.poolmanager.PoolManager):
    """PoolManager that injects the pinned IP into connection pools."""

    def __init__(self, pinned_ip: str = "", original_host: str = "", **kwargs):
        super().__init__(**kwargs)
        self._pinned_ip = pinned_ip
        self._original_host = original_host
        # super().__init__() installs module-default pool classes.
        self.pool_classes_by_scheme = {
            "http": PinnedHTTPConnectionPool,
            "https": PinnedHTTPSConnectionPool,
        }

    def _new_pool(self, scheme, host, port, **kwargs):
        pool = super()._new_pool(scheme, host, port, **kwargs)
        pool.pinned_ip = self._pinned_ip
        pool.original_host = self._original_host
        return pool


class PinnedIPAdapter(requests.adapters.HTTPAdapter):
    """HTTPAdapter that pins connections to a validated IP without global state.

    Each connection object carries its own pinned IP in a PinnedPoolManager.
    """

    def __init__(
        self,
        pinned_ip: str,
        original_host: str,
        original_port: int | None = None,
        scheme: str = "https",
        **kwargs,
    ):
        self.pinned_ip = pinned_ip
        self.original_host = original_host
        self.original_port = original_port
        self.scheme = scheme
        super().__init__(**kwargs)

    def _host_header(self) -> str:
        """Return the Host header value, including port for non-default ports."""
        host = self.original_host
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        default_port = 443 if self.scheme == "https" else 80
        if self.original_port is not None and self.original_port != default_port:
            return f"{host}:{self.original_port}"
        return host

    def init_poolmanager(self, *args, **kwargs):
        self.poolmanager = PinnedPoolManager(
            pinned_ip=self.pinned_ip,
            original_host=self.original_host,
        )

    def send(  # type: ignore[override]
        self, request: requests.PreparedRequest, **kwargs: Any
    ) -> requests.Response:
        request.headers["Host"] = self._host_header()
        return super().send(request, **kwargs)


def _default_port(scheme: str | bytes) -> int | None:
    raw = scheme.decode() if isinstance(scheme, bytes) else scheme
    normalized = (raw or "").lower()
    if normalized == "https":
        return 443
    if normalized == "http":
        return 80
    return None


def _drop_header(headers: dict[str, str], name: str) -> None:
    """Remove a header case-insensitively from a prepared header mapping."""
    for key in list(headers):
        if key.lower() == name.lower():
            headers.pop(key, None)


_SENSITIVE_HEADER_MARKERS = (
    "auth",
    "key",
    "token",
    "secret",
    "cookie",
    "credential",
    "session",
    "signature",
    "password",
)
_AUTH_VALUE_SCHEMES = frozenset(
    {
        "bearer",
        "basic",
        "digest",
        "token",
        "negotiate",
        "oauth",
        "aws4-hmac-sha256",
    }
)


def _header_is_sensitive(name: str, value: object) -> bool:
    """Return whether a header carries credentials or host-scoped state."""
    if any(marker in name.lower() for marker in _SENSITIVE_HEADER_MARKERS):
        return True
    raw = value.decode("latin-1") if isinstance(value, bytes) else str(value)
    first = raw.strip().split(None, 1)[0].lower() if raw.strip() else ""
    return first in _AUTH_VALUE_SCHEMES


def _get_header(headers: dict[str, str], name: str) -> str | None:
    """Return a header value case-insensitively."""
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return None


def _merge_cookie_headers(old: str, new: str) -> str:
    """Merge cookie pairs with new values overriding same-name old values."""
    pairs: dict[str, str] = {}
    order: list[str] = []
    for raw in (old, new):
        for part in raw.split(";"):
            part = part.strip()
            if not part:
                continue
            name, sep, value = part.partition("=")
            name = name.strip()
            if not name:
                continue
            if name not in pairs:
                order.append(name)
            pairs[name] = f"{name}={value}" if sep else name
    return "; ".join(pairs[name] for name in order)


def prepare_redirect_request(
    request: requests.PreparedRequest,
    response: requests.Response,
    redirect_url: str,
) -> requests.PreparedRequest:
    """Build a redirect request without leaking host-scoped credentials."""
    method = request.method or "GET"
    if response.status_code in (301, 302, 303) and method not in ("HEAD", "OPTIONS"):
        method = "GET"

    headers = dict(request.headers)
    _drop_header(headers, "Host")
    if response.status_code in (301, 302, 303) and method == "GET":
        _drop_header(headers, "Content-Length")
        _drop_header(headers, "Content-Type")

    try:
        orig = urlparse(request.url)
        new = urlparse(redirect_url)
        orig_port = orig.port if orig.port is not None else _default_port(orig.scheme)
        new_port = new.port if new.port is not None else _default_port(new.scheme)
        scope_changed = (
            (orig.scheme or "").lower() != (new.scheme or "").lower()
            or (orig.hostname or "").lower() != (new.hostname or "").lower()
            or orig_port != new_port
        )
    except ValueError:
        scope_changed = True
    old_cookie_header = ""
    if scope_changed:
        for name, value in list(headers.items()):
            if _header_is_sensitive(name, value):
                headers.pop(name, None)
    else:
        old_cookie_header = _get_header(headers, "Cookie") or ""
        _drop_header(headers, "Cookie")

    data = request.body if method != "GET" else None
    prepared = requests.Request(
        method=method, url=redirect_url, headers=headers, data=data,
    ).prepare()
    if not scope_changed:
        prepared.prepare_cookies(response.cookies)
        new_cookie_header = prepared.headers.get("Cookie") or ""
        merged_cookies = _merge_cookie_headers(old_cookie_header, new_cookie_header)
        if merged_cookies:
            prepared.headers["Cookie"] = merged_cookies
    return prepared


class PinnedSSRFSessionMixin:
    """Session mixin that pins every hop to an IP validated for that hop."""

    _pinned_max_adapters = 64

    if TYPE_CHECKING:
        cookies: requests.cookies.RequestsCookieJar

        def get_adapter(self, url: str) -> requests.adapters.BaseAdapter: ...

    def __init__(self, *args, **kwargs):
        self._pinned_adapters: dict[tuple, PinnedIPAdapter] = {}
        self._pinned_adapters_lock = threading.Lock()
        super().__init__(*args, **kwargs)  # type: ignore[misc]

    def _resolve_pinned_ip(self, url: str, allow_private: bool) -> str:
        raise NotImplementedError

    def _adapter_for(self, url: str, ip: str) -> PinnedIPAdapter:
        parsed = urlparse(url)
        key = (
            parsed.scheme,
            (parsed.hostname or "").lower(),
            parsed.port,
            ip,
        )
        with self._pinned_adapters_lock:
            adapter = self._pinned_adapters.get(key)
            if adapter is not None:
                return adapter

        base = self.get_adapter(f"{parsed.scheme}://{parsed.hostname or ''}")
        retries = getattr(base, "max_retries", 0)
        adapter = PinnedIPAdapter(
            pinned_ip=ip,
            original_host=parsed.hostname or "",
            original_port=parsed.port,
            scheme=parsed.scheme or "https",
            max_retries=retries,
        )
        evicted: PinnedIPAdapter | None = None
        with self._pinned_adapters_lock:
            existing = self._pinned_adapters.get(key)
            if existing is not None:
                adapter.close()
                return existing
            if len(self._pinned_adapters) >= self._pinned_max_adapters:
                evicted_key = next(iter(self._pinned_adapters))
                evicted = self._pinned_adapters.pop(evicted_key)
            self._pinned_adapters[key] = adapter
        if evicted is not None:
            evicted.close()
        return adapter

    def _extract_cookies(
        self, request: requests.PreparedRequest, response: requests.Response,
    ) -> None:
        raw = getattr(response, "raw", None)
        if raw is None:
            return
        try:
            extract_cookies_to_jar(self.cookies, request, raw)
        except (AttributeError, ValueError, TypeError):
            return

    def _send_hop(
        self,
        request: requests.PreparedRequest,
        allow_private: bool,
        *,
        stream: bool,
        timeout,
        verify,
        cert,
        proxies,
        resolved_ip: str | None = None,
    ) -> requests.Response:
        url = request.url or ""
        ip = resolved_ip or self._resolve_pinned_ip(url, allow_private)
        adapter = self._adapter_for(url, ip)
        response = adapter.send(
            request, stream=stream, timeout=timeout, verify=verify,
            cert=cert, proxies=proxies,
        )
        dispatch_hook("response", request.hooks, response, stream=stream)
        self._extract_cookies(request, response)
        return response

    def send(self, request, **kwargs):  # type: ignore[override]
        stream = kwargs.get("stream", False)
        timeout = kwargs.get("timeout")
        verify = kwargs.get("verify", True)
        cert = kwargs.get("cert")
        proxies = kwargs.get("proxies", {})
        allow_redirects = kwargs.pop("allow_redirects", True)
        allow_private = bool(
            kwargs.pop("allow_private", getattr(self, "allow_private", False))
        )

        resp = self._send_hop(
            request, allow_private, stream=stream, timeout=timeout,
            verify=verify, cert=cert, proxies=proxies,
        )
        if not allow_redirects:
            return resp

        redirect_count = 0
        max_redirects = getattr(self, "max_redirects", 30)
        while resp.is_redirect:
            redirect_count += 1
            if redirect_count > max_redirects:
                resp.close()
                raise requests.exceptions.TooManyRedirects(
                    f"Exceeded {max_redirects} redirects"
                )

            location = resp.headers.get("Location")
            if not location:
                break

            try:
                redirect_url = urljoin(request.url, location)
                prepared = prepare_redirect_request(request, resp, redirect_url)
            except (ValueError, requests.exceptions.RequestException) as exc:
                resp.close()
                raise UnsafeURLError(f"Invalid redirect location: {exc}") from exc
            try:
                next_ip = self._resolve_pinned_ip(redirect_url, allow_private)
            except Exception:
                resp.close()
                raise
            resp.close()
            resp = self._send_hop(
                prepared, allow_private, stream=stream, timeout=timeout,
                verify=verify, cert=cert, proxies=proxies, resolved_ip=next_ip,
            )
            request = prepared

        return resp

    def close(self) -> None:
        with self._pinned_adapters_lock:
            adapters = list(self._pinned_adapters.values())
            self._pinned_adapters.clear()
        for adapter in adapters:
            adapter.close()
        super().close()  # type: ignore[misc]
