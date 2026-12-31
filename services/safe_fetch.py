"""Safe URL fetching with SSRF protection and DNS rebinding mitigation.

DNS resolution is fail-closed: resolve once per hop, validate every resolved
IP, reject if any is blocked, and pin the first validated IP to the connection.
Pinned transport classes connect directly to that IP while keeping the original
hostname for TLS SNI; each redirect hop uses a fresh session with
``trust_env = False`` and ``proxies={}``. ``safe_fetch_url`` adds manual
redirect validation, streaming byte limits, and content-type allowlisting.
All network validation delegates to :mod:`services.url`.
"""

from __future__ import annotations

import logging
import os
import time
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urljoin

import requests
import requests.adapters
import urllib3.connection
import urllib3.connectionpool
import urllib3.poolmanager
import urllib3.util.connection

from services.url import UnsafeURLError, _resolve_and_check, validate_url_safe

logger = logging.getLogger(__name__)

__all__ = [
    "SafeFetchContentTypeError",
    "SafeFetchError",
    "SafeFetchLimits",
    "SafeFetchResult",
    "SafeFetchTooLargeError",
    "SafeFetchTimeoutError",
    "UnsafeFetchError",
    "safe_fetch_url",
]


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
        default_port = 443 if self.scheme == "https" else 80
        if self.original_port is not None and self.original_port != default_port:
            return f"{self.original_host}:{self.original_port}"
        return self.original_host

    def init_poolmanager(self, *args, **kwargs):
        self.poolmanager = PinnedPoolManager(
            pinned_ip=self.pinned_ip,
            original_host=self.original_host,
        )

    def send(self, request, **kwargs):  # type: ignore[override]
        request.headers["Host"] = self._host_header()
        return super().send(request, **kwargs)


def _safe_int_env(name: str, default: int) -> int:
    """Parse an integer env var safely, returning default on any error."""
    val = os.environ.get(name)
    if val is None:
        return default
    try:
        return int(val)
    except (ValueError, TypeError):
        return default


def _safe_float_env(name: str, default: float) -> float:
    """Parse a float env var safely, returning default on any error."""
    val = os.environ.get(name)
    if val is None:
        return default
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


@dataclass(frozen=True)
class SafeFetchLimits:
    """Configurable limits for a single fetch operation."""

    max_redirects: int = field(default_factory=lambda: _safe_int_env("SAFE_FETCH_MAX_REDIRECTS", 5))
    max_bytes: int = field(default_factory=lambda: _safe_int_env("SAFE_FETCH_MAX_BYTES", 2_000_000))
    connect_timeout: float = field(default_factory=lambda: _safe_float_env("SAFE_FETCH_CONNECT_TIMEOUT", 5.0))
    read_timeout: float = field(default_factory=lambda: _safe_float_env("SAFE_FETCH_READ_TIMEOUT", 10.0))
    total_timeout: float = field(default_factory=lambda: _safe_float_env("SAFE_FETCH_TOTAL_TIMEOUT", 20.0))
    allowed_content_types: tuple[str, ...] = (
        "text/html",
        "application/xhtml+xml",
        "text/plain",
        "application/xml",
        "text/xml",
        "application/rss+xml",
        "application/atom+xml",
    )


@dataclass(frozen=True)
class SafeFetchResult:
    """Result returned by :func:`safe_fetch_url`."""

    final_url: str
    status_code: int
    headers: Mapping[str, str]
    body: bytes
    text: str
    content_type: str | None
    redirect_chain: tuple[str, ...]
    resolved_ips: tuple[str, ...]
    selected_ips: tuple[str, ...] = ()


class SafeFetchError(Exception):
    """Base exception for all safe-fetch failures."""


class UnsafeFetchError(SafeFetchError):
    """Raised when the target URL fails SSRF validation."""


class SafeFetchTimeoutError(SafeFetchError):
    """Raised when a fetch operation exceeds its timeout."""


class SafeFetchTooLargeError(SafeFetchError):
    """Raised when the response body exceeds ``max_bytes``."""


class SafeFetchContentTypeError(SafeFetchError):
    """Raised when the response Content-Type is not in the allowlist."""


_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

_HEADERS = {
    "User-Agent": "ainews-safe-fetch/1.0",
    "Accept": (
        "text/html,application/xhtml+xml,application/xml,"
        "text/xml,text/plain;q=0.8,*/*;q=0.1"
    ),
    "Accept-Encoding": "identity",
}


def _timeout_tuple(limits: SafeFetchLimits) -> tuple[float, float]:
    """Return ``(connect, read)`` timeouts; total timeout is enforced during streaming."""
    return (limits.connect_timeout, limits.read_timeout)


def _check_timeout(start: float, total_timeout: float, phase: str = "request") -> None:
    """Raise if total timeout exceeded."""
    elapsed = time.monotonic() - start
    if elapsed > total_timeout:
        raise SafeFetchTimeoutError(
            f"Total timeout ({total_timeout}s) exceeded during {phase} after {elapsed:.1f}s"
        )


def _extract_charset(content_type: str | None) -> str | None:
    """Pull ``charset=...`` from a Content-Type header value."""
    if content_type is None:
        return None
    for part in content_type.split(";"):
        part = part.strip()
        if part.lower().startswith("charset="):
            return part.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def _content_type_base(content_type: str | None) -> str | None:
    """Return the MIME type without parameters (e.g. ``text/html``)."""
    if content_type is None:
        return None
    return content_type.split(";", 1)[0].strip().lower()


def _check_content_type(
    content_type: str | None,
    allowed: tuple[str, ...],
) -> None:
    """Raise :class:`SafeFetchContentTypeError` if not in allowlist."""
    base = _content_type_base(content_type)
    if base is None:
        return
    if base not in allowed:
        raise SafeFetchContentTypeError(
            f"Content-Type {base!r} not in allowed types"
        )


def _validate_and_resolve(url: str) -> tuple[str, list[str]]:
    """Run ``validate_url_safe`` and ``_resolve_and_check``, return IPs."""
    try:
        validate_url_safe(url)
    except UnsafeURLError as exc:
        raise UnsafeFetchError(str(exc)) from exc
    parsed = urllib.parse.urlparse(url)
    hostname = parsed.hostname
    if not hostname:
        raise UnsafeFetchError("URL has no hostname")
    try:
        ips = _resolve_and_check(hostname)
    except UnsafeURLError as exc:
        raise UnsafeFetchError(str(exc)) from exc
    return url, ips


def _log_rejection(url: str, reason: str) -> None:
    safe = _redact_url(url)
    logger.warning("safe_fetch rejected %s: %s", safe, reason)


def _record_fetch_metrics(
    success: bool,
    error_type: str | None,
    duration: float,
) -> None:
    from services.metrics import get_metrics

    m = get_metrics()
    m.counter_inc("safe_fetch.calls", labels={"success": str(success).lower()})
    if error_type is not None:
        m.counter_inc("safe_fetch.errors", labels={"error_type": error_type})
    m.histogram_observe("safe_fetch.duration_seconds", duration)


def _redact_url(url: str) -> str:
    """Redact credentials and sensitive query params from URL for logging."""
    try:
        parsed = urllib.parse.urlparse(url)
        return urllib.parse.urlunparse((
            parsed.scheme,
            parsed.hostname or "",
            parsed.path,
            "",
            "",
            "",
        ))
    except (ValueError, AttributeError):
        return "<redacted>"


@dataclass
class _FetchState:
    """Mutable fetch context shared with per-hop helpers."""

    error_type: str | None = None
    content_type: str | None = None


@dataclass
class _HopResult:
    """Outcome of one HTTP hop: a redirect target or the final response."""

    status: int
    body: bytes
    final_url: str
    headers: dict[str, str]
    next_url: str | None


def _resolve_hop(current_url: str, state: _FetchState) -> tuple[str, list[str]]:
    """Validate and resolve the next hop URL, recording the failure category."""
    try:
        validated_url, ips = _validate_and_resolve(current_url)
    except UnsafeFetchError:
        state.error_type = "ssrf"
        raise
    except Exception as exc:
        state.error_type = "other"
        raise SafeFetchError(f"Failed to resolve {current_url!r}") from exc
    return validated_url, ips


def _read_limited_body(
    response: requests.Response,
    limits: SafeFetchLimits,
    start: float,
) -> bytes:
    """Stream the response body while enforcing byte and total-time limits."""
    chunks: list[bytes] = []
    total_bytes = 0
    for chunk in response.iter_content(chunk_size=8192):
        _check_timeout(start, limits.total_timeout, "streaming")
        total_bytes += len(chunk)
        if total_bytes > limits.max_bytes:
            raise SafeFetchTooLargeError(
                f"Response exceeded {limits.max_bytes} bytes"
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _handle_hop_response(
    response: requests.Response,
    current_url: str,
    limits: SafeFetchLimits,
    start: float,
    state: _FetchState,
) -> _HopResult:
    """Classify one response as redirect, error, or complete body."""
    status = response.status_code

    if status in _REDIRECT_STATUSES:
        location = response.headers.get("Location")
        if not location:
            state.error_type = "other"
            _log_rejection(current_url, "redirect with no Location header")
            raise SafeFetchError(
                f"Redirect {status} without Location header"
            )

        next_url = urljoin(current_url, location)
        try:
            validate_url_safe(next_url)
        except UnsafeURLError as exc:
            state.error_type = "ssrf"
            _log_rejection(next_url, f"unsafe redirect: {exc}")
            raise UnsafeFetchError(
                f"Unsafe redirect to {next_url}: {exc}"
            ) from exc

        return _HopResult(
            status=status,
            body=b"",
            final_url=current_url,
            headers={},
            next_url=next_url,
        )

    if not (200 <= status < 300):
        state.error_type = "other"
        _log_rejection(current_url, f"HTTP {status}")
        raise SafeFetchError(f"HTTP {status} for {current_url}")

    state.content_type = response.headers.get("Content-Type")
    try:
        _check_content_type(state.content_type, limits.allowed_content_types)
    except SafeFetchContentTypeError:
        state.error_type = "content_type"
        _log_rejection(current_url, f"content-type {state.content_type!r}")
        raise

    try:
        body = _read_limited_body(response, limits, start)
    except SafeFetchTooLargeError:
        state.error_type = "too_large"
        _log_rejection(current_url, f"body exceeded {limits.max_bytes} bytes")
        raise

    return _HopResult(
        status=status,
        body=body,
        final_url=response.url or current_url,
        headers=dict(response.headers),
        next_url=None,
    )


def _fetch_single_hop(
    current_url: str,
    selected_ip: str,
    timeout: tuple[float, float],
    limits: SafeFetchLimits,
    start: float,
    state: _FetchState,
) -> _HopResult:
    """Fetch one hop with a fresh pinned session and always close resources."""
    parsed_current = urllib.parse.urlparse(current_url)
    adapter = PinnedIPAdapter(
        pinned_ip=selected_ip,
        original_host=parsed_current.hostname or "",
        original_port=parsed_current.port,
        scheme=parsed_current.scheme or "https",
    )

    # Fresh session per hop to avoid cross-hop state leakage
    session = requests.Session()
    session.trust_env = False
    session.mount(f"{parsed_current.scheme}://", adapter)
    response = None

    try:
        try:
            response = session.get(
                current_url,
                headers=_HEADERS,
                timeout=timeout,
                allow_redirects=False,
                cookies={},
                proxies={},
                stream=True,
            )
            return _handle_hop_response(
                response, current_url, limits, start, state
            )
        except requests.Timeout as exc:
            state.error_type = "timeout"
            _log_rejection(current_url, "timeout")
            raise SafeFetchTimeoutError(
                f"Request timed out: {current_url}"
            ) from exc
        except requests.ConnectionError as exc:
            state.error_type = "connection"
            _log_rejection(current_url, f"connection error: {exc}")
            raise SafeFetchError(
                f"Connection failed: {current_url}"
            ) from exc
        except requests.RequestException as exc:
            state.error_type = "other"
            _log_rejection(current_url, f"request error: {exc}")
            raise SafeFetchError(
                f"Request failed: {current_url}"
            ) from exc
    finally:
        if response is not None:
            response.close()
        session.close()


def _fetch_following_redirects(
    url: str,
    limits: SafeFetchLimits,
    start: float,
    state: _FetchState,
) -> SafeFetchResult:
    """Follow redirects until a complete response or an error is reached."""
    timeout = _timeout_tuple(limits)
    redirect_chain: list[str] = []
    all_resolved_ips: list[str] = []
    all_selected_ips: list[str] = []
    current_url = url

    for _ in range(limits.max_redirects + 1):
        _check_timeout(start, limits.total_timeout, "pre-request")

        current_url, ips = _resolve_hop(current_url, state)
        _check_timeout(start, limits.total_timeout, "dns-resolution")

        all_resolved_ips.extend(ips)
        selected_ip = ips[0]
        all_selected_ips.append(selected_ip)

        hop = _fetch_single_hop(
            current_url, selected_ip, timeout, limits, start, state
        )
        if hop.next_url is not None:
            redirect_chain.append(current_url)
            current_url = hop.next_url
            _check_timeout(start, limits.total_timeout, "redirect")
            continue

        charset = _extract_charset(state.content_type) or "utf-8"
        text = hop.body.decode(charset, errors="replace")
        logger.info(
            "safe_fetch ok url=%s status=%d duration=%.3fs content_type=%s",
            _redact_url(current_url),
            hop.status,
            time.monotonic() - start,
            state.content_type or "none",
        )
        return SafeFetchResult(
            final_url=hop.final_url,
            status_code=hop.status,
            headers=hop.headers,
            body=hop.body,
            text=text,
            content_type=state.content_type,
            redirect_chain=tuple(redirect_chain),
            resolved_ips=tuple(all_resolved_ips),
            selected_ips=tuple(all_selected_ips),
        )

    state.error_type = "other"
    raise SafeFetchError(
        f"Too many redirects (exceeded {limits.max_redirects})"
    )


def safe_fetch_url(
    url: str,
    *,
    limits: SafeFetchLimits | None = None,
) -> SafeFetchResult:
    """Fetch *url* with SSRF protection, redirect validation, and byte limits.

    Raises:
        UnsafeFetchError: URL fails SSRF validation.
        SafeFetchTimeoutError: Connection, read, or total timeout exceeded.
        SafeFetchTooLargeError: Response body exceeds ``limits.max_bytes``.
        SafeFetchContentTypeError: Content-Type is not in the allowlist.
        SafeFetchError: Non-2xx status, redirect, or other fetch failure.
    """
    if limits is None:
        limits = SafeFetchLimits()

    start = time.monotonic()
    state = _FetchState()
    result: SafeFetchResult | None = None
    try:
        result = _fetch_following_redirects(url, limits, start, state)
        return result
    except SafeFetchError:
        logger.warning(
            "safe_fetch fail url=%s error=%s duration=%.3fs",
            _redact_url(url),
            state.error_type or "other",
            time.monotonic() - start,
        )
        raise
    finally:
        _record_fetch_metrics(
            result is not None, state.error_type, time.monotonic() - start
        )
