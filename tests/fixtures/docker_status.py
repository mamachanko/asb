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
        print(json.dumps([container]))
    elif command[0] == "exec":
        assert command[command.index("--user") + 1] == "agent"
        assert container["Id"] in command
        assert container["State"]["Status"] == "running"
        if command[-1].endswith(" install docker 2026.11.12"):
            for _ in range(100):
                if not (root / "hold-install").exists():
                    break
                time.sleep(0.05)
            sys.exit(0)
        print(
            json.dumps(
                {
                    "installed": True,
                    "version": "2026.11.12",
                    "passed": True,
                    "detail": "OpenClaw 2026.11.12 · agent · loopback port 18789"
                    " · enabled at boot",
                }
            )
        )
    else:
        raise AssertionError(command)
