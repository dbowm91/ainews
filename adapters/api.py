import hashlib
import logging
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

import requests

from adapters.base import BaseSourceAdapter, RawItem, register_adapter
from adapters.session import get_crawl_session
from schemas.source import APIConfig
from utils.url import UnsafeURLError, validate_url_safe

logger = logging.getLogger(__name__)


def _url_origin(url: str) -> tuple[str, str, int | None] | None:
    """Return a normalized (scheme, host, port) tuple, or None if malformed."""
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:
        return None
    scheme = (parsed.scheme or "").lower()
    if port is None:
        if scheme == "https":
            port = 443
        elif scheme == "http":
            port = 80
    return scheme, (parsed.hostname or "").lower(), port


@register_adapter("api")
class APIAdapter(BaseSourceAdapter):
    config_class = APIConfig

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._session = get_crawl_session()
        self._user_agent = self.adapter_config.user_agent
        self._current_url = ""

    def close(self):
        pass

    def _request_headers(self) -> dict[str, str]:
        cfg = self.adapter_config
        headers = {"User-Agent": self._user_agent}
        if cfg.api_key:
            if cfg.auth_header:
                headers[cfg.auth_header] = f"Bearer {cfg.api_key}"
            else:
                headers["Authorization"] = f"Bearer {cfg.api_key}"
        return headers

    def fetch(self) -> list[Any]:
        cfg = self.adapter_config
        validate_url_safe(cfg.list_url)

        all_items: list[Any] = []
        next_url = cfg.list_url
        base_origin = _url_origin(cfg.list_url)
        pages_fetched = 0

        while next_url and pages_fetched < cfg.pagination.max_pages:
            self._current_url = next_url
            resp = self._session.get(next_url, headers=self._request_headers(), timeout=cfg.request_timeout)
            resp.raise_for_status()
            data = resp.json()

            if cfg.list_method == "json_array":
                items = data if isinstance(data, list) else []
            elif cfg.list_method == "json_object_items" and cfg.list_items_path:
                items = self._resolve_path(data, cfg.list_items_path) or []
            else:
                items = data if isinstance(data, list) else []

            for item in items:
                if len(all_items) >= cfg.max_items:
                    break
                # When item_url fetches detail records separately, filters apply
                # to those records, so defer them until after fetching.
                if cfg.item_url or self._passes_filters(item, cfg.filters):
                    all_items.append(item)

            if len(all_items) >= cfg.max_items:
                break

            pages_fetched += 1
            if not cfg.pagination.enabled or cfg.pagination.type == "none":
                break
            next_url = self._get_next_url(data, cfg.pagination, pages_fetched)
            if next_url:
                try:
                    validate_url_safe(next_url)
                except UnsafeURLError as e:
                    logger.warning(
                        "[%s] Stopping API pagination at unsafe URL: %s", self.source_id, e,
                    )
                    break
                next_origin = _url_origin(next_url)
                if next_origin is None or next_origin != base_origin:
                    logger.warning(
                        "[%s] Stopping API pagination at cross-origin URL: %s",
                        self.source_id,
                        next_url,
                    )
                    break

        if cfg.item_url:
            ext_id_path = cfg.fields.get("external_id", "$.id")
            if ext_id_path == "$.id":
                logger.warning(
                    "item_url is configured but external_id is not explicitly set. "
                    "Using default path '$.id' which may not exist in API response data."
                )

        if cfg.item_url and all_items:
            return self._fetch_item_records(all_items, cfg)

        return all_items

    def _fetch_item_records(self, items: list[Any], cfg: APIConfig) -> list[dict[str, Any]]:
        """Fetch detail records and apply filters to the fields they contain."""
        fetched = []
        external_id_path = cfg.fields.get("external_id", "$.id")
        for item in items[: cfg.max_items]:
            if isinstance(item, (str, int)) and not isinstance(item, bool):
                item_id = item
            else:
                item_id = self._resolve_path(item, external_id_path)
            if not item_id:
                continue
            fetched_item = self._fetch_item(item_id)
            if fetched_item and self._passes_filters(fetched_item, cfg.filters):
                fetched.append(fetched_item)
        return fetched

    def _get_next_url(self, data: Any, pagination: Any, current_page: int) -> Optional[str]:
        if pagination.type == "next_link" and pagination.next_link_selector:
            result = self._resolve_path(data, pagination.next_link_selector)
            if not isinstance(result, str) or not result.strip():
                return None
            return urljoin(self._current_url, result)
        if pagination.type == "query_param":
            return self._increment_query_param(current_page)
        return None

    def _increment_query_param(self, page: int) -> str:
        from urllib.parse import parse_qs, urlencode

        parsed = urlparse(self._current_url)
        qs = parse_qs(parsed.query)

        page_param = "page" if "page" in qs else "offset"
        try:
            current = int(qs[page_param][0]) if page_param in qs else page
        except (ValueError, IndexError):
            current = page
        qs[page_param] = [str(current + 1)]

        new_query = urlencode(qs, doseq=True)
        return parsed._replace(query=new_query).geturl()

    def parse_item(self, raw: Any) -> Optional[RawItem]:
        cfg = self.adapter_config

        ext_id = str(
            self._resolve_path(raw, cfg.fields.get("external_id", "$.id"))
            or hashlib.sha256(str(raw).encode()).hexdigest()[:16]
        )
        title = self._resolve_path(raw, cfg.fields.get("title", "$.title")) or ""
        if not title:
            return None

        published = None
        pub_raw = self._resolve_path(raw, cfg.fields.get("published_at", "$.time"))
        if pub_raw:
            fmt = cfg.fields.get("published_at_format", "unix")
            if fmt == "unix":
                try:
                    published = datetime.fromtimestamp(float(pub_raw), tz=timezone.utc)
                except (ValueError, TypeError, OSError, OverflowError):
                    pass
            elif fmt == "iso":
                try:
                    raw_str = str(pub_raw).strip()
                    if raw_str.endswith(("Z", "z")):
                        raw_str = raw_str[:-1] + "+00:00"
                    published = datetime.fromisoformat(raw_str)
                    if published.tzinfo is None:
                        published = published.replace(tzinfo=timezone.utc)
                except (ValueError, TypeError):
                    pass

        score_raw = self._resolve_path(raw, cfg.fields.get("raw_score", "$.score"))
        try:
            score = float(score_raw) if score_raw is not None else 0.0
        except (ValueError, TypeError):
            score = 0.0

        raw_meta = {}
        for meta_key, meta_path in (cfg.metadata or {}).items():
            val = self._resolve_path(raw, meta_path)
            if val is not None:
                raw_meta[meta_key] = val

        # Freshness-weighted velocity for time-sensitive ranking.
        if published and score > 0:
            age_hours = max(
                (datetime.now(timezone.utc) - published).total_seconds() / 3600, 0.1
            )
            raw_meta["velocity"] = round(score / age_hours, 2)

        text_content = self._resolve_path(raw, cfg.fields.get("text_content", "$.text"))

        return RawItem(
            source_id=self.source_id,
            external_id=ext_id,
            title=str(title),
            url=self._resolve_path(raw, cfg.fields.get("url", "$.url")),
            author=self._resolve_path(raw, cfg.fields.get("author", "$.by")),
            published_at=published,
            text_content=self._truncate(str(text_content)) if text_content else None,
            raw_score=score,
            raw_metadata=raw_meta,
        )

    def _get_match_text(self, item: RawItem) -> str:
        if item.text_content:
            return f"{item.title} {item.text_content}"
        return item.title

    def _fetch_item(self, item_id: Any) -> Optional[dict[str, Any]]:
        cfg = self.adapter_config
        try:
            url = cfg.item_url.format(id=item_id)
            validate_url_safe(url)
            resp = self._session.get(url, headers=self._request_headers(), timeout=cfg.request_timeout)
            if resp.ok:
                result = resp.json()
                return result if isinstance(result, dict) else None
        except UnsafeURLError as e:
            logger.warning("[%s] Blocked unsafe API item URL: %s", self.source_id, e)
        except requests.RequestException as e:
            logger.warning("Failed to fetch item from API: %s", type(e).__name__)
        return None

    @staticmethod
    def _resolve_path(data: Any, path: str) -> Any:
        if not path or not path.startswith("$"):
            return data
        parts = path.lstrip("$.").split(".")
        current = data
        for part in parts:
            if current is None:
                return None
            if isinstance(current, dict):
                current = current.get(part)
            elif isinstance(current, list) and part.isdigit():
                idx = int(part)
                current = current[idx] if idx < len(current) else None
            else:
                return None
        return current

    def _passes_filters(self, data: Any, filters: list[dict]) -> bool:
        if not filters:
            return True
        for f in filters:
            current = self._resolve_path(data, f.get("field", ""))
            if "equals" in f and current != f["equals"]:
                return False
            if "min" in f:
                try:
                    if float(current) < f["min"]:
                        return False
                except (ValueError, TypeError):
                    return False
            if "exists" in f and f["exists"] and current is None:
                return False
            if "contains" in f and f["contains"] not in str(current):
                return False
        return True
