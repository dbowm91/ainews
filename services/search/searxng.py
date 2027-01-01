import logging
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import Any

from services.search.base import (
    BaseSearchProvider,
    SearchResult,
    register_search_provider,
)
from services.search.evidence import (
    SearchOutcome,
    SearchStatus,
    provider_failure_outcome,
)

logger = logging.getLogger(__name__)

_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="searxng_search")


def _search_impl(provider: "SearXNGSearchProvider", query: str, max_results: int) -> list[SearchResult]:
    from services.search.session import get_session
    from services.url import validate_url_safe

    search_url = f"{provider.host}/search"
    validate_url_safe(search_url, allow_private=provider.allow_private)

    params = {
        "q": query,
        "format": "json",
        "categories": provider.categories,
        "pageno": 1,
    }
    if provider.default_engines:
        params["engines"] = provider.default_engines

    resp = get_session().get(
        search_url,
        params=params,
        timeout=15,
        allow_private=provider.allow_private,
    )
    resp.raise_for_status()
    data = resp.json()

    results = []
    for item in data.get("results", []):
        results.append(
            SearchResult(
                title=item.get("title", ""),
                url=item.get("url", ""),
                snippet=item.get("content", ""),
                source=provider.provider_id,
            ),
        )
        if len(results) >= max_results:
            break
    return results


@register_search_provider("searxng")
class SearXNGSearchProvider(BaseSearchProvider):
    def __init__(self, provider_id: str, config: dict):
        super().__init__(provider_id, config)
        self.host = config.get("host", "http://localhost:8888").rstrip("/")
        self.default_engines = config.get("engines", "")
        self.categories = config.get("categories", "general")
        self.allow_private = bool(config.get("allow_private", True))

    def search_detailed(
        self, query: str, max_results: int = 5, timeout_seconds: float | None = None,
    ) -> SearchOutcome:
        future = None
        try:
            future = _EXECUTOR.submit(_search_impl, self, query, max_results)
            timeout = 20.0 if timeout_seconds is None else max(0.001, timeout_seconds)
            results: list[SearchResult] = future.result(timeout=timeout)
            return SearchOutcome.from_legacy(self.provider_id, results)
        except (FuturesTimeoutError, TimeoutError) as exc:
            if future is not None:
                future.cancel()
            logger.warning("SearXNG search timed out for '%s'", query)
            return provider_failure_outcome(
                self.provider_id, type(exc).__name__,
                retryable=True, deadline_exceeded=True,
            )
        except (ImportError, ConnectionError, ValueError, AttributeError) as exc:
            logger.warning("SearXNG search failed for '%s': %s", query, type(exc).__name__)
            retryable = isinstance(exc, (ImportError, OSError))
            return provider_failure_outcome(
                self.provider_id, type(exc).__name__, retryable=retryable,
            )

    def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        outcome = self.search_detailed(query, max_results)
        from services.search import record_search_failure, record_search_success

        if outcome.status is SearchStatus.FAILED:
            record_search_failure(self.provider_id)
        else:
            record_search_success(self.provider_id)
        return outcome.results

    def health_check(self) -> dict[str, Any]:
        try:
            from services.search.session import get_session
            from services.url import UnsafeURLError, validate_url_safe

            healthz_url = f"{self.host}/healthz"
            validate_url_safe(healthz_url, allow_private=self.allow_private)

            resp = get_session().get(
                healthz_url, timeout=5, allow_private=self.allow_private,
            )
            if resp.ok:
                return {"provider": self.provider_id, "status": "ok", "host": self.host}
            return {
                "provider": self.provider_id,
                "status": f"http {resp.status_code}",
                "host": self.host,
            }
        except UnsafeURLError as e:
            return {
                "provider": self.provider_id,
                "status": f"SSRF blocked: {e}",
                "host": self.host,
            }
        except (ImportError, ConnectionError, TimeoutError,
                ValueError, AttributeError) as e:
            return {
                "provider": self.provider_id,
                "status": f"error: {e}",
                "host": self.host,
            }
