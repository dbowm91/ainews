"""Regression tests for interactive uninstall purge behavior."""

from unittest.mock import MagicMock, patch


def test_declined_backup_still_prompts_for_removal_confirmation():
    import typer

    from ainews_cli.context import CLIContext
    from ainews_cli.output import OutputFormatter
    from ainews_cli.uninstall.commands import register_commands

    app = typer.Typer()
    ctx = MagicMock(spec=CLIContext)
    config = MagicMock()
    config.paths.install_metadata_file.path = "/tmp/metadata.json"
    ctx.ensure_loaded.return_value = config
    out = MagicMock(spec=OutputFormatter)
    register_commands(app, ctx, out)
    command = app.registered_commands[-1].callback
    assert command is not None

    metadata = MagicMock(
        version="1.0.0",
        installed_at="2026-01-01T00:00:00Z",
        install_type="stable",
    )
    plan = {
        "app_files": ["/tmp/app"],
        "config_files": [],
        "data_files": [],
        "backup_files": [],
        "service_definitions": [],
        "cli_shims": [],
    }
    tty = MagicMock()
    tty.isatty.return_value = True
    with (
        patch("ainews_config.paths.load_install_metadata", return_value=metadata),
        patch("ainews_cli.uninstall.commands._create_final_backup", return_value=None),
        patch("ainews_cli.uninstall.commands._build_removal_plan", return_value=plan),
        patch("ainews_cli.uninstall.commands._prompt_confirmation", return_value=False) as confirm,
        patch("ainews_cli.uninstall.commands.sys.stdin", tty),
    ):
        command(
            remove_app_only=False,
            purge=True,
            yes=False,
            dry_run=False,
            json_output=False,
        )

    confirm.assert_called_once()


def test_declined_backup_keeps_purge_running_in_json_mode():
    import typer

    from ainews_cli.context import CLIContext
    from ainews_cli.output import OutputFormatter
    from ainews_cli.uninstall.commands import register_commands

    app = typer.Typer()
    ctx = MagicMock(spec=CLIContext)
    config = MagicMock()
    config.paths.install_metadata_file.path = "/tmp/metadata.json"
    ctx.ensure_loaded.return_value = config
    out = MagicMock(spec=OutputFormatter)
    register_commands(app, ctx, out)
    command = app.registered_commands[-1].callback
    assert command is not None

    metadata = MagicMock(
        version="1.0.0",
        installed_at="2026-01-01T00:00:00Z",
        install_type="stable",
    )
    plan = {
        "app_files": [],
        "config_files": [],
        "data_files": [],
        "backup_files": [],
        "service_definitions": [],
        "cli_shims": [],
    }
    tty = MagicMock()
    tty.isatty.return_value = True
    with (
        patch("ainews_config.paths.load_install_metadata", return_value=metadata),
        patch("ainews_cli.uninstall.commands._create_final_backup", return_value=None),
        patch("ainews_cli.uninstall.commands._build_removal_plan", return_value=plan),
        patch("ainews_cli.uninstall.commands.sys.stdin", tty),
    ):
        command(
            remove_app_only=False,
            purge=True,
            yes=False,
            dry_run=False,
            json_output=True,
        )

    out.json_data.assert_called_once()
    assert out.json_data.call_args.args[0]["requires_confirmation"] is True
