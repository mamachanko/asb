import json
import os
import re
import shlex
import subprocess
from uuid import uuid4

import pytest
from test_cli import ENTRY_POINTS, run_cli

from asb.machine import DOCKER_IMAGE

OWNERSHIP_LABEL = "io.github.mamachanko.asb.machine"


def docker(*args: str, timeout: int = 10) -> str:
    command = ("docker", *args)
    result = subprocess.run(
        command, capture_output=True, text=True, check=False, timeout=timeout
    )
    print(f"$ {shlex.join(command)} [exit {result.returncode}]")
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def create(name: str, *options: str) -> subprocess.CompletedProcess[str]:
    args = ("machine", "create", "--name", name, "--json", *options)
    result = run_cli(args)
    print(f"$ {shlex.join((*ENTRY_POINTS[0], *args))} [exit {result.returncode}]")
    print(result.stdout or result.stderr, end="")
    return result


def inspect(container: str) -> tuple[str, str, str, dict[str, str]]:
    output = docker("container", "inspect", "--format", "{{json .}}", container)
    data = json.loads(output)
    state = (
        data["Id"],
        data["State"]["Status"],
        data["Config"]["Image"],
        data["Config"]["Labels"] or {},
    )
    print(json.dumps(state))
    return state


@pytest.mark.skipif(
    os.environ.get("ASB_TEST_DOCKER") != "1", reason="requires a real Docker daemon"
)
def test_machine_create_with_real_docker() -> None:
    print(docker("info", "--format", "{{.ServerVersion}}"))
    docker("image", "pull", DOCKER_IMAGE, timeout=120)
    name = f"asb-verify-{uuid4().hex}.machine"
    collision = f"{name}-unmanaged"
    try:
        first = create(name, "--backend", "docker")
        assert first.returncode == 0, first.stderr
        assert first.stderr == ""
        container_id, status, image, labels = inspect(name)
        assert re.fullmatch(r"[0-9a-f]{64}", container_id)
        assert status == "running"
        assert image == DOCKER_IMAGE
        assert labels.get(OWNERSHIP_LABEL) == "docker-v1"
        expected = {
            "name": name,
            "backend": "docker",
            "state": status,
            "id": container_id,
        }
        assert json.loads(first.stdout) == expected

        original = docker("container", "create", "--name", collision, DOCKER_IMAGE)
        before = inspect(collision)
        assert before[:2] == (original, "created")
        assert OWNERSHIP_LABEL not in before[3]

        repeat = create(name)
        assert repeat.returncode == 0, repeat.stderr
        assert repeat.stderr == ""
        assert json.loads(repeat.stdout) == expected
        assert inspect(name) == (container_id, status, image, labels)

        docker("container", "stop", "--timeout", "1", container_id)
        assert inspect(container_id)[1] == "exited"
        restarted = create(name, "--backend", "docker")
        assert restarted.returncode == 0, restarted.stderr
        assert restarted.stderr == ""
        assert json.loads(restarted.stdout) == expected
        assert inspect(container_id) == (container_id, status, image, labels)

        refused = create(collision)
        assert refused.returncode == 1
        assert refused.stdout == ""
        assert "unmanaged" in refused.stderr
        assert inspect(collision) == before
    finally:
        for fixture in (name, collision):
            ids = docker(
                "container",
                "ls",
                "--all",
                "--quiet",
                "--no-trunc",
                "--filter",
                f"name=^/{re.escape(fixture)}$",
            )
            for container_id in ids.splitlines():
                docker("container", "rm", "--force", container_id)
