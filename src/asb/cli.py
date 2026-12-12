import json
import os
from dataclasses import asdict
from importlib.metadata import version
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from asb.diagnostics import RuntimeInfo, probe_runtime
from asb.machine_cli import machine_app, require_command
from asb.openclaw_cli import openclaw_app

app = typer.Typer(
    help="Agent sandboxes.",
    context_settings={"help_option_names": ["-h", "--help"]},
)

app.add_typer(machine_app, name="machine")
app.add_typer(openclaw_app, name="openclaw", hidden=True)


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
    """Show the installed version or run a command."""
    if show_version:
        typer.echo(f"asb {version('asb')}")
        raise typer.Exit()
    if ctx.invoked_subcommand is None:
        require_command(ctx, "machine", "create")


@app.command(hidden=True)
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
