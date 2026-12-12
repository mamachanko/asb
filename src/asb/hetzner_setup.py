"""Verify first boot using the pinned SSH identity of an owned Hetzner guest."""

import time
from datetime import UTC, datetime
from pathlib import Path

from asb.hetzner_first_boot import FirstBootObservation, observe_first_boot
from asb.hetzner_furnishing import furnish_agent
from asb.hetzner_guest import (
    GuestIdentity,
    GuestSSH,
    GuestSSHError,
    verify_guest_access,
)
from asb.machine import (
    HetznerAllocation,
    MachineError,
    MachineRecord,
    ReadinessCheck,
    SetupProgress,
    _save,
)
from asb.ssh_identity import AgentIdentity, load_operator_key, saved_agent_identity


class HostKeyRequired(MachineError):
    """The operator needs to obtain the fingerprint from the provider console."""


def _guest_endpoint(record: MachineRecord) -> tuple[HetznerAllocation, str]:
    allocation = record.hetzner
    if allocation is None or allocation.address is None or record.provider_id is None:
        raise MachineError("No verified Hetzner allocation is recorded.")
    return allocation, allocation.address


def _login_identity(
    record: MachineRecord, allocation: HetznerAllocation
) -> Path | AgentIdentity:
    if allocation.ssh_agent_public_key is not None:
        return saved_agent_identity(
            record.name, allocation.ssh_agent_public_key, allocation.ssh_key_fingerprint
        )
    assert allocation.ssh_public_key_path is not None
    public_key = Path(allocation.ssh_public_key_path)
    private_key = public_key.with_suffix("") if public_key.suffix == ".pub" else None
    return private_key if private_key and private_key.is_file() else public_key


def guest_session(record: MachineRecord) -> GuestSSH:
    """Construct the pinned session for a machine with verified provider identity."""
    allocation, address = _guest_endpoint(record)
    if allocation.host_public_key is None:
        raise HostKeyRequired(
            "Open this server in the authenticated Hetzner Console. Save the two "
            "login banner lines beginning 'ASB machine' and 'ASB host key' in a file "
            "and pass it with --host-key-console. Wait for the banner on first boot."
        )
    identity = _login_identity(record, allocation)
    return GuestSSH(record.id, address, identity, allocation.host_public_key)


def _pin_guest(record: MachineRecord, host_key_console: Path | str | None) -> GuestSSH:
    allocation, address = _guest_endpoint(record)
    if allocation.host_public_key is not None or host_key_console is None:
        return guest_session(record)
    banner = host_key_console
    if isinstance(host_key_console, Path):
        try:
            banner = host_key_console.expanduser().read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise MachineError(
                f"Cannot read the host key console lines at {host_key_console}."
            ) from error
    identity = _login_identity(record, allocation)
    ssh = GuestSSH.from_console(record.id, address, identity, banner)
    allocation.host_public_key = ssh.host_public_key
    _save(record)
    return ssh


def _verify_access(record: MachineRecord, ssh: GuestSSH) -> None:
    allocation = record.hetzner
    assert allocation is not None
    public_key = allocation.ssh_agent_public_key
    if public_key is None:
        assert allocation.ssh_public_key_path is not None
        key = load_operator_key(Path(allocation.ssh_public_key_path))
        if key.fingerprint != allocation.ssh_key_fingerprint:
            raise MachineError(
                "Restore the operator SSH public key from the purchase review."
            )
        public_key = key.public_key
    verify_guest_access(ssh, GuestIdentity(record.name, public_key, record.id))


def _boot_detail(boot: FirstBootObservation) -> str:
    return f"{boot.detail}. Reboot pending." if boot.reboot_pending else boot.detail


def observe_host(record: MachineRecord, ssh: GuestSSH) -> ReadinessCheck:
    """Read guest health and propagate SSH transport failures."""
    if ssh.machine_id != record.id:
        return ReadinessCheck("Host", False, "The SSH pin belongs to another machine.")
    boot = observe_first_boot(ssh.run)
    if boot.state != "completed":
        return ReadinessCheck(
            "Host", False if boot.state == "failed" else None, _boot_detail(boot)
        )
    try:
        _verify_access(record, ssh)
    except GuestSSHError:
        raise
    except MachineError as error:
        return ReadinessCheck("Host", False, str(error))
    return ReadinessCheck("Host", True, _boot_detail(boot))


def last_verified_hetzner_step(record: MachineRecord) -> str | None:
    allocation = record.hetzner
    assert allocation is not None
    if record.provisioned:
        return f"Host ready · {allocation.host_verified_at}"
    if record.step == "packages":
        return "Cloud-init and Ubuntu security updates"
    if allocation.host_public_key:
        return "SSH host key"
    return "Hetzner allocation" if record.provider_id else None


def _complete_host(
    record: MachineRecord,
    progress: SetupProgress | None,
    host_key_console: Path | str | None,
) -> GuestSSH:
    """Continue by observing cloud-init. Neither this run nor resume starts updates."""
    if progress:
        progress.step("Verifying the recorded SSH host key")
    ssh = _pin_guest(record, host_key_console)

    if progress:
        progress.step(
            "Waiting for cloud-init and checking security updates", polling=True
        )
    previous_output = ()
    while True:
        boot = observe_first_boot(ssh.run)
        detail = _boot_detail(boot)
        if progress:
            progress.checked(detail)
            for line in boot.recent_output:
                if line not in previous_output:
                    progress.output(line)
            previous_output = boot.recent_output
        if boot.state == "completed":
            break
        if boot.state != "active":
            raise MachineError(f"Guest first boot {boot.state}: {detail}")
        time.sleep(2)

    if record.step == "allocated":
        record.step = "packages"
        _save(record)
    if progress:
        progress.step("Verifying guest accounts, SSH policy and fresh logins")
    _verify_access(record, ssh)
    allocation = record.hetzner
    assert allocation is not None
    allocation.host_verified_at = datetime.now(UTC).isoformat(timespec="seconds")
    allocation.reboot_pending = boot.reboot_pending
    record.step = "baseline"
    record.readiness = "unknown"
    record.checked_at = allocation.host_verified_at
    record.error = None
    _save(record)
    return ssh


def complete_hetzner_setup(
    record: MachineRecord,
    progress: SetupProgress | None,
    host_key_console: Path | str | None,
) -> None:
    """Verify setup with the pinned key or trusted banner text or file."""
    ssh = _complete_host(record, progress, host_key_console)
    try:
        agent = furnish_agent(ssh.run, progress)
    except KeyboardInterrupt as error:
        raise MachineError(
            "Agent environment unknown: furnishing was interrupted."
        ) from error
    if agent.passed is not True:
        record.readiness = "unknown" if agent.passed is None else "failed"
        state = "unknown" if agent.passed is None else "incomplete"
        raise MachineError(f"{agent.name} {state}: {agent.detail}")

    allocation = record.hetzner
    assert allocation is not None
    allocation.agent_verified_at = datetime.now(UTC).isoformat(timespec="seconds")
    record.checked_at = allocation.agent_verified_at
    record.step = "ready"
    record.readiness = "ready"
    _save(record)
