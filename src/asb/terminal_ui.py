"""Native terminal input and an alternate screen for Rich pickers."""

import os
import re
import select
import shutil
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from rich.console import Console
from rich.text import Text

_OPEN_SCREEN = "\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1006h"
_CLOSE_SCREEN = "\x1b[?1006l\x1b[?1000l\x1b[?25h\x1b[?1049l"


@dataclass(frozen=True)
class Click:
    x: int
    y: int


def supports_interactive_screen() -> bool:
    return (
        os.name == "posix"
        and sys.stdin.isatty()
        and sys.stdout.isatty()
        and os.environ.get("TERM") != "dumb"
    )


def read_event(fd: int) -> str | Click | None:
    data = os.read(fd, 1)
    if data == b"\x1b":
        while len(data) < 32 and select.select([fd], [], [], 0.05)[0]:
            byte = os.read(fd, 1)
            if not byte:
                break
            data += byte
            if len(data) > 2 and b"@" <= byte <= b"~":
                break
    mouse = re.fullmatch(rb"\x1b\[<(\d+);(\d+);(\d+)([Mm])", data)
    if mouse:
        button, x, y = map(int, mouse.groups()[:3])
        if button == 0 and mouse[4] == b"M":
            return Click(x, y)
        return {64: "up", 65: "down"}.get(button)
    return {
        b"": "cancel",
        b"\x03": "cancel",
        b"\x1b": "cancel",
        b"\r": "activate",
        b"\n": "activate",
        b" ": "activate",
        b"\t": "next",
        b"\x1b[Z": "previous",
        b"\x1b[A": "up",
        b"\x1b[B": "down",
        b"\x1b[C": "next",
        b"\x1b[D": "previous",
        b"a": "toggle",
        b"l": "locate",
        b"q": "cancel",
    }.get(data)


def output_size() -> os.terminal_size:
    try:
        size = os.get_terminal_size(sys.stdout.fileno())
        if size.columns > 0 and size.lines > 0:
            return size
    except OSError:
        pass
    return shutil.get_terminal_size()


@contextmanager
def interactive_screen() -> Iterator[int]:
    import termios
    import tty

    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        sys.stdout.write(_OPEN_SCREEN)
        sys.stdout.flush()
        yield fd
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        sys.stdout.write(_CLOSE_SCREEN)
        sys.stdout.flush()


def draw_frame(console: Console, lines: list[Text], size: os.terminal_size) -> None:
    console.size = size
    with console.capture() as capture:
        for line in lines:
            console.print(line, overflow="ellipsis", no_wrap=True)
    sys.stdout.write("\x1b[H" + capture.get().replace("\n", "\x1b[K\n") + "\x1b[J")
    sys.stdout.flush()
