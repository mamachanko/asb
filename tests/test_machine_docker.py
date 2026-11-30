import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("ASB_TEST_DOCKER") != "1",
    reason="set ASB_TEST_DOCKER=1 to exercise a real Docker daemon",
)


def run(
    *command: str,
    cwd: Path,
    input: str | None = None,
    timeout: int = 60,
    expected: int = 0,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.update({"NO_COLOR": "1", "COLUMNS": "160"})
    env.pop("PYTHONPATH", None)
    env.pop("UV_RUN_RECURSION_DEPTH", None)
    print(f"$ {shlex.join(command)} (cwd={cwd})", flush=True)
    result = subprocess.run(
        command,
        cwd=cwd,
        env=env,
        input=input,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    print(f"[exit {result.returncode}]")
    print(result.stdout, end="")
    print(result.stderr, end="", file=sys.stderr)
    assert result.returncode == expected, (
        f"{shlex.join(command)} returned {result.returncode}, expected {expected}\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    return result


@pytest.fixture(scope="module")
def installed_asb(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = Path(__file__).resolve().parents[1]
    build = tmp_path_factory.mktemp("installed-asb")
    run("uv", "build", "--no-sources", "--out-dir", str(build), cwd=root)
    environment = build / "venv"
    run("uv", "venv", "--python", sys.executable, str(environment), cwd=build)
    python = environment / "bin" / "python"
    (wheel,) = build.glob("asb-*.whl")
    run("uv", "pip", "install", "--python", str(python), str(wheel), cwd=build)
    origin = run(
        str(python), "-c", "import asb; print(asb.__file__)", cwd=build
    ).stdout.strip()
    assert Path(origin).is_relative_to(environment), origin
    return environment / "bin" / "asb"


def inspect(container_id: str, *, cwd: Path, context: str) -> dict:
    return json.loads(
        run(
            "docker",
            "--context",
            context,
            "container",
            "inspect",
            container_id,
            cwd=cwd,
        ).stdout
    )[0]


def test_installed_machine_workflow(installed_asb: Path, tmp_path: Path) -> None:
    run("docker", "info", "--format", "{{.ServerVersion}}", cwd=tmp_path)
    project = tmp_path / "project"
    fresh = tmp_path / "fresh-project"
    project.mkdir()
    fresh.mkdir()
    executable = str(installed_asb)

    def asb(
        *args: str,
        cwd: Path = project,
        input: str | None = None,
        expected: int = 0,
        timeout: int = 60,
    ) -> subprocess.CompletedProcess[str]:
        return run(
            executable,
            *args,
            cwd=cwd,
            input=input,
            expected=expected,
            timeout=timeout,
        )

    for command in ((), ("machine",)):
        missing = asb(*command, expected=2)
        assert "Usage:" in missing.stdout + missing.stderr
        helped = asb(*command, "--help")
        assert "Usage:" in helped.stdout

    try:
        created = asb(
            "machine",
            "create",
            "--backend",
            "docker",
            "--name",
            "sandbox",
            timeout=1200,
        )
        assert "sandbox is ready" in created.stdout
        assert "agent in /home/agent" in created.stdout
        records = list((project / ".asb" / "machines").glob("*.json"))
        assert len(records) == 1
        record = json.loads(records[0].read_text())
        machine_id = record["id"]
        container_id = record["provider_id"]
        context = record["context"]
        assert records[0].stem == machine_id
        assert len(container_id) == 64
        before = inspect(container_id, cwd=project, context=context)
        assert before["State"]["Running"] is True
        assert before["Name"] == f"/asb-{machine_id}"
        inventory_id = json.loads((project / ".asb" / "inventory.json").read_text())[
            "id"
        ]
        assert record["inventory_id"] == inventory_id
        assert before["Config"]["Labels"]["dev.asb.inventory"] == inventory_id
        assert before["Config"]["Labels"]["dev.asb.machine"] == machine_id
        assert before["HostConfig"]["PortBindings"] in ({}, None)
        assert not before["NetworkSettings"]["Ports"]

        listing = asb("machine", "ls").stdout
        assert all(text in listing for text in ("sandbox", "Running", "Passed"))
        baseline = asb(
            "machine",
            "shell",
            "sandbox",
            input=(
                "set -eu\n"
                "whoami\n"
                'test "$HOME" = /home/agent\n'
                'test "$PWD" = "$HOME"\n'
                'test "$(id -u)" -ne 0\n'
                '. /etc/os-release; test "$ID" = ubuntu\n'
                "command -v codex\n"
                "command -v vim\n"
                "! test -t 0\n"
                'printf "%s\\n" asb-retained > "$HOME/asb-probe-marker"\n'
                "exit\n"
            ),
        )
        assert "agent" in baseline.stdout.splitlines()
        checked = asb("machine", "doctor").stdout
        assert "Operator shell" in checked
        assert "sandbox is ready" in checked

        run(
            "docker",
            "--context",
            context,
            "container",
            "stop",
            "--time",
            "1",
            container_id,
            cwd=project,
        )
        assert (
            inspect(container_id, cwd=project, context=context)["State"]["Running"]
            is False
        )
        stopped = asb("machine", "ls").stdout
        assert all(text in stopped for text in ("sandbox", "Stopped", "Passed"))
        refused = asb("machine", "shell", "sandbox", input="exit\n", expected=1)
        assert "--start" in refused.stdout + refused.stderr
        assert (
            inspect(container_id, cwd=project, context=context)["State"]["Running"]
            is False
        )
        restarted = asb(
            "machine",
            "shell",
            machine_id,
            "--start",
            input='cat "$HOME/asb-probe-marker"\nexit\n',
        )
        assert "asb-retained" in restarted.stdout.splitlines()
        assert (
            inspect(container_id, cwd=project, context=context)["State"]["Running"]
            is True
        )

        run(
            "docker",
            "--context",
            context,
            "container",
            "stop",
            "--time",
            "1",
            container_id,
            cwd=project,
        )
        interrupted = {
            **record,
            "provider_id": None,
            "step": "intent",
            "readiness": "unknown",
            "checked_at": None,
            "checks": [],
        }
        records[0].write_text(json.dumps(interrupted))
        resumed = asb("machine", "create", "--resume", machine_id, timeout=300)
        assert "sandbox is ready" in resumed.stdout
        assert json.loads(records[0].read_text())["provider_id"] == container_id
        after = inspect(container_id, cwd=project, context=context)
        assert after["Id"] == before["Id"]
        assert after["State"]["Running"] is True
        selected = asb("machine", "shell", input='cat "$HOME/asb-probe-marker"\nexit\n')
        assert "asb-retained" in selected.stdout.splitlines()
        fresh_listing = asb("machine", "ls", cwd=fresh).stdout
        assert fresh_listing.splitlines()[0] == f"No sandboxes in {fresh / '.asb'}."
        explicit = asb("machine", "--project", str(project), "ls", cwd=fresh).stdout
        assert "sandbox" in explicit
    finally:
        cleanup_owned_machines(project)


def cleanup_owned_machines(project: Path) -> None:
    for record_path in (project / ".asb" / "machines").glob("*.json"):
        record = json.loads(record_path.read_text())
        context = record["context"]
        daemon_id = run(
            "docker", "--context", context, "info", "--format", "{{.ID}}", cwd=project
        ).stdout.strip()
        assert daemon_id == record["daemon_id"], "Refusing cleanup on another daemon"
        ids = run(
            "docker",
            "--context",
            context,
            "container",
            "ls",
            "--all",
            "--quiet",
            "--no-trunc",
            "--filter",
            f"label=dev.asb.inventory={record['inventory_id']}",
            "--filter",
            f"label=dev.asb.machine={record['id']}",
            cwd=project,
        ).stdout.splitlines()
        for container_id in ids:
            data = inspect(container_id, cwd=project, context=context)
            assert data["Id"] == container_id
            assert (
                data["Config"]["Labels"]["dev.asb.inventory"] == record["inventory_id"]
            )
            assert data["Config"]["Labels"]["dev.asb.machine"] == record["id"]
            run(
                "docker",
                "--context",
                context,
                "container",
                "rm",
                "--force",
                container_id,
                cwd=project,
            )
