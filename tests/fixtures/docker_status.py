"""Simulate read-only Docker status commands in a separate ASB CLI process."""

import json
import os
import sys
from pathlib import Path

root = Path(os.environ["ASB_HETZNER_FIXTURE"])
container = json.loads((root / "docker-status.json").read_text())

with (root / "provider-requests").open("a") as trace:
    print("docker", *sys.argv[1:], file=trace)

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
    else:
        raise AssertionError(command)
