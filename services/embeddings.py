"""Vector embedding generation for articles."""

from typing import cast

import json
import logging
import math

logger = logging.getLogger(__name__)

try:
    from sentence_transformers import SentenceTransformer

    _model = None
    _model_name = "all-MiniLM-L6-v2"

    def _get_model():
        global _model
        if _model is None:
            _model = SentenceTransformer(_model_name)
        return _model

    SENTENCE_TRANSFORMERS_AVAILABLE = True
except ImportError:
    SENTENCE_TRANSFORMERS_AVAILABLE = False


def generate_embedding(text: str) -> list[float] | None:
    """Return the embedding vector for text, or None if empty or unavailable."""
    if not text or not text.strip():
        return None

    if SENTENCE_TRANSFORMERS_AVAILABLE:
        try:
            model = _get_model()
            embedding = model.encode(text, show_progress_bar=False)
            return cast(list[float], embedding.tolist())
        except (RuntimeError, ValueError, ImportError) as e:
            logger.warning("Embedding generation failed: %s", e)
            return None
    else:
        logger.warning("sentence-transformers not available, skipping embedding")
        return None


def serialize_embedding(embedding: list[float]) -> str:
    return json.dumps(embedding)


def deserialize_embedding(embedding_str: str) -> list[float] | None:
    """Return None for empty, malformed, or non-numeric embeddings."""
    if not embedding_str:
        return None
    try:
        parsed = json.loads(embedding_str)
    except (ValueError, TypeError):
        return None
    if not isinstance(parsed, list):
        return None
    values: list[float] = []
    for item in parsed:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            return None
        try:
            number = float(item)
        except (OverflowError, ValueError):
            return None
        if not math.isfinite(number):
            return None
        values.append(number)
    return values
