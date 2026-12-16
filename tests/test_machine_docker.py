import json
import os
import shlex
import subprocess
import sys
import uuid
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

    def status(selector: str) -> dict:
        before_files = {
            path.relative_to(project): path.read_bytes()
            for path in (project / ".asb").rglob("*")
            if path.is_file()
        }
        result = asb("machine", "status", selector, "--json")
        assert result.stderr == ""
        assert {
            path.relative_to(project): path.read_bytes()
            for path in (project / ".asb").rglob("*")
            if path.is_file()
        } == before_files
        return json.loads(result.stdout)

    unmanaged_id = None
    unmanaged_record = None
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
        assert "Refreshing Ubuntu package lists" in created.stderr.splitlines()
        assert "Installing and verifying Codex" in created.stderr.splitlines()
        assert "\x1b" not in created.stderr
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

        running_status = status("sandbox")
        assert running_status == {
            "name": "sandbox",
            "id": machine_id,
            "backend": "docker",
            "context": context,
            "provider_id": before["Id"],
            "state": before["State"]["Status"],
            "setup_step": "ready",
            "setup_detail": None,
            "readiness": "ready",
            "checked_at": record["checked_at"],
        }
        assert status(machine_id) == running_status
        status_text = asb("machine", "status", "sandbox")
        assert status_text.stderr == ""
        assert all(
            text in status_text.stdout
            for text in (machine_id, container_id, "Running", "Passed")
        )
        missing = asb("machine", "status", "unknown-machine", "--json", expected=1)
        assert missing.stdout == ""
        assert "recorded machine" in missing.stderr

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
        elevated = asb(
            "machine",
            "--project",
            str(project),
            "shell",
            machine_id,
            "--admin",
            cwd=fresh,
            input=(
                "set -eu\n"
                "whoami\n"
                'test "$(id -u)" -eq 0\n'
                'test "$HOME" = /root\n'
                'test "$PWD" = "$HOME"\n'
                "exit\n"
            ),
        )
        assert elevated.stdout.splitlines() == ["root"]
        assert "sandbox" in elevated.stderr and "container root" in elevated.stderr
        after_shell = inspect(container_id, cwd=project, context=context)
        assert after_shell["Config"]["User"] == before["Config"]["User"]
        assert after_shell["HostConfig"] == before["HostConfig"]
        assert after_shell["Mounts"] == before["Mounts"]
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
        stopped_info = inspect(container_id, cwd=project, context=context)
        saved_check = json.loads(records[0].read_text())
        stopped_status = status(machine_id)
        assert stopped_status["provider_id"] == stopped_info["Id"]
        assert stopped_status["state"] == stopped_info["State"]["Status"] == "exited"
        assert stopped_status["readiness"] == "ready"
        assert stopped_status["checked_at"] == saved_check["checked_at"]
        stopped_text = asb("machine", "status", "sandbox")
        assert stopped_text.stderr == ""
        assert all(text in stopped_text.stdout for text in ("Stopped", "Passed"))
        refused = asb("machine", "shell", "sandbox", input="exit\n", expected=1)
        assert "--start" in refused.stdout + refused.stderr
        admin_refused = asb(
            "machine", "shell", "sandbox", "--admin", input="exit\n", expected=1
        )
        assert f"shell {machine_id} --start --admin" in admin_refused.stderr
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
            "readiness": "failed",
            "checked_at": None,
            "checks": [],
            "error": "Mirror timed out",
        }
        records[0].write_text(json.dumps(interrupted))
        incomplete = status("sandbox")
        assert incomplete["provider_id"] == container_id
        assert incomplete["state"] == "exited"
        assert incomplete["setup_step"] == "intent"
        assert incomplete["setup_detail"] == "Mirror timed out"
        assert incomplete["readiness"] == "unknown"
        assert incomplete["checked_at"] is None
        needs_setup = asb(
            "machine", "--project", str(project), "status", "sandbox", cwd=fresh
        )
        assert needs_setup.stderr == ""
        assert "Incomplete (intent)" in needs_setup.stdout
        assert "Mirror timed out" in needs_setup.stdout
        assert "Not checked" in needs_setup.stdout
        resume_command = needs_setup.stdout.split("Resume with: ", 1)[1].strip()
        resume_args = shlex.split(resume_command)
        assert resume_args == [
            executable,
            "machine",
            "--project",
            str(project),
            "create",
            "--resume",
            machine_id,
        ]
        assert (
            inspect(container_id, cwd=project, context=context)["State"]["Status"]
            == "exited"
        )
        resumed = run(*resume_args, cwd=fresh, timeout=300)
        assert "Refreshing Ubuntu package lists" in resumed.stderr.splitlines()
        assert "sandbox is ready" in resumed.stdout
        assert json.loads(records[0].read_text())["provider_id"] == container_id
        after = inspect(container_id, cwd=project, context=context)
        assert after["Id"] == before["Id"]
        assert after["State"]["Running"] is True
        selected = asb("machine", "shell", input='cat "$HOME/asb-probe-marker"\nexit\n')
        assert "asb-retained" in selected.stdout.splitlines()
        fresh_listing = asb("machine", "ls", cwd=fresh).stdout
        assert fresh_listing.splitlines()[0] == "No machines in this project."
        explicit = asb("machine", "--project", str(project), "ls", cwd=fresh).stdout
        assert "sandbox" in explicit

        record_bytes = records[0].read_bytes()
        preview = asb("machine", "delete", "sandbox", "--plan")
        assert container_id in preview.stdout
        assert machine_id in preview.stdout
        assert str(project) in preview.stdout
        assert context in preview.stdout
        assert "writable layer" in preview.stdout
        assert records[0].read_bytes() == record_bytes
        assert inspect(container_id, cwd=project, context=context)["Id"] == container_id
        gated = asb("machine", "delete", "sandbox", expected=2)
        assert "--yes" in gated.stderr
        assert records[0].read_bytes() == record_bytes

        deleted = asb("machine", "delete", machine_id, "--yes")
        assert "Deleted sandbox" in deleted.stdout
        assert not records[0].exists()
        remaining = run(
            "docker",
            "--context",
            context,
            "container",
            "ls",
            "--all",
            "--quiet",
            "--no-trunc",
            cwd=project,
        ).stdout.splitlines()
        assert container_id not in remaining
        assert "No machines in this project." in asb("machine", "ls").stdout
        repeated = asb("machine", "delete", machine_id, "--yes")
        assert "already absent" in repeated.stdout

        fixture_machine_id = uuid.uuid4().hex
        native_name = f"asb-{fixture_machine_id}"
        unmanaged_id = run(
            "docker",
            "--context",
            context,
            "container",
            "create",
            "--name",
            native_name,
            record["image"],
            "sleep",
            "infinity",
            cwd=project,
        ).stdout.strip()
        unmanaged_before = inspect(unmanaged_id, cwd=project, context=context)
        assert not (unmanaged_before["Config"].get("Labels") or {}).get(
            "dev.asb.machine"
        )
        unmanaged_status = asb("machine", "status", native_name, "--json", expected=1)
        assert unmanaged_status.stdout == ""
        assert "recorded machine" in unmanaged_status.stderr
        direct = asb("machine", "delete", native_name, "--plan", expected=1)
        assert "Unmanaged Docker names" in direct.stderr
        unmanaged_record = project / ".asb" / "machines" / f"{fixture_machine_id}.json"
        unmanaged_record.write_text(
            json.dumps(
                {
                    **record,
                    "id": fixture_machine_id,
                    "name": "unmanaged-fixture",
                    "provider_id": None,
                    "step": "intent",
                }
            )
        )
        unmanaged_bytes = unmanaged_record.read_bytes()
        refused = asb("machine", "delete", fixture_machine_id, "--yes", expected=1)
        assert "reserved native container name is occupied" in refused.stderr
        assert unmanaged_record.read_bytes() == unmanaged_bytes
        unmanaged_after = inspect(unmanaged_id, cwd=project, context=context)
        assert unmanaged_after["Id"] == unmanaged_before["Id"]
        assert unmanaged_after["Config"] == unmanaged_before["Config"]
        assert unmanaged_after["State"] == unmanaged_before["State"]
    finally:
        cleanup_owned_machines(project)
        if unmanaged_id is not None:
            run(
                "docker",
                "--context",
                context,
                "container",
                "rm",
                unmanaged_id,
                cwd=project,
            )
        if unmanaged_record is not None:
            unmanaged_record.unlink(missing_ok=True)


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
