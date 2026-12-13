"""The separately managed OpenClaw workload commands."""

import json
from dataclasses import asdict
from pathlib import Path
from typing import Annotated

import typer

from asb.cli_help import HelpCommand, HelpGroup
from asb.hetzner_guest import GuestSSHError
from asb.machine import Inventory, MachineError, ReadinessCheck
from asb.machine_cli import _report_error, require_command
from asb.machine_recovery import asb_command
from asb.openclaw import (
    GATEWAY,
    install_openclaw,
    observe_openclaw,
    openclaw_session,
)

openclaw_app = typer.Typer(
    cls=HelpGroup,
    help="Install and check the OpenClaw gateway on a Hetzner guest.",
)
Selector = Annotated[str, typer.Argument(help="Recorded Hetzner machine name or ID.")]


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


@openclaw_app.command(cls=HelpCommand)
def install(ctx: typer.Context, selector: Selector) -> None:
    """Install or recover the pinned OpenClaw gateway as agent."""
    with _report_error():
        inventory = Inventory.discover(ctx.obj)
        with inventory.locked_record(selector, "install OpenClaw on") as record:
            session = openclaw_session(record)
            if session is None:
                raise MachineError(
                    "The recorded guest must be running to install OpenClaw."
                )
            check = install_openclaw(session)
            if check.passed is not True:
                raise MachineError(check.detail)
    typer.echo(f"{record.name} OpenClaw gateway is ready. {check.detail}")


@openclaw_app.command(cls=HelpCommand)
def status(
    ctx: typer.Context,
    selector: Selector,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print gateway readiness as JSON.")
    ] = False,
) -> None:
    """Check current OpenClaw gateway readiness."""
    with _report_error():
        record = Inventory.discover(ctx.obj).resolve(selector)
        session = openclaw_session(record)
        if session is None:
            result = ReadinessCheck(
                GATEWAY, None, "Current guest access is unverified."
            )
        else:
            try:
                result = observe_openclaw(session)
            except GuestSSHError as error:
                result = ReadinessCheck(GATEWAY, None, str(error))
    if json_output:
        typer.echo(json.dumps(asdict(result), indent=2))
        return
    state = {True: "Ready", False: "Failed", None: "Unknown"}[result.passed]
    typer.echo(f"{result.name} on {record.name}  {state}")
    typer.echo(result.detail)
    if result.passed is not True:
        project = ("--project", str(record.root)) if ctx.obj is not None else ()
        typer.echo(
            f"Recover with {asb_command('openclaw', *project, 'install', record.id)}"
        )
