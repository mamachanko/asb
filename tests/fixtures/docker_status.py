"""Simulate Docker commands in a separate ASB CLI process."""

import json
import os
import shlex
import sys
import time
from pathlib import Path

from simulated_guest import exec_guest, run_tui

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
        print(
            container.get("engine", "fixture-engine") if container else "fixture-engine"
        )
    elif command == ["container", "ls", "--all", "--no-trunc", "--quiet"]:
        if container:
            print(container["Id"])
    elif command == ["container", "rm", container["Id"]]:
        assert container["State"]["Status"] == "exited"
        (root / "docker-status.json").write_text("null")
        print(container["Id"])
    elif command == ["container", "inspect", container["Id"]]:
        for _ in range(160):
            if not (root / "hold-inspect").exists():
                break
            time.sleep(0.05)
        time.sleep(container.get("delay", 0))
        print(json.dumps([container]))
        if (root / "replace-inventory-after-inspect").exists():
            identity = root / "chosen inventory" / ".asb" / "inventory.json"
            identity.write_text(json.dumps({"id": "e" * 32}))
        if (root / "start-after-inspect").exists():
            container["State"]["Status"] = "running"
            (root / "docker-status.json").write_text(json.dumps(container))
    elif command == ["container", "start", container["Id"]]:
        assert container["State"]["Status"] == "exited"
        container["State"]["Status"] = "running"
        (root / "docker-status.json").write_text(json.dumps(container))
        print(container["Id"])
    elif command[0] == "exec":
        assert command[command.index("--user") + 1] == "agent"
        assert container["Id"] in command
        assert container["State"]["Status"] == "running"
        if command[-2:] == ["/home/agent/.local/bin/openclaw", "tui"]:
            assert "--tty" in command and "--interactive" in command
            run_tui()
        if command[-3:] == ["codex", "login", "--device-auth"]:
            assert command[command.index("--workdir") + 1] == "/home/agent"
            print("Device flow")
            sys.exit(7)
        if command[-1].endswith(
            (" codex-setup docker", " signal-channel docker null")
        ) and not container.get("simulate_agent"):
            print("skip")
            sys.exit(0)
        if command[-1].endswith(" model-status docker") and not container.get(
            "simulate_agent"
        ):
            print(
                json.dumps(
                    dict(installation="absent", service="absent", selected=False)
                )
            )
            sys.exit(0)
        if command[-1].endswith((" web docker", " tui docker")):
            time.sleep(container.get("gateway_delay", 0))
            with (root / "gateway-checks").open("a") as trace:
                print("connection", file=trace)
            if container.get("simulate_agent"):
                _, _, program, *args = shlex.split(command[-1])
                exec_guest(root, program, *args)
            if (
                container.get("failed_gateway")
                or container.get("fresh")
                or container.get("warming_up")
            ):
                sys.exit(1)
            print(f"asb-{command[-1].split()[-2]}-ready")
            sys.exit(0)
        status = command[-1].endswith(" status docker")
        if status:
            with (root / "gateway-checks").open("a") as trace:
                print("full", file=trace)
        if status and container.get("fresh"):
            print(
                json.dumps(
                    {
                        "installed": False,
                        "version": None,
                        "passed": None,
                        "detail": "Not installed",
                    }
                )
            )
            sys.exit(0)
        if command[-1].endswith(" preflight docker") and container.get("fresh"):
            print(json.dumps({"version": None}))
            sys.exit(0)
        if command[-1].endswith(" restore docker 2026.11.12"):
            assert container["failed_gateway"]
            container["failed_gateway"] = container.get("restore_failure", False)
            (root / "docker-status.json").write_text(json.dumps(container))
            sys.exit(0)
        if command[-1].endswith(" install docker 2026.11.12"):
            if container.pop("fresh", False):
                (root / "docker-status.json").write_text(json.dumps(container))
            print("asb:start-service", flush=True)
            print('{"token": "private-credential"}', flush=True)
            print("asb:health", flush=True)
            for _ in range(100):
                if not (root / "hold-install").exists():
                    break
                time.sleep(0.05)
            sys.exit(0)
        if command[-1].endswith(" dashboard docker") or (
            container.get("simulate_agent")
            and not status
            and command[-1].startswith("/usr/bin/python3 -c ")
        ):
            _, _, program, *args = shlex.split(command[-1])
            exec_guest(root, program, *args)
        if "gateway_port" in container and "python3" in command:
            program = command[command.index("python3") + 2]
            assert command[-3:] == ["relay", "docker", "18789"]
            exec_guest(root, program, "relay", "docker", str(container["gateway_port"]))
        if "logs" in command:
            program, *args = command[command.index("python3") + 2 :]
            exec_guest(root, program, *args)
        failed = container.get("failed_gateway") and status
        if status and container.pop("warming_up", False):
            failed = True
            (root / "docker-status.json").write_text(json.dumps(container))
        print(
            json.dumps(
                {
                    "installed": True,
                    "version": container.get("installed_version", "2026.11.12"),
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
