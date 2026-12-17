"""Install OpenClaw and read gateway logs."""

from pathlib import Path
from typing import Annotated

import typer

from asb import machine_cli
from asb._guest_openclaw import exact_release
from asb.cli_help import HelpCommand, HelpGroup
from asb.machine import Inventory, MachineError, MachineRecord, observe_machine
from asb.machine_cli import _report_error, require_command
from asb.machine_recovery import asb_command, shell_selector
from asb.openclaw import (
    inspect_install,
    install_openclaw,
    openclaw_session,
    start_for_install,
)
from asb.openclaw_logs import read_logs
from asb.waiting import waiting

openclaw_app = typer.Typer(
    cls=HelpGroup,
    help="Install OpenClaw or read gateway logs on a Docker or Hetzner machine.",
)
Selector = Annotated[str | None, typer.Argument(help="Recorded machine name or ID.")]


@openclaw_app.callback(invoke_without_command=True)
def openclaw(
    ctx: typer.Context,
    project: Annotated[
        Path | None,
        typer.Option("--project", help="Use the inventory at this project."),
    ] = None,
) -> None:
    if ctx.invoked_subcommand is None:
        command = asb_command("openclaw", "install", "--help")
        require_command(ctx, f"See gateway installation options with: {command}")
    ctx.obj = project


def select_machine(ctx: typer.Context, selector: str | None) -> MachineRecord | None:
    if selector is None and not machine_cli._terminal():
        raise typer.BadParameter("Provide a machine name or ID outside a terminal.")
    inventory = Inventory.discover(ctx.obj)
    if selector is not None:
        record = inventory.resolve(selector)
        if not record.shell_allowed:
            raise MachineError(f"{record.name} needs setup. {record.setup_detail}")
        return record
    candidates = [record for record in inventory.records() if record.shell_allowed]
    if not candidates:
        raise MachineError("No machine in this project has verified guest access.")
    try:
        return machine_cli._choose_machine(ctx, "openclaw", candidates)
    except (typer.Abort, KeyboardInterrupt):
        typer.echo("Cancelled.")
        return None


@openclaw_app.command(cls=HelpCommand)
def install(
    ctx: typer.Context,
    selector: Selector = None,
    version: Annotated[
        str | None,
        typer.Option(
            "--version", help="Exact release. Required for a fresh scripted install."
        ),
    ] = None,
    start: Annotated[
        bool, typer.Option("--start", help="Start a stopped machine.")
    ] = False,
) -> None:
    """Install or recover the OpenClaw gateway as agent."""
    if version is not None and not exact_release(version):
        raise typer.BadParameter(
            "Choose an exact release such as 2026.11.12.", param_hint="--version"
        )
    with _report_error():
        selected = select_machine(ctx, selector)
        if selected is None:
            return
        inventory = Inventory(selected.root)
        with inventory.locked_record(
            selected.id, "install OpenClaw on", stable_id_only=True
        ) as record:
            typer.echo(
                f"Target: {record.name} ({record.backend.capitalize()}, {record.id})",
                err=True,
            )
            target = shell_selector(
                inventory, record, stable_id_only=True
            ) or shell_selector(inventory, record)
            project = ("--project", str(record.root)) if ctx.obj is not None else ()
            args = (target,) if target else ()

            def retry() -> str:
                release = ("--version", version) if version else ()
                return asb_command("openclaw", *project, "install", *args, *release)

            logs = asb_command("openclaw", *project, "logs", *args)
            state = observe_machine(record)
            if state in ("exited", "off"):
                if not start and not machine_cli._terminal():
                    raise MachineError(
                        f"{record.name} is stopped. To start it, run: {retry()} --start"
                    )
                if not start and not typer.confirm(
                    f"Start {record.name} and install OpenClaw?", default=False
                ):
                    typer.echo("Cancelled.")
                    return
                try:
                    start_for_install(record)
                except MachineError as error:
                    raise MachineError(
                        f"Starting {record.name}: {error}\nRetry: {retry()} --start"
                    ) from error
                _completed(f"Starting {record.name}")
            try:
                session = openclaw_session(record)
                if session is None:
                    raise MachineError(
                        "The recorded guest must be running to install OpenClaw."
                    )
                stage = "Checking OpenClaw ownership"
                typer.echo(f"{stage}…", err=True)
                installed = inspect_install(session)
                _completed(stage)
                if installed and version and installed != version:
                    typer.echo(
                        f"OpenClaw {installed} is installed. "
                        f"Cannot change to {version}.",
                        err=True,
                    )
                    raise typer.Exit(1)
                if version is None:
                    version = installed or _manual_release()
                check = install_openclaw(
                    session,
                    version,
                    _completed,
                    lambda stage: typer.echo(f"{stage}…", err=True),
                )
            except MachineError as error:
                raise MachineError(
                    f"{error}\nInspect logs: {logs}\nRetry: {retry()}"
                ) from error
    typer.echo(f"{record.name} OpenClaw gateway is ready. {check.detail}")


def _manual_release() -> str:
    if not machine_cli._terminal():
        raise typer.BadParameter(
            "For a fresh install, use an exact release such as --version 2026.11.12."
        )
    while True:
        version = typer.prompt("Exact OpenClaw version").strip()
        if exact_release(version):
            return version
        typer.echo("Enter an exact release such as 2026.11.12.", err=True)


def _completed(stage: str) -> None:
    typer.echo(f"Completed: {stage}", err=True)


@openclaw_app.command(cls=HelpCommand)
def logs(
    ctx: typer.Context,
    selector: Selector = None,
    follow: Annotated[
        bool, typer.Option("--follow", help="Stream new entries until interrupted.")
    ] = False,
) -> None:
    """Show recent OpenClaw gateway logs."""
    with _report_error():
        record = select_machine(ctx, selector)
        if record is None:
            return
        raise typer.Exit(show_logs(record, follow=follow))


def show_logs(record: MachineRecord, *, follow: bool = False) -> int:
    with waiting(f"Fetching gateway logs from {record.name}…") as stop:
        return read_logs(record, follow=follow, connected=stop)
