"""Simulate one Docker container across creation, resume, and shell sessions."""

import json
import os
import sys
import time
from pathlib import Path

state = Path("container.json")
container = json.loads(state.read_text()) if state.exists() else None
args = sys.argv[1:]
if args == ["context", "show"]:
    print("test-context")
elif args == ["context", "inspect", "test-context"]:
    print(json.dumps([{"Endpoints": {"docker": {"Host": "unix:///fixture.sock"}}}]))
else:
    assert args[:2] == ["--context", "test-context"]
    command = args[2:]
    if command[0] == "info":
        print("test-engine")
    elif command[:2] == ["container", "ls"]:
        if container:
            print(container["Id"])
    elif command[:2] == ["container", "create"]:
        assert not container
        labels = dict(
            command[i + 1].split("=", 1)
            for i, arg in enumerate(command)
            if arg == "--label"
        )
        container = {
            "Id": "c" * 64,
            "Config": {
                "Labels": labels,
                "Image": command[command.index("--init") + 1],
                "User": command[command.index("--user") + 1],
            },
            "HostConfig": {},
            "State": {"Status": "created"},
        }
        state.write_text(json.dumps(container))
        print(container["Id"])
    elif command == ["container", "inspect", container["Id"]]:
        print(json.dumps([container]))
    elif command == ["container", "start", container["Id"]]:
        container["State"]["Status"] = "running"
        state.write_text(json.dumps(container))
        print(container["Id"])
    else:
        assert command[0] == "exec" and container["Id"] in command
        assert container["State"]["Status"] == "running"
        if "--interactive" in command:
            assert (
                "--tty" in command and command[command.index("--user") + 1] == "agent"
            )
            print("Agent shell connected")
            assert input() == "exit"
        elif "apt-get update" in command[-1] and os.getenv("FAIL_SETUP"):
            sys.exit("token=hidden-value")
        elif "apt-get upgrade" in command[-1] and os.getenv("SLOW_SETUP"):
            print("Updating packages", file=sys.stderr)
            print("token=hidden-value", file=sys.stderr)
            time.sleep(20)
