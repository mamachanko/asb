"""Revisit an owned Hetzner machine through its verified guest identity."""

from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal

from asb.hetzner import cloud_token, get_owned_server
from asb.hetzner_furnishing import observe_agent
from asb.hetzner_guest import (
    GuestSSHError,
    GuestSSHIdentityError,
    verify_admin_login,
    verify_agent_login,
)
from asb.hetzner_provision import owned_guest_session, running_guest_session
from asb.hetzner_setup import observe_host
from asb.machine import (
    CommandRunner,
    Inventory,
    MachineDiagnosis,
    MachineError,
    MachineRecord,
    ReadinessCheck,
    RecoveryAction,
    _save,
)
from asb.machine_assessment import assess
from asb.openclaw import GATEWAY, OpenClawStatus, probe_gateway

_SSH = "SSH as agent"
_HOST = "Host"
_AGENT = "Agent environment"
SSH_RECOVERY = "Check the network path or Hetzner Console."


@dataclass(frozen=True)
class HetznerVisit:
    provider: ReadinessCheck
    ssh: ReadinessCheck
    host: ReadinessCheck
    agent: ReadinessCheck
    gateway: ReadinessCheck
    checked_at: str
    last_success_at: str | None
    power: str | None = None
    ssh_unreachable: bool = False
    ssh_identity_conflict: bool = False
    save_error: str | None = None
    openclaw: OpenClawStatus | None = None

    @property
    def gateway_absent(self) -> bool:
        return self.openclaw is not None and self.openclaw.installed is False

    @property
    def checks(self) -> tuple[ReadinessCheck, ...]:
        return (self.provider, self.ssh, self.host, self.agent, self.gateway)


def _unknown(name: str) -> ReadinessCheck:
    return ReadinessCheck(name, None, "A verified SSH connection is required.")


def _current_time() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _save_visit(
    record: MachineRecord,
    checked_at: str,
    outcome: Literal["reboot", "ready", "failed"],
) -> str | None:
    allocation = record.hetzner
    assert allocation is not None
    with Inventory(record.root).locked_record(
        record.qualified_id, "record visit"
    ) as current:
        latest = current.hetzner
        assert latest is not None
        if (
            current.step,
            current.checked_at,
            current.readiness,
            current.error,
            latest.reboot_pending,
            current.provider_id,
            latest.address,
            latest.firewall_id,
            latest.host_public_key,
        ) != (
            record.step,
            record.checked_at,
            record.readiness,
            record.error,
            allocation.reboot_pending,
            record.provider_id,
            allocation.address,
            allocation.firewall_id,
            allocation.host_public_key,
        ):
            raise MachineError("The recorded guest changed during the check.")
        # Older inventories may only have checked_at for the last success.
        latest.last_visit_success_at = current.last_hetzner_success_at
        if outcome == "ready":
            latest.last_visit_success_at = max(
                latest.last_visit_success_at or "", checked_at
            )
        if outcome == "reboot" or current.setup_complete:
            latest.reboot_pending = outcome == "reboot"
            current.readiness = "unknown" if outcome == "reboot" else outcome
            current.checked_at = checked_at
            if outcome == "ready":
                current.error = None
                latest.setup_issue = None
        _save(current)
        allocation.last_visit_success_at = latest.last_visit_success_at
        allocation.reboot_pending = latest.reboot_pending
        allocation.setup_issue = latest.setup_issue
        record.error = current.error
        record.readiness = current.readiness
        record.checked_at = current.checked_at
        return current.last_hetzner_success_at


def observe_hetzner_visit(
    record: MachineRecord, *, progress=nullcontext
) -> HetznerVisit:
    """Observe the selected provider resource and guest without changing setup."""
    allocation = record.hetzner
    assert allocation is not None
    visit = HetznerVisit(
        ReadinessCheck("Hetzner", None, "Unknown"),
        _unknown(_SSH),
        _unknown(_HOST),
        _unknown(_AGENT),
        _unknown(GATEWAY),
        _current_time(),
        record.last_hetzner_success_at,
    )
    try:
        with progress("Checking Hetzner server status…"):
            token = cloud_token()
            server = get_owned_server(record, token)
    except MachineError as error:
        return replace(visit, provider=ReadinessCheck("Hetzner", None, str(error)))
    if server is None:
        state = "Pending allocation" if record.provider_id is None else "Missing"
        return replace(visit, provider=ReadinessCheck("Hetzner", False, state))

    running = server["status"] == "running"
    visit = replace(
        visit,
        provider=ReadinessCheck("Hetzner", running, server["status"].capitalize()),
        power=server["status"],
    )
    if record.reboot_pending and not record.setup_complete:
        return replace(
            visit,
            host=ReadinessCheck(_HOST, None, "Resume setup to verify the reboot."),
        )
    if not running or not record.provisioned:
        if running and not allocation.host_public_key:
            return replace(
                visit, ssh=ReadinessCheck(_SSH, None, "First SSH connection pending.")
            )
        return visit

    try:
        with progress("Verifying SSH identity…"):
            ssh = owned_guest_session(record, server, token)
    except MachineError as error:
        return replace(
            visit,
            ssh=ReadinessCheck(_SSH, None, str(error)),
            ssh_identity_conflict=isinstance(error, GuestSSHIdentityError),
        )

    try:
        with progress("Connecting over SSH as agent…"):
            verify_agent_login(ssh, record.name)
        visit = replace(
            visit,
            ssh=ReadinessCheck(
                _SSH, True, f"Verified agent at /home/agent on {record.name}"
            ),
        )
        with progress("Checking host and reboot status…"):
            host, reboot_pending = observe_host(record, ssh)
        visit = replace(visit, host=host)
        if reboot_pending and not record.reboot_pending:
            try:
                _save_visit(record, _current_time(), "reboot")
            except MachineError as error:
                allocation.reboot_pending = True
                visit = replace(visit, save_error=str(error))
        with progress("Checking agent tools over SSH…"):
            visit = replace(
                visit, agent=observe_agent(ssh.run, baseline=record.baseline)
            )
        with progress("Checking OpenClaw gateway…"):
            runtime = probe_gateway(ssh, record)
    except GuestSSHError as error:
        identity_conflict = isinstance(error, GuestSSHIdentityError)
        detail = str(error) if identity_conflict else f"Unreachable · {error}"
        return replace(
            visit,
            ssh=ReadinessCheck(_SSH, False, detail),
            ssh_identity_conflict=identity_conflict,
            ssh_unreachable=not identity_conflict,
            checked_at=_current_time(),
        )
    except MachineError as error:
        return replace(visit, ssh=ReadinessCheck(_SSH, False, str(error)))

    checked_at = _current_time()
    visit = replace(
        visit,
        gateway=runtime.check(),
        openclaw=runtime,
        checked_at=checked_at,
    )
    # Only a verified host and agent can clear a pending reboot. An interrupted
    # or inconclusive visit leaves the last recorded result alone.
    passed = visit.host.passed and visit.agent.passed
    if passed is None or (
        not passed and (record.reboot_pending or not record.setup_complete)
    ):
        return visit
    try:
        last_success = _save_visit(record, checked_at, "ready" if passed else "failed")
        return replace(visit, last_success_at=last_success)
    except MachineError as error:
        return replace(visit, save_error=str(error))


def diagnose_hetzner(
    record: MachineRecord, *, progress=nullcontext
) -> MachineDiagnosis:
    visit = observe_hetzner_visit(record, progress=progress)
    checks = visit.checks
    if visit.save_error:
        checks += (ReadinessCheck("Save readiness", False, visit.save_error),)
    assessment = assess(record)
    passed = (
        assessment.complete
        and not assessment.reboot_pending
        and all(
            check.passed is True or (check is visit.gateway and visit.gateway_absent)
            for check in checks
        )
    )
    recovery: list[RecoveryAction] = []
    if visit.ssh_identity_conflict:
        recovery.append("identity")
    elif visit.ssh_unreachable:
        recovery.append("ssh")
    elif visit.save_error:
        recovery.append("retry")
    elif not assessment.complete:
        recovery.append("setup")
    elif assessment.reboot_pending:
        recovery.append("reboot")
    runtime = (
        visit.openclaw
        if not recovery and visit.host.passed and visit.agent.passed
        else None
    )
    return MachineDiagnosis(checks, passed, tuple(recovery), runtime)


def verify_hetzner_login(record: MachineRecord, *, admin: bool):
    if record.reboot_pending:
        raise MachineError("Reboot pending. Check machine status before connecting.")
    ssh = running_guest_session(record)
    user, verify_login = (
        ("admin", verify_admin_login) if admin else ("agent", verify_agent_login)
    )
    verify_login(ssh, record.name)
    return ssh, user


def run_hetzner_command(
    record: MachineRecord,
    argv: tuple[str, ...],
    *,
    terminal: bool,
    admin: bool = False,
    run: CommandRunner,
) -> int:
    ssh, user = verify_hetzner_login(record, admin=admin)
    return ssh.stream_command(user, argv, terminal=terminal, run=run)
