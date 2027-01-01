"""Regression tests for CLI, configuration, and transaction defects."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import yaml
from typer.testing import CliRunner

from ainews_cli import exit_codes
from ainews_cli.main import app
from ainews_config.loader import (
    get_effective_value,
    load_all_configs,
    set_effective_value,
    unset_effective_value,
)
from ainews_config.paths import PathProvenance, ResolvedPath, ResolvedPaths
from tests.cli_json import cli_stdout, parse_cli_json

runner = CliRunner()
ROOT = Path(__file__).resolve().parents[1]


def _rp(path: Path) -> ResolvedPath:
    return ResolvedPath(
        path=path,
        provenance=PathProvenance.EXPLICIT,
        exists=path.exists(),
        is_writable=True,
    )


def _make_resolved_paths(base: Path) -> ResolvedPaths:
    return ResolvedPaths(
        app_dir=_rp(base),
        config_dir=_rp(base),
        data_dir=_rp(base),
        state_dir=_rp(base / "state"),
        backup_dir=_rp(base / "backups"),
        env_file=_rp(base / ".env"),
        providers_file=_rp(base / "providers.yaml"),
        pipeline_file=_rp(base / "pipeline.yaml"),
        sources_file=_rp(base / "sources.yaml"),
        topics_file=_rp(base / "topics.yaml"),
        database_file=_rp(base / "ainews.db"),
        install_metadata_file=_rp(base / "install-metadata.json"),
        transaction_lock=_rp(base / "transaction.lock"),
        transaction_staging=_rp(base / "staging"),
    )


def _write_base_files(
    base: Path,
    *,
    sources: list[dict] | None = None,
    providers: dict | None = None,
) -> None:
    (base / ".env").write_text("SECRET_KEY=test-secret\n")
    provider_data = providers or {
        "default_provider": "ollama-local",
        "providers": {
            "ollama-local": {
                "type": "ollama",
                "enabled": True,
                "config": {"base_url": "http://localhost:11434/v1"},
            }
        },
    }
    (base / "providers.yaml").write_text(yaml.safe_dump(provider_data))
    (base / "pipeline.yaml").write_text(
        yaml.safe_dump(
            {
                "pipeline": {
                    "selector": {"provider": "ollama-local", "model": "qwen3:8b"},
                    "researcher": {"provider": "ollama-local", "model": "qwen3:8b"},
                    "writer": {"provider": "ollama-local", "model": "qwen3:8b"},
                    "editor": {"provider": "ollama-local", "model": "qwen3:8b"},
                }
            }
        )
    )
    (base / "sources.yaml").write_text(yaml.safe_dump({"sources": sources or []}))
    (base / "topics.yaml").write_text(yaml.safe_dump({"topics": {}}))


@pytest.fixture(autouse=True)
def _fresh_ctx(tmp_path: Path) -> None:
    from ainews_cli.main import _ctx as global_ctx
    from ainews_cli.main import _out as global_out
    from ainews_cli.output import set_active_formatter

    global_ctx.config = None
    global_ctx.paths = None
    global_ctx._explicit_paths = {
        "app_dir": tmp_path / "app",
        "config_dir": tmp_path,
        "data_dir": tmp_path,
        "state_dir": tmp_path / "state",
        "backup_dir": tmp_path / "backups",
        "env_file": tmp_path / ".env",
        "providers_file": tmp_path / "providers.yaml",
        "pipeline_file": tmp_path / "pipeline.yaml",
        "sources_file": tmp_path / "sources.yaml",
        "topics_file": tmp_path / "topics.yaml",
        "database_file": tmp_path / "ainews.db",
        "install_metadata_file": tmp_path / "install-metadata.json",
        "transaction_lock": tmp_path / "transaction.lock",
        "transaction_staging": tmp_path / "staging",
    }
    set_active_formatter(None)
    global_out.configure(json_mode=False, no_color=False)

    from ainews_cli.lifecycle import commands as lifecycle_commands

    lifecycle_commands._ctx.config = None
    lifecycle_commands._ctx.paths = None
    lifecycle_commands._out.configure(json_mode=False, no_color=False)

    yield

    global_ctx.config = None
    global_ctx.paths = None
    global_ctx._explicit_paths = {}
    global_out.configure(json_mode=False, no_color=False)
    set_active_formatter(None)
    lifecycle_commands._ctx.config = None
    lifecycle_commands._ctx.paths = None
    lifecycle_commands._out.configure(json_mode=False, no_color=False)


def _make_check(**overrides):
    from ainews_cli.update.models import UpdateCheckResult

    data = {
        "current_version": "1.0.0",
        "latest_version": "1.1.0",
        "current_commit": None,
        "latest_commit": None,
        "channel": "stable",
        "update_available": True,
        "is_upgrade": True,
        "is_downgrade": False,
        "is_reinstall": False,
        "artifact_name": "ainews.tar.gz",
        "artifact_url": "https://example.com/ainews.tar.gz",
        "artifact_size": None,
        "min_supported_version": "1.0.0",
        "resolved": "",
    }
    data.update(overrides)
    return UpdateCheckResult(**data)


def _make_plan(check, **overrides):
    from ainews_cli.update.models import UpdatePlan

    data = {
        "check": check,
        "artifact_sha256": "a" * 64,
        "artifact_size": None,
        "config_migrations": [],
        "db_migrations": [],
        "service_restart_required": True,
        "estimated_downtime": "< 30s",
        "backup_required": True,
        "rollback_capable": True,
        "paths_changed": ["app_dir"],
        "blockers": [],
    }
    data.update(overrides)
    return UpdatePlan(**data)


def _combined_output(result) -> str:
    return result.output or ""


def _clean_home_env(monkeypatch, tmp_path: Path) -> None:
    from ainews_cli.context import PATH_ENV_OVERRIDES

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    for name in (*PATH_ENV_OVERRIDES, "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        monkeypatch.delenv(name, raising=False)


def _write_minimal_config_dir(config_dir: Path) -> None:
    config_dir.mkdir(parents=True, exist_ok=True)
    env_file = config_dir / ".env"
    env_file.write_text("SECRET_KEY=test-secret\n")
    env_file.chmod(0o600)
    (config_dir / "providers.yaml").write_text(
        yaml.safe_dump(
            {
                "default_provider": "ollama-local",
                "providers": {
                    "ollama-local": {
                        "type": "ollama",
                        "enabled": True,
                        "config": {"base_url": "http://localhost:11434/v1"},
                    }
                },
            }
        )
    )
    (config_dir / "pipeline.yaml").write_text(
        yaml.safe_dump(
            {"pipeline": {"selector": {"provider": "ollama-local", "model": "qwen3:8b"}}}
        )
    )
    (config_dir / "sources.yaml").write_text(yaml.safe_dump({"sources": []}))
    (config_dir / "topics.yaml").write_text(yaml.safe_dump({"topics": {}}))


class TestConfigEffectivePersistence:
    @pytest.mark.parametrize(
        ("key", "raw", "expected", "default"),
        [
            ("newsletter.max_articles", "25", 25, 10),
            ("schedule.crawl_interval_minutes", "45", 45, 30),
            ("memory.ttl_days_low", "14", 14, 7),
            ("subagent.default.enabled", "true", True, False),
        ],
    )
    def test_registry_key_set_get_unset_roundtrip(
        self, tmp_path, key, raw, expected, default
    ) -> None:
        _write_base_files(tmp_path)

        set_result = runner.invoke(app, ["--json", "config", "set", key, raw])
        assert set_result.exit_code == 0, set_result.output
        set_data = parse_cli_json(set_result)
        assert set_data["status"] == "success"
        assert set_data["key"] == key
        assert set_data["value"] == str(expected)

        pipeline = yaml.safe_load((tmp_path / "pipeline.yaml").read_text())
        node = pipeline
        for part in key.split("."):
            node = node[part]
        assert node == expected
        assert "pipeline" in pipeline

        get_result = runner.invoke(app, ["--json", "config", "get", key])
        assert get_result.exit_code == 0, get_result.output
        assert parse_cli_json(get_result)["value"] == expected

        unset_result = runner.invoke(app, ["--json", "config", "unset", key])
        assert unset_result.exit_code == 0, unset_result.output
        unset_data = parse_cli_json(unset_result)
        assert unset_data["status"] == "success"
        assert unset_data["key"] == key
        assert unset_data["unset"] is True

        pipeline_after = yaml.safe_load((tmp_path / "pipeline.yaml").read_text())
        node = pipeline_after
        missing = False
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                missing = True
                break
            node = node[part]
        assert missing

        default_result = runner.invoke(app, ["--json", "config", "get", key])
        assert default_result.exit_code == 0, default_result.output
        assert parse_cli_json(default_result)["value"] == default

    def test_experiments_dict_persists_and_unsets(self, tmp_path) -> None:
        from ainews_config.transaction import transaction

        _write_base_files(tmp_path)
        paths = _make_resolved_paths(tmp_path)
        loaded = load_all_configs(paths)
        payload = {"exp_a": {"weight": 25}}

        with transaction(paths) as txn:
            set_effective_value(loaded, "experiments", payload)
            txn.modify_file(
                paths.pipeline_file.path,
                yaml.safe_dump(loaded.pipeline).encode(),
            )

        reloaded = load_all_configs(paths)
        assert get_effective_value(reloaded, "experiments") == payload

        with transaction(paths) as txn:
            unset_effective_value(reloaded, "experiments")
            txn.modify_file(
                paths.pipeline_file.path,
                yaml.safe_dump(reloaded.pipeline).encode(),
            )

        final = load_all_configs(paths)
        assert get_effective_value(final, "experiments") is None

    def test_env_values_resolve_in_get_show_diff_and_provenance(self, tmp_path) -> None:
        _write_base_files(tmp_path)
        env_file = tmp_path / ".env"
        env_file.write_text("SECRET_KEY=test-secret\nSMTP_PORT=2525\n")

        show = runner.invoke(app, ["--json", "config", "show", "--show-secrets"])
        assert show.exit_code == 0, show.output
        show_data = parse_cli_json(show)
        assert show_data["smtp_port"] == "2525"
        assert show_data["secret_key"] == "test-secret"

        get_port = runner.invoke(app, ["--json", "config", "get", "smtp_port"])
        assert get_port.exit_code == 0, get_port.output
        assert parse_cli_json(get_port)["value"] == "2525"

        get_secret = runner.invoke(app, ["--json", "config", "get", "secret_key"])
        assert get_secret.exit_code == 0, get_secret.output
        assert parse_cli_json(get_secret)["value"] == "***REDACTED***"

        diff = runner.invoke(app, ["--json", "config", "diff"])
        assert diff.exit_code == 0, diff.output
        diff_data = parse_cli_json(diff)
        entries = {item["key"]: item for item in diff_data["diffs"]}
        assert entries["smtp_port"]["current"] == "2525"
        assert entries["smtp_port"]["baseline"] == 587

        paths = _make_resolved_paths(tmp_path)
        loaded = load_all_configs(paths)
        assert loaded.provenance["secret_key"].source == "env"
        assert loaded.provenance["smtp_port"].source == "env"
        assert "SECRET_KEY" in loaded.provenance
        assert "SMTP_PORT" in loaded.provenance

        set_effective_value(loaded, "smtp_port", 2526)
        assert loaded.environment["SMTP_PORT"] == 2526
        unset_effective_value(loaded, "smtp_port")
        assert "SMTP_PORT" not in loaded.environment
        assert "smtp_port" not in loaded.environment


class TestOpmlImportExport:
    def test_standard_body_and_nested_folders_import(self, tmp_path) -> None:
        from ainews_cli.sources.opml import export_opml, import_opml

        standard = tmp_path / "standard.opml"
        standard.write_text(
            '<?xml version="1.0"?>'
            '<opml version="2.0"><head><title>Subs</title></head><body>'
            '<outline text="Example" title="Example" type="rss" '
            'xmlUrl="https://example.com/feed.xml"/>'
            "</body></opml>"
        )
        result = import_opml(str(standard), existing_sources=[], dry_run=False)
        assert result.success
        assert len(result.imported) == 1
        assert result.imported[0]["url"] == "https://example.com/feed.xml"
        assert result.imported[0]["name"] == "Example"

        nested = tmp_path / "nested.opml"
        nested.write_text(
            '<opml version="2.0"><body>'
            '<outline text="Tech"><outline text="Deep">'
            '<outline text="Deep Feed" xmlUrl="https://example.com/deep.xml"/>'
            "</outline></outline></body></opml>"
        )
        nested_result = import_opml(str(nested), existing_sources=[], dry_run=False)
        assert nested_result.success
        assert len(nested_result.imported) == 1
        assert nested_result.imported[0]["url"] == "https://example.com/deep.xml"
        assert nested_result.imported[0]["id"] == "deep_feed"

        sources = [
            {
                "id": "feed",
                "name": "Example Feed",
                "type": "rss",
                "enabled": True,
                "config": {"feed_url": "https://example.com/feed.xml"},
            }
        ]
        exported = export_opml(sources)
        roundtrip = tmp_path / "roundtrip.opml"
        roundtrip.write_text(exported)
        roundtrip_result = import_opml(str(roundtrip), existing_sources=[], dry_run=False)
        assert roundtrip_result.success
        assert [item["url"] for item in roundtrip_result.imported] == [
            "https://example.com/feed.xml"
        ]

    def test_conflict_strategies(self, tmp_path) -> None:
        from ainews_cli.sources.opml import import_opml

        existing = [
            {
                "id": "feed",
                "name": "Old",
                "type": "rss",
                "enabled": True,
                "config": {"feed_url": "https://example.com/feed.xml"},
            }
        ]
        opml = tmp_path / "dupe.opml"
        opml.write_text(
            '<opml version="2.0"><body>'
            '<outline text="New" xmlUrl="https://example.com/feed.xml"/>'
            "</body></opml>"
        )

        skipped = import_opml(str(opml), conflict_strategy="skip", existing_sources=existing)
        assert skipped.success
        assert skipped.imported == []
        assert skipped.skipped == [
            {"id": "feed", "url": "https://example.com/feed.xml", "reason": "duplicate"}
        ]

        for strategy in ("replace", "merge"):
            result = import_opml(
                str(opml), conflict_strategy=strategy, existing_sources=existing
            )
            assert result.success
            assert result.conflicts == [
                {
                    "id": "feed",
                    "url": "https://example.com/feed.xml",
                    "strategy": strategy,
                }
            ]
            assert result.imported == [
                {
                    "id": "feed",
                    "type": "rss",
                    "name": "New",
                    "url": "https://example.com/feed.xml",
                    "action": strategy,
                }
            ]

        renamed = import_opml(
            str(opml), conflict_strategy="rename", existing_sources=existing
        )
        assert renamed.success
        assert renamed.conflicts == []
        assert renamed.imported[0]["id"] == "new_imported"
        assert renamed.imported[0]["url"] == "https://example.com/feed.xml"

    def test_cli_replace_and_merge_update_existing_source(self, tmp_path) -> None:
        opml = tmp_path / "feed.opml"
        opml.write_text(
            '<opml version="2.0"><body>'
            '<outline text="New Name" xmlUrl="https://example.com/feed.xml"/>'
            "</body></opml>"
        )
        base_source = {
            "id": "feed",
            "name": "Old",
            "type": "rss",
            "enabled": True,
            "schedule_minutes": 30,
            "config": {
                "feed_url": "https://example.com/feed.xml",
                "custom_key": "keep",
            },
        }

        _write_base_files(tmp_path, sources=[base_source])
        replace_result = runner.invoke(
            app,
            [
                "--json",
                "sources-import-opml",
                str(opml),
                "--conflict",
                "replace",
                "--no-dry-run",
            ],
        )
        assert replace_result.exit_code == 0, replace_result.output
        replace_data = parse_cli_json(replace_result)
        assert replace_data["success"] is True
        assert replace_data["imported"][0]["action"] == "replace"
        replaced = yaml.safe_load((tmp_path / "sources.yaml").read_text())["sources"]
        assert len(replaced) == 1
        assert replaced[0]["id"] == "feed"
        assert replaced[0]["name"] == "New Name"
        assert replaced[0]["config"] == {"feed_url": "https://example.com/feed.xml"}

        _write_base_files(tmp_path, sources=[base_source])
        merge_result = runner.invoke(
            app,
            [
                "--json",
                "sources-import-opml",
                str(opml),
                "--conflict",
                "merge",
                "--no-dry-run",
            ],
        )
        assert merge_result.exit_code == 0, merge_result.output
        merge_data = parse_cli_json(merge_result)
        assert merge_data["success"] is True
        assert merge_data["imported"][0]["action"] == "merge"
        merged = yaml.safe_load((tmp_path / "sources.yaml").read_text())["sources"]
        assert len(merged) == 1
        assert merged[0]["id"] == "feed"
        assert merged[0]["name"] == "New Name"
        assert merged[0]["config"]["feed_url"] == "https://example.com/feed.xml"
        assert merged[0]["config"]["custom_key"] == "keep"

    def test_missing_and_malformed_opml_exit_io_error(self, tmp_path) -> None:
        missing = tmp_path / "missing.opml"
        json_missing = runner.invoke(
            app, ["--json", "sources-import-opml", str(missing)]
        )
        assert json_missing.exit_code == exit_codes.IO_ERROR
        missing_data = parse_cli_json(json_missing)
        assert missing_data["success"] is False
        assert missing_data["errors"]

        text_missing = runner.invoke(app, ["sources-import-opml", str(missing)])
        assert text_missing.exit_code == exit_codes.IO_ERROR
        assert "File not found" in _combined_output(text_missing)

        _write_base_files(tmp_path)
        malformed = tmp_path / "malformed.opml"
        malformed.write_text("<opml><body><outline")
        json_bad = runner.invoke(
            app,
            [
                "--json",
                "sources-import-opml",
                str(malformed),
                "--no-dry-run",
            ],
        )
        assert json_bad.exit_code == exit_codes.IO_ERROR
        bad_data = parse_cli_json(json_bad)
        assert bad_data["success"] is False
        assert bad_data["errors"]

        text_bad = runner.invoke(
            app, ["sources-import-opml", str(malformed), "--no-dry-run"]
        )
        assert text_bad.exit_code == exit_codes.IO_ERROR
        assert "Traceback" not in _combined_output(text_bad)

    def test_export_count_filtering_and_json_output(self, tmp_path) -> None:
        sources = [
            {
                "id": "rss-enabled",
                "name": "Enabled RSS",
                "type": "rss",
                "enabled": True,
                "config": {"feed_url": "https://example.com/enabled.xml"},
            },
            {
                "id": "rss-missing-url",
                "name": "Missing URL",
                "type": "rss",
                "enabled": True,
                "config": {},
            },
            {
                "id": "api-enabled",
                "name": "API Source",
                "type": "api",
                "enabled": True,
                "config": {"list_url": "https://example.com/api"},
            },
            {
                "id": "rss-disabled",
                "name": "Disabled RSS",
                "type": "rss",
                "enabled": False,
                "config": {"feed_url": "https://example.com/disabled.xml"},
            },
        ]
        _write_base_files(tmp_path, sources=sources)

        out_file = tmp_path / "export.opml"
        exported = runner.invoke(
            app,
            [
                "--json",
                "sources-export-opml",
                "--output",
                str(out_file),
            ],
        )
        assert exported.exit_code == 0, exported.output
        exported_data = parse_cli_json(exported)
        assert exported_data["success"] is True
        assert exported_data["count"] == 1
        assert exported_data["file"] == str(out_file)
        text = out_file.read_text()
        assert "https://example.com/enabled.xml" in text
        assert "disabled.xml" not in text
        assert "https://example.com/api" not in text

        all_file = tmp_path / "all.opml"
        all_export = runner.invoke(
            app,
            [
                "--json",
                "sources-export-opml",
                "--output",
                str(all_file),
                "--all",
            ],
        )
        assert all_export.exit_code == 0, all_export.output
        assert parse_cli_json(all_export)["count"] == 2
        assert "disabled.xml" in all_file.read_text()

        text_file = tmp_path / "text-export.opml"
        text_export = runner.invoke(
            app, ["sources-export-opml", "--output", str(text_file)]
        )
        assert text_export.exit_code == 0, text_export.output
        assert text_file.exists()
        assert "Exported 1 source(s)" in _combined_output(text_export)

        inline_json = runner.invoke(app, ["--json", "sources-export-opml"])
        assert inline_json.exit_code == 0, inline_json.output
        inline_data = parse_cli_json(inline_json)
        assert inline_data["success"] is True
        assert inline_data["file"] is None
        assert inline_data["count"] == 1
        assert inline_data["opml"].lstrip().startswith("<?xml")
        assert "https://example.com/enabled.xml" in inline_data["opml"]

        inline_text = runner.invoke(app, ["sources-export-opml"])
        assert inline_text.exit_code == 0
        assert cli_stdout(inline_text).lstrip().startswith("<?xml")

    def test_export_output_under_regular_file_exits_io_error(self, tmp_path) -> None:
        _write_base_files(tmp_path)
        blocker = tmp_path / "blocker"
        blocker.write_text("not a directory")
        out_path = blocker / "out.opml"

        json_result = runner.invoke(
            app,
            [
                "--json",
                "sources-export-opml",
                "--output",
                str(out_path),
            ],
        )
        assert json_result.exit_code == exit_codes.IO_ERROR
        data = parse_cli_json(json_result)
        assert data["success"] is False
        assert data["file"] == str(out_path)
        assert data["count"] == 0
        assert data["error"]

        text_result = runner.invoke(
            app, ["sources-export-opml", "--output", str(out_path)]
        )
        assert text_result.exit_code == exit_codes.IO_ERROR
        combined = _combined_output(text_result)
        assert "Failed to write" in combined
        assert "Traceback" not in combined


class TestUpdateCommands:
    def test_rollback_failed_operation_restores_previous_app(self, tmp_path) -> None:
        from ainews_cli.update.models import UpdateOperation, UpdatePhase, load_update_state, save_update_state

        previous = tmp_path / "previous-app"
        previous.mkdir()
        (previous / "marker.txt").write_text("old")
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        (app_dir / "marker.txt").write_text("new")

        state_dir = tmp_path / "state"
        operation = UpdateOperation(
            phase=UpdatePhase.FAILED,
            source_version="1.0.0",
            target_version="1.1.0",
            previous_app_path=str(previous),
            backup_id=None,
            error_message="activation failed",
        )
        save_update_state(state_dir, operation)

        with patch(
            "ainews_cli.update.engine._get_lifecycle_driver", return_value=None
        ):
            result = runner.invoke(
                app, ["update", "rollback", "--yes", "--json"]
            )

        assert result.exit_code == 0, result.output
        data = parse_cli_json(result)
        assert data["success"] is True
        assert data["operation_id"] == operation.operation_id
        assert data["source_version"] == "1.0.0"
        assert data["target_version"] == "1.1.0"
        assert data["phase"] == "rolled_back"
        assert (app_dir / "marker.txt").read_text() == "old"
        assert not previous.exists()
        assert load_update_state(state_dir) is None

    def test_rollback_failed_without_material_reports_nothing_to_rollback(
        self, tmp_path
    ) -> None:
        from ainews_cli.update.models import UpdateOperation, UpdatePhase, save_update_state

        state_dir = tmp_path / "state"
        operation = UpdateOperation(
            phase=UpdatePhase.FAILED,
            source_version="1.0.0",
            target_version="1.1.0",
            previous_app_path=None,
            backup_id=None,
            error_message="boom",
        )
        save_update_state(state_dir, operation)

        result = runner.invoke(app, ["update", "rollback", "--yes", "--json"])
        assert result.exit_code == 0, result.output
        data = parse_cli_json(result)
        assert data["status"] == "nothing_to_rollback"
        assert data["last_phase"] == "failed"
        assert data["error"] == "boom"

    def test_download_artifact_cleans_temp_dir_on_failure(self, tmp_path) -> None:
        from ainews_cli.update.engine import _download_artifact
        from ainews_cli.update.models import UpdateOperation, UpdatePhase

        paths = _make_resolved_paths(tmp_path)
        check = _make_check()
        plan = _make_plan(check)
        emit = MagicMock()

        tmp_dir = tmp_path / "update-tmp-mismatch"
        tmp_dir.mkdir()

        def _write_wrong(url, dest, description):
            Path(dest).write_bytes(b"tampered")

        operation = UpdateOperation(
            phase=UpdatePhase.IDLE,
            source_version="1.0.0",
            target_version="1.1.0",
        )
        with (
            patch(
                "ainews_cli.update.engine.tempfile.mkdtemp",
                return_value=str(tmp_dir),
            ),
            patch(
                "ainews_cli.update.engine.github.download_file",
                side_effect=_write_wrong,
            ),
        ):
            with pytest.raises(RuntimeError, match="Checksum mismatch"):
                _download_artifact(plan, operation, paths, emit)
        assert not tmp_dir.exists()

        missing_tmp = tmp_path / "update-tmp-missing"
        missing_tmp.mkdir()
        plan_no_url = _make_plan(_make_check(artifact_url=None))
        download_mock = MagicMock()
        operation2 = UpdateOperation(
            phase=UpdatePhase.IDLE,
            source_version="1.0.0",
            target_version="1.1.0",
        )
        with (
            patch(
                "ainews_cli.update.engine.tempfile.mkdtemp",
                return_value=str(missing_tmp),
            ),
            patch(
                "ainews_cli.update.engine.github.download_file", download_mock
            ),
        ):
            with pytest.raises(RuntimeError, match="No artifact URL"):
                _download_artifact(plan_no_url, operation2, paths, emit)
        assert not missing_tmp.exists()
        download_mock.assert_not_called()


class TestDoctorAndLifecyclePaths:
    def test_doctor_and_resolution_use_install_metadata_paths(
        self, tmp_path, monkeypatch
    ) -> None:
        from ainews_cli.context import resolve_runtime_paths
        from ainews_cli.doctor import CheckStatus, run_doctor

        _clean_home_env(monkeypatch, tmp_path)
        default_config = tmp_path / ".config" / "ainews"
        default_state = tmp_path / ".local" / "state" / "ainews"
        custom_config = tmp_path / "custom-config"
        custom_data = tmp_path / "custom-data"
        _write_minimal_config_dir(custom_config)
        custom_data.mkdir(parents=True, exist_ok=True)
        default_state.mkdir(parents=True, exist_ok=True)
        default_config.mkdir(parents=True, exist_ok=True)
        (default_config / "install-metadata.json").write_text(
            json.dumps(
                {
                    "version": "1.0.0",
                    "installed_at": "2026-01-01T00:00:00Z",
                    "install_type": "user",
                    "config_dir": str(custom_config),
                    "data_dir": str(custom_data),
                }
            )
        )

        resolved = resolve_runtime_paths()
        assert resolved.config_dir.path == custom_config
        assert resolved.config_dir.provenance is PathProvenance.INSTALL_METADATA
        assert resolved.data_dir.path == custom_data
        assert resolved.data_dir.provenance is PathProvenance.INSTALL_METADATA
        assert resolved.state_dir.path == default_state
        assert resolved.state_dir.provenance is PathProvenance.PLATFORM_DEFAULT

        report = run_doctor(quick=True)
        checks = {check.name: check for check in report.checks}
        assert checks["path_config_dir"].status is CheckStatus.PASS
        assert str(custom_config) in checks["path_config_dir"].message
        assert checks["path_data_dir"].status is CheckStatus.PASS
        assert str(custom_data) in checks["path_data_dir"].message
        assert checks["path_state_dir"].status is CheckStatus.PASS
        assert str(default_state) in checks["path_state_dir"].message

    def test_missing_metadata_falls_back_to_platform_defaults(
        self, tmp_path, monkeypatch
    ) -> None:
        from ainews_cli.context import resolve_runtime_paths
        from ainews_cli.doctor import CheckStatus, run_doctor

        _clean_home_env(monkeypatch, tmp_path)
        default_config = tmp_path / ".config" / "ainews"
        default_state = tmp_path / ".local" / "state" / "ainews"
        default_data = tmp_path / ".local" / "share" / "ainews"
        _write_minimal_config_dir(default_config)
        default_state.mkdir(parents=True, exist_ok=True)
        default_data.mkdir(parents=True, exist_ok=True)

        resolved = resolve_runtime_paths()
        assert resolved.config_dir.path == default_config
        assert resolved.config_dir.provenance is PathProvenance.PLATFORM_DEFAULT

        report = run_doctor(quick=True)
        checks = {check.name: check for check in report.checks}
        assert checks["path_config_dir"].status is CheckStatus.PASS
        assert str(default_config) in checks["path_config_dir"].message

    def test_logs_raw_passthrough_docker_and_bare_metal(self, tmp_path) -> None:
        from ainews_cli.lifecycle.bare_metal import BareMetalDriver
        from ainews_cli.lifecycle.docker_compose import DockerComposeDriver

        docker_paths = SimpleNamespace(
            data_dir=SimpleNamespace(path=tmp_path / "data"),
            config_dir=SimpleNamespace(path=tmp_path / "config"),
            app_dir=SimpleNamespace(path=tmp_path / "app"),
        )
        run_compose = MagicMock(
            return_value=SimpleNamespace(
                returncode=0, stdout="alpha\nbeta\n", stderr="err\n"
            )
        )
        with patch(
            "ainews_cli.lifecycle.docker_compose._run_compose", run_compose
        ):
            driver = DockerComposeDriver(resolved_paths=docker_paths)
            raw_result = driver.logs(tail=10, raw=True)
            raw_cmd = run_compose.call_args.args[0]
            assert raw_cmd == [
                "logs",
                "--tail=10",
                "--no-color",
                "--no-log-prefix",
            ]
            assert raw_result.success is True
            assert "alpha" in raw_result.output

            default_result = driver.logs(tail=2, raw=False)
            default_cmd = run_compose.call_args.args[0]
            assert default_cmd == ["logs", "--tail=2"]
            assert default_result.truncated is True

        state_dir = tmp_path / "state"
        state_dir.mkdir()
        log_file = state_dir / "ainews.log"
        log_file.write_bytes(b"first\r\nsecond\r\nthird\r\n")
        bare_paths = SimpleNamespace(
            state_dir=SimpleNamespace(path=state_dir),
            app_dir=SimpleNamespace(path=tmp_path / "app"),
        )
        bare = BareMetalDriver(bare_paths)

        raw_all = bare.logs(tail=0, raw=True)
        assert raw_all.success is True
        assert raw_all.output == "first\r\nsecond\r\nthird\r\n"
        assert raw_all.truncated is False

        raw_tail = bare.logs(tail=2, raw=True)
        assert raw_tail.output == "second\r\nthird\r\n"
        assert raw_tail.truncated is True

        formatted = bare.logs(tail=2, raw=False)
        assert formatted.output == "second\nthird\n"
        assert formatted.truncated is True


class TestConfigCheckBackupMigrations:
    def test_config_check_json_includes_cross_file_diagnostics(self, tmp_path) -> None:
        _write_base_files(tmp_path)
        (tmp_path / "pipeline.yaml").write_text(
            yaml.safe_dump(
                {
                    "pipeline": {
                        "selector": {
                            "provider": "ghost-provider",
                            "model": "m",
                        }
                    }
                }
            )
        )

        result = runner.invoke(app, ["config", "check", "--json"])
        assert result.exit_code == exit_codes.VALIDATION_ERROR
        data = parse_cli_json(result)
        assert data["valid"] is False
        assert data["errors"] >= 1
        assert data["diagnostics"]
        assert any(
            "ghost-provider" in str(diag.get("message", ""))
            for diag in data["diagnostics"]
        )

    def test_backup_verify_failure_exit_codes(self, tmp_path) -> None:
        from ainews_config.backup import VerifyResult

        _write_base_files(tmp_path)
        invalid = VerifyResult(
            valid=False,
            reason_code="checksum_mismatch",
            message="checksum does not match",
        )
        with patch("ainews_config.backup.verify_backup", return_value=invalid):
            json_result = runner.invoke(
                app, ["backup", "verify", "backup-1", "--json"]
            )
            assert json_result.exit_code == exit_codes.GENERAL_ERROR
            data = parse_cli_json(json_result)
            assert data["backup_id"] == "backup-1"
            assert data["valid"] is False
            assert data["reason"] == "checksum_mismatch"
            assert data["message"] == "checksum does not match"

            text_result = runner.invoke(app, ["backup", "verify", "backup-1"])
            assert text_result.exit_code == exit_codes.GENERAL_ERROR
            combined = _combined_output(text_result)
            assert "checksum_mismatch" in combined
            assert "invalid" in combined

        valid = VerifyResult(valid=True, reason_code=None, message="Backup is valid")
        with patch("ainews_config.backup.verify_backup", return_value=valid):
            ok_result = runner.invoke(
                app, ["backup", "verify", "backup-1", "--json"]
            )
            assert ok_result.exit_code == 0
            assert parse_cli_json(ok_result)["valid"] is True

    def test_migrations_apply_failure_exit_codes(self, tmp_path) -> None:
        from ainews_config.backup import (
            MigrationApplyResult,
            MigrationPlanDetail,
            MigrationStep,
        )

        _write_base_files(tmp_path)
        plan = MigrationPlanDetail(
            from_revision="036",
            to_revision="037",
            steps=[MigrationStep("036", "037", "add table")],
        )
        failed = MigrationApplyResult(
            applied_count=0,
            from_revision="036",
            to_revision="037",
            success=False,
            error="migration boom",
        )
        with (
            patch("ainews_config.backup.plan_migrations_cli", return_value=plan),
            patch(
                "ainews_config.backup.apply_migrations_cli", return_value=failed
            ),
        ):
            json_result = runner.invoke(
                app, ["--json", "migrations", "apply", "--yes"]
            )
            assert json_result.exit_code == exit_codes.GENERAL_ERROR
            data = parse_cli_json(json_result)
            assert data["status"] == "failed"
            assert data["applied_count"] == 0
            assert data["error"] == "migration boom"

            text_result = runner.invoke(
                app, ["migrations", "apply", "--yes"]
            )
            assert text_result.exit_code == exit_codes.GENERAL_ERROR
            combined = _combined_output(text_result)
            assert "Migration failed" in combined
            assert "migration boom" in combined

        succeeded = MigrationApplyResult(
            applied_count=1,
            from_revision="036",
            to_revision="037",
            success=True,
            error=None,
        )
        with (
            patch("ainews_config.backup.plan_migrations_cli", return_value=plan),
            patch(
                "ainews_config.backup.apply_migrations_cli",
                return_value=succeeded,
            ),
        ):
            ok_result = runner.invoke(
                app, ["--json", "migrations", "apply", "--yes"]
            )
            assert ok_result.exit_code == 0
            assert parse_cli_json(ok_result)["status"] == "applied"


class TestBytecodeCssAndTransactions:
    def test_critical_css_token_extraction_and_palette_guard(
        self, tmp_path, monkeypatch
    ) -> None:
        from scripts.build_critical_css import (
            CRITICAL_SRC,
            VARIABLES_SRC,
            check_token_match,
            extract_tokens,
        )

        tokens = extract_tokens(VARIABLES_SRC.read_text())
        assert "--accent" in tokens
        assert all(
            key.startswith("--") or key.startswith("light:--")
            for key in tokens
        )

        sample = extract_tokens(
            ':root {\n'
            '  /* --not-a-token: red */\n'
            '  --accent: #123456;\n'
            '}\n'
            '[data-theme="light"] {\n'
            '  --accent: #abcdef;\n'
            '}\n'
        )
        assert "--not-a-token" not in sample
        assert sample["--accent"] == "#123456"
        assert sample["light:--accent"] == "#abcdef"
        assert check_token_match() is True

        bad = tmp_path / "critical.css"
        bad.write_text(":root { --accent: #ff0000; }")
        monkeypatch.setattr(
            "scripts.build_critical_css.CRITICAL_SRC", bad
        )
        assert check_token_match() is False
        assert CRITICAL_SRC.exists()

    def test_transaction_manifest_redacts_all_changed_files(self, tmp_path) -> None:
        from ainews_config.transaction import list_rollbacks, transaction

        _write_base_files(tmp_path)
        paths = _make_resolved_paths(tmp_path)
        env_file = tmp_path / ".env"
        providers_file = tmp_path / "providers.yaml"
        env_file.write_text("SECRET_KEY=old_secret_value\n")
        providers_file.write_text("default_provider: old\n")

        with transaction(paths) as txn:
            txn.modify_file(env_file, b"SECRET_KEY=new_secret_value\n")
            txn.modify_file(providers_file, b"default_provider: new\n")

        diffs = txn.redacted_diff
        diff_json = json.dumps(diffs)
        assert str(env_file) in diff_json
        assert str(providers_file) in diff_json
        assert "old_secret_value" not in diff_json
        assert "new_secret_value" not in diff_json
        env_entries = [item for item in diffs if item["file"] == str(env_file)]
        assert env_entries == [
            {
                "file": str(env_file),
                "change": "modified",
                "key": "secret_key",
                "old": "***REDACTED***",
                "new": "***REDACTED***",
            }
        ]
        provider_entries = [
            item for item in diffs if item["file"] == str(providers_file)
        ]
        assert provider_entries == [
            {"file": str(providers_file), "change": "modified"}
        ]

        manifests = list_rollbacks(paths.backup_dir.path)
        assert len(manifests) == 1
        manifest_path = Path(manifests[0].rollback_path) / "manifest.json"
        manifest_data = json.loads(manifest_path.read_text())
        manifest_json = json.dumps(manifest_data)
        assert str(env_file) in manifest_json
        assert str(providers_file) in manifest_json
        assert "old_secret_value" not in manifest_json
        assert "new_secret_value" not in manifest_json


class TestCliJsonMode:
    def test_local_json_flags_emit_pure_json(self, tmp_path) -> None:
        from ainews_cli.lifecycle.driver import LifecycleResult
        from ainews_config.backup import (
            MigrationPlanDetail,
            MigrationStatusDetail,
            MigrationStep,
            VerifyResult,
        )

        _write_base_files(tmp_path)

        version_result = runner.invoke(app, ["version", "--json"])
        assert version_result.exit_code == 0, version_result.output
        version_data = parse_cli_json(version_result)
        for key in ("version", "python", "config_schema", "install_channel"):
            assert key in version_data

        check_result = runner.invoke(app, ["config", "check", "--json"])
        assert check_result.exit_code == 0, check_result.output
        assert parse_cli_json(check_result)["valid"] is True

        fake_report = MagicMock()
        fake_report.all_passed = True
        fake_report.to_dict.return_value = {
            "schema_version": 1,
            "command": "doctor",
            "outcome": "passed",
            "checks": [],
        }
        with patch("ainews_cli.doctor.run_doctor", return_value=fake_report):
            doctor_result = runner.invoke(app, ["doctor", "--json"])
        assert doctor_result.exit_code == 0, doctor_result.output
        assert parse_cli_json(doctor_result)["outcome"] == "passed"

        driver = MagicMock()
        driver.stop.return_value = LifecycleResult(
            success=True, message="stopped"
        )
        with patch(
            "ainews_cli.lifecycle.commands._get_driver", return_value=driver
        ):
            stop_result = runner.invoke(app, ["stop", "--json"])
        assert stop_result.exit_code == 0, stop_result.output
        stop_data = parse_cli_json(stop_result)
        assert stop_data == {"success": True, "message": "stopped"}

        list_result = runner.invoke(app, ["backup", "list", "--json"])
        assert list_result.exit_code == 0, list_result.output
        assert parse_cli_json(list_result) == {
            "schema_version": 1,
            "backups": [],
        }

        valid = VerifyResult(valid=True, reason_code=None, message="Backup is valid")
        with patch("ainews_config.backup.verify_backup", return_value=valid):
            verify_result = runner.invoke(
                app, ["backup", "verify", "id-1", "--json"]
            )
        assert verify_result.exit_code == 0, verify_result.output
        assert parse_cli_json(verify_result)["valid"] is True

        status_detail = MigrationStatusDetail(
            current_revision="036",
            head_revisions=["037"],
            pending_count=1,
            needs_migration=True,
            error=None,
        )
        with patch(
            "ainews_config.backup.get_migration_status_detail",
            return_value=status_detail,
        ):
            status_result = runner.invoke(
                app, ["migrations", "status", "--json"]
            )
        assert status_result.exit_code == 0, status_result.output
        status_data = parse_cli_json(status_result)
        assert status_data["current_revision"] == "036"
        assert status_data["pending_count"] == 1
        assert status_data["needs_migration"] is True

        plan_detail = MigrationPlanDetail(
            from_revision="036",
            to_revision="037",
            steps=[MigrationStep("036", "037", "add table")],
        )
        with patch(
            "ainews_config.backup.plan_migrations_cli",
            return_value=plan_detail,
        ):
            plan_result = runner.invoke(app, ["migrations", "plan", "--json"])
        assert plan_result.exit_code == 0, plan_result.output
        plan_data = parse_cli_json(plan_result)
        assert plan_data["from_revision"] == "036"
        assert plan_data["to_revision"] == "037"
        assert plan_data["steps"] == [
            {"from": "036", "to": "037", "description": "add table"}
        ]


class TestExplicitJsonOutputs:
    def test_output_formatter_finalize_emits_pending_once(self, capsys) -> None:
        from ainews_cli.output import OutputFormatter, set_active_formatter

        formatter = OutputFormatter(json_mode=True)
        set_active_formatter(formatter)
        formatter.success("done")
        assert capsys.readouterr().out == ""

        formatter.finalize()
        assert json.loads(capsys.readouterr().out) == {
            "status": "success",
            "message": "done",
        }
        formatter.finalize()
        assert capsys.readouterr().out == ""

        formatter.configure(json_mode=True)
        formatter.finalize()
        assert json.loads(capsys.readouterr().out) == {"status": "success"}

    def test_config_set_secret_json(self, tmp_path) -> None:
        _write_base_files(tmp_path)
        result = runner.invoke(
            app,
            ["--json", "config", "set-secret", "smtp_password", "--stdin"],
            input="secret-value\n",
        )
        assert result.exit_code == 0, result.output
        data = parse_cli_json(result)
        assert data["status"] == "success"
        assert data["key"] == "smtp_password"
        assert "SMTP_PASSWORD=secret-value" in (tmp_path / ".env").read_text()

    def test_config_rollback_list_and_restore_json(self, tmp_path) -> None:
        _write_base_files(tmp_path)
        first = runner.invoke(
            app, ["--json", "config", "set", "newsletter.max_articles", "25"]
        )
        assert first.exit_code == 0, first.output
        second = runner.invoke(
            app, ["--json", "config", "set", "newsletter.max_articles", "30"]
        )
        assert second.exit_code == 0, second.output

        listed = runner.invoke(app, ["--json", "config", "rollback", "--list"])
        assert listed.exit_code == 0, listed.output
        list_data = parse_cli_json(listed)
        snapshots = list_data["snapshots"]
        assert len(snapshots) >= 2
        for snapshot in snapshots:
            assert {"id", "files", "created_at"} <= set(snapshot)

        target_id = snapshots[-1]["id"]
        restored = runner.invoke(
            app, ["--json", "config", "rollback", "--restore", target_id]
        )
        assert restored.exit_code == 0, restored.output
        restore_data = parse_cli_json(restored)
        assert restore_data["status"] == "success"
        assert restore_data["restored"] == target_id
        pipeline = yaml.safe_load((tmp_path / "pipeline.yaml").read_text())
        assert pipeline["newsletter"]["max_articles"] == 25

    def test_onboard_reset_and_rotation_json(self, tmp_path) -> None:
        _write_base_files(tmp_path)
        with patch("ainews_cli.onboard.OnboardingService") as service_cls:
            reset_result = runner.invoke(
                app, ["onboard", "--reset", "--json"]
            )
        assert reset_result.exit_code == 0, reset_result.output
        assert parse_cli_json(reset_result) == {
            "status": "success",
            "reset": True,
        }
        service_cls.return_value.reset.assert_called_once_with(force=False)

        with (
            patch("ainews_cli.onboard.OnboardingService"),
            patch(
                "ainews_cli.secrets.rotate_application_secrets",
                return_value={
                    "SECRET_KEY": "new-secret",
                    "CELERY_TASK_SECRET": "new-celery",
                },
            ),
            patch("ainews_cli.main._write_rotation_to_env") as write_env,
        ):
            rotation_result = runner.invoke(
                app,
                ["--json", "onboard", "--rotate-application-secrets"],
            )
        assert rotation_result.exit_code == 0, rotation_result.output
        rotation_data = parse_cli_json(rotation_result)
        assert rotation_data["status"] == "success"
        assert rotation_data["rotated"] == [
            "CELERY_TASK_SECRET",
            "SECRET_KEY",
        ]
        assert rotation_data["message"] == "Secrets rotated."
        assert "restarted" in rotation_data["warning"]
        write_env.assert_called_once()

    def test_provider_and_source_and_topic_noop_json(self, tmp_path) -> None:
        providers = {
            "default_provider": "ollama-local",
            "providers": {
                "ollama-local": {
                    "type": "ollama",
                    "enabled": True,
                    "config": {"base_url": "http://localhost:11434/v1"},
                },
                "backup": {
                    "type": "ollama",
                    "enabled": True,
                    "config": {
                        "base_url": "http://localhost:11434/v1",
                        "model": "backup-model",
                    },
                },
                "extra": {
                    "type": "ollama",
                    "enabled": True,
                    "config": {"base_url": "http://localhost:11434/v1"},
                },
            },
        }
        _write_base_files(tmp_path, providers=providers)

        default_result = runner.invoke(
            app, ["--json", "providers-set-default", "backup"]
        )
        assert default_result.exit_code == 0, default_result.output
        default_data = parse_cli_json(default_result)
        assert default_data["success"] is True
        assert default_data["provider_id"] == "backup"
        assert default_data["previous_default"] == "ollama-local"
        assert set(default_data["updated_roles"]) == {
            "selector",
            "researcher",
            "writer",
            "editor",
        }
        provider_file = yaml.safe_load((tmp_path / "providers.yaml").read_text())
        assert provider_file["default_provider"] == "backup"
        pipeline = yaml.safe_load((tmp_path / "pipeline.yaml").read_text())
        assert pipeline["pipeline"]["selector"]["provider"] == "backup"

        assign_result = runner.invoke(
            app,
            [
                "--json",
                "providers-assign",
                "backup",
                "backup-model",
                "--roles",
                "selector",
            ],
        )
        assert assign_result.exit_code == 0, assign_result.output
        assign_data = parse_cli_json(assign_result)
        assert assign_data["success"] is True
        assert assign_data["provider_id"] == "backup"
        assert assign_data["model"] == "backup-model"
        assert assign_data["roles"] == ["selector"]
        assert assign_data["changed_roles"] == []
        pipeline = yaml.safe_load((tmp_path / "pipeline.yaml").read_text())
        assert pipeline["pipeline"]["selector"]["model"] == "backup-model"

        remove_result = runner.invoke(
            app, ["--json", "providers-remove", "extra"]
        )
        assert remove_result.exit_code == 0, remove_result.output
        remove_data = parse_cli_json(remove_result)
        assert remove_data["success"] is True
        assert remove_data["provider_id"] == "extra"
        assert remove_data["reassigned_to"] is None

        sources = [
            {
                "id": "feed",
                "name": "Feed",
                "type": "rss",
                "enabled": True,
                "config": {"feed_url": "https://example.com/feed.xml"},
            },
            {
                "id": "disabled",
                "name": "Disabled Feed",
                "type": "rss",
                "enabled": False,
                "config": {"feed_url": "https://example.com/disabled.xml"},
            },
        ]
        _write_base_files(tmp_path, sources=sources)

        update_result = runner.invoke(
            app, ["--json", "sources-update", "feed"]
        )
        assert update_result.exit_code == 0, update_result.output
        assert parse_cli_json(update_result) == {
            "success": True,
            "source_id": "feed",
            "changed": False,
        }

        enable_result = runner.invoke(
            app, ["--json", "sources-enable", "feed"]
        )
        assert enable_result.exit_code == 0, enable_result.output
        assert parse_cli_json(enable_result) == {
            "success": True,
            "source_id": "feed",
            "enabled": True,
            "changed": False,
        }

        disable_result = runner.invoke(
            app, ["--json", "sources-disable", "disabled"]
        )
        assert disable_result.exit_code == 0, disable_result.output
        assert parse_cli_json(disable_result) == {
            "success": True,
            "source_id": "disabled",
            "enabled": False,
            "changed": False,
        }

        _write_base_files(tmp_path)
        test_result = runner.invoke(app, ["sources-test", "--json"])
        assert test_result.exit_code == 0, test_result.output
        assert parse_cli_json(test_result) == {"results": []}

        (tmp_path / "topics.yaml").write_text(
            yaml.safe_dump(
                {
                    "topics": {
                        "ai": {
                            "display_name": "AI",
                            "description": "AI news",
                            "color": "blue",
                            "query": "ai",
                        }
                    }
                }
            )
        )
        topic_result = runner.invoke(
            app, ["--json", "topics-update", "ai"]
        )
        assert topic_result.exit_code == 0, topic_result.output
        assert parse_cli_json(topic_result) == {
            "success": True,
            "topic_id": "ai",
            "changed": False,
        }

    def test_providers_assign_reports_changed_role(self, tmp_path) -> None:
        providers = {
            "default_provider": "backup",
            "providers": {
                "olt": {
                    "type": "ollama",
                    "enabled": True,
                    "config": {"base_url": "http://localhost:11434/v1"},
                },
                "backup": {
                    "type": "ollama",
                    "enabled": True,
                    "config": {
                        "base_url": "http://localhost:11434/v1",
                        "model": "backup-model",
                    },
                },
            },
        }
        _write_base_files(tmp_path, providers=providers)
        result = runner.invoke(
            app,
            [
                "--json",
                "providers-assign",
                "backup",
                "backup-model",
                "--roles",
                "selector",
            ],
        )
        assert result.exit_code == 0, result.output
        data = parse_cli_json(result)
        assert data["changed_roles"] == ["selector"]


class TestProvidersProbe:
    def _fake_adapters(self):
        class FakeAdapter:
            def __init__(self, success: bool, error: str | None = None):
                self.success = success
                self.error = error

            def build_definition(self, values):
                return SimpleNamespace(id=values.get("id"))

            def probe(self, definition, config):
                return SimpleNamespace(
                    success=self.success,
                    latency_ms=12.0,
                    error=self.error,
                    remediation=["check endpoint"] if not self.success else [],
                    endpoint_resolved="http://localhost:11434/v1",
                    auth_success=self.success,
                )

            def discover_models(self, definition, config):
                models = [SimpleNamespace()] if self.success else []
                return SimpleNamespace(
                    success=self.success,
                    models=models,
                    provenance="catalog",
                    error=None if self.success else "no models",
                )

        return {
            "good": FakeAdapter(True),
            "bad": FakeAdapter(False, "connection refused"),
        }

    def test_providers_test_json_reports_all_and_exits_one_on_failure(
        self, tmp_path
    ) -> None:
        providers = {
            "default_provider": "good",
            "providers": {
                "good": {
                    "type": "good",
                    "enabled": True,
                    "config": {"base_url": "http://good"},
                },
                "bad": {
                    "type": "bad",
                    "enabled": True,
                    "config": {"base_url": "http://bad"},
                },
            },
        }
        _write_base_files(tmp_path, providers=providers)
        adapters = self._fake_adapters()
        with patch(
            "ainews_cli.providers.commands.get_adapter",
            side_effect=lambda ptype: adapters[ptype],
        ):
            result = runner.invoke(app, ["providers-test", "--json"])

        assert result.exit_code == exit_codes.GENERAL_ERROR
        data = parse_cli_json(result)
        results = {item["id"]: item for item in data["results"]}
        assert set(results) == {"good", "bad"}
        assert results["good"]["success"] is True
        assert results["bad"]["success"] is False
        assert results["bad"]["error"] == "connection refused"
        assert results["good"]["model_discovery"]["success"] is True
        assert results["bad"]["model_discovery"]["success"] is False

    def test_providers_test_text_prints_every_result_before_exit(
        self, tmp_path
    ) -> None:
        providers = {
            "default_provider": "good",
            "providers": {
                "good": {
                    "type": "good",
                    "enabled": True,
                    "config": {"base_url": "http://good"},
                },
                "bad": {
                    "type": "bad",
                    "enabled": True,
                    "config": {"base_url": "http://bad"},
                },
            },
        }
        _write_base_files(tmp_path, providers=providers)
        adapters = self._fake_adapters()
        with patch(
            "ainews_cli.providers.commands.get_adapter",
            side_effect=lambda ptype: adapters[ptype],
        ):
            result = runner.invoke(app, ["providers-test"])

        assert result.exit_code == exit_codes.GENERAL_ERROR
        output = _combined_output(result)
        assert "good" in output
        assert "bad" in output
        assert "connection refused" in output
        assert "fail" in output

    def test_providers_test_all_pass_and_empty_exit_zero(self, tmp_path) -> None:
        good_only = {
            "default_provider": "good",
            "providers": {
                "good": {
                    "type": "good",
                    "enabled": True,
                    "config": {"base_url": "http://good"},
                }
            },
        }
        _write_base_files(tmp_path, providers=good_only)
        adapters = self._fake_adapters()
        with patch(
            "ainews_cli.providers.commands.get_adapter",
            side_effect=lambda ptype: adapters[ptype],
        ):
            passed = runner.invoke(app, ["providers-test", "--json"])
        assert passed.exit_code == 0, passed.output
        assert parse_cli_json(passed)["results"][0]["success"] is True

        _write_base_files(
            tmp_path,
            providers={"default_provider": "", "providers": {}},
        )
        empty = runner.invoke(app, ["providers-test", "--json"])
        assert empty.exit_code == 0, empty.output
        assert parse_cli_json(empty) == {"results": []}


class TestChannelSet:
    def _write_metadata(self, tmp_path: Path, install_type: str = "stable") -> Path:
        meta_path = tmp_path / "install-metadata.json"
        meta_path.write_text(
            json.dumps(
                {
                    "version": "1.0.0",
                    "installed_at": "2026-01-01T00:00:00Z",
                    "install_type": install_type,
                }
            )
        )
        return meta_path

    def test_same_channel_json_noop(self, tmp_path) -> None:
        _write_base_files(tmp_path)
        meta_path = self._write_metadata(tmp_path)
        result = runner.invoke(app, ["channel", "set", "stable", "--json"])
        assert result.exit_code == 0, result.output
        assert parse_cli_json(result) == {
            "success": True,
            "channel": "stable",
            "current_channel": "stable",
            "changed": False,
        }
        assert json.loads(meta_path.read_text())["install_type"] == "stable"

    def test_risky_channel_json_without_yes_reads_confirmation(self, tmp_path) -> None:
        _write_base_files(tmp_path)
        meta_path = self._write_metadata(tmp_path)
        result = runner.invoke(
            app,
            ["channel", "set", "main", "--json"],
            input="n\n",
        )
        assert result.exit_code == 0, result.output
        assert parse_cli_json(result) == {
            "success": False,
            "cancelled": True,
            "current_channel": "stable",
            "proposed_channel": "main",
        }
        assert json.loads(meta_path.read_text())["install_type"] == "stable"
        assert "Switch to 'main'" in _combined_output(result)

    def test_channel_set_apply_json_includes_outcome(self, tmp_path) -> None:
        from ainews_cli.update.models import UpdateOperation, UpdatePhase

        _write_base_files(tmp_path)
        meta_path = self._write_metadata(tmp_path)
        check = _make_check()
        plan = _make_plan(check)
        complete = UpdateOperation(
            phase=UpdatePhase.COMPLETE,
            source_version="1.0.0",
            target_version="1.1.0",
        )
        with (
            patch(
                "ainews_cli.update.engine.check_for_update",
                return_value=check,
            ),
            patch(
                "ainews_cli.update.engine.plan_update", return_value=plan
            ),
            patch(
                "ainews_cli.update.engine.apply_update", return_value=complete
            ),
        ):
            result = runner.invoke(
                app,
                ["channel", "set", "prerelease", "--apply", "--yes", "--json"],
            )
        assert result.exit_code == 0, result.output
        data = parse_cli_json(result)
        assert data["success"] is True
        assert data["previous_channel"] == "stable"
        assert data["channel"] == "prerelease"
        assert data["apply"]["status"] == "complete"
        assert data["apply"]["phase"] == "complete"
        assert data["apply"]["source_version"] == "1.0.0"
        assert data["apply"]["target_version"] == "1.1.0"
        assert json.loads(meta_path.read_text())["install_type"] == "prerelease"

        failed = UpdateOperation(
            phase=UpdatePhase.FAILED,
            source_version="1.0.0",
            target_version="1.1.0",
            error_message="activation failed",
        )
        with (
            patch(
                "ainews_cli.update.engine.check_for_update",
                return_value=check,
            ),
            patch(
                "ainews_cli.update.engine.plan_update", return_value=plan
            ),
            patch(
                "ainews_cli.update.engine.apply_update", return_value=failed
            ),
        ):
            failed_result = runner.invoke(
                app,
                ["channel", "set", "main", "--apply", "--yes", "--json"],
            )
        assert failed_result.exit_code == exit_codes.GENERAL_ERROR
        failed_data = parse_cli_json(failed_result)
        assert failed_data["apply"]["status"] == "failed"
        assert failed_data["apply"]["error"] == "activation failed"


class TestUninstall:
    def test_purge_creates_final_backup_outside_removed_paths(
        self, tmp_path, monkeypatch
    ) -> None:
        from ainews_cli.main import _ctx

        _clean_home_env(monkeypatch, tmp_path)
        _ctx._explicit_paths = {}

        app_dir = tmp_path / ".ainews"
        config_dir = tmp_path / ".config" / "ainews"
        data_dir = tmp_path / ".local" / "share" / "ainews"
        state_dir = tmp_path / ".local" / "state" / "ainews"
        app_dir.mkdir(parents=True)
        (app_dir / "app.py").write_text("# app")
        _write_minimal_config_dir(config_dir)
        (config_dir / "install-metadata.json").write_text(
            json.dumps(
                {
                    "version": "1.0.0",
                    "installed_at": "2026-01-01T00:00:00Z",
                    "install_type": "user",
                }
            )
        )
        data_dir.mkdir(parents=True)
        (data_dir / "ainews.db").write_text("")
        state_dir.mkdir(parents=True)

        with patch(
            "ainews_cli.uninstall.commands._stop_services",
            return_value=None,
        ):
            result = runner.invoke(
                app, ["uninstall", "--purge", "--yes", "--json"]
            )

        assert result.exit_code == 0, result.output
        data = parse_cli_json(result)
        assert data["failed_count"] == 0
        assert data["removed_count"] > 0
        backup = data["final_backup"]
        backup_path = Path(backup["path"])
        assert backup_path.exists()
        assert (backup_path / "manifest.json").exists()
        assert backup_path.parent == tmp_path / ".local" / "share" / "ainews-pre-purge-backups"
        assert not app_dir.exists()
        assert not config_dir.exists()
        assert not data_dir.exists()
        assert not state_dir.exists()
        assert backup_path.exists()

    def test_failed_removal_exit_code_json_and_text(
        self, tmp_path
    ) -> None:
        _write_base_files(tmp_path)
        (tmp_path / "install-metadata.json").write_text(
            json.dumps(
                {
                    "version": "1.0.0",
                    "installed_at": "2026-01-01T00:00:00Z",
                    "install_type": "user",
                }
            )
        )
        (tmp_path / "app").mkdir(exist_ok=True)
        results = {
            "removed": [],
            "failed": ["/some/path"],
            "skipped": [],
            "dry_run": False,
        }
        with (
            patch(
                "ainews_cli.uninstall.commands._create_final_backup",
                return_value=None,
            ),
            patch(
                "ainews_cli.uninstall.commands._stop_services",
                return_value=None,
            ),
            patch(
                "ainews_cli.uninstall.commands._execute_removal",
                return_value=results,
            ),
        ):
            json_result = runner.invoke(
                app, ["uninstall", "--purge", "--yes", "--json"]
            )
            assert json_result.exit_code == exit_codes.GENERAL_ERROR
            data = parse_cli_json(json_result)
            assert data["failed_count"] == 1
            assert data["results"]["failed"] == ["/some/path"]

            text_result = runner.invoke(
                app, ["uninstall", "--purge", "--yes"]
            )
            assert text_result.exit_code == exit_codes.IO_ERROR
            assert "Failed to remove" in _combined_output(text_result)
        assert (tmp_path / "install-metadata.json").exists()


class TestSourceAdapterRegistration:
    def test_fresh_process_registers_builtin_source_adapters(self) -> None:
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "ainews_cli.main",
                "--json",
                "sources-add",
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert completed.returncode == 0, completed.stderr
        payload = json.loads(completed.stdout)
        type_ids = {item["type_id"] for item in payload["available_types"]}
        assert {"rss", "api", "web"} <= type_ids
