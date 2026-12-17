"""Run the submitted guest program against a simulated agent home."""

import os
import shlex
import sys
from pathlib import Path


def guest_command(home, program, *args):
    simulation = Path(__file__).parent / "fixtures/hetzner/openclaw.py"
    program = program.replace("/home/agent", str(home)).replace(
        "/proc", str(home / "proc")
    )
    return [sys.executable, "-c", simulation.read_text() + "\n" + program, *args]


def exec_guest(home, program, *args):
    os.environ["HOME"] = str(home)
    os.execv(sys.executable, guest_command(home, program, *args))


if __name__ == "__main__":
    command = shlex.split(sys.argv[1])
    exec_guest(Path.home(), *command[command.index("-c") + 1 :])
