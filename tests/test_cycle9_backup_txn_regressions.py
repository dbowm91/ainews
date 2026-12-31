"""Regression tests for cycle 9 backup, restore, and transaction fixes."""

from __future__ import annotations

import fcntl
import json
import os
import sqlite3
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from ainews_cli import exit_codes
from ainews_cli.backup_commands import (
    _BackupLifecycleAdapter,
    _get_lifecycle_driver,
)
from ainews_config.backup import (
    BackupError,
    RestoreError,
    create_backup,
    restore_backup,
    show_backup,
    verify_backup,
)
from ainews_config.paths import PathProvenance, ResolvedPath, ResolvedPaths
from ainews_config.transaction import (
    TransactionError,
    list_rollbacks,
    restore_rollback,
    transaction,
)

runner = CliRunner()


def _rp(path: Path) -> ResolvedPath:
    return ResolvedPath(
        path=path,
        provenance=PathProvenance.EXPLICIT,
        exists=path.exists(),
        is_writable=True,
    )


def _make_paths(
    tmp_path: Path,
    *,
    env_name: str = ".env",
    providers_name: str = "providers.yaml",
    include_db: bool = True,
    include_meta: bool = True,
) -> ResolvedPaths:
    config_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    state_dir = tmp_path / "state"
    backup_dir = tmp_path / "backups"
    app_dir = tmp_path / "app"
    for directory in (config_dir, data_dir, state_dir, backup_dir, app_dir):
        directory.mkdir(parents=True, exist_ok=True)

    env_file = config_dir / env_name
    env_file.write_text("SECRET_KEY=test-secret-key-12345\nADMIN_PASSWORD=admin123\n")
    env_file.chmod(0o600)

    providers_file = config_dir / providers_name
    providers_file.write_text(
        "providers:\n  ollama:\n    type: ollama\n    enabled: true\n"
    )
    pipeline_file = config_dir / "pipeline.yaml"
    pipeline_file.write_text("pipeline:\n  selector:\n    provider: ollama\n")
    sources_file = config_dir / "sources.yaml"
    sources_file.write_text("sources: []\n")
    topics_file = config_dir / "topics.yaml"
    topics_file.write_text("topics: []\n")

    db_file = data_dir / "ainews.db"
    if include_db:
        conn = sqlite3.connect(str(db_file))
        conn.execute(
            "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"
        )
        conn.execute("INSERT INTO alembic_version (version_num) VALUES ('036')")
        conn.commit()
        conn.close()

    meta_file = config_dir / "install-metadata.json"
    if include_meta:
        meta_file.write_text(
            json.dumps(
                {
                    "version": "1.4.0",
                    "installed_at": "2026-07-15T00:00:00Z",
                    "install_type": "development",
                }
            )
        )

    return ResolvedPaths(
        app_dir=_rp(app_dir),
        config_dir=_rp(config_dir),
        data_dir=_rp(data_dir),
        state_dir=_rp(state_dir),
        backup_dir=_rp(backup_dir),
        env_file=_rp(env_file),
        providers_file=_rp(providers_file),
        pipeline_file=_rp(pipeline_file),
        sources_file=_rp(sources_file),
        topics_file=_rp(topics_file),
        database_file=_rp(db_file),
        install_metadata_file=_rp(meta_file),
        transaction_lock=_rp(state_dir / "transaction.lock"),
        transaction_staging=_rp(state_dir / "staging"),
    )


def _cli_env(tmp_path: Path) -> dict[str, str]:
    return {
        "HOME": str(tmp_path),
        "AINEWS_CONFIG_DIR": str(tmp_path),
        "AINEWS_DATA_DIR": str(tmp_path / "data"),
        "AINEWS_STATE_DIR": str(tmp_path / "state"),
        "AINEWS_BACKUP_DIR": str(tmp_path / "backups"),
        "AINEWS_ENV_FILE": str(tmp_path / ".env"),
        "AINEWS_PROVIDERS_FILE": str(tmp_path / "providers.yaml"),
        "AINEWS_PIPELINE_FILE": str(tmp_path / "pipeline.yaml"),
        "AINEWS_SOURCES_FILE": str(tmp_path / "sources.yaml"),
        "AINEWS_TOPICS_FILE": str(tmp_path / "topics.yaml"),
    }


@pytest.fixture
def backup_paths(tmp_path: Path) -> ResolvedPaths:
    return _make_paths(tmp_path)


class TestLifecycleAdapter:
    def test_adapter_converts_result_objects_to_bool(self, backup_paths: ResolvedPaths) -> None:
        class Driver:
            def stop(self) -> SimpleNamespace:
                return SimpleNamespace(success=True)

            def start(self, timeout: int = 120) -> SimpleNamespace:
                return SimpleNamespace(success=False)

            def health(self, timeout: int = 10) -> SimpleNamespace:
                return SimpleNamespace(success=True)

        adapter = _BackupLifecycleAdapter(Driver())
        assert adapter.stop_services() is True
        assert adapter.start_services() is False
        assert adapter.check_health() is True

    def test_get_lifecycle_driver_exposes_backup_protocol(
        self, backup_paths: ResolvedPaths
    ) -> None:
        adapter = _get_lifecycle_driver(SimpleNamespace(paths=backup_paths))
        assert isinstance(adapter, _BackupLifecycleAdapter)
        assert hasattr(adapter, "stop_services")
        assert hasattr(adapter, "start_services")
        assert hasattr(adapter, "check_health")


class TestBackupIdCollision:
    def test_same_second_backups_use_suffix_and_keep_first(
        self, backup_paths: ResolvedPaths
    ) -> None:
        with patch("ainews_config.backup._make_backup_id", return_value="fixed-id"):
            first = create_backup(backup_paths)
            second = create_backup(backup_paths)

        assert first.backup_id == "fixed-id"
        assert second.backup_id == "fixed-id-2"
        assert (backup_paths.backup_dir.path / "fixed-id").is_dir()
        assert (backup_paths.backup_dir.path / "fixed-id-2").is_dir()


class TestRestoreOrderingAndRollback:
    def test_health_check_runs_after_services_start(
        self, backup_paths: ResolvedPaths
    ) -> None:
        events: list[str] = []

        class Lifecycle:
            def stop_services(self) -> bool:
                events.append("stop")
                return True

            def start_services(self, timeout: int = 120) -> bool:
                events.append("start")
                return True

            def check_health(self, timeout: int = 10) -> bool:
                events.append("health")
                return True

        manifest = create_backup(backup_paths)
        restore_backup(backup_paths, manifest.backup_id, lifecycle=Lifecycle())
        assert events.index("stop") < events.index("start") < events.index("health")

    def test_rollback_runs_without_lifecycle_on_partial_failure(
        self, backup_paths: ResolvedPaths
    ) -> None:
        manifest = create_backup(backup_paths)
        with (
            patch(
                "ainews_config.backup._validate_staged_files",
                side_effect=RuntimeError("boom"),
            ),
            patch("ainews_config.backup._rollback_restore") as mock_rollback,
        ):
            with pytest.raises(RestoreError) as exc:
                restore_backup(backup_paths, manifest.backup_id, lifecycle=None)

        assert exc.value.code == "RESTORE_FAILED"
        mock_rollback.assert_called_once()

    def test_health_failure_raises_even_when_safety_backup_failed(
        self, backup_paths: ResolvedPaths
    ) -> None:
        manifest = create_backup(backup_paths)

        class Unhealthy:
            def stop_services(self) -> bool:
                return True

            def start_services(self, timeout: int = 120) -> bool:
                return True

            def check_health(self, timeout: int = 10) -> bool:
                return False

        with patch(
            "ainews_config.backup.create_backup",
            side_effect=BackupError("no safety", "DISK_FULL"),
        ):
            with pytest.raises(RestoreError) as exc:
                restore_backup(backup_paths, manifest.backup_id, lifecycle=Unhealthy())

        assert exc.value.code == "HEALTH_CHECK_FAILED"

    def test_restore_returns_actual_safety_backup_id(
        self, backup_paths: ResolvedPaths
    ) -> None:
        class Healthy:
            def stop_services(self) -> bool:
                return True

            def start_services(self, timeout: int = 120) -> bool:
                return True

            def check_health(self, timeout: int = 10) -> bool:
                return True

        manifest = create_backup(backup_paths)
        result = restore_backup(backup_paths, manifest.backup_id, lifecycle=Healthy())
        assert result.safety_backup_id is not None
        assert not result.safety_backup_id.startswith("pre-restore-")
        assert (backup_paths.backup_dir.path / result.safety_backup_id).is_dir()


class TestBackupVerification:
    def test_verify_accepts_backup_without_database_or_metadata(
        self, tmp_path: Path
    ) -> None:
        paths = _make_paths(tmp_path, include_db=False, include_meta=False)
        manifest = create_backup(paths)
        assert [section.name for section in manifest.sections] == ["config"]
        result = verify_backup(paths, manifest.backup_id)
        assert result.valid, result.message

    def test_backup_normalizes_env_permissions_for_verification(
        self, backup_paths: ResolvedPaths
    ) -> None:
        backup_paths.env_file.path.chmod(0o644)
        manifest = create_backup(backup_paths)
        result = verify_backup(backup_paths, manifest.backup_id)
        assert result.valid, result.message
        tar_path = backup_paths.backup_dir.path / manifest.backup_id / "config.tar"
        with tarfile.open(str(tar_path), "r") as tar:
            assert tar.getmember(".env").mode & 0o777 == 0o600

    def test_manifest_path_is_actual_directory(
        self, backup_paths: ResolvedPaths
    ) -> None:
        manifest = create_backup(backup_paths)
        expected = backup_paths.backup_dir.path / manifest.backup_id
        assert Path(manifest.path) == expected
        assert expected.is_dir()
        shown = show_backup(backup_paths, manifest.backup_id)
        assert shown.path == str(expected)


class TestCustomConfigFilenames:
    def test_backup_restore_targets_overridden_paths(
        self, tmp_path: Path
    ) -> None:
        paths = _make_paths(
            tmp_path,
            env_name="custom.env",
            providers_name="custom-providers.yaml",
        )
        manifest = create_backup(paths)
        assert verify_backup(paths, manifest.backup_id).valid

        paths.env_file.path.write_text("SECRET_KEY=changed\n")
        paths.providers_file.path.write_text("providers: {}\n")
        restore_backup(paths, manifest.backup_id, lifecycle=None)

        assert "test-secret-key-12345" in paths.env_file.path.read_text()
        assert "ollama" in paths.providers_file.path.read_text()
        assert not (paths.config_dir.path / ".env").exists()
        assert not (paths.config_dir.path / "providers.yaml").exists()


class TestBackupCliErrors:
    def test_backup_create_maps_lock_busy_without_traceback(self, tmp_path: Path) -> None:
        from ainews_cli.main import app

        with patch(
            "ainews_config.backup.create_backup",
            side_effect=BackupError("backup locked", "LOCK_BUSY"),
        ):
            result = runner.invoke(
                app, ["backup", "create"], env=_cli_env(tmp_path)
            )

        assert result.exit_code == exit_codes.LOCK_ERROR
        assert "Traceback" not in result.output


class TestStaleLockSafety:
    def test_transaction_does_not_steal_held_stale_lock(
        self, backup_paths: ResolvedPaths
    ) -> None:
        lock_path = backup_paths.transaction_lock.path
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text("")
        fd = os.open(str(lock_path), os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            old = time.time() - 3600
            os.utime(lock_path, (old, old))
            inode = os.stat(lock_path).st_ino
            with pytest.raises(TransactionError) as exc:
                with transaction(backup_paths):
                    pass
            assert exc.value.code == "LOCK_BUSY"
            assert os.stat(lock_path).st_ino == inode
        finally:
            os.close(fd)

    def test_backup_does_not_steal_held_stale_lock(
        self, backup_paths: ResolvedPaths
    ) -> None:
        lock_path = backup_paths.state_dir.path / "backup.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text("")
        fd = os.open(str(lock_path), os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            old = time.time() - 3600
            os.utime(lock_path, (old, old))
            inode = os.stat(lock_path).st_ino
            with pytest.raises(BackupError) as exc:
                create_backup(backup_paths)
            assert exc.value.code == "LOCK_BUSY"
            assert os.stat(lock_path).st_ino == inode
        finally:
            os.close(fd)


class TestRollbackCreatedAndDeletedFiles:
    def test_rollback_removes_created_and_restores_deleted(
        self, backup_paths: ResolvedPaths
    ) -> None:
        providers = backup_paths.providers_file.path
        original = providers.read_text()
        topics = backup_paths.topics_file.path
        topics.write_text("topics: {}\n")
        topics.unlink()

        with transaction(backup_paths) as txn:
            txn.create_file(topics, b"topics: {}\n")
            txn.delete_file(providers)

        assert topics.exists()
        assert not providers.exists()

        manifests = list_rollbacks(backup_paths.backup_dir.path)
        manifest = next(m for m in manifests if m.transaction_id == txn._transaction_id)
        assert str(topics) in manifest.created_files

        restore_rollback(backup_paths.backup_dir.path, txn._transaction_id, backup_paths)
        assert not topics.exists()
        assert providers.read_text() == original


class TestConfigDiffBaselineIsolation:
    def test_baseline_restore_does_not_mutate_live_config(
        self, backup_paths: ResolvedPaths
    ) -> None:
        from ainews_cli.main import _load_baseline_from_rollback

        providers = backup_paths.providers_file.path
        providers.write_text("default_provider: old-provider\nproviders: {}\n")

        with transaction(backup_paths) as txn:
            txn.modify_file(
                providers, b"default_provider: new-provider\nproviders: {}\n"
            )

        manifests = list_rollbacks(backup_paths.backup_dir.path)
        manifest = next(m for m in manifests if m.transaction_id == txn._transaction_id)
        values = _load_baseline_from_rollback(
            SimpleNamespace(paths=backup_paths), manifest.transaction_id
        )

        assert providers.read_text() == "default_provider: new-provider\nproviders: {}\n"
        assert values.get("default_provider") == "old-provider"
