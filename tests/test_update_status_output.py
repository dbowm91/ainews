"""Regression tests for the update-status command output."""

from unittest.mock import MagicMock, patch

from typer.testing import CliRunner


def test_update_status_prints_details_after_operation_error():
    import typer

    from ainews_cli.context import CLIContext
    from ainews_cli.output import OutputFormatter
    from ainews_cli.update.commands import register_commands
    from ainews_cli.update.models import UpdateOperation, UpdatePhase

    app = typer.Typer()
    ctx = MagicMock(spec=CLIContext)
    ctx.ensure_loaded.return_value = MagicMock()
    register_commands(app, ctx, OutputFormatter())

    operation = UpdateOperation(
        phase=UpdatePhase.FAILED,
        error_message="boom",
        migration_results=[{"migration": "001", "status": "ok"}],
        health_results={"status": "ok"},
    )
    with patch("ainews_cli.update.engine.update_status", return_value=operation):
        result = CliRunner().invoke(app, ["update", "status"])

    assert result.exit_code == 0
    assert "Error:          boom" in result.output
    assert "Migrations:" in result.output
    assert "Health:         ok" in result.output
