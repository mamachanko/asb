import json
import os
import re
import sys
from dataclasses import asdict
from enum import StrEnum
from importlib.metadata import version
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from asb.diagnostics import RuntimeInfo, probe_runtime
from asb.machine import (
    MachineError,
    create_docker_machine,
    suggest_docker_machine_name,
)

app = typer.Typer(
    help="Agent sandboxes. Start with 'asb doctor' to inspect the current runtime.",
    context_settings={"help_option_names": ["-h", "--help"]},
)
machine_app = typer.Typer(
    help="Create disposable machines. Start with 'asb machine create'."
)
app.add_typer(machine_app, name="machine")


class Backend(StrEnum):
    docker = "docker"


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    show_version: Annotated[
        bool,
        typer.Option(
            "--version", help="Show the installed version and exit.", is_eager=True
        ),
    ] = False,
) -> None:
    """Show help when no command is given."""
    if show_version:
        typer.echo(f"asb {version('asb')}")
        raise typer.Exit()
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())


@app.command()
def doctor(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Print runtime facts as a JSON object."),
    ] = False,
) -> None:
    """Show read-only information about asb and the current runtime."""
    info = probe_runtime()
    if json_output:
        typer.echo(json.dumps(asdict(info)))
    else:
        _print_diagnostics(info)


@machine_app.callback(invoke_without_command=True)
def machine_main(ctx: typer.Context) -> None:
    """Show the first step when no machine command is given."""
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())


def _machine_name(value: str | None) -> str | None:
    if value is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]+", value):
        raise typer.BadParameter(
            "Use a Docker name with at least two characters that starts with a "
            "letter or digit and contains "
            "only letters, digits, underscores, periods, and hyphens."
        )
    return value


@machine_app.command("create")
def machine_create(
    name: Annotated[
        str | None,
        typer.Option("--name", help="Name of the machine.", callback=_machine_name),
    ] = None,
    backend: Annotated[
        Backend, typer.Option("--backend", help="Machine backend.")
    ] = Backend.docker,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print machine details as a JSON object.")
    ] = False,
) -> None:
    """Create or resume a machine. Omit --name in a terminal for a guide."""
    if name is None and (
        json_output or not sys.stdin.isatty() or not sys.stdout.isatty()
    ):
        typer.echo(
            "Error: Provide --name when running without a terminal or with --json.",
            err=True,
        )
        typer.echo(
            "Example: asb machine create --name sandbox --backend docker", err=True
        )
        raise typer.Exit(code=2)
    try:
        if name is None:
            name = _guide_machine_create()
            if name is None:
                return
        machine = create_docker_machine(name)
    except MachineError as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(code=1) from error
    if json_output:
        typer.echo(
            json.dumps(
                {
                    "name": machine.name,
                    "backend": backend.value,
                    "state": machine.state,
                    "id": machine.id,
                }
            )
        )
    else:
        typer.echo(f"{machine.name} is {machine.state} · Docker · Ubuntu 24.04")
        typer.echo(f"Open a shell: docker exec -it {machine.name} bash")


def _guide_machine_create() -> str | None:
    typer.echo("Create a machine")
    typer.echo(
        "A machine is a Linux environment for running tools and experimenting "
        "with agents."
    )
    typer.echo("\nBackend   Docker · Run an Ubuntu container on your Docker engine")
    name = typer.prompt(
        "Name", default=suggest_docker_machine_name(), value_proc=_machine_name
    )
    typer.echo(f"\nCreate {name}?")
    typer.echo("  Image       Ubuntu 24.04")
    typer.echo("  Files       Kept when stopped. Removed when the machine is deleted.")
    if not typer.confirm("Create this machine?", default=False):
        typer.echo("Cancelled.")
        return None
    typer.echo(f"Starting {name}…")
    return name


def _print_diagnostics(info: RuntimeInfo) -> None:
    console = Console(
        highlight=False,
        color_system=None if "NO_COLOR" in os.environ else "auto",
    )
    table = Table.grid(padding=(0, 2))
    for label, value in (
        ("asb", info.asb),
        ("Python", info.python),
        ("OS", info.os),
        ("Architecture", info.arch),
    ):
        table.add_row(label, value)
    console.print("asb diagnostics", style="bold cyan")
    console.print(table)
