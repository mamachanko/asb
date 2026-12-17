import json
import subprocess

import pytest
from typer.testing import CliRunner

from asb.cli import app
from asb.machine import Inventory, MachineRecord


@pytest.fixture
def container(tmp_path, monkeypatch, openclaw_guest):
    def make_record(machine_id, inventory_id):
        return MachineRecord(
            id=machine_id,
            name="sandbox",
            inventory_id=inventory_id,
            context="local",
            endpoint="unix:///docker.sock",
            daemon_id="engine",
            root=tmp_path,
            provider_id="a" * 64,
            step="ready",
        )

    with Inventory(tmp_path).reserve("sandbox", make_record) as record:
        info = {
            "Id": record.provider_id,
            "State": {"Status": "running"},
            "HostConfig": {},
            "Config": {
                "Image": record.image,
                "User": "1001:1001",
                "Cmd": ["sleep", "infinity"],
                "Labels": {
                    "dev.asb.inventory": record.inventory_id,
                    "dev.asb.machine": record.id,
                },
            },
        }

    def docker(args, output=None, **kwargs):
        if args[1:3] == ["context", "inspect"]:
            out = json.dumps([{"Endpoints": {"docker": {"Host": record.endpoint}}}])
        elif args[3] == "info":
            out = record.daemon_id
        elif args[3:5] == ["container", "ls"]:
            out = record.provider_id
        elif args[3:5] == ["container", "start"]:
            assert args[5:] == [record.provider_id]
            assert info["State"]["Status"] == "exited"
            if "ExitCode" not in info["State"]:
                info["State"]["Status"] = "running"
            out = record.provider_id
        elif args[3] == "exec":
            assert info["State"]["Status"] == "running"
            if not gateway:
                assert args[5] == "agent"
                return openclaw_guest(args[-1], output)
            out = json.dumps({"passed": True, "detail": "Ready."})
            if args[-1].endswith(" preflight docker"):
                out = json.dumps(
                    {"version": gateway.get("preflight", gateway["version"])}
                )
            if args[-1].endswith(" status docker"):
                assert args[5] == "agent"
                out = json.dumps(gateway)
        else:
            assert args[3:] == ["container", "inspect", record.provider_id]
            out = json.dumps([info])
        return subprocess.CompletedProcess(args, 0, out, "")

    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr("asb.docker_guest.stream_command", docker)
    gateway = dict(installed=True, version="2026.11.12", passed=True, detail="Ready.")
    return info, gateway


def test_legacy_container_needs_runit_before_install(tmp_path, container):
    result = CliRunner().invoke(
        app, ["openclaw", "--project", str(tmp_path), "install", "sandbox"]
    )
    assert result.exit_code == 1, result.exception
    assert "runit" in result.stderr


def test_terminal_start_of_stopped_docker_machine(tmp_path, container, monkeypatch):
    from asb import machine_cli

    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    info, _ = container
    info["State"]["Status"] = "exited"
    info["Config"]["Cmd"] = ["runsvdir", "/etc/service"]
    result = CliRunner().invoke(
        app, ["openclaw", "--project", str(tmp_path), "install"], input="y\n"
    )
    assert result.exit_code == 0, result.output
    assert "Start sandbox" in result.stdout
    assert "gateway is ready" in result.stdout
    assert info["State"]["Status"] == "running"


def test_doctor_isolates_failed_gateway_from_machine_readiness(tmp_path, container):
    info, gateway = container
    info["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    gateway.update(installed=True, version="2026.11.12", passed=False, detail="Stopped")
    machine = ["machine", "--project", str(tmp_path)]
    result = CliRunner().invoke(app, [*machine, "doctor", "sandbox"])
    assert result.exit_code == 1, result.stdout
    assert "PASS  Operator shell" in result.stdout
    assert "FAIL  OpenClaw gateway · Stopped" in result.stdout
    assert f"asb openclaw --project {tmp_path} install sandbox" in result.stderr
    assert f"asb openclaw --project {tmp_path} logs sandbox" in result.stderr
    status = CliRunner().invoke(app, [*machine, "status", "sandbox", "--json"])
    report = json.loads(status.stdout)
    assert report["readiness"] == "ready"
    assert report["openclaw"]["gateway"] == "unhealthy"


def test_doctor_skips_confirmed_absence(tmp_path, container):
    info, gateway = container
    info["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    gateway.update(installed=False, version=None, passed=None, detail="Not installed")
    result = CliRunner().invoke(app, ["machine", "--project", str(tmp_path), "doctor"])
    assert result.exit_code == 0, result.stderr
    assert "SKIP  OpenClaw gateway" in result.stdout


def test_doctor_does_not_prescribe_install_for_unverified_access(tmp_path, container):
    result = CliRunner().invoke(app, ["machine", "--project", str(tmp_path), "doctor"])
    assert result.exit_code == 1
    assert "FAIL  OpenClaw gateway" in result.stdout
    assert "runit" in result.stdout
    assert "Recover OpenClaw" not in result.stderr


def test_runit_retry_after_publication_keeps_manual_native_service_safe(
    tmp_path, container
):
    info, gateway = container
    gateway.clear()  # Run guest commands instead of returning a canned gateway report.
    info["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    (tmp_path / "services").mkdir()
    unit = tmp_path / ".config/systemd/user/openclaw-gateway.service"
    unit.parent.mkdir(parents=True)
    unit.touch()

    install = ["openclaw", "--project", str(tmp_path), "install", "sandbox"]
    requested = [*install, "--version", "2026.8.2-beta.4"]
    runner = CliRunner()
    conflict = runner.invoke(app, requested)
    assert conflict.exit_code == 1 and "independent" in conflict.stderr
    assert not (tmp_path / ".openclaw").exists()
    unit.unlink()
    interrupt = tmp_path / "interrupt-runit"
    interrupt.touch()
    assert runner.invoke(app, requested).exit_code == 1
    service = tmp_path / "services/openclaw"
    original = (service / "run").stat().st_ino
    interrupt.unlink()
    (service / "supervise").mkdir()
    (service / "supervise/ok").touch()
    (tmp_path / "proc/123").mkdir(parents=True)
    (tmp_path / "starts").touch()
    retry = runner.invoke(app, install)
    assert retry.exit_code == 0, retry.output
    assert "2026.8.2-beta.4" in retry.stdout
    assert runner.invoke(app, requested).exit_code == 0
    refused = runner.invoke(app, [*install, "--version", "2026.11.12"])
    assert refused.exit_code == 1 and "2026.8.2-beta.4" in refused.stderr
    assert (service / "run").stat().st_ino == original


def test_script_reports_verified_steps_without_confirming_a_failed_gateway(
    tmp_path, container
):
    info, gateway = container
    info["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    gateway.update(passed=False, detail="Gateway rejected the connection.")
    result = CliRunner().invoke(
        app,
        [
            "openclaw",
            "--project",
            str(tmp_path),
            "install",
            "sandbox",
            "--version",
            "2026.11.12",
        ],
    )
    assert result.exit_code == 1
    assert result.stdout == ""
    assert "agent access" in result.stderr
    assert "Completed: Checking OpenClaw ownership" in result.stderr
    assert "Verifying the OpenClaw gateway" in result.stderr
    assert "Completed: Verifying the OpenClaw gateway" not in result.stderr
    assert "Gateway rejected the connection" in result.stderr
    assert "\x1b" not in result.stderr


@pytest.mark.parametrize(
    "detail",
    [
        '{"gateway":{"auth":{"token":"gateway-private"}}}',
        'apiKey="provider-private"',
        "--password account-private",
    ],
)
def test_verbose_gateway_failure_keeps_credentials_out_of_diagnostics(
    tmp_path, container, detail
):
    info, gateway = container
    info["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    gateway.update(passed=False, detail=detail)
    result = CliRunner().invoke(
        app, ["openclaw", "--project", str(tmp_path), "install", "sandbox", "--verbose"]
    )
    assert result.exit_code == 1
    assert "Verifying the OpenClaw gateway" in result.stderr
    assert "-private" not in result.output


def test_independent_gateway_check_must_confirm_the_chosen_runtime(tmp_path, container):
    info, gateway = container
    info["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    gateway.update(preflight="2026.11.12", version="2026.11.1")
    result = CliRunner().invoke(
        app,
        [
            "openclaw",
            "--project",
            str(tmp_path),
            "install",
            "sandbox",
            "--version",
            "2026.11.12",
        ],
    )
    assert result.exit_code == 1
    assert result.stdout == ""
    assert "Completed: Verifying the OpenClaw gateway" not in result.stderr
    assert "2026.11.12" in result.stderr


def test_container_exiting_on_start_never_counts_as_verified(tmp_path, container):
    info, _ = container
    info["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    info["State"].update(Status="exited", ExitCode=1)
    result = CliRunner().invoke(
        app,
        [
            "openclaw",
            "--project",
            str(tmp_path),
            "install",
            "sandbox",
            "--version",
            "2026.11.12",
            "--start",
        ],
    )
    assert result.exit_code == 1
    assert "Starting sandbox" in result.stderr
    assert "Completed: Starting sandbox" not in result.stderr
    assert "Checking OpenClaw ownership" not in result.stderr
    assert result.stdout == ""
