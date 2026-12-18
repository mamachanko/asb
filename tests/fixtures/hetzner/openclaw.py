"""Simulate guest system commands for the program sent over SSH."""

import subprocess
import time
from io import BytesIO
from pathlib import Path
from urllib import request

home = Path.home()
unit = home / ".config/systemd/user/openclaw-gateway.service"


def simulate(args, **options):
    command, *args = map(str, args)
    if command == "/usr/bin/id":
        return "agent"
    if command == "/usr/bin/curl":
        return ""
    if command == "/usr/bin/sha256sum":
        return globals()["_INSTALLER_CHECKSUMS"][args[0]]
    if args[-1:] == ["command -v openclaw"]:
        return str(home / ".local/bin/openclaw")
    if args[:1] == ["./install-cli.sh"]:
        if (home / "hold-runtime").exists():
            print('{"token":"private-credential"}', flush=True)
            print("asb:npm private-credential", flush=True)
            for _ in range(160):
                if not (home / "hold-runtime").exists():
                    break
                time.sleep(0.05)
        assert "--node-version" not in args
        assert args[args.index("--install-method") + 1] == "npm"
        assert "--no-onboard" in args
        runtime = Path(args[args.index("--prefix") + 1])
        (runtime / "bin").mkdir(parents=True, exist_ok=True)
        (runtime / "bin/openclaw").write_text(args[args.index("--version") + 1])
        if (home / "interrupt-runtime").exists():
            import os

            os._exit(9)
        return ""
    if Path(command).name == "openclaw":
        if args == ["--version"]:
            if (home / "version").exists():
                return "OpenClaw " + (home / "version").read_text()
            return "OpenClaw " + Path(command).read_text()
        if args[:2] == ["gateway", "install"]:
            for _ in range(160):
                if not (home / "hold-start").exists():
                    break
                time.sleep(0.05)
            assert (home / "linger").exists()
            assert (home / ".openclaw/openclaw.json").is_file()
            unit.parent.mkdir(parents=True)
            prefix = home / ".openclaw/tools/node-v24.22.1"
            prefix.mkdir(parents=True)
            (prefix.parent / "node").symlink_to(prefix)
            unit.write_text(
                f"[Service]\nExecStart={prefix}/bin/node "
                "--max-old-space-size=2048 "
                f"{prefix}/lib/node_modules/openclaw/dist/index.js "
                "gateway --port 18789\n"
            )
            (home / "proc/123").mkdir(parents=True)
            (home / "proc/123/cgroup").write_text("0::/gateway")
            if (home / "auto-start").exists():
                (home / "starts").touch()
            if (home / "interrupt").exists():
                import os

                os._exit(9)
            return ""
        if args[:2] == ["gateway", "start"]:
            (home / "starts").touch()
            return ""
        if args[:2] == ["gateway", "health"] or args[0] == "logs":
            (home / args[-1 if args[0] == "gateway" else 0]).touch()
            return "guest-local-secret"
    if (
        command == "/usr/bin/systemctl" and args == ["--user", "restart", unit.name]
    ) or (
        command == "/usr/bin/sv"
        and args == ["restart", str(home / "services/openclaw")]
    ):
        (home / "unhealthy").unlink()
        (home / "starts").touch()
        return ""
    if command == "/usr/bin/loginctl":
        return "yes"
    if command == "/usr/bin/systemctl" and "show" in args:
        if (home / "vendor-unit").exists():
            return "FragmentPath=/usr/lib/systemd/user/openclaw-gateway.service"
        if (home / "oom").exists():
            return (
                f"FragmentPath={unit}\nUnitFileState=enabled\nActiveState=failed\n"
                "Result=oom-kill\nNRestarts=3\nEnvironment=guest-local-secret"
            )
        active = "active" if (home / "starts").exists() else "inactive"
        return (
            f"FragmentPath={unit}\nUnitFileState=enabled\n"
            f"ActiveState={active}\nControlGroup=/gateway"
        )
    if command == "/usr/bin/sv" and args[0] == "status":
        return "run: openclaw: (pid 123) 30s"
    if command == "/usr/bin/ss":
        if not (home / "starts").exists():
            return ""
        if (home / "shared").exists():
            other = home / "proc/321"
            other.mkdir(exist_ok=True)
            (other / "cgroup").write_text("0::/other")
            return (
                "LISTEN 0 128 127.0.0.1:18789 0.0.0.0:* "
                'users:(("node",pid=123,fd=8),("other",pid=321,fd=3))'
            )
        return 'LISTEN 0 128 127.0.0.1:18789 0.0.0.0:* users:(("node",pid=123,fd=8))'
    raise AssertionError((command, args))


_run_command = subprocess.run


def run(args, **options):
    if args[1] == "dashboard":
        return _run_command(args, **options)
    if args[1] == "./install-cli.sh" and (home / "fail-installer").exists():
        partial = home / ".openclaw/bin/openclaw"
        partial.parent.mkdir(exist_ok=True)
        partial.touch()
        return subprocess.CompletedProcess(args, 8, "", "")
    if args[1:] == ("gateway", "start") and (home / "timeout-start").exists():
        if not (home / "oom").exists():
            (home / "starts").touch()
        raise subprocess.TimeoutExpired(
            args, options["timeout"], stderr=b"guest-local-secret"
        )
    if args[1:] == ("gateway", "start") and (home / "fail-start").exists():
        return subprocess.CompletedProcess(args, 7, "", "")
    return subprocess.CompletedProcess(args, 0, simulate(args, **options), "")


class Ready(BytesIO):
    status = 200

    def open(self, url, timeout):
        if (home / "unhealthy").exists():
            return Ready(b'{"ready":false}')
        return Ready(b'{"ready":true}')


subprocess.run = run
request.build_opener = lambda *args: Ready()

if (home / "shared").exists() or (home / "oom").exists():
    time.monotonic = iter([0, 1000]).__next__

if (home / "interrupt-runit").exists():
    import os

    rename = Path.rename

    def interrupt_after_publication(path, target):
        rename(path, target)
        if target == home / "services/openclaw":
            os._exit(9)

    Path.rename = interrupt_after_publication
