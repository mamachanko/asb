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
    program = program.replace("/usr/bin/journalctl", str(home / "journalctl"))
    program = program.replace("/sys/fs/cgroup", str(home / "cgroup"))
    program = program.replace(
        "/usr/lib/{arch}-linux-gnu/libgomp.so.1", str(home / "libgomp.so.1")
    )
    return [sys.executable, "-c", simulation.read_text() + "\n" + program, *args]


def exec_guest(home, program, *args):
    os.environ["HOME"] = str(home)
    os.execv(sys.executable, guest_command(home, program, *args))


def run_tui():
    import tty

    assert sys.stdin.isatty() and sys.stdout.isatty()
    tty.setcbreak(sys.stdin.fileno())
    print("OpenClaw chat as agent", flush=True)
    message = sys.stdin.readline().strip()
    print(f"Guest received {message}")
    sys.exit(7 if message == "/fail" else 0)


if __name__ == "__main__":
    command = shlex.split(sys.argv[1])
    exec_guest(Path.home(), *command[command.index("-c") + 1 :])
