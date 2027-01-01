"""Regression tests for cycle 18 confirmed defects."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

_PROVIDERS_YAML = """\
providers:
  - id: hosted
    type: openai
    enabled: true
    config:
      api_key: "${TEST_API_KEY}"
      base_url: "https://api.example.com/v1"
      model: "hosted-model"
      max_tokens: 4096

  - id: local
    type: openai
    enabled: false
    config:
      api_key: ""
      base_url: "http://127.0.0.1:1234/v1"
      model: "google/gemma-4-e2b"
      max_tokens: 4096
      local: true

default_provider: hosted
"""

_PIPELINE_YAML = """\
pipeline:
  selector:
    enabled: true
    provider: hosted
    model: hosted-model
    max_tokens: 4096
  researcher:
    enabled: true
    provider: hosted
    model: hosted-model
    max_tokens: 4096
  writer:
    enabled: true
    provider: hosted
    model: hosted-model
    max_tokens: 4096
  editor:
    enabled: true
    provider: hosted
    model: hosted-model
    max_tokens: 4096
"""

_TOPICS_YAML = """\
topics:
  ai:
    display_name: "AI & Machine Learning"
    description: "Machine learning"
    color: purple
"""


@pytest.fixture
def settings_config(tmp_path, monkeypatch):
    from ainews_config.paths import PathProvenance, ResolvedPath, ResolvedPaths
    from services import admin_settings

    (tmp_path / "providers.yaml").write_text(_PROVIDERS_YAML, encoding="utf-8")
    (tmp_path / "pipeline.yaml").write_text(_PIPELINE_YAML, encoding="utf-8")
    (tmp_path / "topics.yaml").write_text(_TOPICS_YAML, encoding="utf-8")

    def _rp(path: Path) -> ResolvedPath:
        return ResolvedPath(
            path=path,
            provenance=PathProvenance.EXPLICIT,
            exists=path.exists(),
            is_writable=True,
        )

    paths = ResolvedPaths(
        app_dir=_rp(tmp_path),
        config_dir=_rp(tmp_path),
        data_dir=_rp(tmp_path),
        state_dir=_rp(tmp_path),
        backup_dir=_rp(tmp_path / "backups"),
        env_file=_rp(tmp_path / ".env"),
        providers_file=_rp(tmp_path / "providers.yaml"),
        pipeline_file=_rp(tmp_path / "pipeline.yaml"),
        sources_file=_rp(tmp_path / "sources.yaml"),
        topics_file=_rp(tmp_path / "topics.yaml"),
        database_file=_rp(tmp_path / "ainews.db"),
        install_metadata_file=_rp(tmp_path / "install.json"),
        transaction_lock=_rp(tmp_path / ".config.lock"),
        transaction_staging=_rp(tmp_path / ".staging"),
    )

    monkeypatch.setattr(admin_settings, "_providers_path", lambda: tmp_path / "providers.yaml")
    monkeypatch.setattr(admin_settings, "_pipeline_path", lambda: tmp_path / "pipeline.yaml")
    monkeypatch.setattr(admin_settings, "_topics_path", lambda: tmp_path / "topics.yaml")
    monkeypatch.setattr(admin_settings, "_transaction_paths", lambda: paths)
    return tmp_path


def _provider_entry(config_dir: Path, provider_id: str) -> dict:
    raw = yaml.safe_load((config_dir / "providers.yaml").read_text(encoding="utf-8"))
    return next(entry for entry in raw["providers"] if entry["id"] == provider_id)


def _provider_form(provider_id: str, **overrides: str) -> dict[str, str]:
    form = {
        "csrf_token": "test",
        "provider_row": provider_id,
        "enabled_local": "on",
        "model_local": "google/gemma-4-e2b",
        "endpoint_local": "http://127.0.0.1:1234/v1",
    }
    form.update(overrides)
    return form


def test_unchecking_provider_local_flag_clears_it(auth_client, settings_config):
    response = auth_client.post(
        "/admin/settings/providers",
        data=_provider_form("local"),
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert _provider_entry(settings_config, "local")["config"]["local"] is False

    response = auth_client.post(
        "/admin/settings/providers",
        data=_provider_form("local", local_local="on"),
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert _provider_entry(settings_config, "local")["config"]["local"] is True


def test_clearing_provider_endpoint_field_removes_custom_endpoint(auth_client, settings_config):
    response = auth_client.post(
        "/admin/settings/providers",
        data=_provider_form("local", endpoint_local="", local_local="on"),
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "base_url" not in _provider_entry(settings_config, "local")["config"]
    assert _provider_entry(settings_config, "hosted")["config"]["base_url"] == (
        "https://api.example.com/v1"
    )


def test_omitting_provider_endpoint_field_keeps_custom_endpoint(auth_client, settings_config):
    form = _provider_form("local")
    form.pop("endpoint_local")
    response = auth_client.post(
        "/admin/settings/providers",
        data=form,
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert _provider_entry(settings_config, "local")["config"]["base_url"] == (
        "http://127.0.0.1:1234/v1"
    )


def test_clearing_ollama_endpoint_removes_host_override(settings_config):
    from services.admin_settings import update_providers

    raw = yaml.safe_load((settings_config / "providers.yaml").read_text(encoding="utf-8"))
    raw["providers"].append({
        "id": "ollama",
        "type": "ollama",
        "enabled": False,
        "config": {"model": "llama3", "host": "http://127.0.0.1:9999"},
    })
    (settings_config / "providers.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")

    update_providers({"ollama": {"endpoint": ""}})

    assert "host" not in _provider_entry(settings_config, "ollama")["config"]


def test_public_date_filter_includes_undated_visible_articles(
    app, client, create_article, create_source, monkeypatch
):
    from extensions import db
    from models import AgentAccessConfig
    from services.agent_access import create_credential

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    source = create_source(source_key="cycle18_dates", name="Cycle 18 Dates")
    create_article(
        source=source,
        original_title="Undated recent story",
        created_at=now,
        published_at=None,
    )
    create_article(
        source=source,
        original_title="Undated old story",
        created_at=now - timedelta(days=10),
        published_at=None,
    )
    db.session.add(AgentAccessConfig(id=1, public_api_enabled=True, anonymous_enabled=False))
    _, token = create_credential("cycle 18 reader")
    db.session.commit()
    monkeypatch.setattr(
        "services.agent_access._quota",
        lambda identity, limit: (True, limit - 1, 0),
    )
    headers = {"Authorization": f"Bearer {token}"}

    unfiltered = client.get("/api/public/v1/articles", headers=headers)
    assert unfiltered.status_code == 200
    assert {item["headline"] for item in unfiltered.json["items"]} >= {
        "Undated recent story",
        "Undated old story",
    }

    response = client.get(
        "/api/public/v1/articles",
        query_string={
            "from": (now - timedelta(days=1)).isoformat(),
            "to": (now + timedelta(days=1)).isoformat(),
        },
        headers=headers,
    )
    assert response.status_code == 200
    headlines = {item["headline"] for item in response.json["items"]}
    assert "Undated recent story" in headlines
    assert "Undated old story" not in headlines


def test_admin_search_falls_back_when_fts_admin_table_is_missing(
    auth_client, create_article, create_source
):
    from sqlalchemy import text

    from extensions import db

    source = create_source(source_key="cycle18_fts", name="Cycle 18 Search")
    article = create_article(source=source, original_title="Needle in admin search")
    db.session.commit()
    # The in-memory schema comes from create_all, which has no FTS table.
    db.session.execute(text("DROP TABLE IF EXISTS articles_admin_fts"))
    db.session.commit()

    response = auth_client.get("/api/v1/articles/ids", query_string={"q": "Needle"})

    assert response.status_code == 200
    assert article.id in response.get_json()["data"]["ids"]


def test_sqlite_fts_admin_search_honors_limit(app):
    from sqlalchemy import text

    from extensions import db
    from services.search.sqlite_fts import SQLiteFTSProvider

    with app.app_context():
        db.session.execute(text(
            "CREATE VIRTUAL TABLE articles_admin_fts "
            "USING fts5(original_title, original_author, original_url)"
        ))
        for index in range(3):
            db.session.execute(
                text(
                    "INSERT INTO articles_admin_fts"
                    "(rowid, original_title, original_author, original_url) "
                    "VALUES (:rowid, :title, '', '')"
                ),
                {"rowid": 100 + index, "title": f"needle story {index}"},
            )
        db.session.commit()
        provider = SQLiteFTSProvider()

        assert len(provider.search_admin("needle")) == 3
        assert len(provider.search_admin("needle", limit=2)) == 2
        assert provider.search_admin("needle", limit=0) == []

        db.session.execute(text("DROP TABLE articles_admin_fts"))
        db.session.commit()
