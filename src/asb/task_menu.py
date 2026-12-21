"""Run tasks below the shell prompt, keeping results in scrollback."""

from collections.abc import Callable
from dataclasses import dataclass

import typer
from rich.console import Console
from rich.text import Text

from asb.create_runtime import choose_menu
from asb.machine_recovery import asb_command
from asb.terminal_ui import return_to_menu, supports_interactive_screen
from asb.theme import INFO


@dataclass(frozen=True)
class Task:
    label: str
    command: str
    run: Callable[[], None]

    @property
    def shortcut(self) -> str:
        return asb_command() + self.command.removeprefix("asb")


class BackToMenu(typer.Exit):
    """Return to a calling menu, or exit a direct command successfully."""


class ExitMenu(typer.Exit):
    """Leave all calling menus after choosing Exit on a report."""


def _choose(title: str, tasks: tuple[Task, ...], selected: int) -> int | None:
    if supports_interactive_screen():
        return choose_menu(
            title,
            [task.label for task in tasks],
            shortcuts=[(task.shortcut, task.command) for task in tasks],
            selected=selected,
            cancel_label="Exit",
        )
    typer.echo(title)
    for index, task in enumerate(tasks, 1):
        typer.echo(f"  {index}. {task.label}  {task.shortcut}")
    typer.echo("  0. Exit")
    while True:
        choice = typer.prompt("Choice", type=int)
        if choice == 0:
            return None
        if 1 <= choice <= len(tasks):
            return choice - 1
        typer.echo("Choose a listed number.")


def run_tasks(title: str, tasks: tuple[Task, ...]) -> None:
    selected = 0
    while True:
        choice = _choose(title, tasks, selected)
        if choice is None:
            return
        selected = choice
        if supports_interactive_screen():
            Console().print(Text(f"  ▸ {tasks[choice].shortcut}", INFO), soft_wrap=True)
        try:
            tasks[choice].run()
        except BackToMenu:
            continue
        except ExitMenu:
            raise
        except typer.Exit as exit:
            if exit.exit_code == 130:
                raise
        if not return_to_menu(title):
            return
