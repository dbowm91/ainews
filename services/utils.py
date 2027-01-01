import json
import logging
import re
from typing import Any, Optional

import yaml

logger = logging.getLogger(__name__)

_EMAIL_RE = re.compile(
    r"^[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+"
    r"@[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
    r"(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*"
    r"\.[a-zA-Z]{2,}$",
)


def is_valid_email(email: str) -> bool:
    """Return True if email looks like a valid address."""
    return bool(_EMAIL_RE.match(email.strip()))


def parse_article_headline(
    article: Any,
    fallback_headline: Optional[str] = None,
    include_summary: bool = False,
) -> tuple[str, str]:
    """Extract ``(headline, tldr)`` from the article's final_article JSON.

    Uses ``original_title`` (then ``fallback_headline``) unless valid JSON supplies a
    headline; ``include_summary`` also allows ``article.summary`` as JSON input.
    """
    headline = article.original_title or fallback_headline or ""
    tldr = ""
    text = article.final_article
    if not text and include_summary:
        text = article.summary
    if text:
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            pass
        else:
            if isinstance(data, dict):
                headline_value = data.get("headline", headline)
                tldr_value = data.get("tldr", "")
                if isinstance(headline_value, str):
                    headline = headline_value
                if isinstance(tldr_value, str):
                    tldr = tldr_value
    return headline, tldr


def get_admin_categories() -> list[str]:
    """Get category names from the topic config, with a safe fallback."""
    try:
        from schemas.topic import load_topics

        return list(load_topics().topics.keys())
    except (
        ImportError,
        AttributeError,
        KeyError,
        OSError,
        TypeError,
        ValueError,
        yaml.YAMLError,
    ) as e:
        logger.debug("Failed to load topics from config, using fallback: %s", e)
        return ["ai", "privacy", "security", "programming", "hardware"]
