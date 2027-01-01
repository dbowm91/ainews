"""Channel management commands for the ainews CLI."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Optional

import typer

from ainews_cli import exit_codes
from ainews_cli.context import CLIContext, resolve_json_mode
from ainews_cli.output import OutputFormatter

VALID_CHANNELS = ("stable", "prerelease", "main")
RISKY_CHANNELS = {"prerelease", "main"}


def _read_metadata(path: Path) -> dict:
    """Read install-metadata.json as a raw dict."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_metadata(path: Path, data: dict) -> None:
    """Write install-metadata.json atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    os.chmod(str(tmp), 0o600)
    tmp.replace(path)


def register_commands(  # noqa: C901
    main_app: typer.Typer,
    ctx: CLIContext,
    out: OutputFormatter,
) -> None:
    channel_app = typer.Typer(help="Release channel management")
    main_app.add_typer(channel_app, name="channel")

    @channel_app.command("show")
    def channel_show(
        json_output: bool = typer.Option(False, "--json", "-j", help="Output in JSON format"),
    ) -> None:
        """Show the current release channel."""
        json_mode = resolve_json_mode(ctx, out, json_output, propagate=True)
        config = ctx.ensure_loaded()
        meta_path = config.paths.install_metadata_file.path
        meta = _read_metadata(meta_path)

        if not meta:
            out.error("No install metadata found. Is ainews installed?", exit_codes.NOT_FOUND)

        channel = meta.get("install_type", "unknown")
        version = meta.get("version", "unknown")
        commit = meta.get("commit", "")
        installed_at = meta.get("installed_at", "")
        artifact = meta.get("artifact", "")

        if json_mode:
            out.json_data({
                "channel": channel,
                "version": version,
                "commit": commit,
                "installed_at": installed_at,
                "artifact": artifact,
            })
        else:
            out.kv_pairs([
                ("Channel", channel),
                ("Version", version),
                ("Commit", commit or "(none)"),
                ("Installed", installed_at or "(unknown)"),
                ("Artifact", artifact or "(unknown)"),
            ])

    @channel_app.command("set")
    def channel_set(  # noqa: C901
        channel: str = typer.Argument(help="New channel: stable, prerelease, or main"),
        dry_run: bool = typer.Option(False, "--dry-run", help="Show what would change without writing"),
        yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt"),
        apply: bool = typer.Option(False, "--apply", help="Immediately check for and apply updates after channel change"),
        pinned_version: Optional[str] = typer.Option(
            None,
            "--version",
            help="Pin to a specific version (prevents channel resolution)",
        ),
        json_output: bool = typer.Option(False, "--json", "-j", help="Output in JSON format"),
    ) -> None:
        """Set the release channel; metadata only unless --apply runs an update."""
        json_mode = resolve_json_mode(ctx, out, json_output, propagate=True)
        channel = channel.lower().strip()

        if channel not in VALID_CHANNELS:
            out.error(
                f"Invalid channel: {channel!r}. Must be one of: {', '.join(VALID_CHANNELS)}",
                exit_codes.VALIDATION_ERROR,
            )

        config = ctx.ensure_loaded()
        meta_path = config.paths.install_metadata_file.path
        meta = _read_metadata(meta_path)

        if not meta:
            out.error("No install metadata found. Is ainews installed?", exit_codes.NOT_FOUND)

        current_channel = meta.get("install_type", "unknown")
        current_version = meta.get("version", "unknown")

        if channel == current_channel and not pinned_version:
            if json_mode:
                out.json_data({
                    "success": True,
                    "channel": channel,
                    "current_channel": current_channel,
                    "changed": False,
                })
            else:
                out.info(f"Already on channel '{channel}'.")
            return

        risky_warning: str | None = None
        if channel in RISKY_CHANNELS and not yes:
            risky_warning = (
                f"Switching from '{current_channel}' to '{channel}' may install "
                f"unstable versions. This does NOT trigger an immediate update "
                f"(unless --apply is specified)."
            )
            prompt = f"Switch to '{channel}'? [y/N]: "
            if json_mode:
                sys.stderr.write(risky_warning + "\n" + prompt)
                sys.stderr.flush()
                confirm = sys.stdin.readline().strip().lower()
            else:
                out.warning(risky_warning)
                confirm = input(prompt).strip().lower()
            if confirm not in ("y", "yes"):
                if json_mode:
                    out.json_data({
                        "success": False,
                        "cancelled": True,
                        "current_channel": current_channel,
                        "proposed_channel": channel,
                    })
                else:
                    out.info("Cancelled.")
                return

        if dry_run:
            if json_mode:
                dry_data: dict[str, Any] = {
                    "dry_run": True,
                    "current_channel": current_channel,
                    "proposed_channel": channel,
                    "pinned_version": pinned_version,
                    "version": current_version,
                    "apply": apply,
                }
                if risky_warning:
                    dry_data["warning"] = risky_warning
                out.json_data(dry_data)
            else:
                out.info(f"Would change channel: {current_channel} -> {channel}")
                out.info(f"Current version: {current_version}")
                if pinned_version:
                    out.info(f"Pinned version: {pinned_version}")
                if apply:
                    out.info("Would immediately check for updates.")
                out.info("No files modified (--dry-run).")
            return

        if pinned_version:
            clean_version = pinned_version.lstrip("v")
            meta["pinned_version"] = clean_version
            meta["install_type"] = channel
            _write_metadata(meta_path, meta)
            change_record: dict[str, Any] = {
                "success": True,
                "previous_channel": current_channel,
                "channel": channel,
                "pinned_version": clean_version,
                "version": current_version,
            }
            if not json_mode:
                out.success(f"Channel changed: {current_channel} -> {channel} (pinned to {clean_version})")
        else:
            meta["install_type"] = channel
            # Remove any existing pin when switching channels
            meta.pop("pinned_version", None)
            _write_metadata(meta_path, meta)
            change_record = {
                "success": True,
                "previous_channel": current_channel,
                "channel": channel,
                "version": current_version,
            }
            if not json_mode:
                out.success(f"Channel changed: {current_channel} -> {channel}")

        if risky_warning:
            change_record["warning"] = risky_warning

        apply_result: dict[str, Any] = {}
        if apply:
            if not json_mode:
                out.info("Checking for updates on new channel...")
            from ainews_cli.update.engine import apply_update, check_for_update, plan_update

            try:
                check_result = check_for_update(config.paths, channel=channel)
                if check_result.update_available:
                    if not json_mode:
                        out.info(
                            f"Update available: {check_result.current_version} -> {check_result.latest_version}"
                        )
                    update_plan_result = plan_update(check_result, config.paths)
                    if update_plan_result.blockers:
                        apply_result["status"] = "blocked"
                        apply_result["blockers"] = update_plan_result.blockers
                        if not json_mode:
                            out.warning("Update blocked:")
                            for b in update_plan_result.blockers:
                                out.warning(f"  - {b}")
                    else:
                        if not json_mode:
                            out.info("Applying update...")

                        def _emit_progress(phase: str, message: str) -> None:
                            if not json_mode:
                                out.info(f"  [{phase}] {message}")

                        operation = apply_update(
                            config.paths,
                            update_plan_result,
                            yes=True,
                            callback=_emit_progress,
                        )
                        apply_result["operation_id"] = operation.operation_id
                        apply_result["source_version"] = operation.source_version
                        apply_result["target_version"] = operation.target_version
                        apply_result["phase"] = operation.phase.value
                        apply_result["error"] = operation.error_message
                        if operation.phase.value == "complete":
                            apply_result["status"] = "complete"
                            if not json_mode:
                                out.success(
                                    f"Update complete: {operation.source_version} -> {operation.target_version}"
                                )
                        elif operation.phase.value == "failed":
                            apply_result["status"] = "failed"
                            if not json_mode:
                                out.error(
                                    f"Update failed: {operation.error_message or 'unknown error'}",
                                )
                        elif operation.phase.value == "rolled_back":
                            apply_result["status"] = "rolled_back"
                            if not json_mode:
                                out.warning("Update was rolled back.")
                        else:
                            apply_result["status"] = operation.phase.value
                else:
                    apply_result["status"] = "up_to_date"
                    if not json_mode:
                        out.success("Already running the latest version on this channel.")
            except Exception as e:  # noqa: BLE001
                apply_result["status"] = "check_failed"
                apply_result["error"] = str(e)
                if not json_mode:
                    out.warning(f"Could not check for updates: {e}")
            change_record["apply"] = apply_result
        else:
            if not json_mode:
                out.info("Run 'ainews update check' to see available updates.")

        if json_mode:
            out.json_data(change_record)
            if apply and apply_result.get("status") == "failed":
                sys.exit(exit_codes.GENERAL_ERROR)
