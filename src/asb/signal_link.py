"""Link and identify a Signal device under the selected machine lock."""

import json
import re
import subprocess
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from asb.command_stream import stream_command
from asb.docker_guest import DockerGuest, check_guest
from asb.hetzner_guest import GuestSSH
from asb.hetzner_provision import start_guest
from asb.hetzner_visit import verify_hetzner_login
from asb.machine import (
    NAME_PATTERN,
    Inventory,
    MachineError,
    MachineRecord,
    QualifiedMachineID,
    _atomic_json,
    _lock,
    observe_machine,
)
from asb.openclaw import model_guest_program

_VERSION = r"0\.14\.11(?:\+[A-Za-z0-9.-]+)?"
_INCOMPATIBLE = "Signal linking requires signal-cli 0.14.11 on the guest."


class SignalRetry(MachineError):
    """The operation can be retried on the original machine."""


class SignalDeviceLimit(MachineError):
    pass


@dataclass(frozen=True)
class SignalLink:
    inventory_id: str
    machine_id: str
    attempt_id: str
    device_name: str
    account_id: str | None = None


def _directory(root: Path) -> Path:
    return root / ".asb/signal"


def _link_path(root: Path, machine_id: str) -> Path:
    return _directory(root) / f"{machine_id}.json"


def read_link(record: MachineRecord) -> SignalLink | None:
    target = QualifiedMachineID(record.inventory_id, record.id)
    return saved_link(record.root, target, record.name)


def saved_link(
    root: Path, target: QualifiedMachineID | str, name: str | None = None
) -> SignalLink | None:
    if isinstance(target, str):
        if not _directory(root).is_dir():
            return None
        target = QualifiedMachineID.parse(target) or QualifiedMachineID(
            Inventory(root).identity(), target
        )
    path = _link_path(root, target.machine_id)
    try:
        link = SignalLink(**json.loads(path.read_text()))
        _, saved_name, _ = link.device_name.split(" · ")
        if (
            NAME_PATTERN.fullmatch(saved_name)
            and (name is None or saved_name == name)
            and link.inventory_id == target.inventory_id
            and link.machine_id == target.machine_id
            and re.fullmatch(r"[a-f0-9]{32}", link.attempt_id)
            and link.device_name == f"ASB · {saved_name} · {link.attempt_id[:8]}"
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


def _cleanup_reminder(
    inventory: Inventory, target: QualifiedMachineID
) -> SignalLink | None:
    # The association survives deletion. Its machine record disappearing makes
    # it a reminder, even if ASB exited before printing the deletion result.
    try:
        inventory.record_path(target.machine_id).lstat()
    except FileNotFoundError:
        return saved_link(inventory.root, target)
    except OSError as error:
        raise MachineError(f"Cannot check the machine record: {error}") from error
    return None


def pending_cleanup(inventory: Inventory) -> list[SignalLink]:
    directory = _directory(inventory.root)
    try:
        paths = sorted(directory.iterdir())
    except FileNotFoundError:
        return []
    except OSError as error:
        raise MachineError(f"Cannot read Signal reminders: {error}") from error
    identity = inventory.identity()
    pending = []
    for path in paths:
        if path.suffix == ".json":
            target = QualifiedMachineID(identity, path.stem)
            if link := _cleanup_reminder(inventory, target):
                pending.append(link)
    return pending


def confirm_cleanup(inventory: Inventory, link: SignalLink) -> None:
    target = QualifiedMachineID(link.inventory_id, link.machine_id)
    record = inventory.record_path(target.machine_id)
    with _lock(record.with_suffix(".lock"), "confirm Signal cleanup"):
        if (
            inventory.identity() != target.inventory_id
            or _cleanup_reminder(inventory, target) != link
        ):
            raise MachineError("The Signal reminder changed. Review it again.")
        _link_path(inventory.root, target.machine_id).unlink()


def signal_session(record: MachineRecord, *, start: bool) -> DockerGuest | GuestSSH:
    if record.backend == "docker":
        if start:
            check_guest(record, start=True)
        return DockerGuest(record)
    if start and observe_machine(record) == "off":
        start_guest(record)
    session, _ = verify_hetzner_login(record, admin=False)
    return session


def signal_unavailable(record: MachineRecord) -> str:
    """Check the executable without opening accounts or requesting a link."""
    session = signal_session(record, start=False)
    result = session.run(
        "agent", 'PATH="$HOME/.local/bin:$PATH" signal-cli --version', timeout=15
    )
    if result.returncode == 127:
        return "The guest agent needs a working signal-cli."
    if result.returncode:
        raise MachineError("Could not check the guest agent's signal-cli version.")
    version = result.stdout.strip().partition(" (")[0]
    if not re.fullmatch("signal-cli " + _VERSION, version):
        return _INCOMPATIBLE
    return ""


def link_signal(
    record: MachineRecord,
    session: DockerGuest | GuestSSH,
    show_qr: Callable[[str, str], None] | None,
    on_idle: Callable[[], None] | None = None,
    undisplayed: Callable[[], bool] | None = None,
) -> SignalLink:
    attempt = uuid.uuid4().hex
    saved = read_link(record)
    link = saved or SignalLink(
        record.inventory_id, record.id, attempt, f"ASB · {record.name} · {attempt[:8]}"
    )
    path = _link_path(record.root, record.id)
    program = model_guest_program(
        "_guest_signal", "_guest_signal_state", "_guest_signal_channel"
    )
    command = (
        "/usr/bin/python3",
        "-c",
        program,
        "signal-setup",
        record.backend,
        _VERSION,
        json.dumps(asdict(link)),
    )

    def check_target() -> None:
        try:
            Inventory(record.root).require_unchanged(record)
            if read_link(record) != saved:
                raise MachineError("The saved Signal association changed.")
        except MachineError as error:
            raise MachineError(
                f"{error} Check {link.device_name} on the bot phone under "
                "Signal → Settings → Linked devices."
            ) from None

    def event(line: str) -> None:
        nonlocal saved
        if not link.account_id and show_qr and line.startswith("sgnl://linkdevice?"):
            check_target()
            _atomic_json(path, asdict(link))
            saved = link
            show_qr(link.device_name, line)

    outcome = ""

    def run(args, env):
        nonlocal outcome
        result = stream_command(
            args,
            event,
            timeout=240,
            env=env,
            stdin=subprocess.PIPE,
            on_idle=on_idle,
            on_interrupt=lambda: b"x" if undisplayed and undisplayed() else b"",
        )
        outcome = result.stdout.strip().split("\n")[-1]
        return result.returncode

    try:
        while True:
            if saved:
                mode = "retry" if show_qr else "reuse"
            else:
                mode = "link" if show_qr else "check"
            code = session.stream_command(
                "agent", (*command, mode), terminal=False, run=run
            )
            if code or outcome != "expired" or not show_qr:
                break
            check_target()
    except (OSError, subprocess.TimeoutExpired):
        code = 1
    if outcome == "incompatible":
        raise MachineError(_INCOMPATIBLE)
    if outcome == "limit":
        raise SignalDeviceLimit(
            "Signal reached its device limit. On the primary bot phone, open "
            "Signal → Settings → Linked devices and remove an unused device."
        )
    if outcome == "busy":
        raise SignalRetry(
            "Signal setup is still running on the guest. Wait a few seconds."
        )
    if outcome == "mismatch":
        raise MachineError(
            "Signal account mismatch. OpenClaw was left unchanged. "
            f"Remove {link.device_name} on the phone used to scan the code "
            "under Signal → Settings → Linked devices."
        )
    if outcome == "revoked":
        raise MachineError(
            f"Signal device {link.device_name} is no longer registered and may have "
            "been revoked. Check Signal → Settings → Linked devices on the bot phone."
        )
    if (code or outcome == "uncertain") and saved:
        raise SignalRetry(
            "ASB cannot verify the Signal link. On the bot phone, check "
            f"Signal → Settings → Linked devices for {link.device_name}. "
            "Run Signal linking again to check the guest."
        )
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
        raise SignalRetry("Run Signal linking in an interactive terminal.")
    try:
        account = str(uuid.UUID(outcome))
    except ValueError:
        raise MachineError("Could not verify the Signal link.") from None
    if link.account_id and account != link.account_id:
        raise MachineError("The Signal account changed. Check the linked device.")
    check_target()
    linked = replace(link, account_id=account)
    _atomic_json(path, asdict(linked))
    return linked
