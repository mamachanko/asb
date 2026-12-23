"""Link and identify a Signal device under the selected machine lock."""

import json
import re
import subprocess
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from importlib.resources import files

from asb.command_stream import stream_command
from asb.docker_guest import DockerGuest, check_guest
from asb.hetzner_guest import GuestSSH
from asb.hetzner_provision import start_guest
from asb.hetzner_visit import verify_hetzner_login
from asb.machine import (
    Inventory,
    MachineError,
    MachineRecord,
    _atomic_json,
    observe_machine,
)


@dataclass(frozen=True)
class SignalLink:
    inventory_id: str
    machine_id: str
    attempt_id: str
    device_name: str
    account_id: str | None = None


def read_link(record: MachineRecord) -> SignalLink | None:
    path = record.root / ".asb/signal" / f"{record.id}.json"
    try:
        link = SignalLink(**json.loads(path.read_text()))
        if (
            link.inventory_id == record.inventory_id
            and link.machine_id == record.id
            and re.fullmatch(r"[a-f0-9]{32}", link.attempt_id)
            and link.device_name == f"ASB · {record.name} · {link.attempt_id[:8]}"
            and (
                link.account_id is None
                or str(uuid.UUID(link.account_id)) == link.account_id
            )
        ):
            return link
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    raise MachineError("Cannot verify this machine's saved Signal association.")


def signal_session(record: MachineRecord, *, start: bool) -> DockerGuest | GuestSSH:
    if record.backend == "docker":
        if start:
            check_guest(record, start=True)
        return DockerGuest(record)
    if start and observe_machine(record) == "off":
        start_guest(record)
    session, _ = verify_hetzner_login(record, admin=False)
    return session


def link_signal(
    record: MachineRecord,
    session: DockerGuest | GuestSSH,
    show_qr: Callable[[str, str], None] | None,
) -> SignalLink:
    attempt = uuid.uuid4().hex
    saved = read_link(record)
    link = saved or SignalLink(
        record.inventory_id, record.id, attempt, f"ASB · {record.name} · {attempt[:8]}"
    )
    path = record.root / ".asb/signal" / f"{record.id}.json"
    program = files("asb").joinpath("_guest_signal.py").read_text(encoding="utf-8")
    command = (
        "/usr/bin/python3",
        "-c",
        program,
        "signal-setup",
        json.dumps(asdict(link)),
        "reuse" if saved else "link" if show_qr else "check",
    )

    def event(line: str) -> None:
        if not saved and show_qr and line.startswith("sgnl://linkdevice?"):
            Inventory(record.root).require_unchanged(record)
            _atomic_json(path, asdict(link))
            show_qr(link.device_name, line)

    outcome = ""

    def run(args, env):
        nonlocal outcome
        result = stream_command(
            args, event, timeout=240, env=env, stdin=subprocess.PIPE
        )
        outcome = result.stdout.strip().split("\n")[-1]
        return result.returncode

    try:
        code = session.stream_command("agent", command, terminal=False, run=run)
    except (OSError, subprocess.TimeoutExpired):
        raise MachineError("The Signal setup connection was interrupted.") from None
    if code:
        raise MachineError(
            "The guest agent needs a working signal-cli with JSON-RPC support."
        )
    if outcome == "manual":
        raise MachineError(
            "ASB cannot verify that it linked the existing Signal account. "
            "Left the account and OpenClaw unchanged."
        )
    if outcome == "terminal":
        raise MachineError("Run Signal linking in an interactive terminal.")
    try:
        account = str(uuid.UUID(outcome))
    except ValueError:
        raise MachineError("Could not verify the Signal link.") from None
    if link.account_id and account != link.account_id:
        raise MachineError("The Signal account changed. Check the linked device.")
    Inventory(record.root).require_unchanged(record)
    linked = replace(link, account_id=account)
    _atomic_json(path, asdict(linked))
    return linked
