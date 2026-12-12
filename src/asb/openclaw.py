"""Install and independently check OpenClaw over the pinned guest SSH session."""

import json
import shlex
from importlib.resources import files

from asb.hetzner_guest import GuestSSH
from asb.hetzner_provision import GuestAccessUnavailable, running_guest_session
from asb.machine import MachineError, MachineRecord, ReadinessCheck

GATEWAY = "OpenClaw gateway"


def openclaw_session(record: MachineRecord) -> GuestSSH | None:
    try:
        return running_guest_session(record)
    except GuestAccessUnavailable:
        return None


def _guest_command(action: str) -> str:
    program = files("asb").joinpath("_guest_openclaw.py").read_text(encoding="utf-8")
    return shlex.join(("/usr/bin/python3", "-c", program, action))


def install_openclaw(ssh: GuestSSH) -> ReadinessCheck:
    commands = (
        (
            "agent",
            _guest_command("install"),
            950,
            "Installing the pinned OpenClaw runtime",
        ),
        (
            "admin",
            "/usr/bin/sudo -n /usr/bin/loginctl enable-linger agent",
            30,
            "Enabling the agent user manager at boot",
        ),
        ("agent", _guest_command("activate"), 140, "Starting the OpenClaw gateway"),
    )
    for user, command, timeout, stage in commands:
        result = ssh.run(user, command, timeout=timeout)
        if result.returncode:
            detail = (result.stderr.strip() or result.stdout.strip()).splitlines()
            reason = detail[-1] if detail else f"exit status {result.returncode}"
            raise MachineError(f"{stage}: {reason}")
    return observe_openclaw(ssh)


def observe_openclaw(ssh: GuestSSH) -> ReadinessCheck:
    result = ssh.run("agent", _guest_command("observe"), timeout=35)
    if result.returncode:
        return ReadinessCheck(GATEWAY, False, "Could not check the OpenClaw service.")
    try:
        observation = json.loads(result.stdout)
        passed = observation["passed"]
        detail = observation["detail"]
        if (passed is not None and type(passed) is not bool) or not isinstance(
            detail, str
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        return ReadinessCheck(GATEWAY, False, "Invalid gateway check response.")
    return ReadinessCheck(GATEWAY, passed, detail)
