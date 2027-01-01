import threading
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from utils.pinned_http import PinnedSSRFSessionMixin
from utils.url import UnsafeURLError, _resolve_and_check, validate_url_safe

_CRAWL_SESSION: requests.Session | None = None
_CRAWL_SESSION_LOCK = threading.Lock()

SSRF_MAX_REDIRECTS = 30


class SSRFSafeRedirectHandler:
    """Redirect handler that validates target URLs against SSRF rules.

    Deprecated: kept for compatibility; :class:`SSRFSafeSession` validates
    redirects inside an overridden ``send()`` method.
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
                self._redirect_count -= 1
                raise
            except ValueError as e:
                parsed = urlparse(location)
                if not parsed.scheme or not parsed.netloc:
                    raise requests.exceptions.InvalidURL(f"Invalid redirect location: {location}") from e
            prepared_request = request.copy()
            prepared_request.url = location
            return prepared_request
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


def get_crawl_session() -> requests.Session:
    global _CRAWL_SESSION
    if _CRAWL_SESSION is None:
        with _CRAWL_SESSION_LOCK:
            if _CRAWL_SESSION is None:
                _CRAWL_SESSION = SSRFSafeSession()
                retry = Retry(
                    total=3,
                    backoff_factor=1,
                    status_forcelist=[500, 502, 503, 504],
                )
                adapter = HTTPAdapter(
                    pool_connections=10,
                    pool_maxsize=20,
                    max_retries=retry,
                )
                _CRAWL_SESSION.mount("http://", adapter)
                _CRAWL_SESSION.mount("https://", adapter)
    return _CRAWL_SESSION
