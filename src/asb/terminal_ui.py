"""Native terminal input and an alternate screen for Rich pickers."""

import os
import re
import select
import shutil
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from rich.console import Console
from rich.text import Text

_OPEN_SCREEN = "\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1006h"
_CLOSE_SCREEN = "\x1b[?1006l\x1b[?1000l\x1b[?25h\x1b[?1049l"
_screen_fd: ContextVar[int | None] = ContextVar("screen_fd", default=None)


@dataclass(frozen=True)
class Click:
    x: int
    y: int


@dataclass(frozen=True)
class TypedText:
    value: str


def supports_interactive_screen() -> bool:
    return (
        os.name == "posix"
        and sys.stdin.isatty()
        and sys.stdout.isatty()
        and os.environ.get("TERM") != "dumb"
    )


def _read_paste(fd: int) -> TypedText | None:
    end = b"\x1b[201~"
    data = bytearray()
    while not data.endswith(end):
        if not select.select([fd], [], [], 0.25)[0]:
            return None
        byte = os.read(fd, 1)
        if not byte:
            return None
        data.extend(byte)
    # Pasted line endings belong to the field, never to the confirm action.
    pasted = data[: -len(end)].decode(errors="replace")
    line = " ".join(pasted.splitlines()).replace("\t", " ")
    value = "".join(filter(str.isprintable, line))
    return TypedText(value) if value else None


def read_event(fd: int, *, text: bool = False) -> str | Click | TypedText | None:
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
    if text:
        if data == b"\x1b[200~":
            return _read_paste(fd)
        if data in (b"\x08", b"\x7f"):
            return "backspace"
        if data in (b"\x1b[D", b"\x1bOD"):
            return "left"
        if data in (b"\x1b[C", b"\x1bOC"):
            return "right"
        if b" " <= data <= b"~" and len(data) == 1:
            return TypedText(data.decode())
        if b"\xc2" <= data <= b"\xf4" and len(data) == 1:
            length = 2 if data < b"\xe0" else 3 if data < b"\xf0" else 4
            while len(data) < length and select.select([fd], [], [], 0.05)[0]:
                byte = os.read(fd, 1)
                if not byte:
                    break
                data += byte
            value = data.decode(errors="ignore")
            return TypedText(value) if value.isprintable() else None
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
        b"A": "toggle",
        b"l": "locate",
        b"L": "locate",
        b"r": "refresh",
        b"R": "refresh",
        b"s": "sort",
        b"S": "sort",
        b"q": "cancel",
    }.get(data)


def read_frame_event(
    fd: int, size: os.terminal_size, *, text: bool = False, poll: bool = False
):
    """Return control to the renderer when the terminal changes size."""
    while output_size() == size:
        if select.select([fd], [], [], 0.2)[0]:
            return read_event(fd, text=text)
        if poll:
            break
    return None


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
    existing = current_screen_fd()
    if existing is not None:
        yield existing
        return

    fd = sys.stdin.fileno()
    token = _screen_fd.set(fd)
    try:
        with _key_input(fd):
            sys.stdout.write(_OPEN_SCREEN)
            sys.stdout.flush()
            yield fd
    finally:
        _screen_fd.reset(token)
        sys.stdout.write(_CLOSE_SCREEN)
        sys.stdout.flush()


@contextmanager
def preserve_terminal() -> Iterator[None]:
    if os.name != "posix":
        yield
        return
    import termios

    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    try:
        yield
    finally:
        termios.tcsetattr(fd, termios.TCSAFLUSH, saved)


@contextmanager
def _key_input(fd: int) -> Iterator[None]:
    import tty

    with preserve_terminal():
        tty.setcbreak(fd)
        yield


def return_to_menu(label: str) -> bool:
    """Hold inline results in scrollback until the operator continues or exits."""
    if not supports_interactive_screen():
        while True:
            choice = input(f"1. {label}   0. Exit\nChoice: ").strip()
            if choice in ("0", "1", ""):
                return choice != "0"
    fd = sys.stdin.fileno()
    with _key_input(fd):
        print(f"[Enter] {label}   [Esc] Exit", flush=True)
        while True:
            event = read_event(fd)
            if event in ("activate", "cancel"):
                return event == "activate"


@contextmanager
def bracketed_paste() -> Iterator[None]:
    sys.stdout.write("\x1b[?2004h")
    sys.stdout.flush()
    try:
        yield
    finally:
        sys.stdout.write("\x1b[?2004l")
        sys.stdout.flush()


def current_screen_fd() -> int | None:
    return _screen_fd.get()


def clear_screen_input(fd: int) -> None:
    import termios

    termios.tcflush(fd, termios.TCIFLUSH)


def clear_screen() -> None:
    sys.stdout.write("\x1b[?25l\x1b[H\x1b[J")
    sys.stdout.flush()


def draw_frame(console: Console, lines: list[Text], size: os.terminal_size) -> None:
    console.size = size
    with console.capture() as capture:
        for line in lines:
            console.print(line, overflow="ellipsis", no_wrap=True)
    sys.stdout.write("\x1b[H" + capture.get().replace("\n", "\x1b[K\n") + "\x1b[J")
    sys.stdout.flush()
