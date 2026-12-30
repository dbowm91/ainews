"""Timeout enforcement decorators and budget helpers."""

import functools
import logging
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)


class OperationTimeoutError(TimeoutError):
    """Raised when an operation exceeds its timeout."""

    def __init__(self, operation: str, timeout: float):
        self.operation = operation
        self.timeout = timeout
        super().__init__(f"Operation '{operation}' timed out after {timeout}s")


def timeout(seconds: float, operation: Optional[str] = None):
    """Run ``func`` in a daemon thread and raise OperationTimeoutError after ``seconds``.

    The abandoned thread continues in the background; its result is discarded.
    """

    def decorator(func):
        op_name = operation or func.__name__

        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            result = []
            exc = []

            def target():
                try:
                    result.append(func(*args, **kwargs))
                except BaseException as e:  # noqa: BLE001
                    exc.append(e)

            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            thread.join(timeout=seconds)
            if thread.is_alive():
                logger.warning(
                    "Operation '%s' timed out after %.1fs", op_name, seconds,
                )
                raise OperationTimeoutError(op_name, seconds)
            if exc:
                raise exc[0]
            return result[0]

        return wrapper

    return decorator


class TimeoutBudget:
    """Track a shared monotonic time budget across sequential operations."""

    def __init__(self, total: float):
        self._total = total
        self._start = time.monotonic()

    @property
    def remaining(self) -> float:
        """Remaining budget in seconds."""
        elapsed = time.monotonic() - self._start
        return self._total - elapsed

    @property
    def is_expired(self) -> bool:
        return self.remaining <= 0

    def check(self, operation: Optional[str] = None) -> None:
        """Raise OperationTimeoutError when the budget is exhausted."""
        if self.is_expired:
            raise OperationTimeoutError(operation or "operation", self._total)
