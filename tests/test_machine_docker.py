import json
import os
import select
import shlex
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

# renovate: datasource=npm depName=openclaw
OPENCLAW_TEST_VERSION = "2026.11.12"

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
    if expected is None:
        assert result.returncode in (0, 1)
        assert (
            "Needs attention" in result.stdout or "Incomplete" in result.stdout
        ) == bool(result.returncode)
        assert "Machine doctor" in result.stdout
        return result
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


def test_installed_home_in_a_text_terminal(installed_asb, status_inventory):
    asb, cloud, docker, other = status_inventory
    other.path.unlink()
    with asb.dashboard(
        group=None, entry_point=(installed_asb,), cwd=docker.root, term="dumb"
    ) as terminal:
        terminal.wait_for("3. Resume machine setup", "9. Review deletion", "0. Exit")
        terminal.send(b"3\n")
        terminal.wait_for("No unfinished setup can continue.", "1. Home")
        terminal.send(b"1\n")
        terminal.wait_for(
            "9. Review deletion", "0. Exit", from_byte=len(terminal.output)
        )
        terminal.send(b"9\n")
        terminal.wait_for("Permanently delete stopped", "[y/N]")
        terminal.send(b"\n")
        terminal.wait_for("Cancelled.", "0. Exit", from_byte=len(terminal.output))
        terminal.send(b"0\n")
        assert terminal.process.wait(timeout=5) == 0
        assert b"\x1b" not in terminal.output
    assert docker.path.exists()
    assert "container rm" not in (cloud.parent / "provider-requests").read_text()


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
        assert "Installing Claude Code and T3 Code" in created.stderr.splitlines()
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
            "local_model": {
                "id": "asb-local/lfm1200",
                "installation": "absent",
                "service": "absent",
                "selected": False,
                "detail": "",
            },
            "openclaw": {
                "installed": False,
                "version": None,
                "gateway": "unknown",
                "detail": "Not installed",
            },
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
                "claude --version\n"
                "NO_COLOR=1 t3 --version\n"
                "! test -t 0\n"
                'printf "%s\\n" asb-retained > "$HOME/asb-probe-marker"\n'
                "exit\n"
            ),
        )
        assert "agent" in baseline.stdout.splitlines()
        assert "2.1.352 (Claude Code)" in baseline.stdout.splitlines()
        assert "t3 v0.1.18" in baseline.stdout.splitlines()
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
        checked = asb("machine", "doctor", timeout=240, expected=None).stdout
        assert "Operator shell" in checked
        assert "sandbox is ready" in checked

        asb(
            "machine",
            "shell",
            machine_id,
            input='ln -s "$HOME/independent" services/openclaw\n',
        )
        refused = asb(
            "openclaw",
            "install",
            machine_id,
            "--version",
            OPENCLAW_TEST_VERSION,
            expected=1,
        )
        assert "independent runit service" in refused.stderr
        asb(
            "machine",
            "shell",
            machine_id,
            input="set -eu\ntest ! -e .openclaw\nunlink services/openclaw\n",
        )
        installed = asb(
            "openclaw",
            "install",
            machine_id,
            "--version",
            OPENCLAW_TEST_VERSION,
            timeout=1500,
        )
        assert "OpenClaw gateway is ready" in installed.stdout
        gateway = status(machine_id)["openclaw"]
        assert gateway["version"] == OPENCLAW_TEST_VERSION
        assert gateway["gateway"] == "healthy"
        assert (
            inspect(container_id, cwd=project, context=context)["HostConfig"]
            == before["HostConfig"]
        )
        wait_for_service = """
for attempt in {1..20}; do
    if test -f events && test "$(tail -1 events)" = "started agent"; then
        cat events
        exit 0
    fi
    sleep 1
done
exit 1
"""
        service = asb(
            "machine",
            "shell",
            "sandbox",
            input="""set -eu
mkdir probe
cat > probe/run <<'EOF'
#!/bin/sh
cd "$HOME"
trap 'sleep 1; echo stopped >> events; exit 0' TERM
echo "started $(whoami)" >> events
while :; do sleep 1; done
EOF
chmod +x probe/run
mv probe services/probe
"""
            + wait_for_service,
        )
        assert service.stdout.splitlines() == ["started agent"]
        run(
            "docker",
            "--context",
            context,
            "container",
            "stop",
            "--time",
            "10",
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
        assert (
            f"shell {inventory_id}:{machine_id} --start --admin" in admin_refused.stderr
        )
        assert (
            inspect(container_id, cwd=project, context=context)["State"]["Running"]
            is False
        )
        restarted = asb(
            "machine",
            "shell",
            machine_id,
            "--start",
            input='cat "$HOME/asb-probe-marker"\n' + wait_for_service,
        )
        assert restarted.stdout.splitlines() == [
            "asb-retained",
            "started agent",
            "stopped",
            "started agent",
        ]
        assert (
            inspect(container_id, cwd=project, context=context)["State"]["Running"]
            is True
        )

        asb(
            "machine",
            "shell",
            machine_id,
            input="""set -eu
for attempt in {1..60}; do
    if curl -fsS http://127.0.0.1:18789/readyz 2>/dev/null; then break; fi
    sleep 1
done
openclaw gateway health --json | python3 -c '
import json,sys
health = json.load(sys.stdin)
assert health["ok"] and health["recentCrashes"] == []
'
openclaw logs --limit 3 --plain >/dev/null
test -s services/openclaw/log/main/current
""",
            timeout=120,
        )
        run(
            "docker",
            "--context",
            context,
            "container",
            "stop",
            "--time",
            "10",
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
            f"{inventory_id}:{machine_id}",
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


@pytest.fixture(params=["docker", "hetzner"])
def disposable_machine(request, installed_asb, tmp_path):
    from disposable import cloud_project, create_cloud, delete_disposable

    backend = request.param
    if backend == "hetzner" and not request.config.getoption("--hetzner"):
        pytest.skip("local integration --hetzner only")
    project = cloud_project() if backend == "hetzner" else tmp_path
    name = f"oc-{uuid.uuid4().hex[:12]}"

    cpx02_swap = backend == "hetzner" and os.getenv("ASB_TEST_CPX02_SWAP") == "1"

    def cli(*args, input=None, expected=0, timeout=120):
        if cpx02_swap:
            print(f"CPX02 {int(time.time())} {args[:2]}", flush=True)
        return run(
            str(installed_asb),
            *args,
            cwd=project,
            input=input,
            expected=expected,
            timeout=timeout,
        )

    def follow_logs(*group):
        with subprocess.Popen(
            [str(installed_asb), "openclaw", *group, "logs", name, "--follow"],
            cwd=project,
            stdout=subprocess.PIPE,
            start_new_session=True,
        ) as follower:
            try:
                assert select.select([follower.stdout], [], [], 60)[0]
                assert os.read(follower.stdout.fileno(), 4096).strip()
                assert follower.poll() is None
                os.killpg(follower.pid, signal.SIGINT)
                assert follower.wait(timeout=20) in (130, -signal.SIGINT)
            finally:
                if follower.poll() is None:
                    os.killpg(follower.pid, signal.SIGKILL)

    def check_swap():
        cli(
            "machine",
            "shell",
            name,
            "--admin",
            input="""set -eu
test "$(stat -c '%a:%u:%s' /asb.swap)" = 600:0:2147483648
grep '^/asb.swap[[:space:]]' /proc/swaps
test "$(cat /proc/sys/vm/swappiness)" = 10
""",
        )

    def restart():
        if backend == "docker":
            record = json.loads(
                next((project / ".asb/machines").glob("*.json")).read_text()
            )
            run(
                "docker",
                "--context",
                record["context"],
                "restart",
                record["provider_id"],
                cwd=project,
            )
        else:
            boot = "cat /proc/sys/kernel/random/boot_id\n"
            old = cli("machine", "shell", name, "--admin", input=boot).stdout.strip()
            cli(
                "machine",
                "shell",
                name,
                "--admin",
                input="sudo -n systemd-run --on-active=3s systemctl reboot\n",
            )
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline:
                time.sleep(6)
                probe = subprocess.run(
                    [str(installed_asb), "machine", "shell", name, "--admin"],
                    input=boot + "sudo -n ss -H -ltnp 'sport = :18789'\n"
                    "curl -fsS http://127.0.0.1:18789/readyz >/dev/null\n",
                    cwd=project,
                    capture_output=True,
                    text=True,
                    timeout=90,
                )
                lines = probe.stdout.splitlines()
                if probe.returncode == 0 and lines and lines[0] != old:
                    assert_gateway_listeners(lines[1:])
                    if cpx02_swap:
                        check_swap()
                    return
            pytest.fail("Gateway did not start before agent login on a new boot")

    def control(action, *, check_clean=False):
        command = (
            {
                "interrupt": "sv kill ./services/openclaw",
                "stop": "sv -w 30 down ./services/openclaw",
                "start": "sv up ./services/openclaw",
            }
            if backend == "docker"
            else {
                "interrupt": (
                    "systemctl --user kill --kill-whom=main -s KILL "
                    "openclaw-gateway.service"
                ),
                "stop": "systemctl --user stop openclaw-gateway.service",
                "start": "systemctl --user start openclaw-gateway.service",
            }
        )[action]
        if check_clean and backend == "hetzner":
            command += (
                " && test $(systemctl --user show openclaw-gateway.service "
                "-p Result --value) = success"
            )
        cli("machine", "shell", name, input=command + "\n")

    def terminate(signum, frame):
        raise SystemExit(128 + signum)

    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        if backend == "hetzner":
            create_cloud(installed_asb, project, name, cpx02=cpx02_swap)
            if cpx02_swap:
                check_swap()
                setup = Path(__file__).with_name("sample_memory.sh").read_text()
                cli("machine", "shell", name, "--admin", input=setup)
        else:
            cli("machine", "create", "--backend", backend, "--name", name, timeout=1800)
        try:
            yield name, project, cli, follow_logs, restart, control
        finally:
            if cpx02_swap:
                cli(
                    "machine",
                    "shell",
                    name,
                    "--admin",
                    input="sudo -n cat /var/log/asb-sample.log\n",
                    timeout=60,
                )
    finally:
        signal.signal(signal.SIGTERM, previous)
        delete_disposable(installed_asb, project)
        if backend == "hetzner":
            shutil.rmtree(project)


def assert_gateway_listeners(lines):
    assert lines
    for line in lines:
        assert line.split()[3] in {"127.0.0.1:18789", "[::1]:18789"}
        assert "pid=" in line


def check_control_ui(installed_asb, project, name):
    import pty

    from pty_terminal import Terminal

    browser = Path(__file__).parent / "fixtures/ui_browser.py"
    for mode in ("--pair", "--plain"):
        env = {
            **os.environ,
            "BROWSER": shlex.join((sys.executable, str(browser), "%s", mode)),
            "XDG_STATE_HOME": str(project / "state"),
        }
        args = [str(installed_asb), "oc", "ui", name]
        master, child = pty.openpty()
        try:
            with subprocess.Popen(
                args,
                cwd=project,
                env=env,
                stdin=child,
                stdout=child,
                stderr=child,
                start_new_session=True,
            ) as process:
                try:
                    terminal = Terminal(process, master)
                    output = terminal.wait_for(
                        "http://127.0.0.1:", "Ctrl+C", timeout=120
                    )
                    assert "Could not open" not in output
                    assert "bootstrapToken" not in output and "#token=" not in output
                    process.send_signal(signal.SIGINT)
                    assert process.wait(timeout=10) == 130
                finally:
                    if process.poll() is None:
                        os.killpg(process.pid, signal.SIGKILL)
        finally:
            os.close(child)
            os.close(master)


def test_installed_openclaw(disposable_machine, installed_asb):
    name, project, cli, follow_logs, restart, control = disposable_machine

    def status():
        return json.loads(cli("machine", "status", name, "--json").stdout)["openclaw"]

    assert status()["installed"] is False
    cli("openclaw", "install", "--resume", name, expected=1)
    assert status()["installed"] is False
    assert (
        "SKIP  OpenClaw gateway"
        in cli("machine", "doctor", name, expected=None, timeout=900).stdout
    )
    installed = cli(
        "openclaw", "install", name, "--version", OPENCLAW_TEST_VERSION, timeout=1500
    )
    assert "gateway is ready" in installed.stdout
    gateway = status()
    assert gateway["version"] == OPENCLAW_TEST_VERSION
    assert gateway["gateway"] == "healthy"
    assert "Healthy" in cli("machine", "status", name).stdout
    assert (
        "PASS  OpenClaw gateway"
        in cli("machine", "doctor", name, expected=None, timeout=900).stdout
    )
    assert cli("openclaw", "logs", name).stdout.strip()
    follow_logs()
    check_control_ui(installed_asb, project, name)

    def shell(script):
        return cli(
            "machine", "shell", name, input="set -eu\n" + script + "\n"
        ).stdout.strip()

    shell("""
test "$(whoami)" = agent
bash --login -ic 'set -e
openclaw --version
openclaw gateway health
openclaw logs --plain --limit 3'
printf '\\n' >> .openclaw/openclaw.json
""")
    snapshot = """sha256sum .openclaw/openclaw.json
ss -H -ltnp 'sport = :18789'"""
    before = shell(snapshot)
    assert_gateway_listeners(before.splitlines()[1:])
    cli("openclaw", "install", name, timeout=240)
    assert shell(snapshot) == before
    healthy = cli("openclaw", "install", name, "-r", timeout=240)
    assert "already healthy" in healthy.stdout
    assert shell(snapshot) == before

    def wait_healthy():
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            time.sleep(4)
            if status()["gateway"] == "healthy":
                return
        pytest.fail("Gateway failed to recover")

    restart()
    wait_healthy()
    old = shell(snapshot)
    control("interrupt")
    wait_healthy()
    assert shell(snapshot) != old
    control("stop", check_clean=True)
    assert not shell("ss -H -ltn 'sport = :18789'")
    shell("""
cp -p .openclaw/openclaw.json .openclaw/backup.json
printf '%s\\n' '{"gateway":{"mode":"invalid-asb-test"}}' > .openclaw/openclaw.json
""")
    try:
        control("start")
        deadline = time.monotonic() + 60
        while True:
            fallback = cli("openclaw", "logs", name, expected=1)
            assert "startup output" in fallback.stderr
            if "gateway.mode" in fallback.stderr or "Invalid config" in fallback.stderr:
                break
            if time.monotonic() > deadline:
                pytest.fail("Missing gateway configuration error in supervisor output")
            time.sleep(2)
        assert status()["gateway"] == "unhealthy"
        diagnosis = cli("machine", "doctor", name, expected=1, timeout=900)
        assert "FAIL  OpenClaw gateway" in diagnosis.stdout
        [path] = (project / ".asb/machines").glob("*.json")
        record = json.loads(path.read_text())
        target = f"{record['inventory_id']}:{record['id']}"
        openclaw = ["openclaw", "--project", str(project.resolve())]
        recover = [*openclaw, "install", target, "--resume"]
        for label, expected in (
            ("Inspect OpenClaw logs with: ", [*openclaw, "logs", target]),
            ("Recover OpenClaw with: ", recover),
        ):
            command = diagnosis.stderr.split(label, 1)[1].splitlines()[0]
            args = shlex.split(command)
            assert args[args.index("openclaw") :] == expected
    finally:
        control("stop")
        shell("mv .openclaw/backup.json .openclaw/openclaw.json")
    cli(*recover, timeout=240)
    assert status()["gateway"] == "healthy"
    assert status()["version"] == OPENCLAW_TEST_VERSION
    assert shell(snapshot).splitlines()[0] == before.splitlines()[0]

    docker = record["backend"] == "docker"
    if docker or os.getenv("ASB_TEST_CPX02_SWAP") != "1":
        # Keep credentials in the guest. Compare a digest of the original
        # configuration, excluding exactly the two new model fields.
        def gateway_digest(active, replacement=False):
            return shell(f"""
python3 - <<'CHECK'
import hashlib, json
from pathlib import Path
config = json.loads(Path(".openclaw/openclaw.json").read_text())
if {active}:
    model = config["agents"]["defaults"].pop("model")
    assert model == dict(primary="asb-local/lfm1200")
    provider = config["models"]["providers"].pop("asb-local")
    assert provider["models"][0]["contextWindow"] == 32768
if {replacement}:
    assert config["agents"]["defaults"].pop("model") == dict(primary="openai/gpt-4o")
for parent, key in [("agents", "defaults"), ("models", "providers")]:
    if config.get(parent, {{}}).get(key) == {{}}:
        del config[parent][key]
    if config.get(parent) == {{}}:
        del config[parent]
print(hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest())
CHECK
""")

        original = gateway_digest(False)
        activated = cli("oc", "local-model", "install", name, timeout=1900)
        assert "asb-local/lfm1200" in activated.stdout

        def check_without_agent_login():
            # Only admin may sign in between the reboot and this check.
            cli(
                "machine",
                "shell",
                name,
                "--admin",
                input="""set -eu
test "$(loginctl show-user agent -p Linger --value)" = yes
for attempt in $(seq 1 15); do
  sessions=$(loginctl show-user agent -p Sessions --value)
  test -n "$sessions" || break
  sleep 1
done
test -z "$sessions"
curl --noproxy '*' -fsS --retry 10 --retry-connrefused --retry-delay 2 \
  --max-time 5 http://127.0.0.1:8081/health
""",
            )

        if not docker:
            check_without_agent_login()
        assert gateway_digest(True) == original

        def check_starter_model():
            supervisor = (
                "pid=$(cat services/asb-local-model/supervise/pid)"
                if docker
                else "systemctl --user is-enabled --quiet asb-local-model.service\n"
                "pid=$(systemctl --user show -p MainPID --value "
                "asb-local-model.service)"
            )
            lines = shell(f"""
ss -H -ltnp 'sport = :8081'
{supervisor}
test "$(stat -c %U /proc/$pid)" = agent
runtime=.local/share/asb/openclaw/local-model/llama-b13435
test "/proc/$pid/exe" -ef "$runtime/llama-server"
echo "$pid"
curl --noproxy '*' -fsS --max-time 30 http://127.0.0.1:8081/v1/models
""").splitlines()
            listener, pid, *models = lines
            assert listener.split()[3] == "127.0.0.1:8081"
            assert f"pid={pid}," in listener
            assert [item["id"] for item in json.loads("".join(models))["data"]] == [
                "lfm1200"
            ]

            return pid

        pid = check_starter_model()
        report = json.loads(cli("machine", "status", name, "--json").stdout)
        assert report["local_model"]["installation"] == "installed"
        assert report["local_model"]["service"] == "healthy"
        assert report["local_model"]["selected"] is True
        gateway_before = shell(snapshot)
        cli("oc", "local-model", "install", target, timeout=360)
        assert check_starter_model() == pid
        assert shell(snapshot) == gateway_before

        shell(
            "sv -w 30 down /home/agent/services/asb-local-model"
            if docker
            else "systemctl --user stop asb-local-model.service"
        )
        assert not shell("ss -H -ltn 'sport = :8081'")
        failed = cli("machine", "doctor", name, expected=1, timeout=900)
        assert "PASS  OpenClaw gateway" in failed.stdout
        assert "FAIL  Local model" in failed.stdout
        assert f"local-model install {target}" in failed.stderr
        cli("oc", "local-model", "install", target, timeout=360)
        assert check_starter_model() != pid
        assert shell(snapshot) == gateway_before
        assert status()["version"] == OPENCLAW_TEST_VERSION
        recent = shell(
            "tail -n 10 services/asb-local-model/log/main/current"
            if docker
            else "journalctl --user -u asb-local-model.service -n 10 --quiet --no-pager"
        )
        logs = cli("oc", "local-model", "logs", name)
        assert recent and recent in logs.stdout
        follow_logs("local-model")
        restart()
        if not docker:
            check_without_agent_login()
        wait_healthy()
        check_starter_model()
        assert gateway_digest(True) == original
        reply = json.loads(
            shell(
                "~/.local/bin/openclaw infer model run --gateway --agent main "
                "--model asb-local/lfm1200 --prompt 'Reply with a word.' --json"
            )
        )
        assert reply["ok"] is True and reply["transport"] == "gateway"
        assert reply["provider"] == "asb-local" and reply["model"] == "lfm1200"
        assert reply["attempts"] == []
        assert any(part.get("text", "").strip() for part in reply["outputs"])

        if docker:
            # Keep only verified downloads and their original receipt to
            # exercise resuming partial setup without a second 731 MB fetch.
            shell("""
mkdir -m 700 model-staging
root=.local/share/asb/openclaw/local-model
cp "$root"/owner.json "$root"/*.gguf "$root"/*.tar.gz model-staging/
if test -f "$root/libgomp1.deb"; then cp "$root/libgomp1.deb" model-staging/; fi
""")

            def remove_starter(replacement):
                cli("oc", "local-model", "remove", target, timeout=420)
                assert not shell("""
test ! -e services/asb-local-model
test ! -e .local/share/asb/openclaw/local-model
ss -H -ltn 'sport = :8081'
""")
                assert status()["gateway"] == "healthy"
                assert gateway_digest(False, replacement) == original

            remove_starter(False)
            shell("mv model-staging .local/share/asb/openclaw/local-model")
            cli("oc", "local-model", "install", target, timeout=360)
            check_starter_model()
            shell("""
python3 - <<'SWITCH'
import json
from pathlib import Path
path = Path(".openclaw/openclaw.json")
config = json.loads(path.read_text())
config["agents"]["defaults"]["model"]["primary"] = "openai/gpt-4o"
path.write_text(json.dumps(config))
SWITCH
""")
            wait_healthy()
            check_starter_model()
            remove_starter(True)


@pytest.mark.parametrize("disposable_machine", ["docker"], indirect=True)
def test_installed_signal_link(disposable_machine, installed_asb):
    import pty
    import termios

    from pty_terminal import Terminal
    from test_signal_link import decode_qr

    name, project, cli, *_ = disposable_machine
    missing = cli("machine", "signal-link", name, expected=1)
    assert "signal-cli" in missing.stderr and not missing.stdout
    fake = (Path(__file__).parent / "fixtures/signal-cli").read_text()
    cli(
        "machine",
        "shell",
        name,
        input="set -eu\nmkdir -p .local/bin\ncat > .local/bin/signal-cli <<'EOF'\n"
        + fake
        + "EOF\nchmod 700 .local/bin/signal-cli\n",
    )
    master, child = pty.openpty()
    termios.tcsetwinsize(child, (45, 120))
    try:
        with subprocess.Popen(
            [installed_asb, "m", "signal-link", name],
            env={**os.environ, "BROWSER": "/usr/bin/false %s"},
            cwd=project,
            stdin=child,
            stdout=child,
            stderr=child,
        ) as process:
            try:
                terminal = Terminal(process, master)
                output = terminal.wait_for("Signal device linked", timeout=30)
                assert process.wait(timeout=5) == 0
            finally:
                if process.poll() is None:
                    process.kill()
    finally:
        os.close(child)
        os.close(master)
    assert (
        decode_qr(output) == "sgnl://linkdevice?uuid=simulated-bot&pub_key=mock-secret"
    )
    label = cli("machine", "shell", name, input="cat phone-device\n").stdout
    assert label.startswith(f"ASB · {name} · ") and label in output
    repeated = cli("machine", "signal-link", name)
    assert label in repeated.stdout and "sgnl://" not in repeated.stdout

    machine_id = cli("machine", "ls", "--ids").stdout.strip().split("\t")[1]
    deleted = cli("machine", "delete", machine_id, "--yes")
    assert label in deleted.stdout and "Linked devices" in deleted.stdout
    assert label in cli("machine", "signal-cleanup").stdout
