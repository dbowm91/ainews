"""Utilities for accessing Flask configuration with sensible defaults."""

from __future__ import annotations

import logging
from typing import Any, Callable, TypeVar, cast

logger = logging.getLogger(__name__)

T = TypeVar("T")


def get_config_with_default(
    key: str,
    default: T,
    converter: Callable[[Any], T] | None = None,
    log_missing: bool = True,
) -> T:
    """Return a Flask config value, falling back to *default* outside an app context.

    Args:
        key: Configuration key in ``current_app.config``.
        default: Value returned when the key is absent or conversion fails.
        converter: Optional callable applied to the value; failures return *default*.
        log_missing: Log a warning when the key is absent.
    """
    try:
        from flask import current_app

        value = current_app.config.get(key)
        if value is None:
            if log_missing:
                logger.warning(
                    "Config key '%s' not found, using default: %s", key, default,
                )
            return default

        if converter is not None:
            try:
                return converter(value)
            except (ValueError, TypeError) as e:
                logger.warning(
                    "Config value for '%s' (%r) could not be converted with %s: %s. "
                    "Using default: %s",
                    key,
                    value,
                    converter.__name__,
                    e,
                    default,
                )
                return default

        return cast(T, value)
    except RuntimeError:
        return default
