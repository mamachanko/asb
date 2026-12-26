import os
import pty
import termios

import pytest
from pty_terminal import Terminal
from rich.console import Console
from rich.text import Text

from asb.terminal_ui import draw_frame


@pytest.fixture
def screen():
    master, slave = pty.openpty()
    try:
        termios.tcsetwinsize(slave, (24, 80))
        yield Terminal(None, master), slave
    finally:
        os.close(slave)
        os.close(master)


def test_frame_wait_reads_past_an_empty_row(screen, capsys, monkeypatch):
    terminal, slave = screen
    lines = [Text("Review"), Text(), Text("Cancel")]
    draw_frame(Console(force_terminal=True), lines, os.get_terminal_size(slave))
    os.write(slave, capsys.readouterr().out.encode())
    read = os.read
    monkeypatch.setattr(
        os, "read", lambda fd, size: read(fd, 1 if fd == terminal.master else size)
    )
    frame = terminal.wait_for("Review", frame=True)
    assert frame.splitlines() == ["Review", "", "Cancel"]


def test_repeated_carriage_returns_do_not_move_clicks(screen, capsys, monkeypatch):
    terminal, slave = screen
    lines = [Text("Refresh"), Text("Help")]
    draw_frame(Console(force_terminal=True), lines, os.get_terminal_size(slave))
    terminal.output.extend(capsys.readouterr().out.replace("\n", "\r\r\n").encode())
    frame = terminal.wait_for("Refresh", frame=True)
    sent = []
    monkeypatch.setattr(terminal, "send", sent.append)
    os.write(slave, b"\x1b[6n")
    terminal.click("Refresh")
    assert sent == [b"\x1b[<0;1;22M", b"\x1b[24;1R"]
    assert frame.splitlines() == ["Refresh", "Help"]
