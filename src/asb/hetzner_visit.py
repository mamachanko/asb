"""Revisit an owned Hetzner machine through its verified guest identity."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime

from asb.hetzner import cloud_token, get_owned_server
from asb.hetzner_furnishing import observe_agent
from asb.hetzner_guest import GuestSSHError, GuestSSHIdentityError, verify_agent_login
from asb.hetzner_provision import owned_guest_session, running_guest_session
from asb.hetzner_setup import observe_host
from asb.machine import (
    Inventory,
    MachineDiagnosis,
    MachineError,
    MachineRecord,
    ReadinessCheck,
    RecoveryAction,
    _save,
)
from asb.openclaw import GATEWAY, observe_openclaw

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
    ssh_unreachable: bool = False
    ssh_identity_conflict: bool = False
    save_error: str | None = None
    gateway_absent: bool = False

    @property
    def checks(self) -> tuple[ReadinessCheck, ...]:
        return (self.provider, self.ssh, self.host, self.agent, self.gateway)


def _unknown(name: str) -> ReadinessCheck:
    return ReadinessCheck(name, None, "A verified SSH connection is required.")


def _current_time() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _save_success(record: MachineRecord, checked_at: str) -> str:
    allocation = record.hetzner
    assert allocation is not None
    with Inventory(record.root).locked_record(
        record.id, "record visit", stable_id_only=True
    ) as current:
        latest = current.hetzner
        assert latest is not None
        if (
            current.provider_id,
            latest.address,
            latest.firewall_id,
            latest.host_public_key,
        ) != (
            record.provider_id,
            allocation.address,
            allocation.firewall_id,
            allocation.host_public_key,
        ):
            raise MachineError("The recorded guest changed during the check.")
        latest.last_visit_success_at = max(
            current.last_hetzner_success_at or "", checked_at
        )
        _save(current)
        return latest.last_visit_success_at


def observe_hetzner_visit(record: MachineRecord) -> HetznerVisit:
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
    )
    if not running or not record.provisioned:
        if running and not allocation.host_public_key:
            return replace(
                visit, ssh=ReadinessCheck(_SSH, None, "First SSH connection pending.")
            )
        return visit

    try:
        ssh = owned_guest_session(record, server, token)
    except MachineError as error:
        return replace(
            visit,
            ssh=ReadinessCheck(_SSH, None, str(error)),
            ssh_identity_conflict=isinstance(error, GuestSSHIdentityError),
        )

    try:
        verify_agent_login(ssh, record.name)
    except GuestSSHIdentityError as error:
        return replace(
            visit,
            ssh=ReadinessCheck(_SSH, False, str(error)),
            ssh_identity_conflict=True,
        )
    except GuestSSHError as error:
        return replace(
            visit,
            ssh=ReadinessCheck(_SSH, False, f"Unreachable · {error}"),
            ssh_unreachable=True,
        )
    except MachineError as error:
        return replace(visit, ssh=ReadinessCheck(_SSH, False, str(error)))
    login = ReadinessCheck(
        _SSH, True, f"Verified agent at /home/agent on {record.name}"
    )

    try:
        host = observe_host(record, ssh)
    except GuestSSHError as error:
        host = ReadinessCheck(_HOST, None, str(error))
    agent = observe_agent(ssh.run)
    gateway_absent = False
    try:
        gateway = observe_openclaw(ssh)
        gateway_absent = gateway.passed is None
    except GuestSSHError as error:
        gateway = ReadinessCheck(GATEWAY, None, str(error))
    checked_at = _current_time()
    visit = replace(
        visit,
        ssh=login,
        host=host,
        agent=agent,
        gateway=gateway,
        gateway_absent=gateway_absent,
        checked_at=checked_at,
    )
    if host.passed:
        try:
            return replace(visit, last_success_at=_save_success(record, checked_at))
        except MachineError as error:
            return replace(visit, save_error=str(error))
    return visit


def diagnose_hetzner(record: MachineRecord) -> MachineDiagnosis:
    visit = observe_hetzner_visit(record)
    checks = visit.checks
    passed = all(
        check.passed is True or (check is visit.gateway and visit.gateway_absent)
        for check in checks
    )
    recovery: list[RecoveryAction] = []
    if visit.ssh_identity_conflict:
        recovery.append("identity")
    elif visit.ssh_unreachable:
        recovery.append("ssh")
    elif not record.setup_complete:
        recovery.append("setup")
    if visit.gateway.passed is False:
        recovery.append("openclaw")
    return MachineDiagnosis(checks, passed, tuple(recovery))


def run_hetzner_command(
    record: MachineRecord, argv: tuple[str, ...], *, terminal: bool
) -> int:
    ssh = running_guest_session(record)
    verify_agent_login(ssh, record.name)
    return ssh.agent_command(argv, terminal=terminal)
