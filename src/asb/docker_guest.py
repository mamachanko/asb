"""Access an existing ASB container without replacing it."""

import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from asb.command_stream import stream_command
from asb.machine import (
    CommandRunner,
    MachineError,
    MachineRecord,
    _docker,
    _docker_env,
    _inspect,
    _state,
)


class UnsupportedContainer(MachineError):
    """This machine predates persistent services."""


def check_guest(record: MachineRecord, *, start: bool = False) -> None:
    info = _inspect(record)
    if not record.provider_id or info is None:
        raise MachineError("Recorded container is missing.")
    if "runsvdir" not in " ".join(info["Config"].get("Cmd") or []):
        raise UnsupportedContainer(
            "Persistent services require a newer Docker machine with runit. "
            "Create a new machine to install OpenClaw. This container is unchanged."
        )
    state = _state(info)
    if start and state in ("exited", "created"):
        _docker(record, "container", "start", record.provider_id)
    elif state != "running":
        raise MachineError("The recorded Docker machine must be running.")


@dataclass(frozen=True)
class DockerGuest:
    record: MachineRecord

    def _command(self, user: str, *options: str) -> list[str]:
        record = self.record
        check_guest(record)
        if user != "agent" or not record.provisioned:
            raise MachineError(
                "Docker workload access requires a provisioned agent account."
            )
        return [
            "docker",
            "--context",
            record.context,
            "exec",
            *options,
            "--user",
            user,
            "--env",
            "HOME=/home/agent",
            "--workdir",
            "/home/agent",
            record.provider_id,
        ]

    def stream_command(
        self,
        user: str,
        argv: tuple[str, ...],
        *,
        terminal: bool,
        run: CommandRunner,
    ) -> int:
        options = ["--interactive", "--tty"] if terminal else ["--interactive"]
        command = self._command(user, *options)
        return run([*command, *argv], _docker_env())

    def run(
        self,
        user: str,
        command: str,
        *,
        timeout: int,
        output: Callable[[str], None] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        argv = [*self._command(user), "/bin/sh", "-c", command]
        try:
            if output is not None:
                return stream_command(argv, output, timeout=timeout, env=_docker_env())
            return subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=_docker_env(),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise MachineError("The Docker guest command could not complete.") from exc
