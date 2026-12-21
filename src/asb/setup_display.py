"""Terminal feedback for machine setup and OpenClaw installation."""

import os
import sys
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass, field
from threading import Event, Lock, Thread
from typing import Literal

import typer
from rich.console import Console, Group
from rich.control import Control
from rich.live import Live
from rich.spinner import Spinner
from rich.text import Text

from asb.machine import MachineError, ProvisionError, SelectionChanged
from asb.setup_output import scrub_setup_detail
from asb.terminal_ui import (
    current_screen_fd,
    draw_frame,
    inline_height,
    keep_progress,
    output_size,
)
from asb.theme import GOOD, INFO, INK, MUTED, heading, hints

_Outcome = Literal["completed", "failed", "paused"]


@dataclass
class _Operation:
    label: str
    started: float
    polling: bool
    tail: deque[str] = field(default_factory=lambda: deque(maxlen=4))
    last_output: float | None = None
    observation: str | None = None
    ended: float | None = None
    outcome: _Outcome = "completed"

    def render(self, now: float, spinner: Spinner) -> Group:
        elapsed = int((now if self.ended is None else self.ended) - self.started)
        if self.ended is None:
            marker = spinner.render(now)
        elif self.outcome == "paused":
            marker = Text("Ⅱ", "yellow")
        elif self.outcome == "failed":
            marker = Text("✗", "red")
        else:
            marker = Text("✓", "green")
        header = Text.assemble(
            marker,
            (" " + self.label, "bold"),
            (f"  {elapsed // 60}:{elapsed % 60:02}", "dim"),
            no_wrap=True,
            overflow="ellipsis",
        )
        if self.ended is not None and self.outcome == "completed":
            return Group(header)
        details = list(self.tail)
        if self.ended is None and not self.polling:
            last = self.started if self.last_output is None else self.last_output
            if now - last >= 30:
                details.append(f"No new output for {int(now - last)}s")
        return Group(
            header,
            *(
                Text("  " + s, style="dim", no_wrap=True, overflow="ellipsis")
                for s in details
            ),
        )


class _SetupScreen:
    """Animate in the existing picker screen, without clearing it between ticks."""

    def __init__(
        self, console: Console, title: str, verbose: bool, retain_on: type[MachineError]
    ):
        self.retain_on = retain_on
        self.console = console
        self.title = title
        self.verbose = verbose
        self.spinner = Spinner("dots", style=INFO)
        self.active: _Operation | None = None
        self.confirmed: list[str] = []
        self.last_completed: str | None = None
        self.active_distance = 0
        self.last_size: os.terminal_size | None = None
        self.pending: deque[str] = deque(maxlen=32)
        self.activity: deque[str] = deque(maxlen=80)
        self.lock = Lock()
        self.stopped = Event()
        self.thread = Thread(
            target=copy_context().run, args=(self._animate,), daemon=True
        )

    def _animate(self) -> None:
        while not self.stopped.wait(0.1):
            with self.lock:
                self._refresh()

    def _refresh(self, *, changed: bool = False) -> None:
        if self.active is None:
            return
        size = output_size()
        if self.pending:
            self.activity.append(self.pending.popleft())
            changed = True
        if changed or size != self.last_size or size.lines == 1:
            draw_frame(self.console, self._rows(inline_height(size.lines)), size)
            self.last_size = size
        else:
            # During slow SSH calls only the active row needs a repaint.
            row = self._active_line()
            row.truncate(size.columns, overflow="ellipsis")
            with self.console:
                self.console.control(Control.move(y=-self.active_distance))
                self.console.print(row, end="", no_wrap=True)
                self.console.control(Control.move_to_column(0, y=self.active_distance))

    def _active_line(self) -> Text:
        assert self.active is not None
        now = self.console.get_time()
        elapsed = int(now - self.active.started)
        return Text.assemble(
            "  ",
            self.spinner.render(now),
            ("  " + self.active.label, f"bold {INK}"),
            (f"  {elapsed // 60}:{elapsed % 60:02}", MUTED),
        )

    def _verified_rows(self) -> list[Text]:
        return [
            Text.assemble(("  ✓  ", GOOD), (label, INK)) for label in self.confirmed
        ]

    def _rows(self, height: int) -> list[Text]:
        rows = []
        # Leave the bottom row free so a newline never scrolls the screen.
        space = max(1, height - 1)
        if space >= 4:
            rows.extend([heading(self.title), Text()])
        footer = [hints(("Ctrl+C", "Interrupt"))] if space >= 8 else []
        available = space - len(rows) - len(footer) - 1
        if available > 0:
            rows.extend(self._verified_rows()[-available:])
        if self.active is None:
            return rows
        active_row = len(rows)
        rows.append(self._active_line())
        room = space - len(rows) - len(footer)
        if room and self.activity:
            count = min(room, 80 if self.verbose else 12)
            for detail in list(self.activity)[-count:]:
                rows.append(Text.assemble(("  │  ", INFO), (detail, MUTED)))
        self.active_distance = len(rows) + len(footer) - active_row
        return [*rows, *footer]

    def step(self, label: str, *, polling: bool = False) -> None:
        with self.lock:
            if self.verbose and self.pending:
                # A fast operation can finish between two animation ticks.
                self.activity.extend(self.pending)
                self.pending.clear()
                self._refresh(changed=True)
            self.activity.clear()
            self.pending.clear()
            self.active = _Operation(label, self.console.get_time(), polling)
            self._refresh(changed=True)

    def output(self, line: str, *, immediate: bool = False) -> None:
        with self.lock:
            for detail in scrub_setup_detail(Text.from_ansi(line).plain).splitlines():
                if detail not in self.pending and detail not in self.activity:
                    self.pending.append(detail)
            if immediate:
                self._refresh(changed=True)

    def checked(self, result: str) -> None:
        self.output(result)

    def verified(self, result: str) -> None:
        with self.lock:
            if result not in self.confirmed:
                self.confirmed.append(result)
                self.last_size = None

    def complete(self, label: str) -> None:
        with self.lock:
            assert self.active is not None
            elapsed = int(self.console.get_time() - self.active.started)
            self.last_completed = label
            self.confirmed.append(f"{label}  {elapsed // 60}:{elapsed % 60:02}")
            self._clear_operation()

    def fail(self) -> None:
        with self.lock:
            self._clear_operation()

    def _clear_operation(self) -> None:
        self.active = None
        self.pending.clear()
        self.activity.clear()
        size = output_size()
        draw_frame(self.console, self._rows(inline_height(size.lines)), size)

    def __enter__(self) -> "_SetupScreen":
        self.thread.start()
        return self

    def __exit__(self, kind: object, error: object, traceback: object) -> None:
        self.stopped.set()
        self.thread.join()
        if isinstance(error, SelectionChanged):
            return
        if error is None or isinstance(error, (self.retain_on, KeyboardInterrupt)):
            keep_progress(self.console, self._verified_rows())


class _Display:
    def __init__(self, console: Console, verbose: bool):
        self.console = console
        self.verbose = verbose
        self.interactive = (
            console.is_interactive and sys.stdout.isatty() and not os.getenv("CI")
        )
        self.active: _Operation | None = None
        self.live: Live | None = None
        self.last_completed: str | None = None
        self.spinner = Spinner("dots", style="cyan")

    def render(self) -> Group:
        assert self.active is not None
        return self.active.render(self.console.get_time(), self.spinner)

    def step(self, label: str, *, polling: bool = False) -> None:
        self.finish()
        self.active = _Operation(label, self.console.get_time(), polling)
        if self.interactive:
            self.live = Live(
                console=self.console,
                get_renderable=self.render,
                refresh_per_second=10,
                redirect_stdout=False,
                redirect_stderr=False,
            )
            self.live.start(refresh=True)
        else:
            typer.echo(label, err=True)

    def output(self, line: str, *, immediate: bool = False) -> None:
        if self.active is None:
            return
        detail = Text.from_ansi(line).plain
        self.active.tail.append(detail)
        self.active.last_output = self.console.get_time()
        if immediate:
            if self.live is not None:
                self.live.refresh()
            else:
                typer.echo("  " + detail, err=True)
        elif self.verbose:
            if self.interactive:
                self.console.print(Text(detail), soft_wrap=True)
            else:
                typer.echo(detail, err=True)

    def checked(self, result: str) -> None:
        operation = self.active
        if operation is None or not operation.polling:
            raise ValueError("A poll result requires an active polling operation.")
        if result != operation.observation:
            operation.observation = result
            self.output(result)

    def verified(self, result: str) -> None:
        # Inline output already records each operation as it finishes.
        pass

    def complete(self, label: str) -> None:
        assert self.active is not None
        self.last_completed = label
        self.active.label = label
        self.finish()
        if not self.interactive:
            typer.echo(f"Completed: {label}", err=True)

    def fail(self) -> None:
        self.finish("failed")

    def finish(self, outcome: _Outcome = "completed") -> None:
        if self.active is None:
            return
        self.active.outcome = outcome
        self.active.ended = self.console.get_time()
        if self.live is not None:
            self.live.stop()
            self.live = None
        self.active = None


@contextmanager
def setup_display(
    verbose: bool,
    *,
    screen_title: str = "Setting up Hetzner machine",
    retain_on: type[MachineError] = ProvisionError,
) -> Iterator[_Display | _SetupScreen]:
    if current_screen_fd() is not None:
        with _SetupScreen(Console(), screen_title, verbose, retain_on) as screen:
            yield screen
        return
    display = _Display(Console(stderr=True), verbose)
    try:
        yield display
    except ProvisionError as error:
        display.finish("paused" if error.interrupted else "failed")
        raise
    except KeyboardInterrupt:
        display.finish("paused")
        raise
    except BaseException:
        display.finish("failed")
        raise
    else:
        display.finish()
