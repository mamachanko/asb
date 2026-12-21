import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum

import typer
from rich.cells import cell_len
from rich.console import Console
from rich.text import Text

from asb.hetzner import Offer, cloud_token, load_catalog
from asb.machine import MachineError
from asb.terminal_ui import (
    Click,
    TypedText,
    bracketed_paste,
    clear_screen_input,
    current_screen_fd,
    draw_frame,
    interactive_screen,
    output_size,
    read_frame_event,
)
from asb.theme import ACCENT, GOOD, INFO, INK, MUTED, SELECTION, heading, hints

_INSTALL_DOCS = "https://opentofu.org/docs/intro/install/"


class CancelCreation(Exception):
    """Leave the guide immediately, even when there are earlier prompts."""


class Backend(StrEnum):
    docker = "docker"
    hetzner = "hetzner"


@dataclass(frozen=True)
class HetznerPreparation:
    token: str
    offers: list[Offer] | None


def _wrapped_detail(
    console: Console, detail: Sequence[str | Text], size: os.terminal_size
) -> list[Text]:
    return [
        line
        for paragraph in detail
        for line in (
            Text(paragraph, MUTED) if isinstance(paragraph, str) else paragraph
        ).wrap(console, size.columns, overflow="fold")
    ]


def choose_menu(
    title: str,
    choices: Sequence[str],
    *,
    selected: int = 0,
    detail: Sequence[str | Text] = (),
    cancel_label: str = "Back",
    require_detail: bool = False,
    cancel_on_row: bool = False,
    shortcuts: Sequence[tuple[str, str]] = (),
) -> int | None:
    console = Console(force_terminal=True)
    if cancel_on_row:
        choices = [
            f"[Esc] {label}" if label == cancel_label else label for label in choices
        ]
    try:
        with interactive_screen() as fd:
            fresh = True
            while True:
                size = output_size()
                minimum_choices = min(len(choices), 3)
                detail_height = max(0, size.lines - 5 - minimum_choices)
                notes = _wrapped_detail(console, detail, size)
                if require_detail and len(notes) > detail_height:
                    notes = [note for note in notes if note]
                details_hidden = require_detail and (
                    len(notes) > detail_height or heading(title).cell_len > size.columns
                )
                label_width = max(map(cell_len, choices))
                tasks_hidden = shortcuts and (
                    size.lines < 6 or label_width + 4 > size.columns
                )
                if details_hidden or tasks_hidden:
                    fresh = True
                    prompt = [
                        Text("Resize the terminal to continue."),
                        hints(("Esc", cancel_label)),
                    ]
                    draw_frame(console, prompt[: max(1, size.lines - 1)], size)
                    if read_frame_event(fd, size) == "cancel":
                        return None
                    continue
                lines = [heading(title), *notes[:detail_height], Text()]
                first_row = len(lines) + 1
                visible = max(1, size.lines - len(lines) - 3)
                first = min(
                    max(0, selected - visible // 2), max(0, len(choices) - visible)
                )
                rows = choices[first : first + visible]
                if shortcuts:
                    width = label_width + 3
                    labeled = []
                    for index, label in enumerate(rows, first):
                        for command in shortcuts[index]:
                            if width + cell_len(command) + 4 <= size.columns:
                                label += " " * (width - cell_len(label)) + command
                                break
                        labeled.append(label)
                    rows = labeled
                row_width = min(
                    size.columns, max(Text(label).cell_len for label in rows) + 6
                )
                for index, label in enumerate(rows, first):
                    active = index == selected
                    marker = "▸" if active else " "
                    tone = f"bold {GOOD} on {SELECTION}" if active else INK
                    line = Text(f"  {marker} {label}", tone)
                    line.pad_right(max(0, row_width - line.cell_len))
                    lines.append(line)
                cancel = () if cancel_on_row else (("Esc", cancel_label),)
                footer = hints(("↑↓", "Move"), ("Enter", "Select"), *cancel)
                if footer.cell_len > size.columns:
                    footer = hints(("Enter", "Select"), *cancel)
                if fresh:
                    clear_screen_input(fd)
                    fresh = False
                draw_frame(console, [*lines, Text(), footer], size)
                event = read_frame_event(fd, size)
                if event == "cancel":
                    return None
                if event == "activate":
                    return selected
                if (
                    isinstance(event, Click)
                    and event.x <= row_width
                    and first_row <= event.y < first_row + len(rows)
                ):
                    return first + event.y - first_row
                if event in ("up", "previous"):
                    selected = max(0, selected - 1)
                if event in ("down", "next"):
                    selected = min(len(choices) - 1, selected + 1)
    except KeyboardInterrupt:
        if current_screen_fd() is not None:
            raise
        return None


def prompt_value(
    title: str,
    *,
    default: str = "",
    detail: Sequence[str] = (),
    validate: Callable[[str], str] | None = None,
) -> str | None:
    console = Console(force_terminal=True)
    value = default
    cursor = len(value)
    selected = bool(value)
    error = ""
    try:
        with interactive_screen() as fd, bracketed_paste():
            while True:
                size = output_size()
                notes = _wrapped_detail(console, detail, size)[: max(0, size.lines - 7)]
                entry = Text("  ▸ ", f"bold {GOOD}")
                marked = f"{INFO} on black reverse"
                if selected:
                    entry.append(value, style=marked)
                else:
                    before = value[:cursor]
                    room = max(0, size.columns - entry.cell_len - 3)
                    if cell_len(before) > room:
                        entry.append("…", MUTED)
                        before = before[-room:] if room else ""
                        while cell_len(before) > room:
                            before = before[1:]
                    entry.append(before, style=INK)
                    entry.append(value[cursor : cursor + 1] or " ", marked)
                    entry.append(value[cursor + 1 :], style=INK)
                lines = [heading(title), *notes, Text(), entry]
                if error:
                    lines.append(Text(error, "red"))
                keys = hints(("Enter", "Confirm"), ("Esc", "Back"))
                if size.lines >= 9:
                    lines.append(
                        Text(
                            "    Type to replace · ← → Edit"
                            if selected
                            else "    ← → Move cursor · Backspace to delete",
                            MUTED,
                        )
                    )
                lines.extend((Text(), keys))
                draw_frame(console, lines, size)
                event = read_frame_event(fd, size, text=True)
                if event == "cancel":
                    return None
                if event == "activate":
                    try:
                        return validate(value) if validate else value
                    except (MachineError, typer.BadParameter) as invalid:
                        error = str(invalid)
                elif event in ("left", "right"):
                    direction = -1 if event == "left" else 1
                    cursor = max(0, min(cursor + direction, len(value)))
                    selected = False
                elif event == "backspace" and cursor:
                    value = value[: cursor - 1] + value[cursor:]
                    cursor -= 1
                    selected = False
                    error = ""
                elif isinstance(event, TypedText):
                    if selected:
                        value = ""
                        cursor = 0
                        selected = False
                    value = value[:cursor] + event.value + value[cursor:]
                    cursor += len(event.value)
                    error = ""
    except KeyboardInterrupt:
        if current_screen_fd() is not None:
            raise
        return None


def choose_backend(*, visual: bool, selected: Backend) -> Backend | None:
    title = "Where should this machine run?"
    labels = (
        "Hetzner Cloud · billable VPS",
        "Docker · container on the selected Docker engine",
    )
    values = (Backend.hetzner, Backend.docker)
    if visual:
        choice = choose_menu(
            title, labels, cancel_label="Cancel", selected=values.index(selected)
        )
        return values[choice] if choice is not None else None

    def parse_backend(value: str) -> Backend | None:
        if value.strip().lower() in {"q", "cancel"}:
            return None
        try:
            return Backend(value.strip().lower())
        except ValueError as error:
            raise typer.BadParameter("Choose hetzner or docker.") from error

    for backend, label in zip(values, labels, strict=True):
        typer.echo(f"  {backend.value:<9}{label}")
    typer.echo("  q        Cancel")
    return typer.prompt(title, default=selected.value, value_proc=parse_backend)


def confirm_step(question: str) -> bool:
    typer.echo("Enter b to go back or n to cancel.")
    while True:
        reply = typer.prompt(question + " [Y/n]", default="y", show_default=False)
        match reply.strip().lower():
            case "y" | "yes":
                return True
            case "n" | "no" | "q" | "cancel":
                raise CancelCreation
            case "b" | "back":
                return False


def _install_hint() -> str:
    if sys.platform == "darwin":
        return "On macOS, run brew install opentofu or use the standalone release."
    if sys.platform.startswith("linux"):
        return "On Linux, follow the package instructions for your distribution."
    if sys.platform == "win32":
        return "On Windows, run winget install --exact --id=OpenTofu.Tofu."
    return "Use an OpenTofu package or standalone release for your platform."


def _install_with_homebrew(brew: str) -> str:
    with interactive_screen():
        draw_frame(
            Console(force_terminal=True),
            [Text("Installing OpenTofu with Homebrew…", f"bold {ACCENT}")],
            output_size(),
        )
        try:
            result = subprocess.run(
                [brew, "install", "opentofu"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env={
                    key: value
                    for key, value in os.environ.items()
                    if key != "HCLOUD_TOKEN"
                },
            )
        except OSError:
            return "Could not start Homebrew. Run brew install opentofu in your shell."
    if result.returncode:
        return "Homebrew reported an error. Run brew install opentofu in your shell."
    return "Homebrew finished. If tofu is still missing, check your shell's PATH."


def preflight_hetzner(
    *, terminal: bool, visual: bool, return_to_runtime: bool, retry_command: str
) -> HetznerPreparation | None:
    try:
        token = cloud_token()
    except MachineError as error:
        access = "read-write" if terminal else "read-only"
        if not terminal:
            retry_command += " </dev/null"
        raise MachineError(
            "HCLOUD_TOKEN is missing. In Hetzner Console, open the intended project "
            "and go to Security → API Tokens.\n"
            f"Export a {access} HCLOUD_TOKEN in this shell.\n"
            f"Retry with: {retry_command}"
        ) from error

    if not terminal:
        return HetznerPreparation(token, None)

    install_status = ""
    while shutil.which("tofu") is None:
        detail = ["OpenTofu is missing from PATH.", _install_hint(), _INSTALL_DOCS]
        if not visual:
            raise MachineError("\n".join(detail))
        if install_status:
            detail.append(install_status)
        choices = [
            "Recheck prerequisites",
            "Back to runtimes" if return_to_runtime else "Cancel",
        ]
        brew = shutil.which("brew")
        if brew is not None:
            choices.append("Install OpenTofu with Homebrew")
        choice = choose_menu("Hetzner Cloud prerequisites", choices, detail=detail)
        if choice in (None, 1):
            return None
        if choice == 2 and brew is not None:
            install_status = _install_with_homebrew(brew)

    if visual:
        draw_frame(
            Console(force_terminal=True),
            [Text("Checking Hetzner Cloud access…", f"bold {ACCENT}")],
            output_size(),
        )
    return HetznerPreparation(token, load_catalog(token))
