"""Run the submitted guest program against a simulated agent home."""

import os
import shlex
import sys
from pathlib import Path

BENCHMARK_RULE = "xccdf_org.ssgproject.content_rule_test"


def benchmark_content(archive):
    assert archive is None
    return b"pinned test data", {BENCHMARK_RULE: ("Sample check", "1.1", None)}


def benchmark_response():
    return dict(
        scanner="1.3.9",
        start="2026-01-02T03:04:05",
        end="2026-01-02T03:04:06",
        checks={BENCHMARK_RULE: "pass"},
    )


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


def doctor_response(command):
    if "Read-only Ubuntu probes" in command:
        if " updates agent" in command:
            return dict(security=[], routine=[], total=12)
        if " config agent" in command:
            return dict(local=True, token=True)
        if " runtime agent" in command:
            return dict(cli="v24.24.0", gateway="v24.24.0", private=True)
        return dict(
            ubuntu={"ID": "ubuntu", "VERSION_ID": "24.04"},
            accounts=True,
            permissions=True,
            listeners=[],
            automatic=True,
            reboot=False,
            scanner=False,
            ssh=dict.fromkeys(
                [
                    "allowusers",
                    "permitrootlogin",
                    "passwordauthentication",
                    "kbdinteractiveauthentication",
                    "allowagentforwarding",
                    "authenticationmethods",
                    "pubkeyauthentication",
                    "hostbasedauthentication",
                    "permitemptypasswords",
                    "ignorerhosts",
                    "permituserenvironment",
                ],
                True,
            ),
        )
    if command.endswith("security audit --json"):
        return dict(summary=dict(critical=0, warn=0, info=0), findings=[])
    if command.endswith("doctor --lint --json"):
        return dict(ok=True, findings=[])
    if command.endswith("update status --json"):
        return dict(
            channel=dict(value="stable"),
            availability=dict(available=False),
            update=dict(registry=dict(latestVersion="2026.11.12")),
        )
    return None
