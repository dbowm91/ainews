"""Public-facing routes.

Blueprint: public_bp

Submodules:
- feeds: index, topic, tag, RSS feeds, sitemap
- subscribe: subscribe, unsubscribe, verify
- links: article detail, short URLs, share tracking
"""

import logging

from flask import (
    Blueprint,
    Response,
    jsonify,
    render_template,
    request,
    session,
)

from services.config_cache import get_config_cache

logger = logging.getLogger(__name__)

public_bp = Blueprint("public", __name__)


@public_bp.context_processor
def _agent_access_template_flags() -> dict[str, bool]:
    try:
        from services.agent_access import get_policy
        from services.distribution.dispatch import email_channel_enabled
        return {"agent_access_enabled": bool(get_policy()["api_enabled"]),
            "newsletter_email_enabled": email_channel_enabled("main")}
    except Exception:  # noqa: BLE001 - page rendering should survive a policy-store outage
        logger.warning("Could not load public agent access policy for template navigation", exc_info=True)
        return {"agent_access_enabled": False, "newsletter_email_enabled": False}


def _render_feed_or_page(ctx: dict, full_template: str) -> str:
    if request.headers.get("HX-Request"):
        if ctx.get("page", 1) > 1:
            return render_template("partials/cards.html", **ctx)
        return render_template("partials/feed.html", **ctx)
    return render_template(full_template, **ctx)


# Session-bound CSRF tokens cannot be cached verbatim: a visitor served
# another session's document would submit a token the server rejects.
CSRF_TOKEN_PLACEHOLDER = "__AINEWS_CSRF_TOKEN__"


def _stamp_csrf_placeholder(html: str) -> str:
    """Swap the request's CSRF token for a cache-safe placeholder."""
    from flask_wtf.csrf import generate_csrf

    try:
        token = generate_csrf()
    except Exception:  # noqa: BLE001 - pages without a usable secret stay cacheable
        return html
    if not token or token not in html:
        return html
    return html.replace(token, CSRF_TOKEN_PLACEHOLDER)


def _resolve_cached_csrf(html: str) -> str:
    """Bind a cached document's CSRF placeholder to the current session."""
    if CSRF_TOKEN_PLACEHOLDER not in html:
        return html
    from flask_wtf.csrf import generate_csrf

    try:
        token = generate_csrf()
    except Exception:  # noqa: BLE001 - degrade to the cached bytes
        return html
    return html.replace(CSRF_TOKEN_PLACEHOLDER, token)


def _request_variant() -> str:
    """Return the HTML representation requested by the client.

    Full pages and HTMX fragments share a route and parameters but are distinct
    cache values.
    """
    return "fragment" if request.headers.get("HX-Request") else "page"


def _topics_config_path():
    from schemas.common import BASE_DIR

    return BASE_DIR / "topics.yaml"


def _get_categories() -> list[str]:
    from schemas.common import config_cache_key
    from schemas.topic import load_topics

    topics_path = _topics_config_path()
    result: list[str] = get_config_cache().get(
        config_cache_key("categories", topics_path),
        lambda: list(load_topics(topics_path).topics.keys()),
        ttl=300,
    )
    return result


def _get_topic_icons() -> dict[str, str]:
    from schemas.common import config_cache_key

    topics_path = _topics_config_path()

    def _load() -> dict[str, str]:
        try:
            from schemas.topic import load_topics

            topics = load_topics(topics_path).topics
            return {k: v.icon for k, v in topics.items() if v.icon}
        except Exception:
            logger.exception("Failed to load topic icons")
            return {}

    result: dict[str, str] = get_config_cache().get(
        config_cache_key("topic_icons", topics_path), _load, ttl=300,
    )
    return result


def _get_tag_cloud() -> list[dict]:
    def _load() -> list[dict]:
        from sqlalchemy import func

        from extensions import db
        from models import Article, Tag, article_tags
        from services.publication import published_article_filters

        results = (
            db.session.query(
                Tag.id,
                Tag.name,
                Tag.slug,
                func.count(article_tags.c.article_id).label("count"),
            )
            .outerjoin(article_tags, Tag.id == article_tags.c.tag_id)
            .outerjoin(Article, Article.id == article_tags.c.article_id)
            .filter(*published_article_filters(Article))
            .group_by(Tag.id)
            .order_by(func.count(article_tags.c.article_id).desc())
            .all()
        )

        return [
            {"id": r.id, "name": r.name, "slug": r.slug, "count": r.count}
            for r in results
        ]

    from services.cache import current_cache_scope

    result: list[dict] = get_config_cache().get(
        f"tag_cloud:{current_cache_scope()}", _load, ttl=600,
    )
    return result


def _get_feed_stats():
    """Return the feed rail view model, or ``None`` if it cannot be built.

    A failure degrades to a page without a rail rather than to a 500.
    """
    from services.feed_stats import get_feed_stats

    try:
        return get_feed_stats()
    except Exception:
        logger.exception("Failed to build feed rail statistics")
        return None


def _rail_stats():
    """Return the feed rail's aggregates, or ``None`` for HTMX fragments.

    Fragments carry no rail, so building the aggregates would run three
    grouped queries whose result is discarded.
    """
    if request.headers.get("HX-Request"):
        return None
    return _get_feed_stats()


def _get_share_configs() -> list[dict]:
    def _load() -> list[dict]:
        from models import ShareConfig

        configs = (
            ShareConfig.query.filter_by(active=True)
            .order_by(ShareConfig.sort_order)
            .all()
        )
        return [
            {
                "platform_key": c.platform_key,
                "label": c.label,
                "url_template": c.url_template,
                "icon_name": c.icon_name,
                "sort_order": c.sort_order,
            }
            for c in configs
        ]

    from services.cache import current_cache_scope

    result: list[dict] = get_config_cache().get(
        f"share_configs:{current_cache_scope()}", _load, ttl=300,
    )
    return result


@public_bp.route("/health")
def health() -> tuple[Response, int]:
    from services.health import run_health_checks

    detailed = request.args.get("detailed", "false").lower() == "true"
    if detailed and not session.get("admin"):
        detailed = False
    result = run_health_checks(include_celery=True, detailed=detailed)
    code = 200 if result.is_healthy else 503
    return jsonify(result.to_dict()), code


# Import submodules to register routes
# These must come after Blueprint creation to avoid circular imports
from routes.public import feeds as feeds  # noqa: E402
from routes.public import links as links  # noqa: E402
from routes.public import subscribe as subscribe  # noqa: E402
from routes.public import api as api  # noqa: E402
from routes.public import newsletters as newsletters  # noqa: E402
