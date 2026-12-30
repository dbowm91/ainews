"""Regression tests for Alembic downgrade index ownership."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

VERSIONS_DIR = Path(__file__).resolve().parent.parent / "migrations" / "versions"


def _load_migration(filename: str):
    path = VERSIONS_DIR / filename
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _index_operations(module, function_name: str) -> tuple[list[str], list[str]]:
    fake_op = MagicMock()
    with patch.object(module, "op", fake_op):
        getattr(module, function_name)()
    created = [call.args[0] for call in fake_op.create_index.call_args_list]
    dropped = [call.args[0] for call in fake_op.drop_index.call_args_list]
    return created, dropped


@pytest.mark.parametrize(
    "filename",
    [
        "024_missing_query_indexes.py",
        "030_add_missing_indexes.py",
    ],
)
def test_downgrade_drops_only_indexes_created_by_same_migration(filename: str) -> None:
    module = _load_migration(filename)
    created, dropped = _index_operations(module, "upgrade")
    _, downgraded = _index_operations(module, "downgrade")
    assert created
    assert sorted(downgraded) == sorted(created)


@pytest.mark.parametrize(
    ("filename", "base_index"),
    [
        ("024_missing_query_indexes.py", "ix_search_queries_clicked_article_id"),
        ("030_add_missing_indexes.py", "ix_webhook_active"),
    ],
)
def test_downgrade_keeps_index_owned_by_base_migration(filename: str, base_index: str) -> None:
    module = _load_migration(filename)
    created, _ = _index_operations(module, "upgrade")
    assert base_index not in created
    _, dropped = _index_operations(module, "downgrade")
    assert base_index not in dropped
