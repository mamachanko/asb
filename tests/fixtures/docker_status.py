"""Simulate read-only Docker status commands in a separate ASB CLI process."""

import json
import os
import sys
import time
from pathlib import Path

root = Path(os.environ["ASB_HETZNER_FIXTURE"])
container = json.loads((root / "docker-status.json").read_text())

with (root / "provider-requests").open("a") as trace:
    args = sys.argv[1:4] if "exec" in sys.argv else sys.argv[1:]
    print("docker", *args, file=trace)

if sys.argv[1:] == ["context", "inspect", "recorded"]:
    print(json.dumps([{"Endpoints": {"docker": {"Host": "unix:///fixture.sock"}}}]))
else:
    assert sys.argv[1:3] == ["--context", "recorded"]
    command = sys.argv[3:]
    if command == ["info", "--format", "{{.ID}}"]:
        print("fixture-engine")
    elif command == ["container", "ls", "--all", "--no-trunc", "--quiet"]:
        print(container["Id"])
    elif command == ["container", "inspect", container["Id"]]:
        time.sleep(container.get("delay", 0))
        print(json.dumps([container]))
    elif command == ["container", "start", container["Id"]]:
        assert container["State"]["Status"] == "exited"
        container["State"]["Status"] = "running"
        (root / "docker-status.json").write_text(json.dumps(container))
        print(container["Id"])
    elif command[0] == "exec":
        assert command[command.index("--user") + 1] == "agent"
        assert container["Id"] in command
        assert container["State"]["Status"] == "running"
        if command[-1].endswith(" preflight docker") and container.get("fresh"):
            print(json.dumps({"version": None}))
            sys.exit(0)
        if command[-1].endswith(" install docker 2026.11.12"):
            print("asb:start-service", flush=True)
            print('{"token": "private-credential"}', flush=True)
            print("asb:health", flush=True)
            for _ in range(100):
                if not (root / "hold-install").exists():
                    break
                time.sleep(0.05)
            sys.exit(0)
        if "logs" in command:
            program, *args = command[command.index("python3") + 2 :]
            program = program.replace("/home/agent", str(root))
            simulation = (root / "openclaw.py").read_text()
            os.environ["HOME"] = str(root)
            os.execv(
                sys.executable,
                [sys.executable, "-c", simulation + "\n" + program, *args],
            )
        failed = container.get("failed_gateway") and command[-1].endswith(
            " status docker"
        )
        print(
            json.dumps(
                {
                    "installed": True,
                    "version": "2026.11.12",
                    "passed": not failed,
                    "detail": "Gateway health check failed"
                    if failed
                    else "OpenClaw 2026.11.12 · agent · loopback port 18789"
                    " · enabled at boot",
                }
            )
        )
    else:
        raise AssertionError(command)
