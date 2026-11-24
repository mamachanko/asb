import json
import re
import shlex
import subprocess
from dataclasses import dataclass

DOCKER_IMAGE = (
    "docker.io/library/ubuntu:24.04@"
    "sha256:9c7f200c07e3d4a03e7249d2c16bf66a51120fb876aa2242cf31451412543289"
)
DOCKER_LABEL = "io.github.mamachanko.asb.machine"
DOCKER_LABEL_VALUE = "docker-v1"
DOCKER_TIMEOUT_SECONDS = 300


class MachineError(Exception):
    """A machine could not reach its requested state."""


@dataclass(frozen=True)
class DockerMachine:
    name: str
    id: str
    state: str


@dataclass(frozen=True)
class _Container:
    id: str
    name: str
    image: str
    command: tuple[str, ...]
    entrypoint: tuple[str, ...]
    ownership: str | None
    status: str


def _docker(*args: str) -> str:
    command = ["docker", *args]
    context = shlex.join(command)
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=DOCKER_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as error:
        raise MachineError(
            "Docker CLI was not found. Install Docker and ensure 'docker' is on PATH."
        ) from error
    except subprocess.TimeoutExpired as error:
        detail = error.stderr or ""
        if isinstance(detail, bytes):
            detail = detail.decode(errors="replace")
        raise MachineError(
            f"Docker command timed out after {DOCKER_TIMEOUT_SECONDS}s: {context}. "
            f"Check Docker and retry the command. {detail.strip()}".rstrip()
        ) from error
    except OSError as error:
        raise MachineError(f"Could not run {context}: {error}") from error
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise MachineError(
            f"Docker command failed: {context}: "
            f"{detail or f'exit status {result.returncode}'}"
        )
    return result.stdout.strip()


def _inspect(container_id: str) -> _Container:
    output = _docker("container", "inspect", container_id)
    try:
        records = json.loads(output)
        if not isinstance(records, list) or len(records) != 1:
            raise ValueError("expected one container")
        record = records[0]
        config = record["Config"]
        labels = config["Labels"] or {}
        command = config["Cmd"] or []
        entrypoint = config["Entrypoint"] or []
        values = (
            record["Id"],
            record["Name"],
            config["Image"],
            record["State"]["Status"],
        )
        if (
            not all(isinstance(value, str) for value in values)
            or record["Id"] != container_id
            or not isinstance(labels, dict)
            or not isinstance(command, list)
            or not all(isinstance(arg, str) for arg in command)
            or not isinstance(entrypoint, list)
            or not all(isinstance(arg, str) for arg in entrypoint)
        ):
            raise ValueError("unexpected container fields")
        ownership = labels.get(DOCKER_LABEL)
        if ownership is not None and not isinstance(ownership, str):
            raise ValueError("unexpected ownership label")
        return _Container(
            id=record["Id"],
            name=record["Name"],
            image=config["Image"],
            command=tuple(command),
            entrypoint=tuple(entrypoint),
            ownership=ownership,
            status=record["State"]["Status"],
        )
    except (KeyError, TypeError, ValueError) as error:
        raise MachineError(
            f"Docker returned invalid container information for {container_id}. "
            f"Check 'docker container inspect {container_id}' and retry."
        ) from error


def _find_container(name: str) -> _Container | None:
    output = _docker(
        "container",
        "ls",
        "--all",
        "--quiet",
        "--no-trunc",
        "--filter",
        f"name=^/{re.escape(name)}$",
    )
    if not output:
        return None
    if not re.fullmatch(r"[0-9a-f]{64}", output):
        raise MachineError(
            f"Docker returned unexpected container IDs for {name!r}. "
            "Check 'docker container ls --all --no-trunc' and retry."
        )
    return _inspect(output)


def _check_compatible(container: _Container, name: str) -> None:
    if container.name != f"/{name}":
        reason = "its name does not match the requested machine"
    elif container.ownership is None:
        reason = "it is unmanaged"
    elif container.ownership != DOCKER_LABEL_VALUE:
        reason = "its asb ownership label version is incompatible"
    elif (
        container.image != DOCKER_IMAGE
        or container.command != ("sleep", "infinity")
        or container.entrypoint
    ):
        reason = "its image or command does not match an asb Docker machine"
    else:
        return
    raise MachineError(
        f"Cannot use Docker container {name!r} ({container.id}): {reason}. "
        "Choose a different machine name."
    )


def suggest_docker_machine_name() -> str:
    """Suggest an unused name without changing any Docker containers."""
    names = set(
        _docker("container", "ls", "--all", "--format", "{{.Names}}").splitlines()
    )
    candidate = "sandbox"
    suffix = 2
    while candidate in names:
        candidate = f"sandbox-{suffix}"
        suffix += 1
    return candidate


def create_docker_machine(name: str) -> DockerMachine:
    """Create or resume an owned Docker machine and return its observed state."""
    container = _find_container(name)
    if container is None:
        try:
            container_id = _docker(
                "container",
                "create",
                "--name",
                name,
                "--label",
                f"{DOCKER_LABEL}={DOCKER_LABEL_VALUE}",
                DOCKER_IMAGE,
                "sleep",
                "infinity",
            )
        except MachineError as create_error:
            try:
                container = _find_container(name)
            except MachineError:
                raise create_error from None
            if container is None:
                raise create_error
        else:
            if not re.fullmatch(r"[0-9a-f]{64}", container_id):
                raise MachineError(
                    "Docker returned an invalid ID after creating the machine. "
                    f"Check 'docker container ls --all --filter name={name}' and retry."
                )
            container = _inspect(container_id)

    _check_compatible(container, name)
    if container.status == "running":
        return DockerMachine(
            name=container.name.removeprefix("/"),
            id=container.id,
            state=container.status,
        )
    if container.status not in {"created", "exited"}:
        raise MachineError(
            f"Docker machine {name!r} ({container.id}) is {container.status}. "
            "Stop or unpause the container with Docker before retrying."
        )
    _docker("container", "start", container.id)
    container = _inspect(container.id)
    _check_compatible(container, name)
    if container.status != "running":
        raise MachineError(
            f"Docker machine {name!r} ({container.id}) did not stay running "
            f"after start; its state is {container.status}. "
            f"Check 'docker container logs {container.id}'."
        )
    return DockerMachine(
        name=container.name.removeprefix("/"), id=container.id, state=container.status
    )
