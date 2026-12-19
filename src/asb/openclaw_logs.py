"""Stream OpenClaw logs from a verified running machine."""

import os
import selectors
import subprocess
import sys
from collections.abc import Callable
from importlib.resources import files

from asb.local_model import guest_program
from asb.machine import MachineRecord, run_machine_command


def read_logs(
    record: MachineRecord,
    *,
    follow: bool,
    model: bool = False,
    start: bool = False,
    connected: Callable[[], None] | None = None,
) -> int:
    program = (
        guest_program()
        if model
        else files("asb").joinpath("_guest_openclaw.py").read_text(encoding="utf-8")
    )
    argv = ("python3", "-c", program, "logs", record.backend)
    if follow and connected is not None:
        argv += ("--notify-ready",)
    if follow:
        argv += ("--follow",)

    def stream(args: list[str], env: dict[str, str] | None) -> int:
        stdin = subprocess.PIPE if follow else subprocess.DEVNULL
        if connected is None:
            return subprocess.call(args, env=env, stdin=stdin)
        with subprocess.Popen(
            args, env=env, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as process:
            try:
                return _relay(process, connected, follow=follow)
            finally:
                if process.poll() is None:
                    process.kill()

    try:
        return run_machine_command(
            record,
            argv,
            start=start,
            terminal=False,
            run=stream,
        )
    except KeyboardInterrupt:
        return 130


def _relay(
    process: subprocess.Popen[bytes], connected: Callable[[], None], *, follow: bool
) -> int:
    with selectors.DefaultSelector() as streams:
        streams.register(process.stdout, selectors.EVENT_READ, sys.stdout.buffer)
        streams.register(process.stderr, selectors.EVENT_READ, sys.stderr.buffer)
        pending = True
        awaiting_ready = follow
        while streams.get_map():
            for key, _ in streams.select():
                data = os.read(key.fd, 8192)
                if not data:
                    streams.unregister(key.fileobj)
                    continue
                if pending:
                    connected()
                    pending = False
                if awaiting_ready and key.fileobj is process.stdout:
                    # The guest writes one NUL before the first byte of a follow stream.
                    data = data.removeprefix(b"\0")
                    awaiting_ready = False
                key.data.write(data)
                key.data.flush()
    return process.wait()
