"""Reconcile a verified Signal link with the guest's managed OpenClaw."""

import json
import shlex
from dataclasses import asdict

from asb.docker_guest import DockerGuest
from asb.hetzner_guest import GuestSSH
from asb.machine import Inventory, MachineError, MachineRecord
from asb.openclaw import model_guest_program
from asb.signal_link import SignalLink, SignalRetry, link_signal, read_link

_OUTCOMES = {
    "skip": "",
    "manual": (
        "Signal channel unchanged. ASB cannot verify that it linked "
        "the existing Signal account."
    ),
    "changed": "Signal channel unchanged. The device changed. Check the bot phone.",
    "occupied": "Signal channel unchanged. Check the service on guest port 8080.",
    "plugin": "Signal channel not connected. Check the official Signal plugin.",
    "custom": (
        "Signal channel unchanged. Review the custom Signal account, "
        "transport or plugin policy in OpenClaw."
    ),
    "connected": (
        "Signal channel connected. Replies depend on access, pairing "
        "and a working model."
    ),
    "absent": "Signal channel pending. Install OpenClaw to connect this device.",
}
_UNVERIFIED = "Signal channel not verified. Check OpenClaw."


def _duplicate_warning(record: MachineRecord, link: SignalLink) -> str:
    others = []
    for machine in Inventory(record.root).records(errors=[]):
        if machine.inventory_id != record.inventory_id or machine.id == record.id:
            continue
        try:
            other = read_link(machine)
        except MachineError:
            continue
        if other and other.account_id == link.account_id:
            others.append(machine.name)
    if not others:
        return ""
    return (
        f"\nWarning: This bot is also linked on {', '.join(others)}. "
        "Multiple gateways could send duplicate replies."
    )


def connect_signal(
    record: MachineRecord,
    session: DockerGuest | GuestSSH,
    link: SignalLink | None,
    *,
    retry: str,
) -> str:
    """Run after the setup process exits, still under the selected machine lock."""
    command = shlex.join(
        (
            "/usr/bin/python3",
            "-c",
            model_guest_program("_guest_signal_channel", "_guest_signal_state"),
            "signal-channel",
            record.backend,
            json.dumps(asdict(link) if link else None),
        )
    )
    warning = ""
    try:
        if link:
            warning = _duplicate_warning(record, link)
        Inventory(record.root).require_unchanged(record)
        if read_link(record) != link:
            return "Signal channel unchanged. The saved association changed."
        result = session.run("agent", command, timeout=1000)
    except MachineError:
        outcome = ""
    else:
        outcome = result.stdout.strip().split("\n")[-1] if not result.returncode else ""
    if outcome == "mismatch" and link:
        return (
            "Signal channel unchanged. The custom OpenClaw account differs. "
            "If you linked the wrong phone, open Signal → Settings → Linked devices. "
            f"Remove {link.device_name}."
        ) + warning
    message = _OUTCOMES.get(outcome, _UNVERIFIED)
    if outcome in ("occupied", "plugin") or outcome not in _OUTCOMES:
        message += f"\nRetry: {retry}"
    return message + warning


def connect_saved_signal(
    record: MachineRecord, session: DockerGuest | GuestSSH, *, retry: str
) -> str:
    try:
        if not read_link(record):
            return connect_signal(record, session, None, retry=retry)
        link = link_signal(record, session, None)
    except SignalRetry as error:
        return f"Signal channel unchanged. {error}\nRetry: {retry}"
    except MachineError as error:
        return f"Signal channel unchanged. {error}"
    message = connect_signal(record, session, link, retry=retry)
    return f"Signal device linked: {link.device_name}\n{message}"
