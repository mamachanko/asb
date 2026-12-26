import os
import pty

from pty_terminal import Terminal
from rich.console import Console
from rich.text import Text

from asb.terminal_ui import draw_frame


def test_frame_wait_reads_past_an_empty_row(capsys, monkeypatch):
    lines = [Text("Review"), Text(), Text("Cancel")]
    draw_frame(Console(force_terminal=True), lines, os.terminal_size((80, 24)))
    master, slave = pty.openpty()
    try:
        # Queue the whole frame, then deliver it one byte at a time.
        os.write(slave, capsys.readouterr().out.encode())
        read = os.read
        monkeypatch.setattr(os, "read", lambda fd, _: read(fd, 1))
        frame = Terminal(None, master).wait_for("Review", frame=True)
    finally:
        os.close(slave)
        os.close(master)
    assert frame.splitlines() == ["Review", "", "Cancel"]
