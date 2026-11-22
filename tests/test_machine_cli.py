import json
import subprocess
from dataclasses import dataclass, field

import pytest
from typer.testing import CliRunner, Result

from asb import machine
from asb.cli import app

IMAGE = (
    "docker.io/library/ubuntu:24.04@"
    "sha256:9c7f200c07e3d4a03e7249d2c16bf66a51120fb876aa2242cf31451412543289"
)
LABEL = "io.github.mamachanko.asb.machine"
CONTAINER_ID = "a" * 64


def inspect_container(
    *, status: str = "running", name: str = "demo", **config: object
) -> str:
    return json.dumps(
        [
            {
                "Id": CONTAINER_ID,
                "Name": f"/{name}",
                "Config": {
                    "Image": IMAGE,
                    "Cmd": ["sleep", "infinity"],
                    "Entrypoint": None,
                    "Labels": {LABEL: "docker-v1"},
                    **config,
                },
                "State": {"Status": status},
            }
        ]
    )


@dataclass
class Docker:
    responses: list[str | Exception | tuple[int, str]] = field(default_factory=list)
    calls: list[list[str]] = field(default_factory=list)

    def run(
        self, command: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(command)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, tuple):
            return subprocess.CompletedProcess(command, response[0], "", response[1])
        return subprocess.CompletedProcess(command, 0, response, "")

    @property
    def mutations(self) -> list[list[str]]:
        return [call for call in self.calls if call[2] in {"create", "start"}]


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> Docker:
    docker = Docker()
    monkeypatch.setattr(machine.subprocess, "run", docker.run)
    return docker


def create() -> Result:
    return CliRunner().invoke(app, ["machine", "create", "demo", "--backend", "docker"])


@pytest.mark.parametrize(
    "args",
    [
        ["machine", "create"],
        ["machine", "create", "demo"],
        ["machine", "create", "demo", "--backend", "podman"],
        ["machine", "create", "demo", "extra", "--backend", "docker"],
        *[
            ["machine", "create", "--backend", "docker", "--", name]
            for name in ["", "a", "-demo", ".demo", "_demo", "a b", "a/b", "a\nb"]
        ],
    ],
)
def test_invalid_machine_usage(docker: Docker, args: list[str]) -> None:
    result = CliRunner().invoke(app, args)

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "Error" in result.stderr
    assert docker.calls == []


@pytest.mark.parametrize("action", ["ls", "inspect", "create", "start"])
def test_docker_action_failures(docker: Docker, action: str) -> None:
    failure = (1, "Cannot connect to the Docker daemon: connection refused")
    docker.responses = {
        "ls": [failure],
        "inspect": [CONTAINER_ID, failure],
        "create": ["", failure, ""],
        "start": [CONTAINER_ID, inspect_container(status="exited"), failure],
    }[action]

    result = create()

    assert result.exit_code == 1
    assert result.stdout == ""
    assert f"docker container {action}" in result.stderr
    assert failure[1] in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (FileNotFoundError("docker"), "Install Docker"),
        (PermissionError("Permission denied"), "Permission denied"),
        (
            subprocess.TimeoutExpired("docker", 300, stderr=b"daemon did not respond"),
            "daemon did not respond",
        ),
    ],
)
def test_local_docker_failures(
    docker: Docker, failure: Exception, message: str
) -> None:
    docker.responses = [failure]

    result = create()

    assert result.exit_code == 1
    assert result.stdout == ""
    assert message in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"Labels": {}}, "unmanaged"),
        ({"Labels": {LABEL: "docker-v2"}}, "incompatible"),
        ({"Image": "ubuntu:latest"}, "image or command"),
        ({"Cmd": ["sleep", "60"]}, "image or command"),
        ({"Entrypoint": ["/custom-entrypoint"]}, "image or command"),
    ],
)
def test_name_collision_never_mutates_container(
    docker: Docker, config: dict[str, object], message: str
) -> None:
    docker.responses = [CONTAINER_ID, inspect_container(**config)]

    result = create()

    assert result.exit_code == 1
    assert result.stdout == ""
    assert message in result.stderr
    assert "Choose a different machine name" in result.stderr
    assert docker.mutations == []


@pytest.mark.parametrize(
    "output",
    [
        inspect_container(name="someone-else"),
        inspect_container().replace(CONTAINER_ID, "b" * 64),
        inspect_container(status="paused"),
        "[]",
    ],
)
def test_inspected_identity_and_state_guard_mutations(
    docker: Docker, output: str
) -> None:
    docker.responses = [CONTAINER_ID, output]

    result = create()

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "Error" in result.stderr
    assert docker.mutations == []


def test_concurrent_create_reuses_and_starts_exact_container_id(docker: Docker) -> None:
    docker.responses = [
        "",
        (1, "Name already in use"),
        CONTAINER_ID,
        inspect_container(status="created"),
        CONTAINER_ID,
        inspect_container(),
    ]

    result = create()

    assert result.exit_code == 0, result.stderr
    assert result.stdout == f"{CONTAINER_ID}\n"
    assert result.stderr == ""
    starts = [call for call in docker.mutations if call[2] == "start"]
    assert starts == [["docker", "container", "start", CONTAINER_ID]]


def test_concurrent_unmanaged_claim_is_refused(docker: Docker) -> None:
    docker.responses = [
        "",
        (1, "Name already in use"),
        CONTAINER_ID,
        inspect_container(Labels={}),
    ]

    result = create()

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "unmanaged" in result.stderr
    assert all(call[2] != "start" for call in docker.calls)


def test_create_error_survives_failed_recovery_lookup(docker: Docker) -> None:
    docker.responses = ["", (1, "Image pull denied"), (1, "Docker daemon unavailable")]

    result = create()

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "docker container create" in result.stderr
    assert "Image pull denied" in result.stderr


def test_machine_must_stay_running_after_start(docker: Docker) -> None:
    docker.responses = [
        CONTAINER_ID,
        inspect_container(status="created"),
        CONTAINER_ID,
        inspect_container(status="exited"),
    ]

    result = create()

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "did not stay running" in result.stderr
    assert f"docker container logs {CONTAINER_ID}" in result.stderr
