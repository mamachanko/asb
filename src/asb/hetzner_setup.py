"""Verify first boot using the pinned SSH identity of an owned Hetzner guest."""

import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from asb.hetzner_first_boot import FirstBootObservation, observe_first_boot
from asb.hetzner_furnishing import furnish_agent
from asb.hetzner_guest import (
    GuestIdentity,
    GuestSSH,
    GuestSSHError,
    GuestSSHIdentityError,
    GuestSSHTransientConnectError,
    guest_ssh_failure,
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
from asb.machine_recovery import resume_command
from asb.ssh_identity import AgentIdentity, load_operator_key, saved_agent_identity


class ExistingMachineRebootRequired(MachineError):
    """Only initial provisioning may automatically restart a machine."""


class HetznerSetupUnknown(MachineError):
    """The guest setup check returned no reliable result."""


class HetznerSetupInterrupted(MachineError):
    """The local setup observer was interrupted."""


def _guest_endpoint(record: MachineRecord) -> tuple[HetznerAllocation, str]:
    allocation = record.hetzner
    if allocation is None or allocation.address is None or record.provider_id is None:
        raise MachineError("No verified Hetzner allocation is recorded.")
    return allocation, allocation.address


def _login_identity(
    record: MachineRecord, allocation: HetznerAllocation
) -> Path | AgentIdentity:
    if allocation.ssh_agent_public_key is not None:
        try:
            return saved_agent_identity(
                record.name,
                allocation.ssh_agent_public_key,
                allocation.ssh_key_fingerprint,
            )
        except MachineError as error:
            raise GuestSSHIdentityError(str(error)) from error
    assert allocation.ssh_public_key_path is not None
    public_key = Path(allocation.ssh_public_key_path)
    private_key = public_key.with_suffix("") if public_key.suffix == ".pub" else None
    return private_key if private_key and private_key.is_file() else public_key


def guest_session(record: MachineRecord) -> GuestSSH:
    """Construct the pinned session for a machine with verified provider identity."""
    allocation, address = _guest_endpoint(record)
    if allocation.host_public_key is None:
        raise MachineError(f"To verify access, run: {resume_command(record)}")
    identity = _login_identity(record, allocation)
    return GuestSSH(record.id, address, identity, allocation.host_public_key)


def _pin_guest(record: MachineRecord, host_key_console: Path | str | None) -> GuestSSH:
    allocation, address = _guest_endpoint(record)
    banner = host_key_console
    if isinstance(host_key_console, Path):
        try:
            banner = host_key_console.expanduser().read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise GuestSSHIdentityError(
                f"Cannot read the host key console lines at {host_key_console}."
            ) from error
    if allocation.host_public_key is not None:
        ssh = guest_session(record)
        if banner is not None:
            ssh.verify_console(banner)
        return ssh
    identity = _login_identity(record, allocation)
    ssh = (
        GuestSSH.discover(record.id, address, identity)
        if banner is None
        else GuestSSH.from_console(record.id, address, identity, banner)
    )
    allocation.host_public_key = ssh.host_public_key
    _save(record)
    return ssh


def _verify_access(record: MachineRecord, ssh: GuestSSH) -> None:
    allocation = record.hetzner
    assert allocation is not None
    public_key = allocation.ssh_agent_public_key
    if public_key is None:
        assert allocation.ssh_public_key_path is not None
        try:
            key = load_operator_key(Path(allocation.ssh_public_key_path))
        except MachineError as error:
            raise GuestSSHIdentityError(str(error)) from error
        if key.fingerprint != allocation.ssh_key_fingerprint:
            raise GuestSSHIdentityError(
                "Restore the operator SSH public key from the purchase review."
            )
        public_key = key.public_key
    verify_guest_access(ssh, GuestIdentity(record.name, public_key, record.id))


def _boot_detail(boot: FirstBootObservation) -> str:
    return f"{boot.detail}. Reboot pending." if boot.reboot_pending else boot.detail


def observe_host(
    record: MachineRecord, ssh: GuestSSH
) -> tuple[ReadinessCheck, bool | None]:
    """Read guest health and the current reboot requirement without mutating state."""
    if ssh.machine_id != record.id:
        return ReadinessCheck(
            "Host", False, "The SSH pin belongs to another machine."
        ), None
    boot = observe_first_boot(ssh.run)
    if boot.state != "completed":
        return ReadinessCheck(
            "Host", False if boot.state == "failed" else None, _boot_detail(boot)
        ), None
    if boot.reboot_pending:
        return ReadinessCheck("Host", False, _boot_detail(boot)), True
    if record.hetzner and record.hetzner.reboot_boot_id:
        return ReadinessCheck("Host", None, "Resume to verify the reboot."), None
    try:
        _verify_access(record, ssh)
    except GuestSSHError:
        raise
    except MachineError as error:
        return ReadinessCheck("Host", False, str(error)), False
    return ReadinessCheck("Host", True, _boot_detail(boot)), False


def last_verified_hetzner_step(record: MachineRecord) -> str | None:
    allocation = record.hetzner
    assert allocation is not None
    if record.setup_complete and allocation.agent_verified_at:
        return f"Agent environment ready · {allocation.agent_verified_at}"
    if record.provisioned:
        return f"Host ready · {allocation.host_verified_at}"
    if record.step == "packages":
        return "Cloud-init and Ubuntu security updates"
    if allocation.host_public_key:
        return "SSH host key"
    return "Hetzner allocation" if record.provider_id else None


_REBOOT_TIMEOUT = 180
_BOOT_ID = "cat /proc/sys/kernel/random/boot_id"


def _boot_id(ssh: GuestSSH) -> str:
    result = ssh.run("admin", _BOOT_ID, timeout=12)
    try:
        value = result.stdout.strip()
        if result.returncode or str(UUID(value)) != value:
            raise ValueError
        return value
    except ValueError as error:
        raise HetznerSetupUnknown("Could not verify the guest boot ID.") from error


def _request_reboot(
    record: MachineRecord, ssh: GuestSSH, progress: SetupProgress | None
) -> None:
    allocation = record.hetzner
    assert allocation is not None
    allocation.reboot_pending = True
    record.readiness = "unknown"
    if record.step == "ready" or allocation.agent_verified_at:
        raise ExistingMachineRebootRequired(
            "Reboot pending. ASB will not restart an existing machine."
        )
    if progress:
        progress.step("Restarting the machine to apply updates")
    previous = _boot_id(ssh)
    allocation.reboot_boot_id = previous
    allocation.host_verified_at = None
    record.step = "packages"
    record.error = None
    allocation.setup_issue = None
    _save(record)
    try:
        result = ssh.run(
            "admin",
            f'test "$({_BOOT_ID})" = "{previous}" && test -e /run/reboot-required '
            "&& sudo -n /usr/bin/systemctl reboot",
            timeout=15,
        )
    except GuestSSHIdentityError:
        raise
    except GuestSSHError:
        # A reboot can close the transport before systemctl responds.
        return
    if result.returncode:
        raise MachineError(
            "Reboot request failed. Check the server in Hetzner Console, "
            "restart it if needed and resume setup."
        )


def _wait_for_restart(ssh: GuestSSH, previous: str, deadline: float) -> None:
    while time.monotonic() < deadline:
        try:
            if _boot_id(ssh) != previous:
                return
        except GuestSSHIdentityError:
            raise
        except GuestSSHError:
            pass
        time.sleep(2)
    raise HetznerSetupUnknown(
        "The server did not restart or reconnect in time. Check Hetzner Console, "
        "restart it if needed and resume setup."
    )


def _wait_for_updates(
    record: MachineRecord,
    ssh: GuestSSH,
    progress: SetupProgress | None,
    deadline: float | None = None,
) -> FirstBootObservation:
    allocation = record.hetzner
    assert allocation is not None
    try:
        boot = observe_first_boot(ssh.run)
    except GuestSSHTransientConnectError:
        time.sleep(1)
        boot = observe_first_boot(ssh.run)

    if progress:
        progress.verified("SSH identity verified")
    previous_phase = None
    seen: set[str] = set()
    while True:
        detail = _boot_detail(boot)
        if boot.state == "active" and (
            allocation.first_boot_detail != detail or record.error is not None
        ):
            allocation.first_boot_detail = detail
            allocation.setup_issue = None
            record.error = None
            _save(record)
        if progress:
            # The security update worker runs inside cloud-init. Neither is
            # verified until cloud-init ends and the package audit succeeds.
            if (previous_phase is None and deadline is None) or (
                boot.state == "active" and boot.updating != previous_phase
            ):
                progress.step(
                    "Applying Ubuntu security updates"
                    if boot.updating
                    else "Checking cloud-init",
                    polling=True,
                )
                previous_phase = boot.updating
            progress.checked(boot.detail)
            for line in boot.recent_output:
                if line not in seen:
                    progress.output(line)
                    seen.add(line)
        if boot.state == "completed":
            if progress:
                progress.verified("Ubuntu security updates verified")
                progress.verified("Cloud-init finished")
            return boot
        if boot.state == "unverified":
            raise HetznerSetupUnknown(f"Guest first boot unverified: {detail}")
        if boot.state == "failed":
            raise MachineError(f"Guest first boot failed: {detail}")
        if deadline is not None and time.monotonic() >= deadline:
            raise HetznerSetupUnknown(
                "Cloud-init is still running after reboot. Resume to check again."
            )
        time.sleep(2)
        boot = observe_first_boot(ssh.run)


def _settle_updates(
    record: MachineRecord,
    ssh: GuestSSH,
    progress: SetupProgress | None,
    *,
    initial: bool = False,
) -> bool:
    """Only request a reboot once. A resumed checkpoint is observation-only."""
    allocation = record.hetzner
    assert allocation is not None
    # Later audits see the same first-boot log. Show it only once per run.
    boot_progress = progress if initial else None
    if allocation.reboot_boot_id is None:
        boot = _wait_for_updates(record, ssh, boot_progress)
        if not boot.reboot_pending:
            return False
        _request_reboot(record, ssh, progress)
        boot_progress = None
    if progress:
        progress.step("Waiting for the machine to reconnect after reboot", polling=True)
    assert allocation.reboot_boot_id is not None
    deadline = time.monotonic() + _REBOOT_TIMEOUT
    _wait_for_restart(ssh, allocation.reboot_boot_id, deadline)
    if progress:
        progress.step("Checking Ubuntu updates after reboot", polling=True)
    boot = _wait_for_updates(record, ssh, boot_progress, deadline)
    if boot.reboot_pending:
        raise MachineError(
            "The machine still requires a reboot. Check updates in Hetzner Console "
            "before restarting manually and resuming setup."
        )
    if progress:
        progress.verified("Reboot verified")
    return True


def _complete_host(
    record: MachineRecord,
    progress: SetupProgress | None,
    host_key_console: Path | str | None,
) -> GuestSSH:
    """Continue by observing cloud-init. Neither this run nor resume starts updates."""
    allocation, _ = _guest_endpoint(record)
    if progress:
        progress.verified("Server verified on Hetzner")
        if allocation.host_public_key is None:
            progress.step("Waiting for SSH to accept connections")
    ssh = _pin_guest(record, host_key_console)

    if progress:
        progress.step("Checking the server's SSH identity")
    _settle_updates(record, ssh, progress, initial=True)
    _confirm_host(record, ssh, progress)
    return ssh


def _confirm_host(
    record: MachineRecord, ssh: GuestSSH, progress: SetupProgress | None
) -> None:
    allocation = record.hetzner
    assert allocation is not None
    if record.step == "allocated":
        record.step = "packages"
        allocation.first_boot_detail = None
        allocation.setup_issue = None
        record.error = None
        _save(record)
    if progress:
        progress.step("Checking accounts, SSH settings and fresh logins")
    _verify_access(record, ssh)
    allocation.host_verified_at = datetime.now(UTC).isoformat(timespec="seconds")
    allocation.first_boot_detail = None
    allocation.reboot_pending = False
    allocation.reboot_boot_id = None
    allocation.setup_issue = None
    if record.step != "ready":
        record.step = "baseline"
    record.readiness = "unknown"
    record.checked_at = allocation.host_verified_at
    record.error = None
    _save(record)
    if progress:
        progress.verified("Host ready")


def complete_hetzner_setup(
    record: MachineRecord,
    progress: SetupProgress | None,
    host_key_console: Path | str | None,
) -> None:
    """Pin and verify the checked allocation while holding its machine lock."""
    ssh = _complete_host(record, progress, host_key_console)

    def after_dependencies() -> None:
        if progress:
            progress.step(
                "Checking whether system dependencies require a reboot", polling=True
            )
        if _settle_updates(record, ssh, progress):
            _confirm_host(record, ssh, progress)

    try:
        agent = furnish_agent(
            ssh.run,
            progress,
            baseline=record.baseline,
            after_dependencies=after_dependencies,
        )
    except KeyboardInterrupt as error:
        raise HetznerSetupInterrupted(
            "Agent environment unknown: furnishing was interrupted."
        ) from error
    if agent.passed is None:
        raise guest_ssh_failure(f"{agent.name} unknown: {agent.detail}")
    if not agent.passed:
        record.readiness = "failed"
        record.checked_at = datetime.now(UTC).isoformat(timespec="seconds")
        raise MachineError(f"{agent.name} incomplete: {agent.detail}")

    allocation = record.hetzner
    assert allocation is not None
    allocation.agent_verified_at = datetime.now(UTC).isoformat(timespec="seconds")
    record.checked_at = allocation.agent_verified_at
    record.step = "ready"
    record.readiness = "ready"
    _save(record)
    if progress:
        progress.verified("Agent environment ready")
