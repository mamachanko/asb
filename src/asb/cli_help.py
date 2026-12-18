"""Shared, unboxed help for the public CLI."""

import os
from typing import ClassVar, override

import typer
from rich.cells import cell_len
from rich.console import Console
from rich.padding import Padding
from rich.table import Table
from rich.text import Text
from typer.core import TyperArgument, TyperCommand, TyperGroup

from asb.terminal_ui import output_size
from asb.theme import ACCENT, INFO, MUTED


class HelpGroup(TyperGroup):
    options_heading = "Options"
    option_summaries: ClassVar[dict[str, str]] = {}

    aliases: ClassVar[dict[str, str]] = {}

    @override
    def list_commands(self, ctx: typer.Context) -> list[str]:
        return [*super().list_commands(ctx), *self.aliases]

    @override
    def get_command(self, ctx: typer.Context, cmd_name: str):
        if cmd_name not in self.aliases:
            return super().get_command(ctx, cmd_name)
        group, _, name = self.aliases[cmd_name].partition(" ")
        command = super().get_command(ctx, group)
        if name and isinstance(command, TyperGroup):
            return command.get_command(ctx, name)
        return command

    @override
    def resolve_command(self, ctx: typer.Context, args: list[str]):
        name, command, rest = super().resolve_command(ctx, args)
        return self.aliases.get(name, name), command, rest

    def help_commands(self, ctx: typer.Context) -> list[tuple[str, str]]:
        return [
            (name, command.get_short_help_str(limit=100))
            for name in super().list_commands(ctx)
            if (command := self.get_command(ctx, name)) and not command.hidden
        ]

    @override
    def get_help(self, ctx: typer.Context) -> str:
        return _render_help(
            self,
            ctx,
            self.help_commands(ctx),
            self.options_heading,
            self.option_summaries,
        )


class HelpCommand(TyperCommand):
    @override
    def get_help(self, ctx: typer.Context) -> str:
        return _render_help(self, ctx, [], "Options", {})


def _render_help(
    command: TyperCommand | TyperGroup,
    ctx: typer.Context,
    commands: list[tuple[str, str]],
    options_heading: str,
    option_summaries: dict[str, str],
) -> str:
    console = Console(
        highlight=False,
        markup=False,
        emoji=False,
        width=output_size().columns,
        color_system=None if "NO_COLOR" in os.environ else "auto",
    )
    path = "asb" + ctx.command_path.removeprefix(ctx.find_root().command_path)
    usage = " ".join((path, *command.collect_usage_pieces(ctx)))
    summary, _, details = (command.help or "").partition("\n\n")
    arguments = []
    options = []
    for parameter in command.get_params(ctx):
        if record := parameter.get_help_record(ctx):
            label, description = record
            if parameter.name == "help":
                label = ", ".join(sorted(parameter.opts, key=len))
                description = "Show this help"
            entries = arguments if isinstance(parameter, TyperArgument) else options
            entries.append((label, option_summaries.get(label, description)))

    with console.capture() as capture:
        console.print(Text.assemble((path, f"bold {ACCENT}"), f"  {summary}"))
        console.print(Text.assemble(("Usage:", "bold yellow"), (f" {usage}", MUTED)))
        if details:
            console.print()
            console.print(Text(details))
        for heading, entries in (
            ("Commands", commands),
            (
                "Aliases",
                list(command.aliases.items()) if isinstance(command, HelpGroup) else [],
            ),
            ("Arguments", arguments),
            (options_heading, options),
        ):
            if entries:
                console.print()
                _print_section(console, heading, entries)
    return "\n".join(line.rstrip() for line in capture.get().splitlines())


def _print_section(
    console: Console, heading: str, entries: list[tuple[str, str]]
) -> None:
    console.print(heading, style=f"bold {ACCENT}")
    width = max(cell_len(label) for label, _ in entries)
    if console.width < width + 32:
        for label, description in entries:
            indent = min(2, max(0, console.width - cell_len(label)))
            console.print(
                " " * indent + label,
                style=f"bold {INFO}",
                soft_wrap=heading == "Commands",
            )
            console.print(Padding(Text(description, style=MUTED), (0, 0, 0, 4)))
        return

    table = Table.grid(padding=0)
    table.add_column(width=width + 4, style=f"bold {INFO}")
    table.add_column()
    for label, description in entries:
        table.add_row(f"  {label}", description)
    console.print(table)
