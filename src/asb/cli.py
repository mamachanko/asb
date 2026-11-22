import json
import os
import re
from dataclasses import asdict
from enum import StrEnum
from importlib.metadata import version
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from asb.diagnostics import RuntimeInfo, probe_runtime
from asb.machine import MachineError, create_docker_machine

app = typer.Typer(
    help="Agent sandboxes. Start with 'asb doctor' to inspect the current runtime.",
    context_settings={"help_option_names": ["-h", "--help"]},
)
machine_app = typer.Typer(help="Create disposable machines.")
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


def _machine_name(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]+", value):
        raise typer.BadParameter(
            "Use a Docker name with at least two characters that starts with a "
            "letter or digit and contains "
            "only letters, digits, underscores, periods, and hyphens."
        )
    return value


@machine_app.command("create")
def machine_create(
    name: Annotated[
        str, typer.Argument(help="Name of the machine.", callback=_machine_name)
    ],
    backend: Annotated[Backend, typer.Option("--backend", help="Machine backend.")],
) -> None:
    """Create or resume a machine and print its full ID."""
    try:
        container_id = create_docker_machine(name)
    except MachineError as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(code=1) from error
    typer.echo(container_id)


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
