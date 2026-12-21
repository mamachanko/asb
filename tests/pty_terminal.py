import os
import re
import select
import time

import pytest

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


class Terminal:
    def __init__(self, process, master):
        self.process = process
        self.master = master
        self.output = bytearray()

    def send(self, keys):
        os.write(self.master, keys)

    def drain(self):
        """Collect cleanup sequences after the child exits."""
        while select.select([self.master], [], [], 0.1)[0]:
            try:
                chunk = os.read(self.master, 65536)
            except OSError:
                break
            if not chunk:
                break
            self.output.extend(chunk)

    def scrollback(self):
        """Replay line edits in a transcript, including rows above the viewport."""
        lines = [""]
        row = column = 0
        for part in re.split(f"({_ANSI.pattern}|\\r|\\n)", self.output.decode()):
            if part == "\r":
                column = 0
            elif part == "\n":
                row += 1
                if row == len(lines):
                    lines.append("")
            elif part.startswith("\x1b["):
                if part.endswith("A"):
                    row = max(0, row - int(part[2:-1] or 1))
                elif part.endswith("B"):
                    row += int(part[2:-1] or 1)
                elif part.endswith("G"):
                    column = int(part[2:-1] or 1) - 1
                elif part.endswith("K"):
                    lines[row] = "" if part == "\x1b[2K" else lines[row][:column]
            elif part:
                line = lines[row]
                lines[row] = line[:column] + part + line[column + len(part) :]
                column += len(part)
        return "\n".join(line.rstrip() for line in lines)

    def click(self, label):
        frame = self.output.rsplit(b"\r\x1b[0K", 1)[-1].decode()
        rows = _ANSI.sub("", frame).splitlines()
        # Simulate a terminal with preceding shell output above the picker.
        top = max(1, os.get_terminal_size(self.master).lines - len(rows))
        for row, line in enumerate(rows, start=top):
            if label in line:
                column = line.index(label) + 1
                self.send(f"\x1b[<0;{column};{row}M".encode())
                start = len(self.output)
                while b"\x1b[6n" not in self.output[start:]:
                    if not select.select([self.master], [], [], 0.3)[0]:
                        return  # The picker may discard early input during review.
                    chunk = os.read(self.master, 65536)
                    if not chunk:
                        return
                    self.output.extend(chunk)
                self.send(f"\x1b[{top + len(rows)};1R".encode())
                return
        pytest.fail(f"{label!r} is missing from:\n{frame}")

    def wait_for(self, *expected, from_byte=0, frame=False, timeout=8):
        deadline = time.monotonic() + timeout
        while True:
            assert b"\x1b[?1049" not in self.output
            assert b"\x1b[H" not in self.output
            assert b"\x1b[2J" not in self.output
            transcript = self.output[from_byte:]
            if frame:
                transcript = transcript.rsplit(b"\r\x1b[0K", 1)[-1]
            output = _ANSI.sub("", transcript.decode(errors="replace"))
            complete = not frame or transcript.endswith(b"\n\x1b[K")
            if complete and all(fragment in output for fragment in expected):
                return output
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.master], [], [], remaining)[0]:
                break
            try:
                chunk = os.read(self.master, 65536)
            except OSError:
                break
            if not chunk:
                break
            self.output.extend(chunk)
        pytest.fail(f"Expected {expected!r} in terminal output:\n{output}")
