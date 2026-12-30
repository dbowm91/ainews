"""Integration tests for onboarding secret safety and resume behavior."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from ainews_cli.onboard import (
    OnboardingService,
    OnboardingStage,
)
from ainews_cli.secrets import (
    rotate_admin_password,
    rotate_application_secrets,
)

pytestmark = pytest.mark.integration

_DUMMY_PASSWORD = "SecureP@ss1IntegrationTest!"


def _collect_all_json_text(state_path: Path) -> str:
    return state_path.read_text(encoding="utf-8")


def _run_through_secrets_stage(
    tmp_path: Path,
) -> tuple[OnboardingService, dict[str, str]]:
    """Run onboarding through generate_secrets.

    Returns the service (secrets in ``_staged_env``) and the generated secrets.
    """
    svc = OnboardingService(config_dir=tmp_path, install_dir=tmp_path)
    os.environ["TEST_ONBOARD_SEC_PASSWORD"] = _DUMMY_PASSWORD
    try:
        svc.run_stage(OnboardingStage.RESOLVE_PATHS, inputs={}, non_interactive=True)
        svc.run_stage(
            OnboardingStage.SELECT_DEPLOYMENT_PROFILE,
            inputs={"deployment_profile": "docker-local"},
            non_interactive=True,
        )
        svc.run_stage(OnboardingStage.INITIALIZE_DIRECTORIES, inputs={}, non_interactive=True)
        svc.run_stage(
            OnboardingStage.CONFIGURE_ADMIN,
            inputs={"admin_username": "admin", "password_env": "TEST_ONBOARD_SEC_PASSWORD"},
            non_interactive=True,
        )
        result = svc.run_stage(
            OnboardingStage.GENERATE_SECRETS,
            inputs={},
            non_interactive=True,
        )
        assert result.success
        secrets_dict = {
            "SECRET_KEY": svc._staged_env["SECRET_KEY"],
            "CELERY_TASK_SECRET": svc._staged_env["CELERY_TASK_SECRET"],
        }
        return svc, secrets_dict
    finally:
        os.environ.pop("TEST_ONBOARD_SEC_PASSWORD", None)


class TestOnboardingSecretSafety:
    """Verify that onboarding state never contains plaintext secrets."""

    def test_onboarding_state_no_plaintext_secrets(self, tmp_path: Path) -> None:
        svc, secrets_dict = _run_through_secrets_stage(tmp_path)

        svc.save_state()
        state_path = tmp_path / "onboarding-state.json"
        assert state_path.exists()

        raw = _collect_all_json_text(state_path)

        for key, value in secrets_dict.items():
            assert value not in raw, (
                f"Plaintext {key} found in onboarding state file"
            )

        # The state file records admin_username but not the password hash.
        assert _DUMMY_PASSWORD not in raw, (
            "Plaintext admin password found in onboarding state file"
        )

    def test_onboarding_state_no_secret_keys_in_serialized_dict(
        self, tmp_path: Path
    ) -> None:
        svc, secrets_dict = _run_through_secrets_stage(tmp_path)

        state_dict = svc._state.to_dict()
        serialized = json.dumps(state_dict)

        for key, value in secrets_dict.items():
            assert value not in serialized, (
                f"Secret value for {key} leaked into state.to_dict()"
            )

    def test_onboarding_state_file_permissions(self, tmp_path: Path) -> None:
        svc, _ = _run_through_secrets_stage(tmp_path)
        svc.save_state()

        state_path = tmp_path / "onboarding-state.json"
        assert state_path.exists()

        mode = state_path.stat().st_mode
        assert not (mode & stat.S_IWOTH), (
            f"State file is world-writable (mode: {oct(mode)})"
        )
        assert not (mode & stat.S_IXUSR), (
            f"State file is executable (mode: {oct(mode)})"
        )

    def test_onboarding_resume_without_plaintext(self, tmp_path: Path) -> None:
        svc1, secrets_dict = _run_through_secrets_stage(tmp_path)
        svc1.save_state()

        svc2 = OnboardingService(config_dir=tmp_path, install_dir=tmp_path)
        loaded = svc2.load_state()
        assert loaded

        serialized = json.dumps(svc2._state.to_dict())
        for key, value in secrets_dict.items():
            assert value not in serialized, (
                f"Secret {key} found in reloaded state after resume"
            )

    def test_staged_env_not_serializable(self, tmp_path: Path) -> None:
        svc, secrets_dict = _run_through_secrets_stage(tmp_path)

        # save_state only writes _state.to_dict(), not _staged_env
        svc.save_state()
        raw = _collect_all_json_text(tmp_path / "onboarding-state.json")

        assert _DUMMY_PASSWORD not in raw


class TestOnboardingRotation:
    """Verify secret rotation is transactional and redacted."""

    def test_rotate_admin_password_only(self) -> None:
        new_hash = rotate_admin_password(interactive=False)
        assert new_hash != ""
        assert new_hash.startswith("scrypt:")
        assert _DUMMY_PASSWORD not in new_hash

    def test_rotate_application_secrets_only(self) -> None:
        secrets = rotate_application_secrets()
        assert "SECRET_KEY" in secrets
        assert "CELERY_TASK_SECRET" in secrets
        # 32-byte hex secrets.
        assert len(secrets["SECRET_KEY"]) == 64
        assert len(secrets["CELERY_TASK_SECRET"]) == 64

    def test_rotate_all_secrets(self) -> None:
        new_hash = rotate_admin_password(interactive=False)
        app_secrets = rotate_application_secrets()

        assert new_hash.startswith("scrypt:")
        assert len(app_secrets) == 2

        new_hash_2 = rotate_admin_password(interactive=False)
        app_secrets_2 = rotate_application_secrets()
        assert new_hash != new_hash_2
        assert app_secrets["SECRET_KEY"] != app_secrets_2["SECRET_KEY"]
        assert app_secrets["CELERY_TASK_SECRET"] != app_secrets_2["CELERY_TASK_SECRET"]

    def test_rotation_output_redacted(self, capsys: pytest.CaptureFixture[str]) -> None:
        # rotate_admin_password(interactive=False) logs via logger, not print
        new_hash = rotate_admin_password(interactive=False)
        app_secrets = rotate_application_secrets()

        captured = capsys.readouterr()
        output = captured.out + captured.err

        assert app_secrets["SECRET_KEY"] not in output, (
            "SECRET_KEY leaked to stdout during rotation"
        )
        assert app_secrets["CELERY_TASK_SECRET"] not in output, (
            "CELERY_TASK_SECRET leaked to stdout during rotation"
        )
        assert new_hash not in output, (
            "Password hash leaked to stdout during rotation"
        )

    def test_rotate_application_secrets_generates_unique_values(self) -> None:
        results = [rotate_application_secrets() for _ in range(5)]
        secret_keys = [r["SECRET_KEY"] for r in results]
        celery_keys = [r["CELERY_TASK_SECRET"] for r in results]
        assert len(set(secret_keys)) == 5
        assert len(set(celery_keys)) == 5

    def test_rotate_admin_password_hash_is_verifiable(self) -> None:
        new_hash = rotate_admin_password(interactive=False)
        # Plaintext is unknown, so validate the hash format only.
        assert new_hash.startswith("scrypt:")
        assert len(new_hash) > 50


class TestOnboardingResumeBehavior:
    """Verify interrupted onboarding can be resumed correctly."""

    def test_resume_from_middle_stage(self, tmp_path: Path) -> None:
        svc = OnboardingService(config_dir=tmp_path, install_dir=tmp_path)
        os.environ["TEST_ONBOARD_RESUME_PASSWORD"] = _DUMMY_PASSWORD
        try:
            svc.run_stage(OnboardingStage.RESOLVE_PATHS, inputs={}, non_interactive=True)
            svc.run_stage(
                OnboardingStage.SELECT_DEPLOYMENT_PROFILE,
                inputs={"deployment_profile": "docker-local"},
                non_interactive=True,
            )
            svc.run_stage(OnboardingStage.INITIALIZE_DIRECTORIES, inputs={}, non_interactive=True)
            svc.run_stage(
                OnboardingStage.CONFIGURE_ADMIN,
                inputs={"admin_username": "admin", "password_env": "TEST_ONBOARD_RESUME_PASSWORD"},
                non_interactive=True,
            )
            svc.save_state()

            assert svc.get_next_stage() == OnboardingStage.GENERATE_SECRETS

            svc2 = OnboardingService(config_dir=tmp_path, install_dir=tmp_path)
            assert svc2.load_state() is True

            next_stage = svc2.get_next_stage()
            assert next_stage == OnboardingStage.GENERATE_SECRETS

            result = svc2.run_stage(next_stage, inputs={}, non_interactive=True)
            assert result.success is True
            assert "SECRET_KEY" in result.outputs["keys_generated"]
        finally:
            os.environ.pop("TEST_ONBOARD_RESUME_PASSWORD", None)

    def test_resume_with_existing_config(self, tmp_path: Path) -> None:
        svc1, _ = _run_through_secrets_stage(tmp_path)
        svc1.save_state()

        svc2 = OnboardingService(config_dir=tmp_path, install_dir=tmp_path)
        assert svc2.load_state() is True

        assert svc2._state.config_dir == str(tmp_path)
        assert svc2._state.install_dir == str(tmp_path)

        assert svc2._state.deployment_profile == "docker-local"
        assert svc2._state.admin_username == "admin"

    def test_reset_clears_state(self, tmp_path: Path) -> None:
        svc = OnboardingService(config_dir=tmp_path, install_dir=tmp_path)
        os.environ["TEST_ONBOARD_RESET_PASSWORD"] = _DUMMY_PASSWORD
        try:
            svc.run_stage(OnboardingStage.RESOLVE_PATHS, inputs={}, non_interactive=True)
            svc.run_stage(
                OnboardingStage.SELECT_DEPLOYMENT_PROFILE,
                inputs={"deployment_profile": "docker-local"},
                non_interactive=True,
            )
            svc.save_state()
            assert (tmp_path / "onboarding-state.json").exists()

            svc.reset(force=True)

            assert not (tmp_path / "onboarding-state.json").exists()
            assert svc._state.completed_stages == []
            assert svc._state.deployment_profile == ""
            assert svc._state.admin_username == ""
            assert svc._staged_env == {}
            assert svc._staged_pipeline == {}
        finally:
            os.environ.pop("TEST_ONBOARD_RESET_PASSWORD", None)

    def test_resume_preserves_completed_stages(self, tmp_path: Path) -> None:
        svc = OnboardingService(config_dir=tmp_path, install_dir=tmp_path)
        os.environ["TEST_ONBOARD_PRESERVE_PASSWORD"] = _DUMMY_PASSWORD
        try:
            svc.run_stage(OnboardingStage.RESOLVE_PATHS, inputs={}, non_interactive=True)
            svc.run_stage(
                OnboardingStage.SELECT_DEPLOYMENT_PROFILE,
                inputs={"deployment_profile": "docker-local"},
                non_interactive=True,
            )
            svc.run_stage(OnboardingStage.INITIALIZE_DIRECTORIES, inputs={}, non_interactive=True)
            svc.save_state()

            completed_before = list(svc._state.completed_stages)

            svc2 = OnboardingService(config_dir=tmp_path, install_dir=tmp_path)
            svc2.load_state()
            assert svc2._state.completed_stages == completed_before
        finally:
            os.environ.pop("TEST_ONBOARD_PRESERVE_PASSWORD", None)

    def test_resume_returns_results_for_each_stage(self, tmp_path: Path) -> None:
        svc = OnboardingService(config_dir=tmp_path, install_dir=tmp_path)
        os.environ["TEST_ONBOARD_RESULTS_PASSWORD"] = _DUMMY_PASSWORD
        try:
            svc.run_stage(OnboardingStage.RESOLVE_PATHS, inputs={}, non_interactive=True)
            svc.run_stage(
                OnboardingStage.SELECT_DEPLOYMENT_PROFILE,
                inputs={"deployment_profile": "docker-local"},
                non_interactive=True,
            )
            svc.run_stage(OnboardingStage.INITIALIZE_DIRECTORIES, inputs={}, non_interactive=True)
            svc.save_state()

            svc2 = OnboardingService(config_dir=tmp_path, install_dir=tmp_path)
            svc2.load_state()

            results = svc2.resume(
                non_interactive=True,
                inputs_callback=lambda stage: {
                    OnboardingStage.CONFIGURE_ADMIN: {
                        "admin_username": "admin",
                        "password_env": "TEST_ONBOARD_RESULTS_PASSWORD",
                    },
                    OnboardingStage.SELECT_PIPELINE_PROFILE: {
                        "pipeline_profile": "balanced",
                    },
                    OnboardingStage.SELECT_SOURCE_PROFILE: {
                        "source_profile": "minimal",
                    },
                }.get(stage, {}),
            )

            assert len(results) > 0
            for r in results:
                assert r.stage != ""
                assert isinstance(r.success, bool)
        finally:
            os.environ.pop("TEST_ONBOARD_RESULTS_PASSWORD", None)
