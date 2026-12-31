import os
import threading
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter

from services.url import UnsafeURLError, _resolve_and_check, validate_url_safe
from utils.pinned_http import PinnedSSRFSessionMixin

SEARCH_POOL_MAXSIZE = int(os.environ.get("SEARCH_POOL_MAXSIZE", "10"))
_SEARCH_POOL_CONNECTIONS = int(os.environ.get("SEARCH_POOL_CONNECTIONS", "5"))

_session = None
_session_lock = threading.Lock()

SSRF_MAX_REDIRECTS = 30


class SSRFSafeRedirectHandler:
    """Custom redirect handler that validates target URLs against SSRF protection.

    .. deprecated::
        ``requests.Session`` ignores arbitrary attributes, so setting
        ``session.redirect_handler = SSRFSafeRedirectHandler()`` was dead code.
        Use :class:`SSRFSafeSession` instead, which validates redirect URLs
        inside an overridden ``send()`` method.
    """

    def __init__(self) -> None:
        self._max_redirects = SSRF_MAX_REDIRECTS
        self._redirect_count = 0

    def __call__(self, request: requests.Request, response: requests.Response, **kwargs) -> requests.PreparedRequest | None:
        if response.is_redirect:
            location = response.headers.get("Location")
            if location is None:
                return None
            self._redirect_count += 1
            if self._redirect_count > self._max_redirects:
                raise requests.exceptions.TooManyRedirects(f"Exceeded {self._max_redirects} redirects")
            try:
                validate_url_safe(location)
            except UnsafeURLError:
                raise
            except ValueError as e:
                parsed = urlparse(location)
                if not parsed.scheme or not parsed.netloc:
                    raise requests.exceptions.InvalidURL(f"Invalid redirect location: {location}") from e
            self._redirect_count = 0
            return request
        return None


class SSRFSafeSession(PinnedSSRFSessionMixin, requests.Session):
    """Session that validates and pins every request and redirect hop."""

    max_redirects = SSRF_MAX_REDIRECTS

    def _resolve_pinned_ip(self, url: str, allow_private: bool) -> str:
        validate_url_safe(url, allow_private=allow_private)
        hostname = urlparse(url).hostname
        if not hostname:
            raise UnsafeURLError("URL has no hostname")
        ips = _resolve_and_check(hostname, allow_private=allow_private)
        if not ips:
            raise UnsafeURLError(f"No addresses resolved for {hostname}")
        return ips[0]


def get_session() -> requests.Session:
    """Return a requests.Session with HTTPAdapter for connection pooling."""
    global _session
    if _session is None:
        with _session_lock:
            if _session is None:
                _session = SSRFSafeSession()
                adapter = HTTPAdapter(
                    pool_connections=_SEARCH_POOL_CONNECTIONS,
                    pool_maxsize=SEARCH_POOL_MAXSIZE,
                )
                _session.mount("http://", adapter)
                _session.mount("https://", adapter)
    return _session
