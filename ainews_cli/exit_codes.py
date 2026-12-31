"""Stable exit codes for the ainews CLI."""

from __future__ import annotations

SUCCESS = 0
GENERAL_ERROR = 1
CONFIG_ERROR = 2
VALIDATION_ERROR = 3
IO_ERROR = 4
NOT_FOUND = 5
PERMISSION_ERROR = 6
LOCK_ERROR = 7
ROLLBACK_ERROR = 8
BACKUP_ERROR = 9
UPDATE_ERROR = 10
UNINSTALL_ERROR = 11
SERVICE_ERROR = 12


def transaction_error_code(code: str) -> int:
    """Map a transaction error code to a stable CLI exit code."""
    return {
        "LOCK_BUSY": LOCK_ERROR,
        "VALIDATION_FAILED": VALIDATION_ERROR,
        "EXTERNAL_MODIFICATION": CONFIG_ERROR,
        "APPLY_FAILED": IO_ERROR,
        "ROLLBACK_NOT_FOUND": ROLLBACK_ERROR,
        "ROLLBACK_MISSING": ROLLBACK_ERROR,
    }.get(code, CONFIG_ERROR)
