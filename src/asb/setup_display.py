"""Terminal feedback for create and resume."""

import os
import sys
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

import typer
from rich.console import Console, Group
from rich.live import Live
from rich.spinner import Spinner
from rich.text import Text

from asb.machine import SetupProgress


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
    failed: bool = False

    def render(self, now: float, spinner: Spinner) -> Group:
        elapsed = int((now if self.ended is None else self.ended) - self.started)
        if self.ended is None:
            marker = spinner.render(now)
        else:
            marker = Text("✗", "red") if self.failed else Text("✓", "green")
        header = Text.assemble(
            marker,
            (" " + self.label, "bold"),
            (f"  {elapsed // 60}:{elapsed % 60:02}", "dim"),
            no_wrap=True,
            overflow="ellipsis",
        )
        if self.ended is not None and not self.failed:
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
    def __init__(self, console: Console, verbose: bool):
        self.console = console
        self.verbose = verbose
        self.interactive = (
            console.is_interactive and sys.stdout.isatty() and not os.getenv("CI")
        )
        self.active: _Operation | None = None
        self.live: Live | None = None

    def step(self, label: str, *, polling: bool = False) -> None:
        self.finish()
        operation = _Operation(label, self.console.get_time(), polling)
        self.active = operation
        if self.interactive:
            spinner = Spinner("dots", style="cyan")
            self.live = Live(
                console=self.console,
                get_renderable=lambda: operation.render(
                    self.console.get_time(), spinner
                ),
                refresh_per_second=10,
                redirect_stdout=False,
                redirect_stderr=False,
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

    def finish(self, *, failed: bool = False) -> None:
        if self.active is None:
            return
        self.active.failed = failed
        self.active.ended = self.console.get_time()
        if self.live is not None:
            self.live.stop()
            self.live = None
        self.active = None


@contextmanager
def setup_display(verbose: bool) -> Iterator[SetupProgress]:
    display = _Display(Console(stderr=True), verbose)
    try:
        yield display
    except BaseException:
        display.finish(failed=True)
        raise
    else:
        display.finish()
