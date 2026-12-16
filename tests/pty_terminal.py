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

    def click(self, label):
        frame = self.output.rsplit(b"\x1b[H", 1)[-1].decode()
        for row, line in enumerate(_ANSI.sub("", frame).splitlines(), start=1):
            if label in line:
                column = line.index(label) + 1
                self.send(f"\x1b[<0;{column};{row}M".encode())
                return
        pytest.fail(f"{label!r} is missing from:\n{frame}")

    def wait_for(self, *expected, from_byte=0, frame=False, timeout=8):
        deadline = time.monotonic() + timeout
        while True:
            transcript = self.output[from_byte:]
            if frame:
                transcript = transcript.rsplit(b"\x1b[H", 1)[-1]
            output = _ANSI.sub("", transcript.decode(errors="replace"))
            complete = not frame or transcript.endswith(b"\x1b[J")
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
