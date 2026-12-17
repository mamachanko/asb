"""Install and independently check OpenClaw on a running guest."""

import json
import shlex
import subprocess
import time
from dataclasses import dataclass
from importlib.resources import files
from typing import Literal, Protocol

from asb._guest_openclaw import InstallState, exact_release
from asb.docker_guest import DockerGuest, UnsupportedContainer, check_guest
from asb.hetzner import cloud_token, get_owned_server, power_on_server
from asb.hetzner_guest import (
    GuestSSH,
    GuestSSHError,
    GuestSSHIdentityError,
    GuestSSHTransientConnectError,
)
from asb.hetzner_provision import (
    GuestAccessUnavailable,
    owned_guest_session,
    running_guest_session,
)
from asb.machine import MachineError, MachineRecord, ReadinessCheck, operation_running
from asb.setup_output import scrub_setup_detail

GATEWAY = "OpenClaw gateway"
INSTALL_OPERATION = "install OpenClaw on"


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
    token = cloud_token()
    server = get_owned_server(record, token)
    if server is None or server["status"] != "off":
        raise MachineError(
            "The recorded server is no longer off. Check machine status."
        )
    owned_guest_session(record, server, token)
    power_on_server(server["id"], token)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        server = get_owned_server(record, token)
        if server is None:
            raise MachineError("The recorded server disappeared during startup.")
        if server["status"] == "running":
            ssh = owned_guest_session(record, server, token)
            try:
                if ssh.run("agent", "true", timeout=10).returncode == 0:
                    return
            except GuestSSHTransientConnectError:
                pass
        time.sleep(2)
    raise MachineError("Timed out waiting for the agent account after startup.")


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
) -> ReadinessCheck:
    docker = isinstance(session, DockerGuest)
    if not state.version and state.requested != version:
        stage = f"Recording the requested OpenClaw release {version}"
        progress.step(f"{stage}…")
        command = _guest_command(
            "prepare", version, state.requested or "", docker=docker
        )
        _run_stage(session, "agent", command, 60, stage)
        progress.complete(stage)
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

    command = _guest_command("install", version, docker=docker)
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

    def check(self) -> ReadinessCheck:
        if self.installed is False:
            return ReadinessCheck(GATEWAY, None, self.detail)
        detail = self.detail
        if self.gateway == "unhealthy" and self.version:
            detail += f" · OpenClaw {self.version} installed"
        return ReadinessCheck(GATEWAY, self.gateway == "healthy", detail)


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
                return _unknown(state.running_detail())
            return OpenClawStatus(None, None, "unknown", detail, interrupted=state)
    except (KeyError, TypeError, ValueError):
        return _unknown("Invalid gateway check response.")
    health = {True: "healthy", False: "unhealthy", None: "unknown"}[passed]
    return OpenClawStatus(installed, version, health, detail)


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
