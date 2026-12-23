"""Capture a subprocess result while delivering its output as complete lines."""

import os
import re
import selectors
import subprocess
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path


def stream_command(
    args: list[str],
    output: Callable[[str], None],
    *,
    timeout: float,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    stdin: int | None = None,
    on_idle: Callable[[], None] | None = None,
    on_interrupt: Callable[[], bytes] | None = None,
) -> subprocess.CompletedProcess[str]:
    deadline = time.monotonic() + timeout
    with (
        subprocess.Popen(
            args,
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd=cwd,
            start_new_session=stdin == subprocess.PIPE,
        ) as process,
        selectors.DefaultSelector() as streams,
    ):
        captured = {process.stdout: bytearray(), process.stderr: bytearray()}
        try:
            for pipe in captured:
                streams.register(pipe, selectors.EVENT_READ, bytearray())
            while streams.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(args[0], timeout)
                if process.stdin:
                    remaining = min(remaining, 0.25)
                ready = streams.select(remaining)
                if not ready and on_idle:
                    on_idle()
                for key, _ in ready:
                    chunk = os.read(key.fd, 8192)
                    captured[key.fileobj].extend(chunk)
                    pending = key.data
                    pending.extend(chunk)
                    lines = re.split(rb"[\r\n]", pending)
                    pending[:] = lines.pop()
                    if not chunk:
                        streams.unregister(key.fileobj)
                        lines.append(bytes(pending))
                    for line in lines:
                        if line:
                            output(line.decode(errors="replace"))
            returncode = process.wait(timeout=max(0, deadline - time.monotonic()))
        except KeyboardInterrupt:
            if process.stdin and on_interrupt:
                with suppress(BrokenPipeError):
                    process.stdin.write(on_interrupt())
                    process.stdin.flush()
            raise
        finally:
            # A guest watching stdin can close its own subprocesses on EOF.
            if process.stdin and process.poll() is None:
                process.stdin.close()
                try:
                    process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    process.kill()
            elif process.poll() is None:
                process.kill()
    return subprocess.CompletedProcess(
        args,
        returncode,
        captured[process.stdout].decode(errors="replace"),
        captured[process.stderr].decode(errors="replace"),
    )
