"""Regression tests for cycle 9 CLI, configuration, doctor, and update fixes."""

from __future__ import annotations

import importlib
import io
import json
import subprocess
import tarfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import yaml
from typer.testing import CliRunner

from ainews_cli import exit_codes
from ainews_cli.main import app
from ainews_config.loader import load_all_configs
from ainews_config.paths import PathProvenance, ResolvedPath, ResolvedPaths
from ainews_config.transaction import TransactionError
from tests.cli_json import parse_cli_json

runner = CliRunner()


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
    (base / "sources.yaml").write_text(
        yaml.safe_dump({"sources": sources or []})
    )
    (base / "topics.yaml").write_text(yaml.safe_dump({"topics": {}}))


@pytest.fixture(autouse=True)
def _fresh_ctx(tmp_path: Path) -> None:
    from ainews_cli.main import _ctx as global_ctx

    global_ctx.config = None
    global_ctx.paths = None
    global_ctx._explicit_paths = {
        "env_file": tmp_path / ".env",
        "providers_file": tmp_path / "providers.yaml",
        "pipeline_file": tmp_path / "pipeline.yaml",
        "sources_file": tmp_path / "sources.yaml",
        "topics_file": tmp_path / "topics.yaml",
        "config_dir": tmp_path,
        "data_dir": tmp_path,
        "state_dir": tmp_path / "state",
        "backup_dir": tmp_path / "backups",
    }
    yield
    global_ctx.config = None
    global_ctx.paths = None
    global_ctx._explicit_paths = {}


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


class TestOnboardingPersistence:
    def _service(self, tmp_path: Path):
        from ainews_cli.onboard import OnboardingService

        service = OnboardingService(
            config_dir=tmp_path / "config",
            install_dir=tmp_path / "install",
        )
        service._staged_env = {
            "SECRET_KEY": "s3cr3t",
            "ADMIN_PASSWORD": "hashed-password",
            "PORT": " 5000 ",
        }
        service._staged_providers = {
            "default_provider": "ollama-local",
            "providers": {
                "ollama-local": {
                    "type": "ollama",
                    "enabled": True,
                    "config": {
                        "base_url": "http://localhost:11434/v1",
                        "default_model": "auto",
                    },
                }
            },
        }
        service._staged_pipeline = {
            "pipeline": {
                "selector": {"provider": "ollama-local", "model": "auto"}
            }
        }
        service._staged_sources = [
            {
                "id": "feed",
                "name": "Feed",
                "type": "rss",
                "url": "https://example.com/feed.xml",
            }
        ]
        service._staged_topics = {
            "ai": {
                "display_name": "AI",
                "description": "AI news",
                "color": "blue",
                "query": "ai",
            }
        }
        return service

    def test_write_record_persists_and_verifies_config(self, tmp_path: Path) -> None:
        service = self._service(tmp_path)
        result = service._stage_write_record({}, dry_run=False, non_interactive=True)
        assert result.success, result.message
        config_dir = tmp_path / "config"
        env_path = config_dir / ".env"
        assert env_path.exists()
        assert env_path.stat().st_mode & 0o777 == 0o600
        providers = yaml.safe_load((config_dir / "providers.yaml").read_text())
        assert isinstance(providers["providers"], list)
        assert providers["providers"][0]["id"] == "ollama-local"
        assert (config_dir / "install-metadata.json").exists()

        loaded = load_all_configs(_make_resolved_paths(config_dir))
        errors = [d for d in loaded.diagnostics if d.severity == "error"]
        assert errors == []
        assert loaded.sources[0]["id"] == "feed"
        assert loaded.dotenv["PORT"] == " 5000 "

    def test_write_record_reports_verification_failure(self, tmp_path: Path) -> None:
        service = self._service(tmp_path)
        with patch.object(
            service, "_verify_persisted_config", side_effect=ValueError("invalid")
        ):
            result = service._stage_write_record({}, dry_run=False, non_interactive=True)
        assert not result.success
        assert result.error_code == "IO_ERROR"

    def test_write_record_dry_run_writes_nothing(self, tmp_path: Path) -> None:
        service = self._service(tmp_path)
        result = service._stage_write_record({}, dry_run=True, non_interactive=True)
        assert result.success
        assert not (tmp_path / "config" / ".env").exists()


class TestSourcesLoaderShapes:
    def test_wrapped_sources_are_loaded(self, tmp_path: Path) -> None:
        paths = _make_resolved_paths(tmp_path)
        paths.sources_file.path.write_text(
            "sources:\n  - id: wrapped\n    type: rss\n    url: https://example.com/a.xml\n"
        )
        loaded = load_all_configs(paths)
        assert [s["id"] for s in loaded.sources] == ["wrapped"]
        assert not [d for d in loaded.diagnostics if d.severity == "error"]

    def test_list_sources_are_loaded(self, tmp_path: Path) -> None:
        paths = _make_resolved_paths(tmp_path)
        paths.sources_file.path.write_text(
            "- id: listed\n  type: rss\n  url: https://example.com/b.xml\n"
        )
        loaded = load_all_configs(paths)
        assert [s["id"] for s in loaded.sources] == ["listed"]

    def test_invalid_sources_wrapper_reports_schema_error(self, tmp_path: Path) -> None:
        paths = _make_resolved_paths(tmp_path)
        paths.sources_file.path.write_text("sources: not-a-list\n")
        loaded = load_all_configs(paths)
        assert loaded.sources == []
        assert any(
            d.code == "SCHEMA_VIOLATION" and d.key == "sources"
            for d in loaded.diagnostics
        )

    def test_source_entries_require_id_type_and_endpoint(self, tmp_path: Path) -> None:
        paths = _make_resolved_paths(tmp_path)
        paths.sources_file.path.write_text("- id: incomplete\n")
        loaded = load_all_configs(paths)
        keys = {
            d.key
            for d in loaded.diagnostics
            if d.code == "SCHEMA_VIOLATION"
        }
        assert "sources[0].type" in keys
        assert "sources[0].url" in keys


class TestProviderSerialization:
    def test_providers_file_data_returns_list_shape(self) -> None:
        from ainews_cli.providers.serialization import providers_file_data

        data = providers_file_data(
            {
                "default_provider": "ollama-local",
                "providers": {
                    "ollama-local": {"type": "ollama", "enabled": True}
                },
            }
        )
        assert data["providers"] == [
            {"id": "ollama-local", "type": "ollama", "enabled": True}
        ]
        assert data["default_provider"] == "ollama-local"

    def test_providers_file_data_rejects_invalid_definition(self) -> None:
        from ainews_cli.providers.serialization import providers_file_data

        with pytest.raises(ValueError):
            providers_file_data(
                {
                    "default_provider": "bad",
                    "providers": {"Bad Id": {"type": "ollama"}},
                }
            )

    def test_config_set_writes_list_shaped_providers(self, tmp_path: Path) -> None:
        _write_base_files(tmp_path)
        result = runner.invoke(
            app, ["config", "set", "default_provider", "other-provider"]
        )
        assert result.exit_code == exit_codes.SUCCESS, result.output
        data = yaml.safe_load((tmp_path / "providers.yaml").read_text())
        assert isinstance(data["providers"], list)
        assert data["default_provider"] == "other-provider"

    def test_providers_remove_writes_list_shape(self, tmp_path: Path) -> None:
        providers = {
            "default_provider": "alpha",
            "providers": {
                "alpha": {"type": "ollama", "enabled": True},
                "beta": {"type": "ollama", "enabled": True},
            },
        }
        _write_base_files(tmp_path, providers=providers)
        result = runner.invoke(app, ["providers-remove", "beta"])
        assert result.exit_code == exit_codes.SUCCESS, result.output
        data = yaml.safe_load((tmp_path / "providers.yaml").read_text())
        assert isinstance(data["providers"], list)
        assert [p["id"] for p in data["providers"]] == ["alpha"]


class TestUpdateCommitChannel:
    def test_compare_versions_handles_commit_sha(self) -> None:
        from ainews_cli.update.engine import _compare_versions

        assert _compare_versions("1.2.3", "abcdef1234567890") in (-1, 1)

    def test_check_for_update_handles_main_commit_release(
        self, tmp_path: Path
    ) -> None:
        from ainews_cli.update.engine import check_for_update

        paths = _make_resolved_paths(tmp_path)
        paths.install_metadata_file.path.write_text(
            json.dumps(
                {
                    "version": "1.2.3",
                    "installed_at": "2026-01-01T00:00:00Z",
                    "install_type": "main",
                    "commit": "oldcommit123456",
                }
            )
        )
        with (
            patch(
                "ainews_cli.update.engine.github.resolve_version",
                return_value="commit:abcdef1234567890",
            ),
            patch(
                "ainews_cli.update.engine.github.resolve_artifact_url",
                return_value=(
                    "https://example.com/a.tar.gz",
                    "a.tar.gz",
                    "abcdef1234567890",
                ),
            ),
            patch("ainews_cli.update.engine._fetch_artifact_size", return_value=None),
        ):
            result = check_for_update(paths, channel="main")

        assert result.latest_commit == "abcdef1234567890"
        assert result.latest_version == "1.2.3"
        assert result.update_available is True
        assert result.is_reinstall is True
        assert result.is_upgrade is False
        assert result.is_downgrade is False
        assert result.resolved == "commit:abcdef1234567890"

    def test_check_for_update_same_commit_is_not_reinstall(
        self, tmp_path: Path
    ) -> None:
        from ainews_cli.update.engine import check_for_update

        paths = _make_resolved_paths(tmp_path)
        paths.install_metadata_file.path.write_text(
            json.dumps(
                {
                    "version": "1.2.3",
                    "installed_at": "2026-01-01T00:00:00Z",
                    "install_type": "main",
                    "commit": "abcdef1234567890",
                }
            )
        )
        with (
            patch(
                "ainews_cli.update.engine.github.resolve_version",
                return_value="commit:abcdef1234",
            ),
            patch(
                "ainews_cli.update.engine.github.resolve_artifact_url",
                return_value=(
                    "https://example.com/a.tar.gz",
                    "a.tar.gz",
                    "abcdef1234",
                ),
            ),
            patch("ainews_cli.update.engine._fetch_artifact_size", return_value=None),
        ):
            result = check_for_update(paths, channel="main")

        assert result.update_available is False
        assert result.is_reinstall is False


class TestTarballSafety:
    @staticmethod
    def _write_tar(path: Path, members: list[tuple[str, bytes | None, str]]) -> None:
        with tarfile.open(path, "w:gz") as tar:
            for name, data, kind in members:
                info = tarfile.TarInfo(name)
                if kind == "symlink":
                    info.type = tarfile.SYMTYPE
                    info.linkname = "/etc/passwd"
                    tar.addfile(info)
                else:
                    payload = data or b""
                    info.size = len(payload)
                    tar.addfile(info, io.BytesIO(payload))

    def _stage(self, tmp_path: Path, members: list[tuple[str, bytes | None, str]]):
        from ainews_cli.update.engine import stage_artifact

        artifact = tmp_path / "update.tar.gz"
        self._write_tar(artifact, members)
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        return stage_artifact(artifact, app_dir)

    def test_valid_archive_is_staged(self, tmp_path: Path) -> None:
        staging = self._stage(
            tmp_path, [("pkg/good.txt", b"hello", "file")]
        )
        assert (staging / "good.txt").read_text() == "hello"

    def test_absolute_member_is_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(RuntimeError, match="Unsafe"):
            self._stage(tmp_path, [("/etc/passwd", b"x", "file")])

    def test_parent_traversal_member_is_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(RuntimeError, match="Unsafe"):
            self._stage(tmp_path, [("../escape.txt", b"x", "file")])

    def test_sibling_prefix_member_is_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(RuntimeError, match="Unsafe"):
            self._stage(
                tmp_path,
                [("../.staging-update.tar-evil/file.txt", b"x", "file")],
            )

    def test_symlink_member_is_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(RuntimeError, match="Unsafe entry"):
            self._stage(tmp_path, [("link", None, "symlink")])


class TestActivationRecovery:
    def test_activate_staged_restores_previous_on_failure(
        self, tmp_path: Path
    ) -> None:
        import shutil

        from ainews_cli.update.engine import activate_staged

        app_dir = tmp_path / "app"
        app_dir.mkdir()
        (app_dir / "old.txt").write_text("old")
        staging = tmp_path / "staging"
        staging.mkdir()
        (staging / "new.txt").write_text("new")
        previous = tmp_path / "previous"
        real_move = shutil.move

        def flaky_move(src, dst, *args, **kwargs):
            if Path(src) == staging:
                raise OSError("swap failed")
            return real_move(src, dst, *args, **kwargs)

        with patch("ainews_cli.update.engine.shutil.move", side_effect=flaky_move):
            with pytest.raises(OSError, match="swap failed"):
                activate_staged(staging, app_dir, previous)

        assert (app_dir / "old.txt").read_text() == "old"
        assert staging.exists()
        assert not previous.exists()

    def test_apply_update_records_previous_path_before_activation(
        self, tmp_path: Path
    ) -> None:
        from ainews_cli.update.engine import apply_update
        from ainews_cli.update.models import UpdatePhase, load_update_state

        paths = _make_resolved_paths(tmp_path)
        (tmp_path / "app").mkdir()
        paths.state_dir.path.mkdir(parents=True, exist_ok=True)
        check = _make_check()
        plan = _make_plan(check, backup_required=False, rollback_capable=False)
        download_dir = tmp_path / "download"
        download_dir.mkdir()
        artifact = download_dir / "ainews.tar.gz"
        artifact.write_bytes(b"artifact")
        staging = tmp_path / "staging"
        staging.mkdir()
        expected_previous = str(paths.app_dir.path.parent / "previous-1.0.0")
        observed: dict[str, str | None] = {}

        def fake_activate(staging_path, app_dir, previous_path):
            state = load_update_state(paths.state_dir.path)
            observed["previous_app_path"] = state.previous_app_path
            raise RuntimeError("activation failed")

        with (
            patch("ainews_cli.update.engine._check_disk_space", return_value=None),
            patch(
                "ainews_cli.update.engine._download_artifact",
                return_value=artifact,
            ),
            patch("ainews_cli.update.engine._create_pre_update_backup"),
            patch("ainews_cli.update.engine.stage_artifact", return_value=staging),
            patch("ainews_cli.update.engine._get_lifecycle_driver", return_value=None),
            patch("ainews_cli.update.engine._run_migrations"),
            patch(
                "ainews_cli.update.engine.activate_staged",
                side_effect=fake_activate,
            ),
            patch("ainews_cli.update.engine.rollback_update", return_value=False),
        ):
            operation = apply_update(paths, plan)

        assert operation.phase == UpdatePhase.FAILED
        assert observed["previous_app_path"] == expected_previous


class TestPinnedChecksumPlanning:
    def _plan(self, check, sha_value="a" * 64):
        from ainews_cli.update.engine import plan_update

        paths = _make_resolved_paths(Path("/tmp"))
        with (
            patch("ainews_cli.update.engine._check_disk_space", return_value=None),
            patch(
                "ainews_cli.update.engine._detect_config_migrations",
                return_value=[],
            ),
            patch("ainews_cli.update.engine._detect_db_migrations", return_value=[]),
            patch("ainews_cli.update.engine._migration_preflight", return_value=[]),
            patch(
                "ainews_cli.update.engine._fetch_sha256_from_release",
                return_value=sha_value,
            ) as fetch,
        ):
            plan = plan_update(check, paths)
        return plan, fetch

    def test_plan_uses_resolved_ref_for_checksum(self) -> None:
        check = _make_check(resolved="tag:v1.1.0")
        plan, fetch = self._plan(check)
        fetch.assert_called_once_with("tag:v1.1.0", "ainews.tar.gz")
        assert plan.artifact_sha256 == "a" * 64
        assert plan.blockers == []

    def test_plan_derives_commit_ref_when_resolved_missing(self) -> None:
        check = _make_check(
            resolved="",
            channel="main",
            latest_commit="abcdef1234567890",
        )
        _plan, fetch = self._plan(check)
        fetch.assert_called_once_with("commit:abcdef1234567890", "ainews.tar.gz")

    def test_missing_checksum_adds_blocker(self) -> None:
        check = _make_check(resolved="tag:v1.1.0")
        plan, _fetch = self._plan(check, sha_value=None)
        assert (
            "Could not verify SHA-256 checksum for ainews.tar.gz."
            in plan.blockers
        )


class TestCliJsonNormalization:
    def test_topics_add_json_emits_single_document(self, tmp_path: Path) -> None:
        _write_base_files(tmp_path)
        result = runner.invoke(
            app,
            [
                "--json",
                "topics-add",
                "--name",
                "AI Safety",
                "--description",
                "Safety news",
                "--query",
                "ai safety",
            ],
        )
        assert result.exit_code == exit_codes.SUCCESS, result.output
        data = parse_cli_json(result)
        assert data["success"] is True
        assert data["topic_id"] == "ai_safety"
        assert "Would create" not in result.output

    def test_pipeline_validate_local_json_invalid_exits_validation(
        self, tmp_path: Path
    ) -> None:
        _write_base_files(tmp_path)
        (tmp_path / "pipeline.yaml").write_text(
            "pipeline:\n  selector:\n    provider: missing\n    model: x\n"
        )
        result = runner.invoke(app, ["pipeline-validate", "--json"])
        assert result.exit_code == exit_codes.VALIDATION_ERROR
        data = parse_cli_json(result)
        assert data["valid"] is False
        assert data["errors"]

    def test_update_check_root_json_emits_document(self, tmp_path: Path) -> None:
        _write_base_files(tmp_path)
        check = _make_check(update_available=False, is_upgrade=False)
        with patch(
            "ainews_cli.update.engine.check_for_update", return_value=check
        ):
            result = runner.invoke(app, ["--json", "update", "check"])
        assert result.exit_code == exit_codes.SUCCESS, result.output
        data = parse_cli_json(result)
        assert data["current_version"] == "1.0.0"

    def test_update_check_local_json_emits_document(self, tmp_path: Path) -> None:
        _write_base_files(tmp_path)
        check = _make_check(update_available=False, is_upgrade=False)
        with patch(
            "ainews_cli.update.engine.check_for_update", return_value=check
        ):
            result = runner.invoke(app, ["update", "check", "--json"])
        assert result.exit_code == exit_codes.SUCCESS, result.output
        data = parse_cli_json(result)
        assert data["latest_version"] == "1.1.0"


class TestUpdateJsonExitCodes:
    def test_update_apply_json_failure_exits_io_error(
        self, tmp_path: Path
    ) -> None:
        from ainews_cli.update.models import UpdateOperation, UpdatePhase

        _write_base_files(tmp_path)
        check = _make_check()
        plan = _make_plan(check)
        failed = UpdateOperation(
            phase=UpdatePhase.FAILED,
            source_version="1.0.0",
            target_version="1.1.0",
            error_message="boom",
        )
        with (
            patch(
                "ainews_cli.update.engine.detect_incomplete_operation",
                return_value=None,
            ),
            patch(
                "ainews_cli.update.engine.check_for_update", return_value=check
            ),
            patch("ainews_cli.update.engine.plan_update", return_value=plan),
            patch("ainews_cli.update.engine.apply_update", return_value=failed),
        ):
            result = runner.invoke(
                app, ["update", "apply", "--yes", "--json"]
            )
        assert result.exit_code == exit_codes.IO_ERROR
        data = parse_cli_json(result)
        assert data["phase"] == "failed"

    def test_update_rollback_json_failure_exits_rollback_error(
        self, tmp_path: Path
    ) -> None:
        from ainews_cli.update.models import UpdateOperation, UpdatePhase

        _write_base_files(tmp_path)
        incomplete = UpdateOperation(
            phase=UpdatePhase.STAGED,
            source_version="1.0.0",
            target_version="1.1.0",
        )
        with (
            patch(
                "ainews_cli.update.engine.detect_incomplete_operation",
                return_value=incomplete,
            ),
            patch("ainews_cli.update.engine.rollback_update", return_value=False),
        ):
            result = runner.invoke(
                app, ["update", "rollback", "--yes", "--json"]
            )
        assert result.exit_code == exit_codes.ROLLBACK_ERROR
        data = parse_cli_json(result)
        assert data["success"] is False


class TestDoctorSourceCheck:
    def test_list_shaped_sources_are_probed(self, tmp_path: Path) -> None:
        from ainews_cli.doctor.checks.sources import _check_source_connectivity

        loaded = SimpleNamespace(
            sources=[
                {
                    "id": "feed",
                    "type": "rss",
                    "config": {"feed_url": "https://example.com/feed.xml"},
                }
            ]
        )
        checks = []
        with (
            patch("ainews_config.load_all_configs", return_value=loaded),
            patch(
                "ainews_cli.doctor.checks.sources.probe_source",
                return_value={
                    "outcome": "reachable",
                    "status_code": 200,
                    "latency_ms": 12.0,
                    "reason_code": None,
                    "message": "HTTP 200",
                },
            ) as probe,
        ):
            _check_source_connectivity(tmp_path, checks)

        assert checks[0].name == "source_connectivity"
        assert checks[0].status.value == "pass"
        assert probe.call_count == 1

    def test_extract_primary_url_handles_bad_config_and_unknown_type(
        self,
    ) -> None:
        from ainews_cli.doctor.checks.sources import _extract_primary_url

        assert (
            _extract_primary_url(
                {"type": "rss", "config": "broken", "url": "https://example.com/rss"}
            )
            == "https://example.com/rss"
        )
        assert (
            _extract_primary_url({"type": "custom", "url": "https://example.com/x"})
            == "https://example.com/x"
        )


class TestDoctorEnvironment:
    def test_effective_environment_merges_dotenv_and_process(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ainews_cli.doctor.checks.environment import effective_environment

        paths = _make_resolved_paths(tmp_path)
        paths.env_file.path.write_text("PORT=54321\nSMTP_HOST=mail.example.com\n")
        monkeypatch.delenv("PORT", raising=False)
        monkeypatch.delenv("SMTP_HOST", raising=False)
        env = effective_environment(paths)
        assert env["PORT"] == "54321"
        assert env["SMTP_HOST"] == "mail.example.com"

        monkeypatch.setenv("PORT", "6001")
        env = effective_environment(paths)
        assert env["PORT"] == "6001"

    def test_port_check_reads_dotenv_value(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ainews_cli.doctor.checks.runtime import _check_port_available

        paths = _make_resolved_paths(tmp_path)
        paths.env_file.path.write_text("PORT=54321\n")
        monkeypatch.delenv("PORT", raising=False)

        class FakeSocket:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def bind(self, address):
                return None

        checks = []
        with patch(
            "ainews_cli.doctor.checks.runtime.socket.socket",
            return_value=FakeSocket(),
        ):
            _check_port_available(checks, paths)

        assert "54321" in checks[0].message


class TestOpmlCommands:
    OPML = (
        '<?xml version="1.0"?><opml version="2.0">'
        '<outline text="Example" title="Example" type="rss" '
        'xmlUrl="https://example.com/feed.xml"/></opml>'
    )

    def _write_opml(self, tmp_path: Path) -> Path:
        path = tmp_path / "feeds.opml"
        path.write_text(self.OPML)
        return path

    def test_import_default_dry_run_does_not_write(self, tmp_path: Path) -> None:
        _write_base_files(tmp_path)
        opml = self._write_opml(tmp_path)
        before = (tmp_path / "sources.yaml").read_text()
        result = runner.invoke(
            app, ["--json", "sources-import-opml", str(opml)]
        )
        assert result.exit_code == exit_codes.SUCCESS, result.output
        data = parse_cli_json(result)
        assert data["dry_run"] is True
        assert data["imported"]
        assert (tmp_path / "sources.yaml").read_text() == before

    def test_import_no_dry_run_persists_and_skips_duplicates(
        self, tmp_path: Path
    ) -> None:
        _write_base_files(tmp_path)
        opml = self._write_opml(tmp_path)
        first = runner.invoke(
            app,
            ["--json", "sources-import-opml", str(opml), "--no-dry-run"],
        )
        assert first.exit_code == exit_codes.SUCCESS, first.output
        first_data = parse_cli_json(first)
        assert first_data["dry_run"] is False
        assert first_data["imported"]

        saved = yaml.safe_load((tmp_path / "sources.yaml").read_text())
        entries = saved["sources"] if isinstance(saved, dict) else saved
        assert [entry["id"] for entry in entries] == ["example"]

        second = runner.invoke(
            app,
            ["--json", "sources-import-opml", str(opml), "--no-dry-run"],
        )
        assert second.exit_code == exit_codes.SUCCESS, second.output
        second_data = parse_cli_json(second)
        assert second_data["imported"] == []
        assert second_data["skipped"]

    def test_export_defaults_to_enabled_and_all_includes_disabled(
        self, tmp_path: Path
    ) -> None:
        sources = [
            {
                "id": "enabled",
                "name": "Enabled",
                "type": "rss",
                "enabled": True,
                "config": {"feed_url": "https://example.com/a.xml"},
            },
            {
                "id": "disabled",
                "name": "Disabled",
                "type": "rss",
                "enabled": False,
                "config": {"feed_url": "https://example.com/b.xml"},
            },
            {
                "id": "api",
                "name": "API",
                "type": "api",
                "enabled": True,
                "config": {"list_url": "https://example.com/api"},
            },
        ]
        _write_base_files(tmp_path, sources=sources)
        enabled_out = tmp_path / "enabled.opml"
        result = runner.invoke(
            app, ["sources-export-opml", "--output", str(enabled_out)]
        )
        assert result.exit_code == exit_codes.SUCCESS, result.output
        enabled_content = enabled_out.read_text()
        assert "https://example.com/a.xml" in enabled_content
        assert "https://example.com/b.xml" not in enabled_content
        assert "https://example.com/api" not in enabled_content

        all_out = tmp_path / "all.opml"
        result = runner.invoke(
            app, ["sources-export-opml", "--all", "--output", str(all_out)]
        )
        assert result.exit_code == exit_codes.SUCCESS, result.output
        all_content = all_out.read_text()
        assert "https://example.com/a.xml" in all_content
        assert "https://example.com/b.xml" in all_content
        assert "https://example.com/api" not in all_content


class TestUninstallRoots:
    def test_approved_roots_include_default_user_install_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ainews_cli.uninstall.commands import _get_approved_roots, _is_path_owned

        monkeypatch.setenv("HOME", str(tmp_path))
        roots = _get_approved_roots()
        default_root = Path.home() / ".ainews"
        assert default_root in roots
        assert _is_path_owned(default_root / "app", roots)


class TestContextInstallMetadata:
    def test_ensure_loaded_re_resolves_from_install_metadata(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ainews_cli.context import PATH_ENV_OVERRIDES, CLIContext

        for name in PATH_ENV_OVERRIDES:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("HOME", str(tmp_path))

        custom_config = tmp_path / "custom-config"
        custom_data = tmp_path / "custom-data"
        custom_config.mkdir()
        custom_data.mkdir()
        (custom_config / ".env").write_text("SECRET_KEY=from-metadata\n")
        metadata_file = tmp_path / "install-metadata.json"
        metadata_file.write_text(
            json.dumps(
                {
                    "version": "1.0.0",
                    "installed_at": "2026-01-01T00:00:00Z",
                    "install_type": "onboarding",
                    "config_dir": str(custom_config),
                    "data_dir": str(custom_data),
                }
            )
        )
        monkeypatch.setenv("AINEWS_INSTALL_METADATA_FILE", str(metadata_file))

        ctx = CLIContext()
        config = ctx.ensure_loaded()

        assert ctx.paths is not None
        assert ctx.paths.config_dir.path == custom_config.resolve()
        assert ctx.paths.data_dir.path == custom_data.resolve()
        assert ctx.paths.env_file.path == (custom_config / ".env").resolve()
        assert config.dotenv["SECRET_KEY"] == "from-metadata"


class TestStrictBooleanParsing:
    def test_parse_value_handles_boolean_tokens(self) -> None:
        from ainews_cli.main import _parse_value
        from ainews_config.fields import FIELD_REGISTRY

        fld = FIELD_REGISTRY.lookup("themes_strict_contrast")
        assert fld is not None
        for raw in ("true", "1", "yes", "on", "TRUE"):
            assert _parse_value(raw, fld) is True
        for raw in ("false", "0", "no", "off", "FALSE"):
            assert _parse_value(raw, fld) is False
        with pytest.raises(ValueError):
            _parse_value("maybe", fld)

    def test_config_set_invalid_boolean_exits_validation(
        self, tmp_path: Path
    ) -> None:
        _write_base_files(tmp_path)
        result = runner.invoke(
            app, ["config", "set", "themes_strict_contrast", "maybe"]
        )
        assert result.exit_code == exit_codes.VALIDATION_ERROR
        assert "Invalid value" in result.output


class TestTransactionErrorMapping:
    def test_transaction_error_codes_map_to_cli_codes(self) -> None:
        assert exit_codes.transaction_error_code("LOCK_BUSY") == exit_codes.LOCK_ERROR
        assert (
            exit_codes.transaction_error_code("VALIDATION_FAILED")
            == exit_codes.VALIDATION_ERROR
        )
        assert (
            exit_codes.transaction_error_code("ROLLBACK_NOT_FOUND")
            == exit_codes.ROLLBACK_ERROR
        )
        assert exit_codes.transaction_error_code("UNKNOWN") == exit_codes.CONFIG_ERROR

    def test_config_set_transaction_error_uses_mapped_exit_code(
        self, tmp_path: Path
    ) -> None:
        _write_base_files(tmp_path)

        @contextmanager
        def _raise_txn(paths):
            raise TransactionError("configuration locked", "LOCK_BUSY")
            yield

        with patch("ainews_config.transaction", _raise_txn):
            result = runner.invoke(
                app, ["config", "set", "default_provider", "other"]
            )
        assert result.exit_code == exit_codes.LOCK_ERROR
        assert "Traceback" not in result.output

    def test_providers_remove_transaction_error_uses_mapped_exit_code(
        self, tmp_path: Path
    ) -> None:
        providers = {
            "default_provider": "alpha",
            "providers": {
                "alpha": {"type": "ollama", "enabled": True},
                "beta": {"type": "ollama", "enabled": True},
            },
        }
        _write_base_files(tmp_path, providers=providers)

        @contextmanager
        def _raise_txn(paths):
            raise TransactionError("configuration locked", "LOCK_BUSY")
            yield

        txn_module = importlib.import_module("ainews_config.transaction")
        with patch.object(txn_module, "transaction", _raise_txn):
            result = runner.invoke(app, ["providers-remove", "beta"])
        assert result.exit_code == exit_codes.LOCK_ERROR
        assert "Traceback" not in result.output


class TestLifecycleFixes:
    def test_start_command_forwards_skip_migrations_and_no_wait(
        self, tmp_path: Path
    ) -> None:
        from ainews_cli.lifecycle.driver import LifecycleResult

        driver = MagicMock()
        driver.start.return_value = LifecycleResult(
            success=True,
            message="ok",
            details={"web_url": "http://localhost:5000"},
        )
        with patch(
            "ainews_cli.lifecycle.commands._get_driver", return_value=driver
        ):
            result = runner.invoke(
                app,
                [
                    "start",
                    "--skip-doctor",
                    "--skip-migrations",
                    "--no-wait",
                    "--json",
                ],
            )
        assert result.exit_code == exit_codes.SUCCESS, result.output
        driver.start.assert_called_once_with(
            timeout=120, no_wait=True, skip_migrations=True
        )

    def test_docker_start_skips_db_migrate_when_requested(self) -> None:
        from ainews_cli.lifecycle.docker_compose import DockerComposeDriver

        paths = SimpleNamespace(
            data_dir=SimpleNamespace(path=Path("/tmp/ainews-data")),
            config_dir=SimpleNamespace(path=Path("/tmp/ainews-config")),
            app_dir=SimpleNamespace(path=Path("/tmp/ainews-app")),
        )
        driver = DockerComposeDriver(resolved_paths=paths)

        def ok_compose(cmd, **kwargs):
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        with patch(
            "ainews_cli.lifecycle.docker_compose._run_compose",
            side_effect=ok_compose,
        ) as mock_run:
            result = driver.start(no_wait=True, skip_migrations=True)
        assert result.success
        commands = [call.args[0] for call in mock_run.call_args_list]
        assert ["run", "--rm", "db-migrate"] not in commands

        with patch(
            "ainews_cli.lifecycle.docker_compose._run_compose",
            side_effect=ok_compose,
        ) as mock_run:
            result = driver.start(no_wait=True, skip_migrations=False)
        assert result.success
        commands = [call.args[0] for call in mock_run.call_args_list]
        assert ["run", "--rm", "db-migrate"] in commands

    def test_docker_start_no_wait_skips_health_checks(self) -> None:
        from ainews_cli.lifecycle.docker_compose import DockerComposeDriver

        paths = SimpleNamespace(
            data_dir=SimpleNamespace(path=Path("/tmp/ainews-data")),
            config_dir=SimpleNamespace(path=Path("/tmp/ainews-config")),
            app_dir=SimpleNamespace(path=Path("/tmp/ainews-app")),
        )
        driver = DockerComposeDriver(resolved_paths=paths)
        with (
            patch(
                "ainews_cli.lifecycle.docker_compose._run_compose",
                return_value=subprocess.CompletedProcess(
                    args=[], returncode=0, stdout="", stderr=""
                ),
            ),
            patch(
                "ainews_cli.lifecycle.docker_compose._wait_for_health",
                side_effect=AssertionError("health wait should be skipped"),
            ),
        ):
            result = driver.start(no_wait=True, skip_migrations=True)
        assert result.success

    def test_docker_logs_truncation_flag(self) -> None:
        from ainews_cli.lifecycle.docker_compose import DockerComposeDriver

        paths = SimpleNamespace(
            data_dir=SimpleNamespace(path=Path("/tmp/ainews-data")),
            config_dir=SimpleNamespace(path=Path("/tmp/ainews-config")),
            app_dir=SimpleNamespace(path=Path("/tmp/ainews-app")),
        )
        driver = DockerComposeDriver(resolved_paths=paths)

        def compose_with_output(lines: int):
            return subprocess.CompletedProcess(
                args=[], returncode=0, stdout="line\n" * lines, stderr=""
            )

        with patch(
            "ainews_cli.lifecycle.docker_compose._run_compose",
            return_value=compose_with_output(2),
        ):
            assert driver.logs(tail=5).truncated is False
        with patch(
            "ainews_cli.lifecycle.docker_compose._run_compose",
            return_value=compose_with_output(10),
        ):
            assert driver.logs(tail=5).truncated is True
        with patch(
            "ainews_cli.lifecycle.docker_compose._run_compose",
            return_value=compose_with_output(10),
        ):
            assert driver.logs(tail=0).truncated is False

    def test_bare_metal_no_wait_skips_health_wait(self, tmp_path: Path) -> None:
        from ainews_cli.lifecycle.bare_metal import BareMetalDriver

        state_dir = tmp_path / "state"
        state_dir.mkdir()
        paths = SimpleNamespace(
            state_dir=SimpleNamespace(path=state_dir),
            app_dir=SimpleNamespace(path=tmp_path),
        )
        driver = BareMetalDriver(paths)
        fake_proc = MagicMock()
        fake_proc.pid = 4321
        with (
            patch(
                "ainews_cli.lifecycle.bare_metal.subprocess.Popen",
                return_value=fake_proc,
            ),
            patch(
                "ainews_cli.lifecycle.bare_metal._wait_for_health",
                side_effect=AssertionError("health wait should be skipped"),
            ),
        ):
            result = driver.start(no_wait=True, skip_migrations=True)
        assert result.success

    def test_bare_metal_logs_truncation_flag(self, tmp_path: Path) -> None:
        from ainews_cli.lifecycle.bare_metal import BareMetalDriver

        state_dir = tmp_path / "state"
        state_dir.mkdir()
        (state_dir / "ainews.log").write_text(
            "".join(f"line{i}\n" for i in range(10))
        )
        paths = SimpleNamespace(
            state_dir=SimpleNamespace(path=state_dir),
            app_dir=SimpleNamespace(path=tmp_path),
        )
        driver = BareMetalDriver(paths)
        short = driver.logs(tail=3)
        assert short.truncated is True
        assert len(short.output.splitlines()) == 3
        assert driver.logs(tail=10).truncated is False
        assert driver.logs(tail=20).truncated is False
