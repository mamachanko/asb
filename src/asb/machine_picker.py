"""Choose a local machine in the calling terminal."""

import os
import select
import sys
import time
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass

import typer
from rich.cells import cell_len
from rich.console import Console
from rich.text import Text

from asb.machine import Inventory, MachineError, MachineRecord, SelectionChanged
from asb.machine_review import machine_location
from asb.terminal_ui import (
    Click,
    TypedText,
    bracketed_paste,
    clear_screen_input,
    draw_frame,
    inline_height,
    interactive_screen,
    mouse_enabled,
    output_size,
    read_frame_event,
    supports_interactive_screen,
)
from asb.theme import DANGER, GOOD, INK, WARN, button, heading, hints
from asb.waiting import WaitIndicator


@dataclass(frozen=True)
class MachineChoice:
    record: MachineRecord | None
    detail: str = ""
    unavailable: str = ""
    failed: bool = False
    pending: bool = False
    alternative: str = ""

    @property
    def identity(self) -> str:
        record = self.record
        if record is None:
            return self.unavailable
        backend = record.backend.capitalize()
        return f"{record.name} · {backend} · {machine_location(record)}"

    @property
    def label(self) -> str:
        if self.record is None:
            return self.unavailable
        name = self.identity
        reason = self.unavailable or self.detail
        return f"{name} · {reason}" if reason else name

    @property
    def key(self) -> str:
        return self.record.id if self.record else self.unavailable


type LoadChoices = Callable[[], list[MachineChoice]]


@dataclass
class MachinePicker:
    title: str
    action: str
    query: str = ""
    selected_id: str | None = None
    show_all: bool = False
    inventory_id: str | None = None
    destructive: bool = False
    require_detail: bool = False
    poll: LoadChoices | None = None
    chose_alternative: bool = False
    empty: str = ""
    activity: WaitIndicator | None = None

    def pick(
        self,
        inventory: Inventory,
        load: LoadChoices,
        *,
        allow_sole: bool = False,
        visual: bool = True,
        changed: bool = False,
        recheck: Callable[[MachineRecord], MachineRecord] | None = None,
        initial: list[MachineChoice] | None = None,
    ) -> MachineRecord | None:
        try:
            if self.inventory_id is None:
                self.inventory_id = inventory.identity()

            def refresh():
                if inventory.identity() != self.inventory_id:
                    raise MachineError("Inventory identity changed.")
                return load()

            choices = refresh() if initial is None else initial
            if changed:
                self.selected_id = None
            while True:
                self.chose_alternative = False
                eligible = [row for row in choices if not row.unavailable]
                if (
                    allow_sole
                    and not self.destructive
                    and not changed
                    and len(eligible) == 1
                    and not any(row.failed for row in choices)
                ):
                    self.selected_id = None
                    chosen = eligible[0].record
                elif visual and supports_interactive_screen():
                    chosen = self._screen(choices, refresh, changed)
                else:
                    if changed:
                        typer.echo("Selection changed. Choose a machine again.")
                    chosen = self._text(choices, refresh)
                if chosen is None:
                    return None
                if chosen.inventory_id != self.inventory_id:
                    raise MachineError("Inventory identity changed.")
                try:
                    return (recheck or inventory.recheck)(chosen)
                except SelectionChanged:
                    choices = refresh()
                    changed = True
                    self.selected_id = None
        except (typer.Abort, KeyboardInterrupt):
            return None

    def _text(
        self, choices: list[MachineChoice], load: LoadChoices
    ) -> MachineRecord | None:
        while True:
            if self.destructive:
                if os.name == "posix" and sys.stdin.isatty():
                    clear_screen_input(sys.stdin.fileno())
                typer.echo(f"{self.action} — choosing a machine skips review.")
            options = []
            seen = set()
            if any(row.pending for row in choices):
                typer.echo("Checking machines…  0. Cancel")
            while True:
                for row in choices:
                    if row.pending or row.key in seen:
                        continue
                    seen.add(row.key)
                    if row.unavailable:
                        typer.echo(f"  Unavailable: {row.label}")
                        continue
                    options.append((row, False))
                    typer.echo(f"  {len(options)}. {row.label}")
                    if row.alternative:
                        options.append((row, True))
                        typer.echo(f"  {len(options)}. {row.alternative} · {row.label}")
                if not self.poll or not any(row.pending for row in choices):
                    break
                if sys.stdin.isatty():
                    if select.select([sys.stdin], [], [], 0.1)[0]:
                        break
                else:
                    time.sleep(0.1)
                choices = self.poll()
            if (
                self.empty
                and not options
                and not any(row.failed or row.pending for row in choices)
            ):
                typer.echo(self.empty)
            retry = len(options) + 1
            typer.echo(f"  {retry}. Retry")
            typer.echo("  0. Cancel")
            answer = typer.prompt("Machine", type=int)
            if answer == 0:
                return None
            if answer == retry:
                choices = load()
            elif 1 <= answer <= len(options):
                chosen, self.chose_alternative = options[answer - 1]
                self.selected_id = chosen.key
                return chosen.record

    def _visible(self, choices: list[MachineChoice]) -> list[MachineChoice]:
        return [
            item
            for item in choices
            if (self.show_all or not item.unavailable)
            and self.query.casefold() in item.label.casefold()
        ]

    def _read(
        self,
        console: Console,
        fd: int,
        rows: list[MachineChoice],
        selected: int,
        focus: int,
        actions: dict[str, str],
        failed: int,
        pending: int,
        changed: bool,
        clicked: bool,
    ):
        size = output_size()
        if size.columns < 32 or size.lines < 9 + int(changed) + int(self.destructive):
            draw_frame(console, [Text("Resize terminal · Esc cancels", WARN)], size)
            return "cancel" if read_frame_event(fd, size) == "cancel" else None
        lines = [heading(self.title), Text(f"Filter: {self.query}")]
        if changed:
            lines.append(Text("Selection changed. Choose a machine again.", WARN))
        if self.destructive:
            hint = "Move then Enter to delete."
            if mouse_enabled():
                hint = (
                    "To delete, click again."
                    if clicked
                    else "Move then Enter, or click twice."
                )
            lines.append(Text(hint, WARN))
        if pending:
            activity = self.activity.render() if self.activity else None
            lines.append(
                Text.assemble(
                    f"Pending: {pending} · ", activity or "Checking machines…"
                )
            )
        if failed:
            lines.append(Text(f"Could not check {failed} · [A] Show reasons", WARN))
        space = inline_height(size.lines) - len(lines) - 5
        split_reason = (
            self.require_detail
            and space >= 2
            and selected >= 0
            and rows[selected].record is not None
            and bool(rows[selected].unavailable)
            and cell_len(rows[selected].label) + 2 > size.columns
        )
        count = max(1, space - int(split_reason))
        first = min(max(0, selected - count // 2), max(0, len(rows) - count))
        hits = {}
        blocked = set()
        for index, row in enumerate(rows[first : first + count], first):
            active = index == selected
            required = row.label if self.require_detail else row.identity
            if (
                (self.require_detail or self.destructive)
                and not row.unavailable
                and cell_len(required) + 2 > size.columns
            ):
                blocked.add(index)
                marker = "▸ " if active else "  "
                lines.append(Text(f"{marker}Resize terminal · {row.label}", WARN))
                continue
            label = row.identity if active and split_reason else row.label
            line = Text(
                ("▸ " if active else "  ") + " ".join(label.splitlines()),
                style=WARN if row.unavailable else GOOD if active else INK,
            )
            lines.append(line)
            hits[len(lines)] = (line.cell_len, index)
            if active and split_reason:
                reason = " ".join(row.unavailable.splitlines())
                lines.append(Text(f"  {reason}", WARN))
        if not rows and not pending:
            if failed and not self.query:
                lines.append(Text("Checks incomplete. Retry to check again."))
            elif self.empty and not self.query:
                lines.append(Text(self.empty))
            else:
                lines.append(Text("No matching machines."))
        bar = Text()
        buttons = []
        for i, label in enumerate(actions.values()):
            start = bar.cell_len + 1
            color = DANGER if self.destructive and i == 0 else GOOD
            bar.append(button(("▸ " if focus == i else "") + label, focus == i, color))
            buttons.append((start, bar.cell_len))
            bar.append(" ")
        lines.append(bar)
        button_row = len(lines)
        lines.append(
            hints(
                ("A", "Eligible" if self.show_all else "All"),
                ("R", "Refresh"),
                ("Tab", "Actions"),
            )
        )
        lines.append(
            hints(
                ("↑↓", "Move"),
                ("Enter", "Select"),
                ("Esc", "Clear" if self.query else "Cancel"),
            )
        )
        draw_frame(console, lines, size)
        event = read_frame_event(fd, size, text=True, poll=bool(pending))
        if output_size() != size:
            return None
        if event == "activate":
            event = list(actions)[focus]
        elif isinstance(event, Click):
            if event.y in hits and event.x <= hits[event.y][0]:
                return rows[hits[event.y][1]]
            if event.y != button_row:
                return None
            for i, (start, end) in enumerate(buttons):
                if start <= event.x <= end:
                    if self.destructive and i == 0:
                        return None
                    event = list(actions)[i]
                    break
            else:
                return None
        if selected in blocked and event in ("select", "alternative"):
            return None
        return event

    def _screen(
        self, choices: list[MachineChoice], load: LoadChoices, changed: bool
    ) -> MachineRecord | None:
        console = Console()
        focus = 0
        clicked_id = None
        refreshing = None
        paste = bracketed_paste() if self.destructive else nullcontext()
        with interactive_screen() as fd, paste:
            size = output_size()
            if self.destructive:
                self.selected_id = None
                clear_screen_input(fd)
            while True:
                if self.destructive and output_size() != size:
                    size = output_size()
                    self.selected_id = clicked_id = None
                    clear_screen_input(fd)
                if self.poll and any(row.pending for row in choices):
                    choices = self.poll()
                rows = self._visible(choices)
                if refreshing and refreshing.key == self.selected_id:
                    current = next(
                        (row for row in choices if row.key == refreshing.key), None
                    )
                    if current is None or not current.pending:
                        if current != refreshing:
                            self.selected_id = None
                            changed = True
                            focus = 0
                        refreshing = None
                ids = [row.key for row in rows]
                if (
                    ids
                    and self.selected_id not in ids
                    and not changed
                    and not any(
                        row.key == self.selected_id and row.pending for row in choices
                    )
                    and not self.destructive
                ):
                    self.selected_id = ids[0]
                selected = (
                    ids.index(self.selected_id) if self.selected_id in ids else -1
                )
                failed = sum(row.failed for row in choices)
                actions = {"select": self.action}
                if selected >= 0 and rows[selected].alternative:
                    actions["alternative"] = rows[selected].alternative
                actions.update(refresh="Retry" if failed else "Refresh", close="Cancel")
                event = self._read(
                    console,
                    fd,
                    rows,
                    selected,
                    focus,
                    actions,
                    failed,
                    sum(row.pending for row in choices),
                    changed,
                    clicked_id is not None,
                )
                if self.destructive and output_size() != size:
                    continue
                if isinstance(event, MachineChoice):
                    self.selected_id = event.key
                    changed = False
                    focus = 0
                    if event.unavailable:
                        clicked_id = None
                        continue
                    if self.destructive and clicked_id != event.key:
                        clicked_id = event.key
                        clear_screen_input(fd)
                        continue
                    return event.record
                if event is None:
                    continue
                if clicked_id is not None:
                    self.selected_id = clicked_id = None
                    selected = -1
                if event == "close":
                    return None
                if (
                    event in ("select", "alternative")
                    and selected >= 0
                    and not rows[selected].unavailable
                ):
                    self.chose_alternative = event == "alternative"
                    return rows[selected].record
                if self.destructive and event not in ("up", "down"):
                    self.selected_id = None
                if event == "refresh" or event == TypedText("R"):
                    old = rows[selected].record if selected >= 0 else None
                    if self.poll and selected >= 0 and not rows[selected].pending:
                        refreshing = rows[selected]
                    choices = load()
                    if self.destructive:
                        clear_screen_input(fd)
                    if (
                        old
                        and not self.poll
                        and not any(
                            row.record
                            and row.record.same_target(old)
                            and not row.unavailable
                            for row in self._visible(choices)
                        )
                    ):
                        self.selected_id = None
                        changed = True
                    focus = 0
                elif isinstance(event, TypedText):
                    if event.value == "A":
                        self.show_all = not self.show_all
                    else:
                        self.query += event.value
                    focus = 0
                elif event == "cancel":
                    if not self.query:
                        return None
                    self.query = ""
                    focus = 0
                elif event == "backspace":
                    self.query = self.query[:-1]
                    focus = 0
                elif event in ("next", "previous"):
                    focus = (focus + (1 if event == "next" else -1)) % len(actions)
                elif event in ("up", "down") and ids:
                    changed = False
                    selected = max(0, selected) if event == "up" else selected
                    self.selected_id = ids[
                        (selected + (1 if event == "down" else -1)) % len(ids)
                    ]
                    focus = 0
                    if self.destructive:
                        clear_screen_input(fd)
