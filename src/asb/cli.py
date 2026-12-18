import json
import os
import sys
from dataclasses import asdict
from importlib.metadata import version
from typing import Annotated, ClassVar, override

import typer
from rich.console import Console
from rich.table import Table

from asb import machine_cli
from asb.cli_help import HelpCommand, HelpGroup
from asb.diagnostics import RuntimeInfo, probe_runtime
from asb.machine_recovery import asb_command
from asb.openclaw_cli import openclaw_app, openclaw_tasks
from asb.task_menu import Task, run_tasks


class _RootGroup(HelpGroup):
    aliases: ClassVar[dict[str, str]] = {
        "m": "machine",
        "oc": "openclaw",
        "sh": "machine shell",
        "ls": "machine ls",
        "st": "machine status",
        "rm": "machine delete",
        "create": "machine create",
    }

    options_heading = "Global options"
    option_summaries: ClassVar[dict[str, str]] = {
        "-V, --version": "Show the installed version",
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
    help=(
        "Create and manage machines for agents on Docker or Hetzner Cloud."
        "\n\nRun asb without arguments in a terminal to choose a task."
    ),
    context_settings={"help_option_names": ["-h", "--help"]},
)

app.command("resume", cls=HelpCommand)(machine_cli.resume_setup)
app.add_typer(machine_cli.machine_app, name="machine")
app.add_typer(openclaw_app, name="openclaw")


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    show_version: Annotated[
        bool,
        typer.Option(
            "-V",
            "--version",
            help="Show the installed version and exit.",
            is_eager=True,
        ),
    ] = False,
) -> None:
    """Show the installed version or run a command."""
    if show_version:
        typer.echo(f"asb {version('asb')}")
        raise typer.Exit()
    if ctx.invoked_subcommand is None:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            typer.echo("A command is required.", err=True)
            typer.echo(ctx.get_help(), err=True)
            raise typer.Exit(2)
        run_tasks(
            "Home",
            (
                machine_cli.access_task(ctx),
                Task("Create a machine", "asb create", lambda: machine_cli.create(ctx)),
                Task(
                    "Resume machine setup",
                    "asb resume",
                    lambda: machine_cli.resume_setup(ctx),
                ),
                Task("Manage machines", "asb m", lambda: machine_cli.machines(ctx)),
                *openclaw_tasks(ctx),
                machine_cli.access_task(ctx, login=True),
                machine_cli.deletion_task(ctx),
            ),
        )


@app.command(cls=HelpCommand, hidden=True)
def doctor(
    json_output: Annotated[
        bool,
        typer.Option("-j", "--json", help="Print runtime facts as a JSON object."),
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
