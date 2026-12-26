"""Native terminal input and inline Rich pickers."""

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

from asb.theme import INFO, INK, MUTED

_CHOICE = "  \u203a  "


@dataclass
class _InlineBlock:
    fd: int
    mouse: bool
    rows: int = 0
    size: os.terminal_size | None = None
    choices: tuple[tuple[str, str], ...] = ()
    prefix_rows: int = 0

    def trail(self, room: int) -> list[Text]:
        if not self.choices or room < 1:
            return []
        if room < len(self.choices):
            values = _CHOICE.join(value for _, value in self.choices)
            return [Text(_CHOICE + values, INFO)]
        return [
            Text.assemble((_CHOICE, INFO), (f"{label:<10}", MUTED), (value, INK))
            for label, value in self.choices
        ]

    def erase(self) -> str:
        rows, self.rows = self.rows, 0
        if rows and self.size and self.size.lines == 1:
            return "\r\x1b[2K"
        # Only the visible suffix is reachable. Some terminals reflow on
        # narrowing, others clip. Guessing extra wraps can erase shell history.
        reachable = min(rows, output_size().lines - 1) if rows else 0
        return "\r" + "\x1b[1A\x1b[2K" * reachable


_block: ContextVar[_InlineBlock | None] = ContextVar("block", default=None)


@dataclass(frozen=True)
class Click:
    x: int
    y: int


@dataclass(frozen=True)
class TypedText:
    value: str


def _click(fd: int, x: int, y: int) -> Click | None:
    block = _block.get()
    if not block or not block.mouse or not block.rows or not block.size:
        return None
    size = block.size
    if not (1 <= x <= size.columns and 1 <= y <= size.lines):
        return None
    # Mouse reports use physical rows. Ask for the cursor below the inline
    # block, since printing and scrolling can both shift its origin.
    sys.stdout.write("\x1b[6n")
    sys.stdout.flush()
    data = bytearray()
    while len(data) < 64 and select.select([fd], [], [], 0.1)[0]:
        byte = os.read(fd, 1)
        if not byte:
            break
        data.extend(byte)
        if byte == b"R":
            cursor = re.search(rb"\x1b\[(\d+);1R$", data)
            if (
                cursor
                and output_size() == size
                and block.rows < int(cursor[1]) <= size.lines
            ):
                body = block.rows - block.prefix_rows
                row = y - int(cursor[1]) + body + 1
                if 1 <= row <= body:
                    return Click(x, row)
            break
    return None


def has_posix_terminal() -> bool:
    return os.name == "posix" and sys.stdin.isatty() and sys.stdout.isatty()


def supports_interactive_screen() -> bool:
    return has_posix_terminal() and os.environ.get("TERM") != "dumb"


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
        if not mouse_enabled():
            return None
        button, x, y = map(int, mouse.groups()[:3])
        if button == 0 and mouse[4] == b"M":
            return _click(fd, x, y)
        # Wheel reports can come from anywhere, including earlier shell output.
        return None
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
            event = read_event(fd, text=text)
            return event if event == "cancel" or output_size() == size else None
        if poll:
            break
    return None


def inline_height(lines: int) -> int:
    """Budget for expandable content, leaving shell context in tall windows."""
    return min(lines, max(24, lines * 2 // 3))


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
    block = _InlineBlock(fd, mouse=os.getenv("ASB_MOUSE") == "1")
    token = _block.set(block)
    try:
        with _key_input(fd):
            sys.stdout.write("\r\x1b[?25l")
            if block.mouse:
                sys.stdout.write("\x1b[?1000h\x1b[?1006h")
            sys.stdout.flush()
            yield fd
    finally:
        _block.reset(token)
        sys.stdout.write(block.erase())
        if block.mouse:
            sys.stdout.write("\x1b[?1006l\x1b[?1000l")
        sys.stdout.write("\r\x1b[?25h")
        sys.stdout.flush()


@contextmanager
def preserve_terminal() -> Iterator[None]:
    if os.name != "posix" or not sys.stdin.isatty():
        yield
        return
    import termios

    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    try:
        yield
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, saved)
        clear_screen_input(fd)


@contextmanager
def _key_input(fd: int) -> Iterator[None]:
    import tty

    with preserve_terminal():
        tty.setcbreak(fd)
        yield


@contextmanager
def input_hint(label: str) -> Iterator[None]:
    if not supports_interactive_screen():
        print(label, flush=True)
        yield
        return
    try:
        Console().print(Text(label), end="", no_wrap=True, overflow="ellipsis")
        yield
    finally:
        sys.stdout.write("\r\x1b[2K")
        sys.stdout.flush()


def return_to_menu(label: str) -> bool:
    """Hold inline results in scrollback until the operator continues or exits."""
    if not supports_interactive_screen():
        while True:
            choice = input(f"1. {label}   0. Exit\nChoice: ").strip()
            if choice in ("0", "1", ""):
                return choice != "0"
    fd = sys.stdin.fileno()
    with _key_input(fd), input_hint(f"[Enter] {label}   [Esc] Exit"):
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
    block = _block.get()
    return block.fd if block else None


def mouse_enabled() -> bool:
    block = _block.get()
    return block is not None and block.mouse


def discard_terminal_input() -> None:
    if os.name == "posix" and sys.stdin.isatty():
        clear_screen_input(sys.stdin.fileno())


def clear_screen_input(fd: int) -> None:
    import termios

    termios.tcflush(fd, termios.TCIFLUSH)


def clear_picker() -> None:
    if block := _block.get():
        sys.stdout.write(block.erase())
        sys.stdout.flush()


def set_choices(**choices: str) -> None:
    """Replace the current path when the guide moves forward or back."""
    if block := _block.get():
        block.choices = tuple((k.capitalize(), v) for k, v in choices.items())


def keep_progress(console: Console, completed: list[Text]) -> None:
    """Leave only accepted choices and verified work above the next prompt."""
    if block := _block.get():
        clear_picker()
        for line in [*block.trail(len(block.choices)), *completed]:
            console.print(line, highlight=False)
        block.choices = ()


def draw_frame(console: Console, lines: list[Text], size: os.terminal_size) -> None:
    console.size = size
    block = _block.get()
    if block:
        room = size.lines - 1 - len(lines)
        prefix = block.trail(room)
        if prefix and room > len(prefix):
            prefix.append(Text())
        block.prefix_rows = len(prefix)
        lines = [*prefix, *lines][: max(1, size.lines - 1)]
    with console.capture() as capture:
        for line in lines:
            console.print(line, overflow="ellipsis", no_wrap=True)
    rendered = capture.get()
    erase = block.erase() if block else ""
    if block:
        block.size = size
        block.rows = rendered.count("\n")
        if size.lines == 1:
            rendered = rendered.removesuffix("\n")
    # Rows end with ESC[K. The explicit 0 marks the end of the frame for PTY tests.
    sys.stdout.write(
        erase + "\r\x1b[0K" + rendered.replace("\n", "\x1b[K\n") + "\x1b[0K"
    )
    sys.stdout.flush()
