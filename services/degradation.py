"""Decorators and helpers for fallback behavior when components fail."""

import functools
import logging
from typing import Any, Callable

logger = logging.getLogger(__name__)


def degrade_on_failure(
    fallback: Callable,
    exceptions: tuple[type[Exception], ...] = (Exception,),
    log_level: str = "warning",
):
    """Call *fallback* with the same arguments when the wrapped function raises."""

    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            try:
                return func(*args, **kwargs)
            except exceptions as e:
                log_fn = getattr(logger, log_level, logger.warning)
                log_fn(
                    "%s failed, using fallback: %s",
                    func.__name__,
                    e,
                    exc_info=True,
                )
                return fallback(*args, **kwargs)

        return wrapper

    return decorator


def fallback_chain(
    *functions: Callable, exceptions: tuple[type[Exception], ...] = (Exception,),
):
    """Return a callable that tries zero-arg callables in order for the first success.

    Raises the last exception if every callable fails.
    """

    def execute(exceptions=exceptions):
        last_exc = None
        for fn in functions:
            try:
                return fn()
            except exceptions as e:
                last_exc = e
                logger.debug("Fallback chain: %s failed with %s", fn.__name__, e)
        if last_exc is None:
            raise ValueError("fallback_chain called with empty functions tuple")
        raise last_exc

    return execute


def safe_default(
    default: Any = None, exceptions: tuple[type[Exception], ...] = (Exception,),
):
    """Return *default* when the wrapped function raises."""

    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            try:
                return func(*args, **kwargs)
            except exceptions as e:
                logger.warning("%s failed, returning default: %s", func.__name__, e)
                return default

        return wrapper

    return decorator
