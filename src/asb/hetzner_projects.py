import os

import typer

from asb.create_runtime import choose_menu, prompt_value
from asb.machine import Inventory, MachineError
from asb.terminal_ui import supports_interactive_screen

_TITLE = "Hetzner Cloud project"
_MANUAL = "Enter a project name…"
_GUIDANCE = (
    "Use the name shown at https://console.hetzner.com/projects.",
    "Hetzner charges the project that issued HCLOUD_TOKEN. Confirm it at review.",
)


def _project_name(value: str) -> str:
    project = value.strip()
    if not project or not project.isprintable():
        raise typer.BadParameter("Enter the project name shown in Hetzner Console.")
    return project


def select_project(inventory: Inventory, *, terminal: bool) -> str | None:
    configured = os.environ.get("HCLOUD_PROJECT", "").strip()
    if not terminal:
        if not configured:
            raise MachineError(
                "Set HCLOUD_PROJECT to the project name shown in Hetzner Console."
            )
        return configured

    visual = supports_interactive_screen()
    if configured and not visual:
        return configured

    known = {
        record.context for record in inventory.records() if record.backend == "hetzner"
    }
    projects = list(dict.fromkeys(filter(None, (configured, *sorted(known)))))
    labels = [
        f"{project} (HCLOUD_PROJECT)" if project == configured else project
        for project in projects
    ]
    if visual:
        while True:
            if projects:
                choice = choose_menu(_TITLE, [*labels, _MANUAL], detail=_GUIDANCE)
                if choice is None:
                    return None
                if choice < len(projects):
                    return projects[choice]
            name = prompt_value(
                f"{_TITLE} name", detail=_GUIDANCE, validate=_project_name
            )
            if name is not None or not projects:
                return name

    if projects:
        for index, label in enumerate([*labels, _MANUAL], 1):
            typer.echo(f"  {index}. {label}")
        while True:
            index = typer.prompt(_TITLE, default=1)
            if 1 <= index <= len(projects):
                return projects[index - 1]
            if index == len(projects) + 1:
                break
            typer.echo(f"Choose a number from 1 to {len(projects) + 1}.", err=True)
    return typer.prompt(
        "Hetzner Cloud project name from the Console", value_proc=_project_name
    )
