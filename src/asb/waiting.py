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

    started = monotonic()
    stopped = Event()
    inline = current_screen_fd() is None

    def animate() -> None:
        if stopped.wait(0.25):
            return
        spinner = Spinner("dots", style=INFO)
        if inline:
            console.show_cursor(False)
        try:
            while not stopped.is_set():
                now = monotonic()
                elapsed = int(now - started)
                line = Text.assemble(spinner.render(now), " ", label)
                if elapsed:
                    line.append(f"  {elapsed // 60}:{elapsed % 60:02}", MUTED)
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
