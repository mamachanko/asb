"""Guided OpenClaw release choices in full-screen and text terminals."""

import typer
from rich.text import Text

from asb._guest_openclaw import exact_release
from asb.create_runtime import choose_menu, prompt_value
from asb.machine import MachineError
from asb.openclaw_releases import suggested_releases
from asb.terminal_ui import clear_screen_input, current_screen_fd
from asb.theme import GOOD
from asb.waiting import waiting


def gateway_ready(fd: int, machine: str, detail: str) -> str:
    clear_screen_input(fd)
    choice = choose_menu(
        "Install OpenClaw",
        ("Open agent shell", "View logs", "Finish"),
        detail=[
            machine,
            Text(),
            Text.assemble(("✓ ", GOOD), "OpenClaw gateway is ready"),
            detail,
        ],
        cancel_label="Finish",
        cancel_on_row=True,
        require_detail=True,
    )
    return {0: "shell", 1: "logs"}.get(choice, "finish")


def confirm_start(machine: str) -> bool:
    detail = (
        "Start the machine to inspect OpenClaw. "
        "Cancelling afterwards leaves it running."
    )
    if current_screen_fd() is not None:
        return (
            choose_menu(
                f"Start {machine}?",
                ("Cancel", "Start machine"),
                detail=[detail],
                require_detail=True,
                cancel_label="Cancel",
            )
            == 1
        )
    typer.echo(detail)
    return typer.confirm(f"Start {machine}?", default=False)


def _menu(
    title: str, choices: list[str], *, detail: str = "", cancel: str = "Cancel"
) -> int | None:
    if current_screen_fd() is not None:
        return choose_menu(
            title,
            choices,
            detail=detail.splitlines(),
            cancel_label=cancel,
            cancel_on_row=cancel in choices,
        )
    typer.echo(title, err=True)
    if detail:
        typer.echo(detail, err=True)
    for index, label in enumerate(choices, 1):
        typer.echo(f"  {index}. {label}", err=True)
    if cancel not in choices:
        typer.echo(f"  0. {cancel}", err=True)
    while True:
        choice = typer.prompt("Choice", default=1, err=True)
        if choice == 0:
            return None
        if 1 <= choice <= len(choices):
            return choice - 1
        typer.echo("Choose a listed number.", err=True)


def retry_release(machine: str, version: str, *, failure: str = "") -> str:
    action = _menu(
        f"OpenClaw installation incomplete on {machine}",
        [f"Retry {version}", "Choose another release", "Finish"],
        detail=failure,
        cancel="Finish",
    )
    if action in (None, 2):
        if failure and current_screen_fd() is not None:
            # The outer CLI reports this after restoring the calling terminal.
            raise MachineError(failure)
        raise typer.Exit(1 if failure else 0)
    return version if action == 0 else choose_release(machine)


def choose_release(machine: str) -> str:
    title = f"Choose an OpenClaw release for {machine}"
    manual = "Enter an exact version"
    while True:
        try:
            with waiting("Fetching OpenClaw releases from npm…"):
                stable, beta = suggested_releases()
            break
        except MachineError as error:
            while True:
                choice = _menu(title, ["Retry", manual], detail=str(error))
                if choice is None:
                    raise typer.Exit() from error
                if choice == 0:
                    break
                if version := _manual_release():
                    return version
    releases = [*stable]
    labels = [f"{stable[0]} · Latest stable", *stable[1:]]
    if beta:
        releases.append(beta)
        labels.append(f"{beta} · Latest beta")
    while True:
        choice = _menu(title, [*labels, manual])
        if choice is None:
            raise typer.Exit()
        if choice < len(releases):
            return releases[choice]
        if version := _manual_release():
            return version


def _manual_release() -> str | None:
    def validate(value: str) -> str:
        if not exact_release(value.strip()):
            raise typer.BadParameter("Enter an exact release such as 2026.11.12.")
        return value.strip()

    if current_screen_fd() is not None:
        return prompt_value("Exact OpenClaw version", validate=validate)
    while True:
        try:
            value = typer.prompt("Exact OpenClaw version (0 to go back)", err=True)
            if value == "0":
                return None
            return validate(value)
        except typer.BadParameter as error:
            typer.echo(str(error), err=True)
