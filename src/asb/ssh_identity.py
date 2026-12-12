"""Discover operator keys through the effective OpenSSH agent configuration."""

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from asb.machine import MachineError

OPERATOR_KEY_TYPES = {
    "ssh-ed25519",
    "ssh-rsa",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
    "sk-ssh-ed25519@openssh.com",
    "sk-ecdsa-sha2-nistp256@openssh.com",
}


@dataclass(frozen=True)
class OperatorKey:
    path: Path | None
    public_key: str
    fingerprint: str
    label: str = ""


@dataclass(frozen=True)
class AgentIdentity:
    socket: str
    public_key: str

    def environment(self) -> dict[str, str]:
        return {**os.environ, "SSH_AUTH_SOCK": self.socket}


def _fingerprint(key: str) -> str:
    fields = subprocess.run(
        ["ssh-keygen", "-l", "-E", "sha256", "-f", "-"],
        input=f"{key}\n",
        text=True,
        capture_output=True,
        check=True,
        timeout=10,
    ).stdout.split()
    if len(fields) < 2 or not fields[1].startswith("SHA256:"):
        raise ValueError("Missing SSH key fingerprint.")
    return fields[1]


def load_operator_key(path: Path | None) -> OperatorKey:
    path = (path or Path("~/.ssh/id_ed25519.pub")).expanduser().resolve()
    try:
        key = path.read_text().strip()
    except (OSError, UnicodeError) as error:
        raise MachineError(
            f"Cannot read SSH public key at {path}. Pass --ssh-key."
        ) from error
    if len(key.splitlines()) != 1 or not key.startswith(("ssh-", "ecdsa-", "sk-")):
        raise MachineError(f"Use a single OpenSSH public key at {path}.")
    try:
        fingerprint = _fingerprint(key)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise MachineError(f"Cannot fingerprint SSH public key at {path}.") from error
    return OperatorKey(path, key, fingerprint)


def configured_agent(name: str) -> str | None:
    try:
        result = subprocess.run(
            ["ssh", "-G", "-T", "--", name],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    agent = next(
        (
            line.removeprefix("identityagent ")
            for line in result.stdout.splitlines()
            if line.startswith("identityagent ")
        ),
        "SSH_AUTH_SOCK",
    )
    if agent == "none":
        return None
    if agent == "SSH_AUTH_SOCK" or re.fullmatch(r"\$[A-Za-z_][A-Za-z0-9_]*", agent):
        return os.environ.get(agent.removeprefix("$")) or None
    return os.path.expanduser(agent) or None


def agent_keys(socket: str | None) -> list[OperatorKey]:
    if socket is None:
        return []
    try:
        result = subprocess.run(
            ["ssh-add", "-L"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            check=True,
            timeout=10,
            env={**os.environ, "SSH_AUTH_SOCK": socket},
        )
    except (OSError, subprocess.SubprocessError):
        return []

    keys: dict[str, OperatorKey] = {}
    for line in result.stdout.splitlines():
        fields = line.split(maxsplit=2)
        if len(fields) < 2 or fields[0] not in OPERATOR_KEY_TYPES:
            continue
        public_key = f"{fields[0]} {fields[1]}"
        if public_key in keys:
            continue
        try:
            fingerprint = _fingerprint(public_key)
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
        comment = fields[2] if len(fields) == 3 else ""
        label = "".join(char for char in comment if char.isprintable()).strip()
        keys[public_key] = OperatorKey(
            None, public_key, fingerprint, label or fields[0]
        )
    return list(keys.values())


def saved_agent_identity(name: str, public_key: str, fingerprint: str) -> AgentIdentity:
    socket = configured_agent(name)
    if socket and any(
        key.public_key == public_key and key.fingerprint == fingerprint
        for key in agent_keys(socket)
    ):
        return AgentIdentity(socket, public_key)
    raise MachineError(
        f"The configured SSH agent for {name} does not offer {fingerprint}. "
        "Unlock the agent and make the key selected at purchase available."
    )
