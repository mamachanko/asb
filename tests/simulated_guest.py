"""Run the submitted guest program against a simulated agent home."""

import os
import shlex
import sys
from pathlib import Path


def model_memory(home, *, ram_limit=None, swap_limit=None):
    (home / "proc/self").mkdir(parents=True)
    (home / "proc/self/cgroup").write_text("0::/")
    (home / "proc/meminfo").write_text("MemTotal: 8388608 kB\nSwapTotal: 4194304 kB")
    for name, limit in (("memory.max", ram_limit), ("memory.swap.max", swap_limit)):
        if limit is not None:
            (home / "cgroup").mkdir(exist_ok=True)
            (home / "cgroup" / name).write_text(str(limit))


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
    tty.setcbreak(sys.stdin.fileno(), tty.TCSANOW)
    print("OpenClaw chat as agent", flush=True)
    message = sys.stdin.readline().strip()
    print(f"Guest received {message}")
    sys.exit(7 if message == "/fail" else 0)


if __name__ == "__main__":
    command = shlex.split(sys.argv[1])
    exec_guest(Path.home(), *command[command.index("-c") + 1 :])
