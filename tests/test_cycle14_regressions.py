"""Regression coverage for cycle 14 defect fixes."""

import json
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


def test_config_cache_ignores_unknown_pydantic_class():
    from services.config_cache import ConfigCache

    class CorruptRedis:
        def __init__(self, payload):
            self._payload = payload
            self._store = {}

        def get(self, key):
            if key in self._store:
                return self._store[key]
            if key == "test:cfg":
                return self._payload
            return None

        def set(self, key, value, nx=False, ex=None):
            if nx and key in self._store:
                return False
            self._store[key] = value if isinstance(value, bytes) else str(value).encode()
            return True

        def setex(self, key, ttl, value):
            self._store[key] = value.encode()

        def delete(self, *keys):
            for key in keys:
                self._store.pop(key, None)
            return len(keys)

    payload = json.dumps(
        {"_type": "pydantic", "_class": "schemas.nope.Missing", "data": {}}
    ).encode()
    cache = ConfigCache(CorruptRedis(payload), prefix="test")
    calls = []

    def loader():
        calls.append(1)
        return {"value": 42}

    assert cache.get("cfg", loader, ttl=60) == {"value": 42}
    assert cache.get("cfg", loader, ttl=60) == {"value": 42}
    assert calls == [1]


@pytest.mark.parametrize(
    "raw",
    [
        '"abc"',
        "[]",
        '{"openai/gpt-4o": 5}',
        '{"openai/gpt-4o": {"input": 1}}',
        '{"openai/gpt-4o": {"input": "x", "output": 2}}',
        '{"openai/gpt-4o": {"input": true, "output": 2}}',
    ],
)
def test_load_rates_rejects_malformed_custom_rates(raw):
    from services.cost_tracker import _load_rates

    with patch.dict("os.environ", {"COST_RATES": raw}):
        rates = _load_rates()
    assert rates["openai/gpt-4o"] == {"input": 2.50, "output": 10.00}


def test_cost_summary_falls_back_when_custom_rates_malformed():
    from services.cost_tracker import get_cost_summary

    mock_metrics = MagicMock()
    mock_metrics.get_metrics.return_value = {
        "counters": {"llm.tokens{model=gpt-4o,provider=openai}": 1000}
    }
    with patch.dict(
        "os.environ",
        {"COST_RATES": '{"openai/gpt-4o": {"input": "x", "output": 2}}'},
    ):
        with patch("services.metrics.get_metrics") as mock_get:
            mock_get.return_value = mock_metrics
            summary = get_cost_summary()
    assert summary.total_tokens == 1000
    assert summary.total_cost_usd > 0


def test_admin_url_helpers_handle_malformed_ipv6_query():
    from routes.admin.api.articles import _query_looks_like_url as api_looks_like_url
    from routes.admin.articles import _query_looks_like_url as page_looks_like_url

    assert page_looks_like_url("//[") is False
    assert api_looks_like_url("//[") is False
    assert page_looks_like_url("https://example.com/post") is True
    assert api_looks_like_url("https://example.com/post") is True


def test_sqlite_fts_admin_search_handles_malformed_query(app):
    from extensions import db
    from services.search.sqlite_fts import SQLiteFTSProvider

    with app.app_context():
        db.create_all()
        assert SQLiteFTSProvider().search_admin("//[") == []


def test_admin_article_routes_handle_malformed_ipv6_query(auth_client):
    page = auth_client.get("/admin/articles", query_string={"q": "//["})
    api = auth_client.get("/api/v1/articles/ids", query_string={"q": "//["})
    assert page.status_code == 200
    assert api.status_code == 200
    assert api.get_json()["data"]["ids"] == []


def test_safe_redirect_url_rejects_malformed_ipv6(app):
    from routes.admin.auth import _safe_redirect_url

    with app.test_request_context("/admin/login"):
        dashboard = _safe_redirect_url("")
        assert _safe_redirect_url("//[") == dashboard


def test_login_redirect_ignores_malformed_next(client, app):
    from flask import url_for

    app.config["ADMIN_PASSWORD"] = "scrypt:dummy:hash:for:testing"
    with app.test_request_context():
        expected_path = url_for("admin.dashboard")
    with patch("routes.admin.auth._verify_password", return_value=True):
        response = client.post(
            "/admin/login",
            query_string={"next": "//["},
            data={"password": "correct"},
        )
    assert response.status_code == 302
    assert "//[" not in response.headers["Location"]
    assert response.headers["Location"].endswith(expected_path)


@pytest.mark.parametrize(
    "url",
    ["http://[", "http://example.com:99999/", "http://example.com:bad/"],
)
def test_validate_url_safe_wraps_parse_errors(url):
    from utils.url import UnsafeURLError, validate_url_safe

    with pytest.raises(UnsafeURLError):
        validate_url_safe(url)


def test_safe_fetch_redirect_with_malformed_location_is_ssrf():
    import requests

    from services.safe_fetch import (
        SafeFetchLimits,
        UnsafeFetchError,
        _FetchState,
        _handle_hop_response,
    )

    response = requests.Response()
    response.status_code = 302
    response.headers["Location"] = "http://["
    limits = SafeFetchLimits(
        max_redirects=5,
        max_bytes=1000,
        connect_timeout=2.0,
        read_timeout=5.0,
        total_timeout=10.0,
    )
    state = _FetchState()
    with pytest.raises(UnsafeFetchError):
        _handle_hop_response(
            response, "https://example.com/start", limits, time.monotonic(), state
        )
    assert state.error_type == "ssrf"


@pytest.mark.parametrize(
    ("broker", "backend", "expected_keys"),
    [
        ("redis://localhost:bad/0", "redis://localhost:6379/1", ["CELERY_BROKER_URL"]),
        ("redis://localhost:6379/0", "redis://[/1", ["CELERY_RESULT_BACKEND"]),
        (
            "redis://[/0",
            "redis://localhost:bad/1",
            ["CELERY_BROKER_URL", "CELERY_RESULT_BACKEND"],
        ),
    ],
)
def test_validate_redis_reports_malformed_urls(broker, backend, expected_keys):
    from ainews_config.validation import validate_cross_file

    cfg = {
        "environment": {
            "CELERY_BROKER_URL": broker,
            "CELERY_RESULT_BACKEND": backend,
        }
    }
    result = validate_cross_file(cfg)
    invalid = [e for e in result.errors if e.code == "REDIS_URL_INVALID"]
    assert sorted(e.key for e in invalid) == sorted(expected_keys)
    assert not result.is_valid


def test_load_installed_units_rejects_corrupt_shapes(tmp_path):
    from ainews_cli.service.state import load_installed_units

    state_file = tmp_path / "service-state.json"
    bad_payloads = [
        [],
        {"units": "bad"},
        {"units": [1]},
        {
            "units": [
                {
                    "unit_name": "x",
                    "unit_type": "systemd",
                    "install_path": "/tmp/x",
                    "content_hash": "h",
                    "installed_at": "t",
                    "scope": "bogus",
                }
            ]
        },
    ]
    for payload in bad_payloads:
        state_file.write_text(json.dumps(payload))
        assert load_installed_units(tmp_path) == []


@pytest.mark.parametrize("payload", ["[]", '"text"', "5", "null", "true"])
def test_load_update_state_rejects_non_object_json(tmp_path, payload):
    from ainews_cli.update.models import load_update_state

    (tmp_path / "update-state.json").write_text(payload)
    assert load_update_state(tmp_path) is None


def test_channel_read_metadata_rejects_non_object_json(tmp_path):
    from ainews_cli.channel.commands import _read_metadata

    path = tmp_path / "install-metadata.json"
    path.write_text("[1, 2]")
    assert _read_metadata(path) == {}


def test_update_engine_read_full_metadata_rejects_non_object_json(tmp_path):
    from ainews_cli.update.engine import _read_full_metadata

    path = tmp_path / "install-metadata.json"
    path.write_text("[1]")
    assert _read_full_metadata(path) == {}


def test_onboarding_load_state_rejects_non_object_json(tmp_path):
    from ainews_cli.onboard import OnboardingService

    (tmp_path / "onboarding-state.json").write_text("[]")
    service = OnboardingService(config_dir=tmp_path, install_dir=tmp_path / "install")
    assert service.load_state() is False


@pytest.mark.parametrize(
    "payload",
    ["[]", '{"rules": "bad"}', '{"rules": [1]}'],
)
def test_logrotate_state_rejects_corrupt_shapes(tmp_path, monkeypatch, payload):
    from ainews_cli.service import logrotate_commands

    config = SimpleNamespace(
        paths=SimpleNamespace(config_dir=SimpleNamespace(path=tmp_path))
    )
    monkeypatch.setattr(
        logrotate_commands,
        "_ctx",
        SimpleNamespace(ensure_loaded=lambda: config),
    )
    (tmp_path / "logrotate-state.json").write_text(payload)
    assert logrotate_commands._load_logrotate_state() == {"rules": []}


def test_logrotate_state_keeps_valid_rules(tmp_path, monkeypatch):
    from ainews_cli.service import logrotate_commands

    config = SimpleNamespace(
        paths=SimpleNamespace(config_dir=SimpleNamespace(path=tmp_path))
    )
    monkeypatch.setattr(
        logrotate_commands,
        "_ctx",
        SimpleNamespace(ensure_loaded=lambda: config),
    )
    data = {"rules": [{"name": "ainews", "log_paths": ["/var/log/ainews/app.log"]}]}
    (tmp_path / "logrotate-state.json").write_text(json.dumps(data))
    assert logrotate_commands._load_logrotate_state() == data


def test_load_install_metadata_rejects_non_object_json(tmp_path):
    from ainews_config.paths import load_install_metadata

    path = tmp_path / "install-metadata.json"
    path.write_text("[]")
    assert load_install_metadata(path) is None


def test_list_rollbacks_skips_non_object_manifests(tmp_path):
    from ainews_config.transaction import list_rollbacks

    backup_dir = tmp_path / "rollbacks"
    bad = backup_dir / "txn-bad"
    bad.mkdir(parents=True)
    (bad / "manifest.json").write_text("[]")
    good = backup_dir / "txn-good"
    good.mkdir()
    (good / "manifest.json").write_text(
        json.dumps(
            {
                "transaction_id": "txn-good",
                "files_changed": [str(tmp_path / "providers.yaml")],
                "rollback_path": str(good),
                "created_at": "2026-01-01T00:00:00Z",
                "created_files": [],
            }
        )
    )
    manifests = list_rollbacks(backup_dir)
    assert [m.transaction_id for m in manifests] == ["txn-good"]


def test_backup_verify_rejects_non_object_manifest(tmp_path):
    from ainews_config.backup import verify_backup

    backup_base = tmp_path / "backups"
    bad = backup_base / "bad"
    bad.mkdir(parents=True)
    (bad / "manifest.json").write_text("[]")
    result = verify_backup(backup_base, "bad")
    assert result.valid is False
    assert result.reason_code == "manifest_invalid"


def test_load_pinned_ids_rejects_malformed_pins(tmp_path):
    from ainews_config.backup import _load_pinned_ids

    pins = tmp_path / "pins.json"
    for payload in ("[]", '{"pinned": "not-a-list"}'):
        pins.write_text(payload)
        assert _load_pinned_ids(tmp_path) == set()
    pins.write_text('{"pinned": ["b1"]}')
    assert _load_pinned_ids(tmp_path) == {"b1"}


def test_load_migration_history_rejects_malformed_history(tmp_path):
    from ainews_config.backup import _load_migration_history

    path = tmp_path / "history.json"
    for payload in ("[]", '{"applied": "not-a-list"}'):
        path.write_text(payload)
        assert _load_migration_history(path) == set()
    path.write_text('{"applied": ["m1"]}')
    assert _load_migration_history(path) == {"m1"}


def test_get_backup_size_falls_back_on_non_object_manifest(tmp_path):
    from ainews_config.backup import _get_backup_size

    backup_dir = tmp_path / "backup"
    backup_dir.mkdir()
    (backup_dir / "manifest.json").write_text("[]")
    (backup_dir / "data.bin").write_bytes(b"1234567")
    expected = sum(f.stat().st_size for f in backup_dir.iterdir() if f.is_file())
    size = _get_backup_size(backup_dir)
    assert isinstance(size, int)
    assert size == expected
    assert size != 0


def test_list_backups_skips_non_object_manifest(tmp_path):
    from ainews_config.backup import list_backups

    backup_base = tmp_path / "backups"
    backup_base.mkdir()
    (backup_base / "pins.json").write_text("[]")
    bad = backup_base / "bad"
    bad.mkdir()
    (bad / "manifest.json").write_text("[]")
    good = backup_base / "good"
    good.mkdir()
    (good / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "backup_id": "good",
                "created_at": "2026-01-01T00:00:00Z",
                "application_version": "0.0.0",
                "config_schema_version": "1",
                "sections": [],
            }
        )
    )
    manifests = list_backups(backup_base)
    assert [m.backup_id for m in manifests] == ["good"]


def test_create_backup_handles_non_object_install_metadata(tmp_path):
    from ainews_config.backup import create_backup
    from ainews_config.paths import PathProvenance, ResolvedPath, ResolvedPaths

    config_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    state_dir = tmp_path / "state"
    backup_dir = tmp_path / "backups"
    app_dir = tmp_path / "app"
    for directory in (config_dir, data_dir, state_dir, backup_dir, app_dir):
        directory.mkdir(parents=True)
    install_meta = config_dir / "install-metadata.json"
    install_meta.write_text("[]")

    def _rp(path):
        return ResolvedPath(
            path=path,
            provenance=PathProvenance.DEVELOPMENT,
            exists=path.exists(),
            is_writable=True,
        )

    paths = ResolvedPaths(
        app_dir=_rp(app_dir),
        config_dir=_rp(config_dir),
        data_dir=_rp(data_dir),
        state_dir=_rp(state_dir),
        backup_dir=_rp(backup_dir),
        env_file=_rp(config_dir / ".env"),
        providers_file=_rp(config_dir / "providers.yaml"),
        pipeline_file=_rp(config_dir / "pipeline.yaml"),
        sources_file=_rp(config_dir / "sources.yaml"),
        topics_file=_rp(config_dir / "topics.yaml"),
        database_file=_rp(data_dir / "ainews.db"),
        install_metadata_file=_rp(install_meta),
        transaction_lock=_rp(state_dir / "transaction.lock"),
        transaction_staging=_rp(state_dir / "staging"),
    )
    manifest = create_backup(paths)
    assert manifest.source_install == {"channel": "unknown", "commit": "unknown"}
    assert (backup_dir / manifest.backup_id / "manifest.json").exists()


def test_read_providers_handles_non_mapping_config(tmp_path, monkeypatch):
    from services.admin_settings import read_providers

    providers_file = tmp_path / "providers.yaml"
    providers_file.write_text(
        "default_provider: hosted\n"
        "providers:\n"
        "  - id: hosted\n"
        "    type: openai\n"
        "    enabled: true\n"
        "    config: not-a-mapping\n"
    )
    monkeypatch.setattr("services.admin_settings._providers_path", lambda: providers_file)
    providers = read_providers()
    assert [p.id for p in providers] == ["hosted"]
    assert providers[0].endpoint == ""


def test_import_opml_rejects_entities_before_parsing(tmp_path, monkeypatch):
    from ainews_cli.sources.opml import import_opml

    def _fail_parse(_content):
        raise AssertionError("XML parser must not run for entity declarations")

    monkeypatch.setattr("ainews_cli.sources.opml.ET.fromstring", _fail_parse)
    opml_file = tmp_path / "bad.opml"
    opml_file.write_text(
        '<?xml version="1.0"?>\n'
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>\n'
        '<opml version="2.0"><outline text="Test" xmlUrl="&xxe;" /></opml>'
    )
    result = import_opml(str(opml_file))
    assert result.success is False
    assert any("entity" in error.lower() for error in result.errors)
