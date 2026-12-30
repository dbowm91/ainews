"""The name the site attributes its summaries to.

A configured site-wide or per-topic agent name wins over the writer model.
Names live in ``topics.yaml`` next to topic definitions, which the admin panel
already edits and the topic routes already read.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

# What the site says when there is no configured name and no writer model.
FALLBACK_AGENT_NAME = "ai agent"


def configured_agent_name(topic: Optional[str] = None) -> str:
    """Return the topic or site-wide agent name, or "" when unset.

    An empty string tells the caller to fall back to the writer model.
    """
    try:
        from schemas.topic import load_topics

        config = load_topics()
    except Exception:
        logger.exception("Failed to load the topic configuration for the agent name")
        return ""

    if topic:
        entry = config.topics.get(topic)
        if entry is not None and entry.agent_name:
            return entry.agent_name.strip()

    site_name = config.site.agent_name
    return site_name.strip() if isinstance(site_name, str) else ""


def agent_display_name(article: Any) -> str:
    """Return the configured author name, falling back to the article's writer model."""
    configured = configured_agent_name(getattr(article, "category", None))
    if configured:
        return configured

    writer_model = getattr(article, "writer_model", None)
    return writer_model or FALLBACK_AGENT_NAME
