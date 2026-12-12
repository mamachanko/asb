import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum

import typer
from rich.console import Console
from rich.text import Text

from asb.hetzner import Offer, cloud_token, load_catalog
from asb.machine import MachineError
from asb.terminal_ui import (
    Click,
    TypedText,
    bracketed_paste,
    draw_frame,
    interactive_screen,
    output_size,
    read_event,
)

_MENU_FOOTER = "↑ ↓ move · Enter or click select · Esc back"
_INSTALL_DOCS = "https://opentofu.org/docs/intro/install/"
_PURPLE, _CYAN, _GREEN = "#c5a1ff", "#65d8ff", "#9ae79e"
_INK, _MUTED, _SELECTION = "#e9f4f4", "#9bb6bd", "#152b33"


class Backend(StrEnum):
    docker = "docker"
    hetzner = "hetzner"


@dataclass(frozen=True)
class HetznerPreparation:
    token: str
    offers: list[Offer]


def _wrapped_detail(
    console: Console, detail: Sequence[str | Text], size: os.terminal_size
) -> list[Text]:
    return [
        line
        for paragraph in detail
        for line in (
            Text(paragraph, _MUTED) if isinstance(paragraph, str) else paragraph
        ).wrap(console, size.columns, overflow="fold")
    ]


def choose_menu(
    title: str,
    choices: Sequence[str],
    *,
    selected: int = 0,
    detail: Sequence[str | Text] = (),
    footer: str = _MENU_FOOTER,
) -> int | None:
    console = Console(force_terminal=True)
    try:
        with interactive_screen() as fd:
            while True:
                size = output_size()
                minimum_choices = min(len(choices), 3)
                detail_height = max(0, size.lines - 4 - minimum_choices)
                notes = _wrapped_detail(console, detail, size)[:detail_height]
                lines = [Text(title, f"bold {_PURPLE}"), *notes, Text()]
                first_row = len(lines) + 1
                visible = max(1, size.lines - len(lines) - 2)
                first = min(
                    max(0, selected - visible // 2), max(0, len(choices) - visible)
                )
                rows = choices[first : first + visible]
                row_width = min(
                    size.columns, max(Text(label).cell_len for label in rows) + 6
                )
                for index, label in enumerate(rows, first):
                    active = index == selected
                    marker = "▸" if active else " "
                    tone = f"bold {_GREEN} on {_SELECTION}" if active else _INK
                    line = Text(f"  {marker} {label}", tone)
                    line.pad_right(max(0, row_width - line.cell_len))
                    lines.append(line)
                draw_frame(console, [*lines, Text(), Text(footer, _CYAN)], size)
                event = read_event(fd)
                if event == "cancel":
                    return None
                if event == "activate":
                    return selected
                if isinstance(event, Click) and first_row <= event.y < first_row + len(
                    rows
                ):
                    return first + event.y - first_row
                if event in ("up", "previous"):
                    selected = max(0, selected - 1)
                if event in ("down", "next"):
                    selected = min(len(choices) - 1, selected + 1)
    except KeyboardInterrupt:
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
                entry = Text("  ▸ ", f"bold {_GREEN}")
                marked = f"{_CYAN} on black reverse"
                if selected:
                    entry.append(value, style=marked)
                else:
                    entry.append(value[:cursor], style=_INK)
                    entry.append(value[cursor : cursor + 1] or " ", marked)
                    entry.append(value[cursor + 1 :], style=_INK)
                lines = [Text(title, f"bold {_PURPLE}"), *notes, Text(), entry]
                if error:
                    lines.append(Text(error, "red"))
                edit_keys = (
                    "Type to replace · ← → edit"
                    if selected
                    else "← → move · Backspace edit"
                )
                lines.extend(
                    (Text(), Text(f"{edit_keys} · Enter confirm · Esc back", _CYAN))
                )
                draw_frame(console, lines, size)
                event = read_event(fd, text=True)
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
        return None


def choose_backend(*, visual: bool) -> Backend | None:
    title = "Where should this machine run?"
    labels = (
        "Hetzner Cloud · billable VPS",
        "Docker · container on the selected Docker engine",
    )
    values = (Backend.hetzner, Backend.docker)
    if visual:
        choice = choose_menu(
            title, labels, footer="↑ ↓ move · Enter or click select · Esc cancel"
        )
        return values[choice] if choice is not None else None

    def parse_backend(value: str) -> Backend:
        try:
            return Backend(value.strip().lower())
        except ValueError as error:
            raise typer.BadParameter("Choose hetzner or docker.") from error

    for backend, label in zip(values, labels, strict=True):
        typer.echo(f"  {backend.value:<9}{label}")
    return typer.prompt(title, default=Backend.hetzner.value, value_proc=parse_backend)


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
            [Text("Installing OpenTofu with Homebrew…", f"bold {_PURPLE}")],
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
    *, visual: bool, return_to_runtime: bool
) -> HetznerPreparation | None:
    install_status = ""
    while True:
        token_error = ""
        try:
            token = cloud_token()
        except MachineError as error:
            token = None
            token_error = str(error)
        tofu = shutil.which("tofu")
        if token is not None and tofu is not None:
            if visual:
                draw_frame(
                    Console(force_terminal=True),
                    [Text("Checking Hetzner Cloud access…", f"bold {_PURPLE}")],
                    output_size(),
                )
            return HetznerPreparation(token, load_catalog(token))
        detail = []
        if token_error:
            if visual:
                detail.extend(
                    (
                        "HCLOUD_TOKEN is missing. In Hetzner Console, open the project "
                        "and go to Security → API Tokens.",
                        "Export a read-write HCLOUD_TOKEN and rerun ASB. "
                        "This session cannot see new shell exports.",
                    )
                )
            else:
                detail.extend((token_error, "Export HCLOUD_TOKEN and rerun ASB."))
        if tofu is None:
            detail.extend(
                ("OpenTofu is missing from PATH.", _install_hint(), _INSTALL_DOCS)
            )
        if not visual:
            raise MachineError("\n".join(detail))
        if install_status:
            detail.append(install_status)
        choices = [
            "Recheck prerequisites",
            "Back to runtimes" if return_to_runtime else "Cancel",
        ]
        brew = shutil.which("brew") if tofu is None else None
        if brew is not None:
            choices.append("Install OpenTofu with Homebrew")
        choice = choose_menu("Hetzner Cloud prerequisites", choices, detail=detail)
        if choice in (None, 1):
            return None
        if choice == 2 and brew is not None:
            install_status = _install_with_homebrew(brew)
