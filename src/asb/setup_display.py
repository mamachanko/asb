"""Terminal feedback for create and resume."""

import os
import sys
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Literal

import typer
from rich.console import Console, Group
from rich.live import Live
from rich.spinner import Spinner
from rich.text import Text

from asb.machine import ProvisionError, SetupProgress
from asb.terminal_ui import clear_screen, current_screen_fd

_Outcome = Literal["completed", "failed", "paused"]


@dataclass
class _Operation:
    label: str
    started: float
    polling: bool
    tail: deque[str] = field(default_factory=lambda: deque(maxlen=4))
    last_output: float | None = None
    last_check: float | None = None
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
        if self.ended is None:
            if self.polling:
                if self.last_check is not None:
                    details.append(f"Last checked {int(now - self.last_check)}s ago")
            else:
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


class _Display:
    def __init__(self, console: Console, verbose: bool, screen_title: str | None):
        self.console = console
        self.verbose = verbose
        self.screen_title = screen_title
        self.interactive = screen_title is not None or (
            console.is_interactive and sys.stdout.isatty() and not os.getenv("CI")
        )
        self.active: _Operation | None = None
        self.confirmed: list[Text] = []
        self.live: Live | None = None
        self.spinner = Spinner("dots", style="cyan")

    def render(self) -> Group:
        assert self.active is not None
        operation = self.active.render(self.console.get_time(), self.spinner)
        if self.screen_title is not None:
            first = max(0, len(self.confirmed) - max(0, self.console.height - 8))
            return Group(
                Text(self.screen_title, "bold"),
                Text(),
                *self.confirmed[first:],
                operation,
            )
        return operation

    def step(self, label: str, *, polling: bool = False) -> None:
        if self.screen_title is None:
            self.finish()
        self.active = _Operation(label, self.console.get_time(), polling)
        if self.live is not None:
            self.live.refresh()
        elif self.interactive:
            if self.screen_title is not None:
                clear_screen()
            self.live = Live(
                console=self.console,
                get_renderable=self.render,
                refresh_per_second=10,
                redirect_stdout=False,
                redirect_stderr=False,
                transient=self.screen_title is not None,
            )
            self.live.start(refresh=True)
        else:
            typer.echo(label, err=True)

    def output(self, line: str) -> None:
        if self.active is None:
            return
        detail = Text.from_ansi(line).plain
        self.active.tail.append(detail)
        self.active.last_output = self.console.get_time()
        if self.verbose:
            if self.interactive:
                self.console.print(Text(detail), soft_wrap=True)
            else:
                typer.echo(detail, err=True)

    def checked(self, result: str) -> None:
        operation = self.active
        if operation is None or not operation.polling:
            raise ValueError("A poll result requires an active polling operation.")
        operation.last_check = self.console.get_time()
        if result != operation.observation:
            operation.observation = result
            self.output(result)

    def verified(self, result: str) -> None:
        if self.screen_title is not None:
            self.confirmed.append(
                Text.assemble(
                    ("✓ ", "green"), result, no_wrap=True, overflow="ellipsis"
                )
            )

    def finish(self, outcome: _Outcome = "completed") -> None:
        if self.active is None:
            return
        self.active.outcome = outcome
        self.active.ended = self.console.get_time()
        if self.live is not None:
            self.live.stop()
            self.live = None
            if self.screen_title is not None:
                clear_screen()
        self.active = None


@contextmanager
def setup_display(
    verbose: bool, *, screen_title: str = "Setting up Hetzner machine"
) -> Iterator[SetupProgress]:
    screen = current_screen_fd() is not None
    display = _Display(
        Console(stderr=not screen), verbose, screen_title if screen else None
    )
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
