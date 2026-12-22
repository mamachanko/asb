"""Install and independently check OpenClaw on a running guest."""

import json
import re
import shlex
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from importlib.resources import files
from typing import Literal, Protocol

from asb._guest_openclaw import InstallState, exact_release
from asb.docker_guest import DockerGuest, UnsupportedContainer, check_guest
from asb.hetzner_guest import (
    SSH_IDENTITY_RECOVERY,
    GuestSSH,
    GuestSSHError,
    GuestSSHIdentityError,
)
from asb.hetzner_provision import (
    GuestAccessUnavailable,
    running_guest_session,
    start_guest,
)
from asb.machine import (
    Inventory,
    MachineBusy,
    MachineError,
    MachineRecord,
    ReadinessCheck,
    SelectionChanged,
    operation_running,
    run_machine_command,
    terminal_runner,
)
from asb.openclaw_recovery import RecoveryAssessment, RuntimeCondition, assess_recovery
from asb.setup_output import scrub_setup_detail

GATEWAY = "OpenClaw gateway"
INSTALL_OPERATION = "install OpenClaw on"


class NeedsGatewayCheck(Exception):
    """Use the conventional diagnostics and guided setup before trying again."""


def openclaw_session(record: MachineRecord) -> GuestSSH | DockerGuest | None:
    if record.backend == "docker":
        return DockerGuest(record)
    try:
        return running_guest_session(record)
    except GuestAccessUnavailable:
        return None


def start_for_install(record: MachineRecord) -> None:
    if record.backend == "docker":
        check_guest(record, start=True)
        check_guest(record)
        return
    start_guest(record)


def model_guest_program(entry: str, *modules: str) -> str:
    """Bundle the gateway checks for the standalone guest process."""
    program = "import sys, types\n"
    for name in ("_guest_openclaw", "_guest_model_config", *modules):
        source = files("asb").joinpath(f"{name}.py").read_text(encoding="utf-8")
        program += (
            f"module = types.ModuleType({name!r})\n"
            "sys.modules[module.__name__] = module\n"
            f"exec({source!r}, vars(module))\n"
        )
    return program + files("asb").joinpath(f"{entry}.py").read_text(encoding="utf-8")


def connect_codex(
    session: GuestSSH | DockerGuest, notify: Callable[[str], None]
) -> str:
    """Run under the machine lock. Only expose known guest events and model IDs."""
    backend = "docker" if isinstance(session, DockerGuest) else "hetzner"
    command = shlex.join(
        (
            "/usr/bin/python3",
            "-c",
            model_guest_program("_guest_codex"),
            "codex-setup",
            backend,
        )
    )
    stages = {
        "plugin": "preparing the official Codex plugin",
        "sharing": "sharing the Codex login, settings, plugins and conversations",
        "discovery": "looking for an available Codex subscription model",
        "selection": "selecting and verifying the OpenClaw primary model",
    }
    stage = "checking the login and gateway"

    def event(line: str) -> None:
        nonlocal stage
        if line in stages:
            stage = stages[line]
            notify(stage[0].upper() + stage[1:] + "…")

    try:
        result = session.run("agent", command, timeout=1200, output=event)
    except MachineError:
        result = None
    if result and not result.returncode:
        outcome = result.stdout.strip().split("\n")[-1]
        if outcome == "skip":
            return ""
        if outcome == "existing":
            return "Kept the existing OpenClaw primary model."
        if outcome == "custom":
            return "Kept the existing OpenAI settings. Choose a model in OpenClaw."
        if outcome == "unavailable":
            return "No recommended Codex model is available. Check OpenClaw Models."
        if outcome == "signed-out":
            return "Codex sign-in changed. Sign in again to select a model."
        if re.fullmatch(r"openai/[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", outcome):
            return f"OpenClaw uses {outcome} with the machine's Codex login."
    return f"Codex setup for OpenClaw failed while {stage}. Check OpenClaw Models."


def _guest_command(action: str, *args: str, docker: bool = False) -> str:
    program = files("asb").joinpath("_guest_openclaw.py").read_text(encoding="utf-8")
    return shlex.join(
        (
            "/usr/bin/python3",
            "-c",
            program,
            action,
            *(("docker",) if docker else ()),
            *args,
        )
    )


def _run_stage(
    session: GuestSSH | DockerGuest,
    user: str,
    command: str,
    timeout: int,
    stage: str,
) -> str:
    try:
        result = session.run(user, command, timeout=timeout)
    except MachineError as error:
        raise MachineError(f"{stage}: {error}") from error
    return _stage_result(stage, result)


def _stage_result(stage: str, result: subprocess.CompletedProcess[str]) -> str:
    if result.returncode:
        detail = scrub_setup_detail(result.stderr.strip()).splitlines()
        reason = detail[-1] if detail else f"exit status {result.returncode}"
        raise MachineError(f"{stage}: {reason}")
    return result.stdout


def inspect_install(session: GuestSSH | DockerGuest) -> InstallState:
    command = _guest_command("preflight", docker=isinstance(session, DockerGuest))
    raw = _run_stage(session, "agent", command, 60, "Checking OpenClaw ownership")
    try:
        data = json.loads(raw)
        state = InstallState(data["version"], data.get("requested"))
        if state.version and state.requested:
            raise ValueError
        for release in state:
            if release is not None and (
                not isinstance(release, str) or not exact_release(release)
            ):
                raise ValueError
        return state
    except (ValueError, KeyError, TypeError) as error:
        raise MachineError(
            "Could not verify the OpenClaw installation state."
        ) from error


_ACTIVITY = {
    "asb:download:install-cli.sh": "Downloading install-cli.sh",
    "asb:download:install-policy.sh": "Downloading install-policy.sh",
    "asb:npm": "Installing runtime with npm",
    "asb:restart": "Restarting the unhealthy gateway service",
    "asb:health": "Waiting for gateway health",
    "asb:systemd-start": "Starting the systemd user service",
    "asb:runit-start": "Starting the runit service",
}
_VERBOSE_ACTIVITY = {
    "asb:listener": "Checking service ownership of the listener",
    "asb:verified:install-cli.sh": "Verified install-cli.sh checksum",
    "asb:verified:install-policy.sh": "Verified install-policy.sh checksum",
    "asb:systemd-install": "Installing the systemd user service",
    "asb:runit-install": "Installing the runit service",
}


class InstallProgress(Protocol):
    verbose: bool

    def step(self, label: str) -> None: ...
    def complete(self, label: str) -> None: ...
    def output(self, line: str, *, immediate: bool = False) -> None: ...


def install_openclaw(
    session: GuestSSH | DockerGuest,
    state: InstallState,
    version: str,
    progress: InstallProgress,
    *,
    resume: bool = False,
) -> ReadinessCheck:
    docker = isinstance(session, DockerGuest)
    if not state.version and state.requested != version:
        stage = f"Recording the requested OpenClaw release {version}"
        progress.step(f"{stage}…")
        command = _guest_command(
            "correct" if resume else "prepare",
            version,
            state.requested or "",
            docker=docker,
        )
        _run_stage(session, "agent", command, 60, stage)
        progress.complete(stage)
    elif resume and inspect_install(session) != state:
        raise MachineError("The OpenClaw installation changed. Retry recovery.")
    if not docker:
        stage = "Enabling the agent user manager at boot"
        progress.step(f"{stage}…")
        _run_stage(
            session,
            "admin",
            "/usr/bin/sudo -n /usr/bin/loginctl enable-linger agent",
            30,
            stage,
        )
        progress.complete(stage)
    stage = (
        "Checking the OpenClaw runtime"
        if state.version
        else "Installing the OpenClaw runtime"
    )
    progress.step(f"{stage}…")

    def event(line: str) -> None:
        nonlocal stage
        # The guest emits these transitions only after verifying the runtime
        # under the installation lock. Never forward arbitrary installer output.
        if line in ("asb:check-service", "asb:start-service"):
            progress.complete(stage)
            stage = (
                "Checking the running OpenClaw gateway"
                if line == "asb:check-service"
                else "Starting the OpenClaw gateway"
            )
            progress.step(f"{stage}…")
        elif line in _ACTIVITY:
            progress.output(_ACTIVITY[line], immediate=True)
        elif progress.verbose and line in _VERBOSE_ACTIVITY:
            progress.output(_VERBOSE_ACTIVITY[line], immediate=True)

    action = "restore" if resume and state.version else "install"
    command = _guest_command(action, version, docker=docker)
    try:
        result = session.run("agent", command, timeout=1300, output=event)
    except MachineError as error:
        raise MachineError(f"{stage}: {error}") from error
    _stage_result(stage, result)
    progress.complete(stage)
    stage = "Verifying the OpenClaw gateway"
    progress.step(f"{stage}…")
    try:
        status = probe_gateway(session)
        check = status.check()
    except MachineError as error:
        raise MachineError(f"{stage}: {error}") from error
    if check.passed is not True:
        raise MachineError(f"{stage}: {scrub_setup_detail(check.detail)}")
    if status.version != version:
        raise MachineError(f"{stage}: Could not confirm OpenClaw {version}.")
    progress.complete(stage)
    return ReadinessCheck(check.name, check.passed, scrub_setup_detail(check.detail))


@dataclass(frozen=True)
class OpenClawStatus:
    installed: bool | None
    version: str | None
    gateway: str
    detail: str
    access_issue: Literal["identity", "ssh", "access"] | None = None
    interrupted: InstallState | None = None
    busy: bool = False

    @property
    def recovery(self) -> RecoveryAssessment:
        return assess_recovery(self)

    def check(self) -> ReadinessCheck:
        if self.installed is False:
            return ReadinessCheck(GATEWAY, None, self.detail)
        detail = self.detail
        if self.gateway == "unhealthy" and self.version:
            detail += f" · OpenClaw {self.version} installed"
        return ReadinessCheck(GATEWAY, self.gateway == "healthy", detail)


type GatewayAvailability = Literal["setup", "stopped"] | RuntimeCondition


def gateway_availability(
    record: MachineRecord, power: str, runtime: OpenClawStatus | None
) -> GatewayAvailability:
    """Classify a visit once, including work between locked guest commands."""
    if not record.openclaw_install_allowed:
        return "setup"
    if (runtime and runtime.busy) or operation_running(record, INSTALL_OPERATION):
        return "busy"
    if power in ("exited", "created", "off"):
        return "stopped"
    return runtime.recovery.condition if runtime else "unknown"


def _unknown(detail: str) -> OpenClawStatus:
    return OpenClawStatus(None, None, "unknown", detail)


def probe_gateway(
    session: GuestSSH | DockerGuest, record: MachineRecord | None = None
) -> OpenClawStatus:
    command = _guest_command("status", docker=isinstance(session, DockerGuest))
    try:
        result = session.run("agent", command, timeout=80)
    except GuestSSHError as error:
        if not isinstance(error.__cause__, subprocess.TimeoutExpired):
            raise
        return OpenClawStatus(None, None, "unknown", str(error), "ssh")
    if result.returncode:
        return _unknown("Could not run the gateway check as agent.")
    try:
        response = json.loads(result.stdout)
        installed = response["installed"]
        version = response["version"]
        passed = response["passed"]
        detail = response["detail"]
        if (
            (installed is not None and type(installed) is not bool)
            or (
                version is not None
                and (not isinstance(version, str) or not exact_release(version))
            )
            or (installed and type(passed) is not bool)
            or (not installed and (version is not None or passed is not None))
            or not isinstance(detail, str)
        ):
            raise ValueError
        if response.get("busy") is True:
            return OpenClawStatus(None, None, "unknown", detail, busy=True)
        if "interrupted" in response:
            requested = response["interrupted"]["requested"]
            if installed is not None or (
                requested is not None
                and (not isinstance(requested, str) or not exact_release(requested))
            ):
                raise ValueError
            state = InstallState(requested=requested)
            # Boot setup runs as admin between two locked guest commands.
            if record and operation_running(record, INSTALL_OPERATION):
                return OpenClawStatus(
                    None, None, "unknown", state.running_detail(), busy=True
                )
            return OpenClawStatus(None, None, "unknown", detail, interrupted=state)
    except (KeyError, TypeError, ValueError):
        return _unknown("Invalid gateway check response.")
    health = {True: "healthy", False: "unhealthy", None: "unknown"}[passed]
    return OpenClawStatus(installed, version, health, detail)


def inspect_recovery(session: GuestSSH | DockerGuest) -> OpenClawStatus:
    try:
        status = probe_gateway(session)
    except GuestSSHIdentityError as error:
        raise MachineError(f"{error} {SSH_IDENTITY_RECOVERY}") from error
    except GuestSSHError as error:
        raise MachineError(f"{error} Check SSH access and retry.") from error
    if status.recovery.condition in ("busy", "unknown"):
        raise MachineError(
            f"Cannot verify OpenClaw. {scrub_setup_detail(status.detail)} "
            "Check machine status."
        )
    return status


def _require_recovery(
    session: GuestSSH | DockerGuest, expected: RecoveryAssessment
) -> None:
    if probe_gateway(session).recovery != expected:
        raise SelectionChanged("OpenClaw recovery changed.")


def inspect_release(
    session: GuestSSH | DockerGuest,
    *,
    resume: bool,
    expected: RecoveryAssessment | None,
    resolving_tag: bool,
    choosing_release: bool,
) -> InstallState | RecoveryAssessment:
    """Keep enough guest evidence to detect a change while choosing a release."""
    if expected is not None:
        if not resume and inspect_install(session) != expected.installation:
            raise SelectionChanged("OpenClaw installation changed.")
        _require_recovery(session, expected)
        return expected
    if resume:
        return inspect_recovery(session).recovery

    installation = inspect_install(session)
    # Preflight alone cannot detect health changes or distinguish absence
    # from a legacy request while waiting for npm or the operator.
    if (resolving_tag and not installation.requested) or (
        choosing_release and installation == InstallState()
    ):
        evidence = probe_gateway(session).recovery
        if evidence.condition in ("busy", "unknown") or (
            evidence.installation != installation
        ):
            raise SelectionChanged("OpenClaw installation changed.")
        return evidence
    return installation


def recheck_installation(
    inventory: Inventory,
    record: MachineRecord,
    expected: InstallState | RecoveryAssessment,
) -> GuestSSH | DockerGuest:
    """Reopen the selected guest after waiting for npm or the operator."""
    inventory.require_unchanged(record)
    session = openclaw_session(record)
    if session is None:
        raise SelectionChanged("Machine power changed.")
    if isinstance(expected, RecoveryAssessment):
        _require_recovery(session, expected)
    elif inspect_install(session) != expected:
        raise SelectionChanged("OpenClaw installation changed.")
    inventory.require_unchanged(record)
    return session


def gateway_status(record: MachineRecord, state: str) -> OpenClawStatus:
    if state != "running":
        return _unknown(f"Machine is not running ({state}).")
    try:
        if not record.shell_allowed:
            return _unknown("Guest access is not verified.")
        session = openclaw_session(record)
        if session is None:
            return OpenClawStatus(
                None, None, "unknown", "Guest access is unavailable.", "access"
            )
        return probe_gateway(session, record)
    except UnsupportedContainer as error:
        return _unknown(str(error))
    except GuestSSHIdentityError as error:
        return OpenClawStatus(None, None, "unknown", str(error), "identity")
    except GuestSSHError as error:
        return OpenClawStatus(None, None, "unknown", str(error), "ssh")
    except MachineError as error:
        return OpenClawStatus(None, None, "unknown", str(error), "access")


def check_gateway(
    record: MachineRecord, power: str, *, started: bool
) -> OpenClawStatus:
    """Give the installed service time to boot after starting a machine."""
    inventory = Inventory(record.root)
    deadline = time.monotonic() + 30
    while True:
        inventory.recheck(record, require_unchanged=True)
        status = gateway_status(record, power)
        inventory.recheck(record, require_unchanged=True)
        if (
            not started
            or gateway_availability(record, power, status) != "unhealthy"
            or time.monotonic() >= deadline
        ):
            return status
        time.sleep(1)


def require_interface_target(record: MachineRecord) -> MachineRecord:
    """Revalidate the selected machine after waits and before opening channels."""
    current = Inventory(record.root).require_unchanged(record)
    if not current.openclaw_interface_allowed:
        raise MachineError("Verified agent access is required to open OpenClaw.")
    if operation_running(current, INSTALL_OPERATION):
        raise MachineBusy("An OpenClaw installation is already running.")
    return current


def check_docker_interface(
    record: MachineRecord, action: Literal["web", "tui"]
) -> None:
    """Check managed service ownership without launching the OpenClaw CLI."""
    try:
        result = DockerGuest(require_interface_target(record)).run(
            "agent", _guest_command(action, docker=True), timeout=15
        )
    except MachineError as error:
        raise NeedsGatewayCheck from error
    if result.returncode or result.stdout.strip() != f"asb-{action}-ready":
        raise NeedsGatewayCheck
    require_interface_target(record)


def run_tui(record: MachineRecord, *, handoff: Callable[[], None] | None) -> int:
    return run_machine_command(
        record,
        ("/home/agent/.local/bin/openclaw", "tui"),
        start=False,
        terminal=True,
        run=terminal_runner(handoff),
    )
