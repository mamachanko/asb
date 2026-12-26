import os
import re
import select
import time

import pytest
from rich.cells import cell_len, chop_cells

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def _latest_frame(transcript):
    frame = transcript.rsplit(b"\r\x1b[0K", 1)[-1]
    return re.sub(rb"\r{2,}\n", b"\r\n", frame)


def _logical_lines(lines, wrapped):
    result = []
    for index, line in enumerate(lines):
        if index in wrapped:
            result[-1] += line
        else:
            result.append(line)
    return [line.rstrip() for line in result]


class Terminal:
    def __init__(self, process, master):
        self.process = process
        self.master = master
        self.output = bytearray()
        self.sizes = [(0, os.get_terminal_size(master))]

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
        """Keep hard line breaks when copying wrapped output."""
        lines, wrapped, _ = self._replay()
        return "\n".join(_logical_lines(lines, wrapped))

    def viewport(self):
        lines, _, top = self._replay()
        return "\n".join(lines[top : top + self.sizes[-1][1].lines])

    def _replay(self):
        """Follow the physical viewport, including soft wraps and resize reflow."""
        lines = [""]
        wrapped = set()
        row = column = top = 0

        def advance(*, soft=False):
            nonlocal row, top
            row += 1
            top = max(top, row - height + 1)
            if row == len(lines):
                lines.append("")
            if soft:
                wrapped.add(row)
            else:
                wrapped.discard(row)

        for index, (start, (width, height)) in enumerate(self.sizes):
            if index:
                # The inline cursor rests on a fresh line after every frame.
                previous = _logical_lines(lines[:row], wrapped)
                lines, wrapped = [], set()
                for line in previous:
                    pieces = chop_cells(line, width) or [""]
                    wrapped.update(range(len(lines) + 1, len(lines) + len(pieces)))
                    lines.extend(pieces)
                row = len(lines)
                lines.append("")
                top = max(0, row - height + 1)
            end = self.sizes[index + 1][0] if index + 1 < len(self.sizes) else None
            data = self.output[start:end].decode()
            for part in re.split(f"({_ANSI.pattern}|\\r|\\n)", data):
                if part == "\r":
                    column = 0
                elif part == "\n":
                    advance()
                elif part.startswith("\x1b["):
                    if part.endswith("A"):
                        row = max(top, row - int(part[2:-1] or 1))
                    elif part.endswith("B"):
                        row = min(top + height - 1, row + int(part[2:-1] or 1))
                    elif part.endswith("G"):
                        column = int(part[2:-1] or 1) - 1
                    elif part.endswith("K"):
                        if part == "\x1b[2K":
                            wrapped.discard(row)
                            lines[row] = ""
                        else:
                            lines[row] = lines[row][:column]
                elif part:
                    for char in part:
                        cells = cell_len(char)
                        if column + cells > width:
                            advance(soft=True)
                            column = 0
                        line = lines[row]
                        lines[row] = line[:column] + char + line[column + 1 :]
                        column += cells
        return lines, wrapped, top

    def click(self, label):
        frame = _latest_frame(self.output).decode()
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
        size = os.get_terminal_size(self.master)
        if size != self.sizes[-1][1]:
            self.sizes.append((len(self.output), size))
        deadline = time.monotonic() + timeout
        while True:
            assert b"\x1b[?1049" not in self.output
            assert b"\x1b[H" not in self.output
            assert b"\x1b[2J" not in self.output
            transcript = self.output[from_byte:]
            if frame:
                transcript = _latest_frame(transcript)
            output = _ANSI.sub("", transcript.decode(errors="replace"))
            complete = not frame or transcript.endswith(b"\x1b[0K")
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
