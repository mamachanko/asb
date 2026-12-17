"""Install OpenClaw and read gateway logs."""

import os
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import Annotated

import typer

from asb import machine_cli
from asb._guest_openclaw import exact_release
from asb.cli_help import HelpCommand, HelpGroup
from asb.create_runtime import choose_menu, prompt_value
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
from asb.openclaw_releases import TAGS, resolve_tag
from asb.setup_display import setup_display
from asb.terminal_ui import (
    current_screen_fd,
    interactive_screen,
    supports_interactive_screen,
)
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
            "--version",
            help="Exact release, latest or beta. Required for fresh scripted installs.",
        ),
    ] = None,
    verbose: Annotated[
        bool,
        typer.Option(
            "--verbose", help="Show additional installer and service activity."
        ),
    ] = False,
    start: Annotated[
        bool, typer.Option("--start", help="Start a stopped machine.")
    ] = False,
) -> None:
    """Install or recover the OpenClaw gateway as agent."""
    if version is not None and version not in TAGS and not exact_release(version):
        raise typer.BadParameter(
            "Choose latest, beta or an exact release such as 2026.11.12.",
            param_hint="--version",
        )
    with _report_error():
        selected = select_machine(ctx, selector)
        if selected is None:
            return
        inventory = Inventory(selected.root)
        with inventory.locked_record(
            selected.id, "install OpenClaw on", stable_id_only=True
        ) as record:
            guided = machine_cli._terminal() and (selector is None or version is None)
            _install_on(
                inventory, record, ctx.obj is not None, version, start, guided, verbose
            )


def _install_on(
    inventory: Inventory,
    record: MachineRecord,
    explicit_project: bool,
    version: str | None,
    start: bool,
    guided: bool,
    verbose: bool,
) -> None:
    typer.echo(
        f"Target: {record.name} ({record.backend.capitalize()}, {record.id})",
        err=True,
    )
    target = shell_selector(inventory, record, stable_id_only=True) or shell_selector(
        inventory, record
    )
    project = ("--project", str(record.root)) if explicit_project else ()
    args = (target,) if target else ()
    last_verified = f"Selected {record.name}"

    def completed(stage: str) -> None:
        nonlocal last_verified
        last_verified = stage
        progress.complete(stage)

    def retry() -> str:
        release = ("--version", version) if version else ()
        power = ("--start",) if start else ()
        return asb_command("openclaw", *project, "install", *args, *release, *power)

    try:
        with waiting(f"Checking power for {record.name}…"):
            state = observe_machine(record)
        stopped = state in ("exited", "off")
        if stopped:
            if not start and not machine_cli._terminal():
                raise MachineError(
                    f"{record.name} is stopped. To start it, run: {retry()} --start"
                )
            if not start and not typer.confirm(
                f"Start {record.name} and install OpenClaw?", default=False
            ):
                typer.echo("Cancelled.")
                return
            start = True
        visual = (
            guided
            and supports_interactive_screen()
            and sys.stderr.isatty()
            and not os.getenv("CI")
        )
        with (
            interactive_screen() if visual else nullcontext(),
            setup_display(
                verbose, screen_title=f"Install OpenClaw on {record.name}"
            ) as progress,
        ):
            if stopped:
                stage = f"Starting {record.name}"
                progress.step(stage)
                try:
                    start_for_install(record)
                except MachineError as error:
                    raise MachineError(
                        f"Starting {record.name}: {error}\nRetry: {retry()}"
                    ) from error
                completed(stage)
            stage = "Checking OpenClaw ownership and agent access"
            progress.step(stage)
            session = openclaw_session(record)
            if session is None:
                raise MachineError(
                    "The recorded guest must be running to install OpenClaw."
                )
            installation = inspect_install(session)
            installed = installation.version
            completed(stage)
            if version in TAGS:
                tag = version
                if installation.requested:
                    version = installation.requested
                    message = (
                        f"Resuming saved OpenClaw {version} without looking up {tag}. "
                        "To change it, pass an exact release with --version."
                    )
                else:
                    try:
                        with waiting(f"Resolving OpenClaw {tag} on npm…"):
                            version = resolve_tag(tag)
                    except MachineError as error:
                        raise MachineError(
                            f"{error} Supply an exact release with --version."
                            f"\nRetry: {retry()}"
                        ) from error
                    message = f"OpenClaw {tag} resolved to {version}."
                if visual:
                    progress.verified(message)
                else:
                    typer.echo(message, err=True)
            if installed and version and installed != version:
                raise MachineError(
                    f"OpenClaw {installed} is installed. Cannot change to {version}."
                )
            if version is None:
                version = installed or installation.requested or _manual_release()
                if guided and installation.requested:
                    version = _retry_release(version)
            while True:
                try:
                    check = install_openclaw(
                        session,
                        installation,
                        version,
                        completed,
                        lambda stage: progress.step(f"{stage}…"),
                        lambda detail: progress.output(detail, immediate=True),
                        verbose=verbose,
                    )
                    break
                except MachineError as error:
                    progress.fail()
                    try:
                        with waiting("Checking installation state…"):
                            installation = inspect_install(session)
                    except MachineError as inspection:
                        raise MachineError(
                            f"{error}\n{inspection}\nRetry: {retry()}"
                        ) from error
                    if installation.version:
                        logs = asb_command("openclaw", *project, "logs", *args)
                        raise MachineError(
                            f"{error}\nInspect logs: {logs}\nRetry: {retry()}"
                        ) from error
                    if not guided or installation.requested != version:
                        raise MachineError(f"{error}\nRetry: {retry()}") from error
                    version = _retry_release(
                        version, failure=f"Error: {error}\nRetry: {retry()}"
                    )
    except (KeyboardInterrupt, typer.Abort) as error:
        typer.echo(
            f"Interrupted. Last verified: {last_verified}.\n"
            f"Remote work may continue. Wait for it to finish.\nRetry: {retry()}",
            err=True,
        )
        raise typer.Exit(130) from error
    typer.echo(f"{record.name} OpenClaw gateway is ready. {check.detail}")


def _retry_release(version: str, *, failure: str = "") -> str:
    if current_screen_fd() is not None:
        action = choose_menu(
            "OpenClaw installation incomplete",
            (f"Retry {version}", "Choose another release", "Finish"),
            detail=failure.splitlines(),
            cancel_label="Finish",
        )
        if action in (None, 2):
            raise typer.Exit(1 if failure else 0)
        return version if action == 0 else _manual_release()
    if failure:
        typer.echo(failure, err=True)
    typer.echo(f"1. Retry {version}   2. Choose another release   3. Finish", err=True)
    while (choice := typer.prompt("Action", default=1, err=True)) not in (1, 2, 3):
        typer.echo("Choose 1, 2 or 3.", err=True)
    if choice == 3:
        raise typer.Exit(1 if failure else 0)
    return version if choice == 1 else _manual_release()


def _manual_release() -> str:
    if not machine_cli._terminal():
        raise typer.BadParameter(
            "For a fresh install, pass --version with latest, beta or an exact "
            "release such as 2026.11.12."
        )
    if current_screen_fd() is not None:

        def validate(value: str) -> str:
            if not exact_release(value.strip()):
                raise typer.BadParameter("Enter an exact release such as 2026.11.12.")
            return value.strip()

        selected = prompt_value("Exact OpenClaw version", validate=validate)
        if selected is None:
            raise typer.Exit()
        return selected
    while True:
        version = typer.prompt("Exact OpenClaw version").strip()
        if exact_release(version):
            return version
        typer.echo("Enter an exact release such as 2026.11.12.", err=True)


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
