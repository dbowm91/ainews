"""Serialization helpers for provider configuration files."""

from __future__ import annotations

from typing import Any


def providers_file_data(providers_config: Any) -> dict[str, Any]:
    """Return providers.yaml data with a list-shaped providers section.

    Raises:
        ValueError: If the resulting definition fails application validation.
    """
    data = dict(providers_config) if isinstance(providers_config, dict) else {}
    raw = data.get("providers")
    providers_list: list[dict[str, Any]] = []
    if isinstance(raw, dict):
        for provider_id, entry in raw.items():
            if not isinstance(entry, dict):
                continue
            providers_list.append(
                {"id": provider_id, **{k: v for k, v in entry.items() if k != "id"}}
            )
    elif isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict):
                providers_list.append(dict(entry))

    data["providers"] = providers_list
    default_provider = data.get("default_provider")
    data["default_provider"] = default_provider if isinstance(default_provider, str) else ""

    from schemas.llm import LLMProvidersConfig

    try:
        LLMProvidersConfig(
            providers=providers_list,
            default_provider=data["default_provider"],
        )
    except Exception as exc:
        raise ValueError(f"Invalid provider configuration: {exc}") from exc
    return data
