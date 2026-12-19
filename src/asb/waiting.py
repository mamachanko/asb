"""Transient terminal feedback for operations without their own progress display."""

import os
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Event, Thread
from time import monotonic

from rich.console import Console
from rich.control import Control
from rich.segment import ControlType
from rich.spinner import Spinner
from rich.text import Text

from asb.terminal_ui import current_screen_fd, output_size, supports_interactive_screen
from asb.theme import INFO, MUTED

_CLEAR = Control(ControlType.CARRIAGE_RETURN, (ControlType.ERASE_IN_LINE, 2))
_DELAY = 0.25


class WaitIndicator:
    """Render a slow operation within an existing terminal frame."""

    def __init__(self, label: str):
        self.label = label
        self.started = monotonic()
        self.spinner = Spinner("dots", style=INFO)

    def render(self) -> Text | None:
        now = monotonic()
        elapsed = now - self.started
        if elapsed < _DELAY:
            return None
        line = Text.assemble(self.spinner.render(now), " ", self.label)
        if elapsed >= 1:
            minutes, seconds = divmod(int(elapsed), 60)
            line.append(f"  {minutes}:{seconds:02}", MUTED)
        return line


def waiting_console() -> Console | None:
    console = Console(stderr=True)
    if (
        not supports_interactive_screen()
        or not sys.stderr.isatty()
        or not console.is_interactive
        or os.getenv("CI")
    ):
        return None
    return console


@contextmanager
def waiting(label: str) -> Iterator[Callable[[], None] | None]:
    """Yield a stop function for early handoffs, or None without a display."""
    console = waiting_console()
    if console is None:
        yield None
        return

    indicator = WaitIndicator(label)
    stopped = Event()
    inline = current_screen_fd() is None

    def animate() -> None:
        if stopped.wait(_DELAY):
            return
        if inline:
            console.show_cursor(False)
        try:
            while not stopped.is_set():
                line = indicator.render()
                with console:
                    console.size = output_size()
                    console.control(_CLEAR)
                    console.print(line, end="", no_wrap=True, overflow="ellipsis")
                stopped.wait(0.1)
        finally:
            console.control(_CLEAR)
            if inline:
                console.show_cursor(True)

    thread = Thread(target=animate, daemon=True)

    def stop() -> None:
        stopped.set()
        thread.join()

    thread.start()
    try:
        yield stop
    finally:
        stop()
