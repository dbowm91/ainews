from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ainews_config import ResolvedPaths

logger = logging.getLogger(__name__)


def effective_environment(paths: ResolvedPaths | None = None) -> dict[str, str]:
    """Return .env values overlaid with the process environment."""
    env: dict[str, str] = {}
    try:
        from ainews_cli.context import path_env_overrides
        from ainews_config import load_all_configs, resolve_paths

        resolved = paths
        if resolved is None:
            resolved = resolve_paths(env_overrides=path_env_overrides())
        config = load_all_configs(resolved)
        env.update(config.dotenv)
    except Exception:  # noqa: BLE001
        logger.debug("Could not load .env values for doctor checks", exc_info=True)
    env.update(os.environ)
    return env
