import json
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from io import BytesIO
from unittest.mock import patch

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
    return CliRunner().invoke(
        app, ["machine", "create", "--name", "demo", "--backend", "docker", "--json"]
    )


class TerminalRunner(CliRunner):
    stdin_tty = True
    stdout_tty = True

    @contextmanager
    def isolation(
        self,
        input: str | bytes | None = None,
        env: dict[str, str | None] | None = None,
        color: bool = False,
    ) -> Iterator[tuple[BytesIO, BytesIO, BytesIO]]:
        with (
            super().isolation(input=input, env=env, color=color) as streams,
            patch.object(sys.stdin, "isatty", return_value=self.stdin_tty),
            patch.object(sys.stdout, "isatty", return_value=self.stdout_tty),
        ):
            yield streams


@pytest.mark.parametrize(
    "args",
    [
        ["machine", "create"],
        ["machine", "create", "demo"],
        ["machine", "create", "--name", "demo", "--backend", "podman"],
        ["machine", "create", "--name", "demo", "extra"],
        *[
            ["machine", "create", f"--name={name}"]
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


def test_machine_group_help_shows_first_step(docker: Docker) -> None:
    result = CliRunner().invoke(app, ["machine"])

    assert result.exit_code == 0, result.stderr
    assert "asb machine create" in result.stdout
    assert result.stderr == ""
    assert docker.calls == []


def test_create_help_shows_options_and_default_backend(docker: Docker) -> None:
    result = CliRunner().invoke(app, ["machine", "create", "--help"])

    assert result.exit_code == 0, result.stderr
    assert "--name" in result.stdout
    assert "--backend" in result.stdout
    assert "docker" in result.stdout
    assert "--json" in result.stdout
    assert result.stderr == ""
    assert docker.calls == []


@pytest.mark.parametrize("json_output", [False, True])
@pytest.mark.parametrize(
    "stdin_tty,stdout_tty", [(False, False), (False, True), (True, False)]
)
def test_missing_name_without_terminal_shows_example(
    docker: Docker, json_output: bool, stdin_tty: bool, stdout_tty: bool
) -> None:
    runner = TerminalRunner()
    runner.stdin_tty = stdin_tty
    runner.stdout_tty = stdout_tty
    args = ["machine", "create"] + (["--json"] if json_output else [])

    result = runner.invoke(app, args)

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "Example: asb machine create --name sandbox --backend docker" in (
        result.stderr.splitlines()
    )
    assert docker.calls == []


def test_json_missing_name_never_opens_guide(docker: Docker) -> None:
    result = TerminalRunner().invoke(app, ["machine", "create", "--json"])

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "Example: asb machine create --name sandbox --backend docker" in (
        result.stderr.splitlines()
    )
    assert docker.calls == []


def test_create_human_output_defaults_to_docker(docker: Docker) -> None:
    docker.responses = [CONTAINER_ID, inspect_container()]

    result = CliRunner().invoke(app, ["machine", "create", "--name", "demo"])

    assert result.exit_code == 0, result.stderr
    assert result.stdout == (
        "demo is running · Docker · Ubuntu 24.04\n"
        "Open a shell: docker exec -it demo bash\n"
    )
    assert result.stderr == ""
    assert docker.mutations == []


@pytest.mark.parametrize("backend_args", [[], ["--backend", "docker"]])
def test_json_reports_observed_machine_with_full_id(
    docker: Docker, backend_args: list[str]
) -> None:
    docker.responses = [CONTAINER_ID, inspect_container()]

    result = CliRunner().invoke(
        app,
        ["machine", "create", "--name", "demo", "--json", *backend_args],
        env={"FORCE_COLOR": "1"},
    )

    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout) == {
        "name": "demo",
        "backend": "docker",
        "state": "running",
        "id": CONTAINER_ID,
    }
    assert "\x1b" not in result.stdout
    assert result.stderr == ""


@pytest.mark.parametrize("answer", ["n", ""])
@pytest.mark.parametrize(
    ("names", "suggestion"),
    [("", "sandbox"), ("sandbox", "sandbox-2"), ("sandbox\nsandbox-2", "sandbox-3")],
)
def test_guide_suggests_available_name_and_cancels_without_mutation(
    docker: Docker, names: str, suggestion: str, answer: str
) -> None:
    docker.responses = [names]

    result = TerminalRunner().invoke(app, ["machine", "create"], input=f"\n{answer}\n")

    assert result.exit_code == 0, result.stderr
    assert "A machine is a Linux environment" in result.stdout
    assert "Docker · Run an Ubuntu container on your Docker engine" in result.stdout
    assert f"Name [{suggestion}]" in result.stdout
    assert "Ubuntu 24.04" in result.stdout
    assert "Kept when stopped. Removed when the machine is deleted." in result.stdout
    assert "Create this machine? [y/N]" in result.stdout
    assert "Cancelled." in result.stdout
    assert result.stderr == ""
    assert docker.calls == [
        ["docker", "container", "ls", "--all", "--format", "{{.Names}}"]
    ]


@pytest.mark.parametrize("backend_args", [[], ["--backend", "docker"]])
@pytest.mark.parametrize("chosen_name", ["", "my-sandbox"])
def test_guide_accepts_default_or_edited_name_after_confirmation(
    docker: Docker, backend_args: list[str], chosen_name: str
) -> None:
    name = chosen_name or "sandbox"
    docker.responses = [
        "",
        "",
        CONTAINER_ID,
        inspect_container(name=name, status="created"),
        CONTAINER_ID,
        inspect_container(name=name),
    ]

    result = TerminalRunner().invoke(
        app, ["machine", "create", *backend_args], input=f"{chosen_name}\ny\n"
    )

    assert result.exit_code == 0, result.stderr
    assert f"Create {name}?" in result.stdout
    assert f"Starting {name}…" in result.stdout
    assert f"{name} is running · Docker · Ubuntu 24.04" in result.stdout
    assert f"docker exec -it {name} bash" in result.stdout
    assert result.stderr == ""
    assert [call[2] for call in docker.mutations] == ["create", "start"]
    assert docker.mutations[0][3:5] == ["--name", name]
    assert docker.mutations[1] == ["docker", "container", "start", CONTAINER_ID]


def test_guide_reprompts_for_invalid_name(docker: Docker) -> None:
    docker.responses = [""]

    result = TerminalRunner().invoke(
        app, ["machine", "create"], input="invalid/name\nvalid-name\nn\n"
    )

    assert result.exit_code == 0, result.stderr
    assert "Use a Docker name" in result.stdout
    assert "Create valid-name?" in result.stdout
    assert docker.mutations == []


def test_guide_eof_before_confirmation_never_mutates(docker: Docker) -> None:
    docker.responses = [""]

    result = TerminalRunner().invoke(app, ["machine", "create"], input="\n")

    assert result.exit_code == 1
    assert "Aborted" in result.stderr
    assert docker.mutations == []


def test_backend_completion_suggests_docker(docker: Docker) -> None:
    result = CliRunner().invoke(
        app,
        [],
        prog_name="asb",
        env={
            "_ASB_COMPLETE": "complete_bash",
            "COMP_WORDS": "asb machine create --backend doc",
            "COMP_CWORD": "4",
        },
    )

    assert result.exit_code == 0, result.stderr
    assert result.stdout.strip() == "docker"
    assert result.stderr == ""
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
    assert json.loads(result.stdout) == {
        "name": "demo",
        "backend": "docker",
        "state": "running",
        "id": CONTAINER_ID,
    }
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
