"""Simulate SSH and the guest's first-boot record in separate CLI processes."""

import json
import os
import sys
import time
from pathlib import Path

HOST_KEY = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHpj4ghnVu6aNHGpnGO2WFo7SCEM2p0kVUVV7ZuuirII"
)
state_file = Path(os.environ["ASB_HETZNER_FIXTURE"]) / "guest.json"
state = json.loads(state_file.read_text())
commands = state["commands"]


def record(command):
    commands.append(command)
    state_file.write_text(json.dumps(state))


if Path(sys.argv[0]).name == "ssh-keyscan":
    assert "ed25519" in sys.argv
    record("keyscan")
    print(f"{sys.argv[-1]} {HOST_KEY}")
else:
    assert "StrictHostKeyChecking=yes" in sys.argv
    assert "ForwardAgent=no" in sys.argv
    host_alias = next(
        arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("HostKeyAlias=")
    )
    known_hosts = next(
        arg.split('"')[1] for arg in sys.argv if arg.startswith("UserKnownHostsFile=")
    )
    assert Path(known_hosts).read_text() == f"{host_alias} {HOST_KEY}\n"
    role = sys.argv[sys.argv.index("-l") + 1]
    command = sys.argv[-1]
    if state["mode"] == "timeout":
        record("ssh-timeout")
        print(
            f"ssh: connect to host {sys.argv[-2]} port 22: Operation timed out",
            file=sys.stderr,
        )
        sys.exit(255)
    if "/var/lib/asb/first-boot" in command:
        assert role == "admin"
        assert command.endswith("observe /var/lib/asb/first-boot")
        record("observe")
        if state["mode"] == "disconnect" and commands.count("observe") > 1:
            print("Connection closed during package verification", file=sys.stderr)
            sys.exit(255)
        if state["mode"] == "failed":
            print(
                json.dumps(
                    {
                        "state": "failed",
                        "detail": "Unable to refresh the Ubuntu security package index",
                        "reboot_pending": False,
                    }
                )
            )
            sys.exit(0)
        active = state["mode"] == "disconnect"
        print(
            json.dumps(
                {
                    "state": "active" if active else "completed",
                    "detail": "Applying Ubuntu security updates"
                    if active
                    else "Updates verified",
                    "reboot_pending": None if active else True,
                }
            )
        )
    elif "Unexpected SSH login user" in command:
        assert role in {"admin", "agent"}
        record(f"{role}-policy")
    elif "Worktrunk Bash function is missing" in command:
        assert role == "agent"
        assert "--login -ic" in command
        record("agent-readiness")
        if not state.get("agent_ready", True):
            print("Worktrunk Bash function is missing.", file=sys.stderr)
            sys.exit(1)
    elif "asb-agent-dependencies-" in command:
        assert role == "admin"
        record("agent-dependencies")
    elif "Install" in command and "install_tool" in command:
        assert role == "agent"
        record("agent-install")
        if state.get("progress"):
            print("Installing yq 4.52.2.", flush=True)
            print("Log record with guest-private-secret", file=sys.stderr, flush=True)
            for _ in range(100):
                if (state_file.parent / "allow-furnish").is_file():
                    break
                time.sleep(0.05)
        if state.get("furnish_error"):
            print(state["furnish_error"], file=sys.stderr)
            sys.exit(1)
        state["agent_ready"] = True
        state_file.write_text(json.dumps(state))
        print("yq 4.52.2 installed.")
    elif "asb-openclaw.service" in command and command.endswith(" observe"):
        assert role == "agent"
        record("gateway")
        gateway = state.get("gateway")
        passed = None if gateway == "absent" else gateway != "failed"
        print(
            json.dumps(
                {
                    "passed": passed,
                    "detail": {
                        True: "Gateway passed",
                        False: "Gateway failed",
                        None: "OpenClaw has not been installed.",
                    }[passed],
                }
            )
        )
    elif command in {"exec /bin/bash", "exec /bin/bash -l"}:
        assert role == "agent"
        assert ("-tt" in sys.argv) == command.endswith("-l")
        record("agent-shell")
        print("agent /home/agent sandbox", flush=True)
        for line in sys.stdin:
            if line.startswith("exit"):
                sys.exit(int(line.removeprefix("exit").strip() or "0"))
    else:
        raise AssertionError(f"Unexpected guest command for {role}")
