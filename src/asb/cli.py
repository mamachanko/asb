import json
import os
import sys
from dataclasses import asdict
from importlib.metadata import version
from typing import Annotated, ClassVar, override

import typer
from rich.console import Console
from rich.table import Table

from asb.cli_help import HelpCommand, HelpGroup
from asb.diagnostics import RuntimeInfo, probe_runtime
from asb.machine_cli import machine_app
from asb.machine_recovery import asb_command
from asb.openclaw_cli import openclaw_app


class _RootGroup(HelpGroup):
    """Offer the two common entry points before shell integration options."""

    options_heading = "Global options"
    option_summaries: ClassVar[dict[str, str]] = {
        "--version": "Show the installed version",
        "--install-completion": "Install shell completion",
        "--show-completion": "Print the completion script",
    }

    @override
    def help_commands(self, ctx: typer.Context) -> list[tuple[str, str]]:
        return [
            (asb_command(name), summary) for name, summary in super().help_commands(ctx)
        ] + [(asb_command("machine", "create"), "Create a machine")]


app = typer.Typer(
    cls=_RootGroup,
    help="Create and manage machines for agents on Docker or Hetzner Cloud.",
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
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
        if not interactive:
            typer.echo("A command is required.", err=True)
        typer.echo(ctx.get_help(), err=not interactive)
        raise typer.Exit(0 if interactive else 2)


@app.command(cls=HelpCommand, hidden=True)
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
