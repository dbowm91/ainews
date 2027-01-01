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

_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ddg_search")


def _search_impl(provider: "DuckDuckGoSearchProvider", query: str, max_results: int) -> list[SearchResult]:
    from duckduckgo_search import DDGS

    from services.url import UnsafeURLError, validate_url_safe

    with DDGS(timeout=15) as ddgs:
        results = ddgs.text(query, max_results=max_results)
        validated_results = []
        for r in results:
            url = r.get("href", "")
            try:
                validate_url_safe(url)
                validated_results.append(
                    SearchResult(
                        title=r.get("title", ""),
                        url=url,
                        snippet=r.get("body", ""),
                        source=provider.provider_id,
                    ),
                )
            except UnsafeURLError:
                logger.warning("DuckDuckGo returned blocked URL: %s", url)
                continue
        return validated_results


@register_search_provider("duckduckgo")
class DuckDuckGoSearchProvider(BaseSearchProvider):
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
            logger.warning("DuckDuckGo search timed out for '%s'", query)
            return provider_failure_outcome(
                self.provider_id, type(exc).__name__,
                retryable=True, deadline_exceeded=True,
            )
        except (ImportError, ConnectionError, ValueError, AttributeError) as exc:
            logger.warning("DuckDuckGo search failed for '%s': %s", query, type(exc).__name__)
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
            from duckduckgo_search import DDGS

            with DDGS(timeout=15) as ddgs:
                list(ddgs.text("test", max_results=1))
            return {"provider": self.provider_id, "status": "ok"}
        except (ImportError, ConnectionError, TimeoutError,
                ValueError, AttributeError) as e:
            return {"provider": self.provider_id, "status": f"error: {e}"}
