"""Stream OpenClaw logs from a verified running machine."""

import subprocess
from importlib.resources import files

from asb.machine import MachineRecord, run_machine_command


def read_logs(record: MachineRecord, *, follow: bool) -> int:
    program = files("asb").joinpath("_guest_openclaw.py").read_text(encoding="utf-8")
    argv = ("python3", "-c", program, "logs", record.backend)
    if follow:
        argv += ("--follow",)
    try:
        return run_machine_command(
            record,
            argv,
            start=False,
            terminal=False,
            stdin=subprocess.PIPE if follow else subprocess.DEVNULL,
        )
    except KeyboardInterrupt:
        return 130
