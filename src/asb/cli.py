import json
import os
import sys
from dataclasses import asdict
from importlib.metadata import version
from typing import Annotated, override

import typer
from rich.console import Console
from rich.padding import Padding
from rich.table import Table
from rich.text import Text
from typer.core import TyperGroup, TyperOption

from asb.diagnostics import RuntimeInfo, probe_runtime
from asb.machine_cli import machine_app
from asb.machine_recovery import asb_command
from asb.openclaw_cli import openclaw_app
from asb.terminal_ui import output_size
from asb.theme import ACCENT, INFO, MUTED


class _RootGroup(TyperGroup):
    """Offer the two common entry points before shell integration options."""

    @override
    def get_help(self, ctx) -> str:
        console = Console(
            highlight=False,
            markup=False,
            width=output_size().columns,
            color_system=None if "NO_COLOR" in os.environ else "auto",
        )
        with console.capture() as capture:
            console.print(Text.assemble(("asb  ", f"bold {ACCENT}"), self.help or ""))
            console.print("Usage: asb [OPTIONS] COMMAND [ARGS]...", style=MUTED)
            console.print()
            commands = [
                (asb_command(name), cmd.get_short_help_str())
                for name in self.list_commands(ctx)
                if (cmd := self.get_command(ctx, name)) and not cmd.hidden
            ]
            commands.append((asb_command("machine", "create"), "Create a machine"))
            summaries = {
                "--version": "Show the installed version",
                "--install-completion": "Install shell completion",
                "--show-completion": "Print the completion script",
                "--help": "Show this help",
            }
            options = [
                (
                    ", ".join(sorted(param.opts, key=len)),
                    next(
                        (summaries[o] for o in param.opts if o in summaries),
                        param.help or "",
                    ),
                )
                for param in self.get_params(ctx)
                if isinstance(param, TyperOption) and not param.hidden
            ]
            for title, entries in (("Commands", commands), ("Global options", options)):
                console.print(title, style=f"bold {ACCENT}")
                width = max(len(label) for label, _ in entries)
                for label, description in entries:
                    if console.width < width + 32:
                        indent = min(2, max(0, console.width - len(label)))
                        console.print(" " * indent + label, style=f"bold {INFO}")
                        console.print(
                            Padding(Text(description, style=MUTED), (0, 0, 0, 4))
                        )
                    else:
                        console.print(
                            Text.assemble(
                                (f"  {label:<{width}}  ", f"bold {INFO}"), description
                            )
                        )
                console.print()
        return capture.get().rstrip()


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
