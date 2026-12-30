"""Shared helpers for asserting on CLI JSON output.

``--json`` output is a stdout contract, but click 8.2+ exposes ``result.output``
as the combined stdout and stderr stream. These helpers read stdout only.
"""

from __future__ import annotations

import json
import re
from typing import Any


_ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")


def strip_ansi(output: str) -> str:
    """Strip ANSI styling that breaks plain substring assertions.

    Rich interleaves style codes inside words when a terminal is detected,
    such as GitHub Actions runners that set GITHUB_ACTIONS/FORCE_COLOR.
    """
    return _ANSI_ESCAPE.sub("", output)


def cli_stdout(result: Any) -> str:
    """Return the command's stdout, falling back to ``output`` on older click."""
    stdout = getattr(result, "stdout", None)
    if stdout:
        return stdout
    return getattr(result, "output", "") or ""


def parse_cli_json(result: Any) -> Any:
    """Parse the JSON payload a CLI command wrote to stdout."""
    return json.loads(cli_stdout(result))
