import errno
import fcntl
import io
import json
import os
import pty
import re
import select
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import termios
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from time import monotonic, sleep
from urllib import request

import pytest
from pty_terminal import Terminal
from typer.testing import CliRunner

from asb import machine, machine_cli
from asb.cli import app

runner = CliRunner()


@pytest.fixture
def catalog(monkeypatch, tmp_path):
    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    monkeypatch.setattr("asb.hetzner_cli.configured_agent", lambda _: None)
    monkeypatch.setenv("HCLOUD_TOKEN", "simulated-token")
    monkeypatch.delenv("HCLOUD_PROJECT", raising=False)
    (tmp_path / "tofu").touch(mode=0o700)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    monkeypatch.setenv("DOCKER_HOST", "unix:///unreachable-docker.sock")
    public_key = tmp_path / "id_ed25519.pub"
    public_key.write_text(
        "ssh-ed25519 "
        "AAAAC3NzaC1lZDI1NTE5AAAAIAABAgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4f "
        "test@example\n"
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".ssh").mkdir()
    public_key.rename(tmp_path / ".ssh" / public_key.name)
    return {
        "/pricing": {
            "pricing": {
                "currency": "USD",
                "primary_ips": [
                    {
                        "type": "ipv4",
                        "prices": [
                            {
                                "location": "fsn1",
                                "price_monthly": {"net": "0.50", "gross": "0.60"},
                            }
                        ],
                    }
                ],
            }
        },
        "/server_types?per_page=50&page=1": {
            "server_types": [
                {
                    "name": "cx23",
                    "architecture": "x86",
                    "cores": 2,
                    "memory": 4,
                    "disk": 40,
                    "locations": [{"name": "fsn1", "available": False}],
                    "prices": [
                        {"location": "fsn1", "price_monthly": {"gross": "5.20"}}
                    ],
                }
            ],
            "meta": {"pagination": {"next_page": 2}},
        },
        "/server_types?per_page=50&page=2": {
            "server_types": [
                {
                    "name": "cx33",
                    "architecture": "x86",
                    "cores": 4,
                    "memory": 8,
                    "disk": 80,
                    "locations": [{"name": "fsn1", "available": True}],
                    "prices": [
                        {"location": "fsn1", "price_monthly": {"gross": "11.20"}}
                    ],
                }
            ],
            "meta": {"pagination": {"next_page": None}},
        },
    }


def simulate_catalog(
    monkeypatch, catalog, *, change_after_review=False, token="simulated-token"
):
    paths = []

    def simulate_provider(req, *, timeout):
        path = req.full_url.removeprefix("https://api.hetzner.cloud/v1")
        assert req.get_method() == "GET"
        assert req.get_header("Authorization") == f"Bearer {token}"
        assert timeout > 0
        paths.append(path)
        if change_after_review and len(paths) == len(catalog) + 1:
            catalog["/server_types?per_page=50&page=2"]["server_types"][0]["prices"][0][
                "price_monthly"
            ]["gross"] = "12.20"
        return io.BytesIO(json.dumps(catalog[path]).encode())

    monkeypatch.setattr(request, "urlopen", simulate_provider)
    return paths


def test_hetzner_offer_is_priced_and_cancellable_without_docker(
    monkeypatch, tmp_path, catalog
):
    paths = simulate_catalog(monkeypatch, catalog)

    result = runner.invoke(
        app,
        ["machine", "--project", str(tmp_path), "create", "--name", "sandbox"],
        input="hetzner\n\n\n",
    )

    assert result.exit_code == 0, repr(result.exception)
    assert result.stderr == ""
    for expected in (
        "Hetzner bills the project that issued HCLOUD_TOKEN.",
        "sandbox",
        "Falkenstein (fsn1)",
        "cx33",
        "11.20 USD",
        "Public IPv4",
        "0.60 USD",
        "Public IPv6",
        "Estimated monthly total",
        "SSH key fingerprint",
        "Ubuntu 24.04",
        "11.80 USD",
        "Cancelled.",
    ):
        assert expected in result.stdout
    assert "cx23" not in result.stdout
    assert "simulated-token" not in result.output
    assert str(tmp_path / ".asb") in result.stdout
    assert paths == list(catalog)
    assert not (tmp_path / ".asb").exists()


def test_purchase_review_gives_billing_guidance_without_labels_or_credentials(
    monkeypatch, tmp_path, catalog
):
    prefix, secret = "p" * 32, "s" * 32
    monkeypatch.setenv("HCLOUD_TOKEN", prefix + secret)
    monkeypatch.setenv("HCLOUD_PROJECT", "misleading-billing-project")
    simulate_catalog(monkeypatch, catalog, token=prefix + secret)

    result = runner.invoke(
        app,
        ["machine", "--project", str(tmp_path), "create", "--name", "sandbox"],
        input="hetzner\n\nn\n",
    )

    assert result.exit_code == 0, repr(result.exception)
    assert (
        result.stdout.count("Hetzner bills the project that issued HCLOUD_TOKEN.") == 1
    )
    assert "misleading-billing-project" not in result.output
    assert prefix not in result.output
    assert secret not in result.output


def test_changed_price_reopens_offer_selection_and_requires_new_confirmation(
    monkeypatch, tmp_path, catalog
):
    paths = simulate_catalog(monkeypatch, catalog, change_after_review=True)

    result = runner.invoke(
        app,
        ["machine", "--project", str(tmp_path), "create", "--name", "sandbox"],
        input="hetzner\n\ny\n\nn\n",
    )

    assert result.exit_code == 0, repr(result.exception)
    assert "Offer changed" in result.stdout
    assert "11.80 USD" in result.stdout
    assert "12.80 USD" in result.stdout
    assert result.stdout.count("Create machine?") == 2
    assert "Cancelled." in result.stdout
    assert paths == list(catalog) * 2
    assert not (tmp_path / ".asb").exists()


@pytest.fixture
def subprocess_cloud(tmp_path, catalog):
    fixture_files = Path(__file__).parent / "fixtures" / "hetzner"
    ssh = shutil.which("ssh")
    assert ssh is not None
    binaries = (
        ("tofu", "tofu"),
        ("ssh", "ssh"),
        ("ssh-keyscan", "ssh"),
        ("ssh-add", "ssh"),
    )
    for binary, fixture in binaries:
        executable = tmp_path / binary
        executable.write_text(
            f"#!{sys.executable}\n" + (fixture_files / f"{fixture}.py").read_text()
        )
        executable.chmod(0o700)
    cloud_file = tmp_path / "cloud.json"
    cloud_file.write_text(
        json.dumps(
            {"servers": [], "firewalls": [], "applies": 0, "mode": "lose-response"}
        )
    )
    (tmp_path / "guest.json").write_text(
        json.dumps({"mode": "completed", "commands": []})
    )
    (tmp_path / "catalog.json").write_text(json.dumps(catalog))
    env = {
        **os.environ,
        "ASB_HETZNER_FIXTURE": str(tmp_path),
        "ASB_REAL_SSH": ssh,
        "PYTHONPATH": str(fixture_files),
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "HCLOUD_TOKEN": "fixture-token",
        "COLUMNS": "120",
        "NO_COLOR": "1",
        "TERM": "dumb",
        "SSH_AUTH_SOCK": str(tmp_path / "ambient agent.sock"),
    }

    def asb(*args, answers=None, input=None, token=None, project_label=None, path=None):
        command_env = env.copy()
        if path is not None:
            command_env["PATH"] = str(path)
        if project_label is not None:
            command_env["HCLOUD_PROJECT"] = project_label
        if token is not None:
            command_env["HCLOUD_TOKEN"] = token
        command = [sys.executable, "-m", "asb", "machine", *args]
        if answers is None:
            result = subprocess.run(
                command,
                cwd=tmp_path,
                env=command_env,
                text=True,
                input=input,
                capture_output=True,
                timeout=15,
            )
            return result.returncode, result.stdout, result.stderr

        terminal, child = pty.openpty()
        transcript = b""
        with subprocess.Popen(
            command,
            cwd=tmp_path,
            env=command_env,
            stdin=child,
            stdout=child,
            stderr=child,
        ) as process:
            os.close(child)
            try:
                os.write(terminal, answers.encode())
                while select.select([terminal], [], [], 5)[0]:
                    try:
                        chunk = os.read(terminal, 65536)
                    except OSError as error:
                        if error.errno != errno.EIO:
                            raise
                        break
                    if not chunk:
                        break
                    transcript += chunk
                if process.poll() is None:
                    process.wait(timeout=2)
                return process.returncode, transcript.decode(), ""
            finally:
                os.close(terminal)
                if process.poll() is None:
                    process.kill()

    @contextmanager
    def interactive(
        *args,
        group="machine",
        width=118,
        height=25,
        term="xterm-256color",
        capture_stdout=False,
        capture_stderr=False,
    ):
        master, child = pty.openpty()
        fcntl.ioctl(child, termios.TIOCSWINSZ, struct.pack("HHHH", height, width, 0, 0))
        with subprocess.Popen(
            [sys.executable, "-m", "asb", group, *args],
            cwd=tmp_path,
            env={**env, "TERM": term},
            stdin=child,
            stdout=subprocess.PIPE if capture_stdout else child,
            stderr=subprocess.PIPE if capture_stderr else child,
        ) as process:
            try:
                yield Terminal(process, master)
            finally:
                os.close(child)
                os.close(master)
                if process.poll() is None:
                    process.kill()

    asb.dashboard = interactive
    asb.environment = env
    return asb, cloud_file


@pytest.fixture
def status_inventory(tmp_path, subprocess_cloud):
    asb, cloud_file = subprocess_cloud
    project = tmp_path / "chosen inventory"
    docker = machine.MachineRecord(
        id="b" * 32,
        name="stopped",
        context="recorded",
        daemon_id="fixture-engine",
        endpoint="unix:///fixture.sock",
        inventory_id="c" * 32,
        root=project,
        provider_id="d" * 64,
        step="ready",
    )
    hetzner = machine.MachineRecord(
        id="a" * 32,
        name=docker.id,
        context="hetzner",
        daemon_id=None,
        endpoint=None,
        inventory_id=docker.inventory_id,
        root=project,
        backend="hetzner",
        image=machine.HETZNER_IMAGE,
        hetzner=machine.HetznerAllocation(
            location="fsn1",
            server_type="cx33",
            architecture="x86",
            currency="USD",
            server_monthly="11.20",
            ipv4_monthly="0.60",
            ipv6_monthly="0",
            ipv4_enabled=True,
            ipv6_enabled=True,
            ssh_public_key_path="/fixture/id_ed25519.pub",
            ssh_key_fingerprint="fixture",
        ),
    )
    docker.path.parent.mkdir(parents=True)
    for record in (docker, hetzner):
        persisted = asdict(record)
        del persisted["root"]
        record.path.write_text(json.dumps(persisted))
    docker_bin = tmp_path / "docker"
    fixture = Path(__file__).parent / "fixtures" / "docker_status.py"
    docker_bin.write_text(f"#!{sys.executable}\n" + fixture.read_text())
    docker_bin.chmod(0o700)
    docker_state = {
        "Id": docker.provider_id,
        "Config": {
            "Labels": {
                "dev.asb.inventory": docker.inventory_id,
                "dev.asb.machine": docker.id,
            }
        },
        "State": {"Status": "exited"},
    }
    (tmp_path / "docker-status.json").write_text(json.dumps(docker_state))
    (tmp_path / "provider-requests").touch()
    return asb, cloud_file, docker, hetzner


@pytest.mark.parametrize("json_output", [False, True])
def test_terminal_status_picks_exact_record_in_explicit_project(
    tmp_path, status_inventory, json_output
):
    asb, cloud_file, docker, hetzner = status_inventory
    before = [path.read_bytes() for path in (cloud_file, docker.path, hetzner.path)]
    args = ("--project", str(docker.root), "status")
    if json_output:
        args += ("--json",)
    else:
        args += ("--details",)
    provider_requests = tmp_path / "provider-requests"
    with asb.dashboard(*args, capture_stdout=json_output) as terminal:
        terminal.wait_for(
            "Inspect a machine",
            "stopped · Docker",
            f"{hetzner.name} · Hetzner",
            frame=True,
        )
        assert provider_requests.read_text() == ""
        if json_output:
            terminal.click(f"{hetzner.name} · Hetzner")
            stdout, _ = terminal.process.communicate(timeout=5)
            assert json.loads(stdout) == {
                "name": hetzner.name,
                "id": hetzner.id,
                "backend": "hetzner",
                "context": "hetzner",
                "provider_id": None,
                "state": "pending",
                "openclaw": {
                    "installed": None,
                    "version": None,
                    "gateway": "unknown",
                    "detail": "Machine is not running (pending).",
                },
                "setup_step": "intent",
                "setup_detail": "Allocation has not completed.",
                "readiness": "unknown",
                "checked_at": None,
            }
            assert "/servers?" in provider_requests.read_text()
            assert "docker " not in provider_requests.read_text()
        else:
            terminal.send(b"\x1b[B\r")
            terminal.wait_for("Stopped", docker.id, docker.provider_id, docker.endpoint)
            assert (
                f"docker --context recorded container inspect {docker.provider_id}"
                in (provider_requests.read_text())
            )
            assert "/servers?" not in provider_requests.read_text()
        assert terminal.process.wait(timeout=5) == 0
    assert [
        path.read_bytes() for path in (cloud_file, docker.path, hetzner.path)
    ] == before


def test_status_refreshes_the_selected_id_after_waiting_at_the_picker(status_inventory):
    asb, _, docker, hetzner = status_inventory
    with asb.dashboard(
        "--project", str(docker.root), "status", "--json", capture_stdout=True
    ) as terminal:
        label = f"{hetzner.name} · Hetzner"
        terminal.wait_for("Inspect a machine", label, frame=True)
        for record, new_name in ((hetzner, "renamed"), (docker, hetzner.id)):
            saved = json.loads(record.path.read_text())
            record.path.write_text(json.dumps({**saved, "name": new_name}))
        terminal.click(label)
        stdout, _ = terminal.process.communicate(timeout=5)
        assert terminal.process.returncode == 0
    status = json.loads(stdout)
    assert (status["id"], status["name"]) == (hetzner.id, "renamed")


@pytest.mark.parametrize("backend", ["docker", "hetzner"])
def test_terminal_status_inspects_sole_stopped_or_incomplete_record(
    status_inventory, backend
):
    asb, _, docker, hetzner = status_inventory
    if backend == "docker":
        hetzner.path.unlink()
        expected = ("Stopped", "Docker", "recorded")
    else:
        docker.path.unlink()
        expected = ("Incomplete (intent)", "Review and confirm a current offer")
    with asb.dashboard("--project", str(docker.root), "status") as terminal:
        transcript = terminal.wait_for(*expected)
        assert terminal.process.wait(timeout=5) == 0
    assert "Inspect a machine" not in transcript
    assert "Machine:" not in transcript


def test_status_erases_saved_facts_on_fatal_provider_error(status_inventory):
    asb, cloud, docker, _ = status_inventory
    asb.environment.pop("CI", None)
    state = cloud.parent / "docker-status.json"
    container = json.loads(state.read_text())
    container["Config"]["Labels"] = {}
    state.write_text(json.dumps({**container, "delay": 0.5}))
    args = ("--project", str(docker.root), "status", docker.name)
    with asb.dashboard(*args, width=80, height=18) as terminal:
        terminal.wait_for("Docker", "recorded", "Saved setup", "Checking machine power")
        terminal.wait_for("Error: Container ownership")
        assert terminal.process.wait(timeout=5) == 1
        before, error = terminal.output.split(b"Error:", 1)
        cleanup = before.rsplit(b"Checking machine power", 1)[-1]
        assert b"\x1b[?25h" in cleanup
        assert b"\x1b[1A" in cleanup and b"\x1b[2K" in cleanup
        assert b"Machine status" not in error
    code, stdout, stderr = asb(*args)
    assert code == 1 and not stdout
    assert "Error: Container ownership" in stderr
    assert "Saved setup" not in stderr and "\x1b" not in stderr


def test_interrupted_status_removes_the_pending_report(status_inventory):
    asb, cloud, _, hetzner = status_inventory
    asb.environment.pop("CI", None)
    cloud.write_text(json.dumps({"delay": 10}))
    args = ("--project", str(hetzner.root), "status", hetzner.id)
    with asb.dashboard(*args) as terminal:
        mode = termios.tcgetattr(terminal.master)
        terminal.wait_for("Incomplete", "Checking machine power", timeout=3)
        terminal.process.send_signal(signal.SIGINT)
        assert terminal.process.wait(timeout=3) == 130
        while select.select([terminal.master], [], [], 0)[0]:
            terminal.output.extend(os.read(terminal.master, 65536))
        tail = terminal.output.rsplit(b"Checking machine power", 1)[-1]
        assert b"\x1b[?25h" in tail and b"\x1b[1A" in tail and b"\x1b[2K" in tail
        assert termios.tcgetattr(terminal.master) == mode


@pytest.mark.parametrize("mode", ["ci", "json", "redirected"])
def test_slow_status_without_animation(status_inventory, mode):
    asb, cloud, docker, _ = status_inventory
    asb.environment.pop("CI", None)
    if mode == "ci":
        asb.environment["CI"] = "true"
    state = cloud.parent / "docker-status.json"
    state.write_text(json.dumps({**json.loads(state.read_text()), "delay": 0.4}))
    args = ("--project", str(docker.root), "status", docker.name)
    if mode == "json":
        args += ("--json",)
    with asb.dashboard(*args, capture_stdout=mode == "redirected") as terminal:
        stdout, _ = terminal.process.communicate(timeout=5)
        assert terminal.process.returncode == 0
        while select.select([terminal.master], [], [], 0)[0]:
            terminal.output.extend(os.read(terminal.master, 65536))
        assert b"\x1b" not in re.sub(rb"\x1b\[[0-9;]*m", b"", terminal.output)
        if mode == "json":
            assert json.loads(terminal.output)["state"] == "exited"
        elif mode == "redirected":
            assert docker.id.encode() in stdout and not terminal.output
        else:
            assert terminal.output.count(b"Machine status") == 1
            assert b"Stopped" in terminal.output and b"Checking" not in terminal.output


def test_status_shows_saved_then_live_facts_through_an_ssh_timeout(ready_hetzner):
    asb, cloud, guest, _ = ready_hetzner
    asb.environment.pop("CI", None)
    cloud.write_text(json.dumps({**json.loads(cloud.read_text()), "delay": 0.6}))
    guest.write_text(json.dumps({**json.loads(guest.read_text()), "mode": "timeout"}))
    with asb.dashboard("status", "sandbox", width=152, height=44) as terminal:
        pending = terminal.wait_for(
            "sandbox",
            "Hetzner",
            "Falkenstein",
            "cx33",
            "Saved setup",
            "Passed",
            "Checking machine power",
            timeout=3,
        )
        assert "Running" not in pending
        termios.tcsetwinsize(terminal.master, (18, 80))
        start = len(terminal.output)
        checking = terminal.wait_for(
            "Running", "Checking gateway health", from_byte=start
        )
        assert "SSH unreachable" not in checking
        assert terminal.process.poll() is None
        report = terminal.wait_for("SSH unreachable", "doctor sandbox", from_byte=start)
        assert terminal.process.wait(timeout=5) == 0
        assert report.count("Running") == 1
        power, gateway = terminal.output[start:].split(b"Running", 1)
        assert b"\x1b[2K" in power
        assert b"\x1b[2K" in gateway.rsplit(b"Checking gateway health", 1)[-1]
        assert b"\x1b[?25h" in gateway


@pytest.mark.parametrize(("width", "height"), [(80, 18), (152, 44)])
def test_terminal_status_shows_verified_gateway_once(ready_hetzner, width, height):
    asb, _, _, machine_id = ready_hetzner
    asb.environment["COLUMNS"] = str(width)
    if width > 80:
        asb.environment.pop("NO_COLOR")
    with asb.dashboard("status", "sandbox", width=width, height=height) as terminal:
        assert terminal.process.wait(timeout=5) == 0
        report = terminal.wait_for(
            "Running", "Gateway healthy", "enabled at boot", timeout=1
        )
    assert "agent" in report and "loopback" in report and "18789" in report
    assert report.count("2026.11.12") == 1
    assert "Last successful check" not in report
    assert machine_id not in report
    assert "Next" not in report


@pytest.mark.parametrize(
    ("gateway", "message", "action"),
    [
        ("absent", "Not installed", "install"),
        ("failed", "Gateway unhealthy", "logs"),
        ("inaccessible", "Gateway unknown", None),
    ],
)
def test_terminal_status_guides_gateway_work(ready_hetzner, gateway, message, action):
    asb, cloud, guest, machine_id = ready_hetzner
    state = json.loads(guest.read_text())
    guest.write_text(json.dumps({**state, "gateway": gateway}))
    code, report, _ = asb(
        "--project", str(cloud.parent), "status", machine_id, answers=""
    )
    assert code == 0, report
    assert message in report
    if action:
        line = next(line for line in report.splitlines() if " -m asb " in line)
        assert shlex.split(line)[-7:] == [
            "-m",
            "asb",
            "openclaw",
            "--project",
            str(cloud.parent),
            action,
            "sandbox",
        ]
    else:
        assert "Could not run the gateway check" in report
        assert "openclaw install" not in report and "openclaw logs" not in report
    if gateway == "absent":
        assert "!" not in report and "unhealthy" not in report
    if gateway == "failed":
        assert "Gateway failed" in report


@pytest.mark.parametrize(
    ("guest_state", "message", "action"),
    [
        ({}, "Gateway healthy", "create --resume sandbox"),
        ({"gateway": "failed"}, "Gateway unhealthy", "create --resume sandbox"),
        ({"mode": "timeout"}, "SSH unreachable", "doctor sandbox"),
        ({"host_key": "changed"}, "SSH identity", "Check the selected SSH login key"),
    ],
)
def test_terminal_status_prioritizes_machine_recovery(
    ready_hetzner, guest_state, message, action
):
    asb, cloud, guest, machine_id = ready_hetzner
    path, _ = _deletion_paths(cloud, machine_id)
    saved = json.loads(path.read_text())
    saved.update(step="baseline", readiness="unknown", checked_at=None)
    path.write_text(json.dumps(saved))
    guest.write_text(json.dumps({**json.loads(guest.read_text()), **guest_state}))
    code, report, _ = asb("status", "sandbox", answers="")
    assert code == 0, report
    assert "Running" in report and "Incomplete" in report
    assert message in report and action in report
    assert report.count(" -m asb ") <= 1
    assert "openclaw logs" not in report and "openclaw install" not in report
    assert json.loads(path.read_text()) == saved


def test_terminal_status_rechecks_pending_reboot_by_safe_id(
    ready_hetzner, status_inventory
):
    asb, cloud, _, machine_id = ready_hetzner
    _, _, docker, _ = status_inventory
    path, _ = _deletion_paths(cloud, machine_id)
    record = json.loads(path.read_text())
    record["hetzner"]["reboot_pending"] = True
    provider = json.loads(cloud.read_text())
    provider["servers"][0]["name"] = record["name"] = docker.id
    cloud.write_text(json.dumps(provider))
    path.write_text(json.dumps(record))
    shutil.copy(docker.path, path.parent)
    code, report, _ = asb(
        "--project", str(cloud.parent), "status", machine_id, answers=""
    )
    assert code == 0, report
    assert "Awaiting reboot verification" in report and "Skipped" in report
    assert "Machine ID" in report and machine_id in report
    assert f"doctor {machine_id}" in report
    assert "openclaw" not in report.lower().split("skipped")[-1]


def test_terminal_status_off_hetzner_has_no_docker_start_hint(ready_hetzner):
    asb, cloud, guest, _ = ready_hetzner
    provider = json.loads(cloud.read_text())
    provider["servers"][0]["status"] = "off"
    cloud.write_text(json.dumps(provider))
    before = guest.read_bytes()
    code, report, _ = asb("status", "sandbox", answers="")
    assert code == 0, report
    assert "Off" in report and "Skipped" in report and "Passed" in report
    assert "Hetzner Console" in report and "--start" not in report
    assert guest.read_bytes() == before


def test_terminal_status_details_show_local_check_and_recorded_infrastructure(
    ready_hetzner,
):
    asb, cloud, _, machine_id = ready_hetzner
    path, _ = _deletion_paths(cloud, machine_id)
    record = json.loads(path.read_text())
    record["checked_at"] = "2025-01-02T03:04:05+00:00"
    for field in ("host_verified_at", "agent_verified_at", "last_visit_success_at"):
        record["hetzner"][field] = record["checked_at"]
    path.write_text(json.dumps(record))
    code, report, _ = asb("status", "sandbox", "--details", answers="")
    assert code == 0, report
    assert "Falkenstein" in report and "cx33" in report
    assert machine_id in report and record["provider_id"] in report
    assert record["hetzner"]["address"] in report
    local = datetime.fromisoformat(record["checked_at"]).astimezone()
    assert local.strftime("%Y-%m-%d %H:%M:%S %Z") in report
    assert "Last successful check" not in report
    record.update(readiness="failed", checked_at="2025-02-02T00:00:00+00:00")
    path.write_text(json.dumps(record))
    code, report, _ = asb("status", "sandbox", answers="")
    assert code == 0, report
    assert "Failed" in report and "Last successful check" in report
    assert report.count("ago") == 2
    assert "doctor sandbox" in report
    assert machine_id not in report


def test_terminal_status_separates_stopped_power_from_saved_success(status_inventory):
    asb, cloud, docker, hetzner = status_inventory
    hetzner.path.unlink()
    record = json.loads(docker.path.read_text())
    record.update(readiness="ready", checked_at="2025-01-02T03:04:05+00:00")
    docker.path.write_text(json.dumps(record))
    args = ("--project", str(docker.root), "status", docker.name)
    code, report, _ = asb(*args, answers="")
    assert code == 0, report
    assert "Machine status" in report
    assert "stopped" in report and "Stopped" in report
    assert "Docker" in report and "recorded" in report
    assert "Last readiness" in report and "Passed" in report and "ago" in report
    assert "Skipped" in report and "not running" in report
    assert docker.id not in report and docker.provider_id not in report
    assert "shell stopped --start" in report
    assert "2025-01-02" not in report
    trace = (cloud.parent / "provider-requests").read_text()
    assert trace.count("container inspect") == 1
    assert " exec " not in trace and " start " not in trace
    code, plain, stderr = asb(*args)
    assert code == 0 and not stderr
    assert docker.id in plain and docker.provider_id in plain
    assert record["checked_at"] in plain


@pytest.mark.parametrize("empty", [False, True])
def test_terminal_status_without_selection_leaves_json_stdout_empty(
    tmp_path, status_inventory, empty
):
    asb, _, docker, _ = status_inventory
    project = docker.root
    if empty:
        project = tmp_path / "empty project"
        project.mkdir()
    with asb.dashboard(
        "--project", str(project), "status", "--json", capture_stdout=True
    ) as terminal:
        if empty:
            terminal.wait_for("No machines in this project.", "Create one with")
        else:
            terminal.wait_for("[Esc] Cancel", frame=True)
            terminal.send(b"\x1b")
            terminal.wait_for("Cancelled.")
        stdout, _ = terminal.process.communicate(timeout=5)
        assert terminal.process.returncode == 0
    assert stdout == b""
    assert (tmp_path / "provider-requests").read_text() == ""


@pytest.mark.parametrize("sole_record", [False, True])
def test_terminal_status_json_with_redirected_stderr(status_inventory, sole_record):
    asb, cloud_file, docker, hetzner = status_inventory
    if sole_record:
        hetzner.path.unlink()
    with asb.dashboard(
        "--project", str(docker.root), "status", "--json", capture_stderr=True
    ) as terminal:
        _, stderr = terminal.process.communicate(timeout=5)
        stdout = bytearray()
        while select.select([terminal.master], [], [], 0)[0]:
            stdout.extend(os.read(terminal.master, 65536))
    if sole_record:
        assert terminal.process.returncode == 0, stderr
        assert json.loads(stdout)["id"] == docker.id
        assert stderr == b""
    else:
        assert terminal.process.returncode == 2, stderr
        assert stdout == b""
        assert b"Provide a machine name or ID when stderr is redirected." in stderr
        assert (cloud_file.parent / "provider-requests").read_bytes() == b""


def test_incomplete_docker_status_can_resume_by_exact_id_when_names_collide(
    status_inventory,
):
    asb, _, docker, hetzner = status_inventory
    assert docker.id == hetzner.name
    incomplete = json.loads(docker.path.read_text())
    docker.path.write_text(json.dumps({**incomplete, "step": "allocated"}))

    code, stdout, stderr = asb("--project", str(docker.root), "status", docker.name)
    assert code == 0, stdout + stderr
    resume = next(
        line for line in stdout.splitlines() if line.startswith("Resume with")
    )
    assert shlex.split(resume)[-5:] == [
        "--project",
        str(docker.root),
        "create",
        "--resume-id",
        docker.id,
    ]


def test_status_still_rejects_an_explicit_ambiguous_selector(
    tmp_path, status_inventory
):
    asb, _, docker, _ = status_inventory
    code, stdout, stderr = asb(
        "--project", str(docker.root), "status", docker.id, "--json"
    )
    assert code == 1
    assert stdout == ""
    assert "No unique recorded machine matches" in stderr
    assert (tmp_path / "provider-requests").read_text() == ""


@pytest.mark.parametrize("project_label", [None, "misleading-billing-project"])
def test_noninteractive_hetzner_preview_uses_token_and_local_inventory(
    tmp_path, subprocess_cloud, project_label
):
    asb, cloud_file = subprocess_cloud
    before = cloud_file.read_bytes()
    inventory = tmp_path / "chosen inventory"
    inventory.mkdir()

    code, stdout, stderr = asb(
        "--project",
        str(inventory),
        "create",
        "--backend",
        "hetzner",
        "--name",
        "sandbox",
        project_label=project_label,
    )

    assert code == 0, stdout + stderr
    assert "Preview only" in stdout
    assert str(inventory / ".asb") in stdout
    assert "HCLOUD_PROJECT" not in stdout + stderr
    assert "misleading-billing-project" not in stdout + stderr
    assert cloud_file.read_bytes() == before
    assert not list(tmp_path.rglob(".asb"))


@pytest.mark.parametrize("choose_with_mouse", [False, True])
def test_hetzner_agent_key_is_chosen_and_reused_across_processes(
    tmp_path, subprocess_cloud, choose_with_mouse
):
    asb, cloud_file = subprocess_cloud
    cloud = json.loads(cloud_file.read_text())
    cloud_file.write_text(json.dumps({**cloud, "mode": "progress"}))
    args = ("create", "--backend", "hetzner", "--name", "sandbox")
    disk_key = tmp_path / ".ssh" / "id_ed25519.pub"
    first = " ".join(disk_key.read_text().split()[:2])
    disk_key.unlink()
    chosen = (
        "ssh-ed25519 "
        "AAAAC3NzaC1lZDI1NTE5AAAAIB8eHRwbGhkYFxYVFBMSERAPDg0MCwoJCAcGBQQDAgEA"
    )
    fingerprint = subprocess.run(
        ["ssh-keygen", "-l", "-E", "sha256", "-f", "-"],
        input=f"{chosen}\n",
        text=True,
        capture_output=True,
        check=True,
    ).stdout.split()[1]
    socket = tmp_path / "configured agent.sock"
    socket.write_text(f"{first} Work key one\n{chosen} Work key two\n")
    ambient = tmp_path / "ambient agent.sock"
    ambient.write_text(f"{first} Other agent\n")
    config = tmp_path / "ssh_config"

    def configure_agent(socket):
        config.write_text(
            f'Host sandbox\n  IdentityAgent "{socket}"\nHost *\n  IdentityAgent none\n'
        )

    configure_agent(socket)
    code, stdout, stderr = asb(*args)
    assert code == 0, stdout + stderr
    assert "Preview only" in stdout
    assert not (tmp_path / "agent-queries").exists()

    with asb.dashboard(*args, width=80, height=17) as terminal:
        terminal.wait_for("Monthly incl. public IPs", "Review", frame=True)
        assert b"Machine name" not in terminal.output
        terminal.send(b"\r")
        compact = terminal.wait_for(
            "Choose an SSH key", "Work key one", "Work key two", "host key", frame=True
        )
        assert fingerprint in compact
        assert chosen not in compact and str(socket) not in compact
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    assert not (tmp_path / ".asb").exists()
    assert json.loads(cloud_file.read_text())["applies"] == 0

    guest = tmp_path / "guest.json"
    guest.write_text(
        json.dumps(
            {
                "mode": "completed",
                "commands": [],
                "identity": chosen,
                "socket": str(socket),
            }
        )
    )
    width, height = (118, 25) if choose_with_mouse else (80, 17)
    with asb.dashboard(*args, width=width, height=height) as terminal:
        terminal.wait_for("Monthly incl. public IPs", "Review", frame=True)
        terminal.send(b"\r")
        terminal.wait_for(
            "Choose an SSH key",
            "local OpenSSH agent",
            "Work key one",
            "Work key two",
            fingerprint,
            frame=True,
        )
        if choose_with_mouse:
            terminal.click("Work key two")
        else:
            terminal.send(b"\x1b[B\r\r\r")
        terminal.wait_for(
            "Review machine",
            "Local OpenSSH agent · Work key two",
            fingerprint,
            "11.80 USD/month",
            "Hetzner bills the project that issued HCLOUD_TOKEN.",
            "▸ Create machine",
            "Release Enter",
            frame=True,
        )
        if not choose_with_mouse:
            for _ in range(8):
                terminal.send(b"\r")
                sleep(0.15)
        terminal.wait_for("Review machine", "[Enter] Select", frame=True)
        assert not (tmp_path / ".asb").exists()
        assert json.loads(cloud_file.read_text())["applies"] == 0
        if choose_with_mouse:
            terminal.click("▸ Create machine")
        else:
            terminal.send(b"\r")
        terminal.wait_for(
            "Setting up Hetzner machine", "Creating Hetzner SSH firewall."
        )
        assert b"\x1b[?1049l" not in terminal.output
        (tmp_path / "allow-apply").touch()
        terminal.wait_for(
            "sandbox is ready",
            "Agent environment ready",
            "Open agent shell",
            frame=True,
        )
        terminal.send(b"\x1b")
        terminal.wait_for("Host and agent environment verified.")
        assert terminal.process.wait(timeout=5) == 0
        assert terminal.output.count(b"\x1b[?1049h") == 1
        assert terminal.output.count(b"\x1b[?1049l") == 1
        assert b"fixture-token" not in terminal.output

    [record] = (tmp_path / ".asb" / "machines").glob("*.json")
    saved = json.loads(record.read_text())
    assert saved["hetzner"]["ssh_public_key_path"] is None
    assert saved["hetzner"]["ssh_agent_public_key"] == chosen
    assert saved["hetzner"]["ssh_key_fingerprint"] == fingerprint
    assert str(socket) not in record.read_text()
    machine_id = saved["id"]
    new_socket = tmp_path / "new agent.sock"
    socket.rename(new_socket)
    configure_agent(new_socket)
    state = json.loads(guest.read_text())
    guest.write_text(json.dumps({**state, "socket": str(new_socket)}))
    code, stdout, stderr = asb("create", "--resume", machine_id)
    assert code == 0, stdout + stderr
    assert "Agent environment ready" in stdout
    code, stdout, stderr = asb("shell", "sandbox", input="exit\n")
    assert code == 0, stdout + stderr
    assert stdout == "agent /home/agent sandbox\n"
    code, stdout, stderr = asb("shell", "sandbox", "--admin", input="exit\n")
    assert code == 0, stdout + stderr
    assert stdout == "admin /home/admin sandbox\n"
    commands = json.loads(guest.read_text())["commands"]
    assert {"admin-policy", "agent-policy", "agent-shell", "admin-shell"} <= set(
        commands
    )
    queries = (tmp_path / "agent-queries").read_text().splitlines()
    assert queries == [str(socket)] * 3 + [str(new_socket)] * 3

    new_socket.write_text(f"{first} First key\n")
    code, stdout, stderr = asb("shell", "sandbox", "--admin", input="exit\n")
    assert code == 1
    assert stdout == ""
    assert fingerprint in stderr
    assert "Unlock the agent" in stderr
    assert json.loads(guest.read_text())["commands"] == commands


def test_corrected_paste_is_used_in_review_inventory_and_hetzner_hostname(
    tmp_path, subprocess_cloud
):
    asb, cloud_file = subprocess_cloud
    cloud = json.loads(cloud_file.read_text())
    cloud_file.write_text(json.dumps({**cloud, "mode": "success"}))
    (tmp_path / "guest.json").write_text(
        json.dumps({"mode": "completed", "commands": []})
    )
    name = "review-box"

    with asb.dashboard("create", "--backend", "hetzner") as terminal:
        terminal.wait_for("Machine name", "sandbox", frame=True)
        terminal.send(b"\x1b[200~review\nbox\x1b[201~")
        terminal.wait_for("Machine name", "review box", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Machine name", "Name must start", frame=True)
        terminal.send(b"\x1b[D" * 3 + b"\x7f-\r")
        terminal.wait_for("Monthly incl. public IPs", "Review", frame=True)
        terminal.click("Review")
        terminal.wait_for(
            "Review machine",
            name,
            "▸ Create machine",
            "[Enter] Select",
            frame=True,
        )
        assert json.loads(cloud_file.read_text())["applies"] == 0
        terminal.click("▸ Create machine")
        terminal.wait_for(
            "Host ready", "Agent environment ready", "[Esc] Finish", frame=True
        )
        terminal.send(b"\x1b")
        terminal.wait_for(f"{name} is ready. Host and agent environment verified.")
        assert terminal.process.wait(timeout=5) == 0

    code, stdout, stderr = asb("status", name, "--json")
    assert code == 0, stdout + stderr
    status = json.loads(stdout)
    assert status["name"] == name
    cloud = json.loads(cloud_file.read_text())
    [server] = cloud["servers"]
    assert server["name"] == name
    assert cloud["applies"] == 1
    _, tofu = _deletion_paths(cloud_file, status["id"])
    config = json.loads((tofu / "machine.tf.json").read_text())
    user_data = config["resource"]["hcloud_server"]["machine"]["user_data"]
    assert json.loads(user_data.removeprefix("#cloud-config\n"))["hostname"] == name


def test_confirmed_hetzner_creation_pins_the_host_and_logs_in_automatically(
    tmp_path, subprocess_cloud
):
    asb, cloud_file = subprocess_cloud
    cloud = json.loads(cloud_file.read_text())
    cloud_file.write_text(json.dumps({**cloud, "mode": "success"}))
    guest = tmp_path / "guest.json"
    guest.write_text(
        json.dumps({"mode": "completed", "commands": [], "unavailable_scans": 1})
    )
    known_hosts = tmp_path / ".ssh" / "known_hosts"
    known_hosts.write_text("operator known hosts\n")
    key = tmp_path / ".ssh" / "id_ed25519.pub"

    with asb.dashboard(
        "create",
        "--backend",
        "hetzner",
        "--name",
        "sandbox",
        "--ssh-key",
        str(key),
        width=80,
        height=18,
    ) as terminal:
        terminal.wait_for("Monthly incl. public IPs", "Review", frame=True)
        terminal.click("Review")
        terminal.wait_for(
            "Review machine", "▸ Create machine", "[Enter] Select", frame=True
        )
        terminal.click("▸ Create machine")
        terminal.wait_for(
            "Setting up Hetzner machine · sandbox",
            "Waiting for SSH to accept connections",
        )
        terminal.send(b"\x1b[A\r")
        frame = terminal.wait_for(
            "sandbox",
            "Host ready",
            "Agent environment ready",
            "[Enter] Open agent shell",
            "[Esc] Finish",
            frame=True,
        )
        assert frame.lower().count("finish") == 1
        assert "move" not in frame
        assert b"Server ID" not in terminal.output
        assert b"Firewall ID" not in terminal.output
        assert b"terraform.tfstate" not in terminal.output
        assert terminal.process.poll() is None
        terminal.click("Finish")
        terminal.wait_for("Host and agent environment verified.")
        assert terminal.process.wait(timeout=5) == 0
        assert terminal.output.count(b"\x1b[?1049h") == 1
        assert terminal.output.count(b"\x1b[?1049l") == 1

    cloud = json.loads(cloud_file.read_text())
    [server] = cloud["servers"]
    machine_id = server["labels"]["dev.asb.machine"]
    record = tmp_path / ".asb" / "machines" / f"{machine_id}.json"
    assert json.loads(record.read_text())["hetzner"]["host_public_key"].startswith(
        "ssh-ed25519 "
    )
    assert known_hosts.read_text() == "operator known hosts\n"
    assert cloud["applies"] == 1
    assert json.loads(guest.read_text())["commands"][:5] == [
        "keyscan",
        "keyscan",
        "observe",
        "admin-policy",
        "agent-policy",
    ]
    assert "agent-shell" not in json.loads(guest.read_text())["commands"]
    code, stdout, stderr = asb("shell", "sandbox", input="exit\n")
    assert code == 0, stdout + stderr
    assert stdout == "agent /home/agent sandbox\n"


@pytest.mark.parametrize(
    ("connection_error", "failures", "attempts", "expected_code"),
    [
        ("ssh: connect to host {address} port 22: Connection refused", 1, 2, 0),
        (
            "kex_exchange_identification: read: Connection reset by peer\n"
            "Connection reset by {address} port 22",
            1,
            2,
            0,
        ),
        ("ssh: connect to host {address} port 22: Connection refused", 2, 2, 1),
        ("admin@{address}: Permission denied (publickey).", 1, 1, 1),
    ],
    ids=["restart-refused", "restart-reset", "still-unavailable", "auth-rejected"],
)
def test_hetzner_creation_retries_transient_ssh_once_after_key_discovery(
    tmp_path, subprocess_cloud, connection_error, failures, attempts, expected_code
):
    asb, cloud_file = subprocess_cloud
    cloud = json.loads(cloud_file.read_text())
    cloud_file.write_text(json.dumps({**cloud, "mode": "success"}))
    guest = tmp_path / "guest.json"
    observe_errors = [connection_error.format(address="192.0.2.10")] * failures
    guest.write_text(
        json.dumps(
            {"mode": "completed", "commands": [], "observe_errors": observe_errors}
        )
    )

    code, transcript, stderr = asb(
        "create", "--backend", "hetzner", "--name", "sandbox", answers="\ny\n"
    )

    assert code == expected_code, transcript + stderr
    cloud = json.loads(cloud_file.read_text())
    [server] = cloud["servers"]
    assert cloud["applies"] == 1
    record, _ = _deletion_paths(cloud_file, server["labels"]["dev.asb.machine"])
    assert json.loads(record.read_text())["hetzner"]["host_public_key"]
    commands = json.loads(guest.read_text())["commands"]
    assert commands.count("keyscan") == 1
    assert commands.count("observe") == attempts
    if expected_code == 0:
        assert "Host ready" in transcript
        assert "Agent environment ready" in transcript
    else:
        assert "Last verified: SSH host key" in transcript
        if "Permission denied" in connection_error:
            assert "Check the selected SSH login key" in transcript
            assert "Resume with:" not in transcript
        else:
            assert "create --resume sandbox" in transcript
        assert commands == ["keyscan"] + ["observe"] * attempts


@pytest.fixture
def unpinned_hetzner(tmp_path, subprocess_cloud):
    asb, cloud_file = subprocess_cloud
    cloud = json.loads(cloud_file.read_text())
    cloud_file.write_text(json.dumps({**cloud, "mode": "success"}))
    guest = tmp_path / "guest.json"
    guest.write_text(json.dumps({"mode": "scan-timeout", "commands": []}))
    code, transcript, _ = asb(
        "create", "--backend", "hetzner", "--name", "sandbox", answers="\ny\n"
    )
    assert code == 1, transcript
    assert "Timed out waiting for an Ed25519 guest SSH host key" in transcript
    [record] = (tmp_path / ".asb" / "machines").glob("*.json")
    assert json.loads(record.read_text())["hetzner"]["host_public_key"] is None
    assert "create --resume sandbox" in transcript
    assert "--host-key-console" not in transcript
    commands = json.loads(guest.read_text())["commands"]
    assert len(commands) > 1 and set(commands) == {"keyscan"}
    guest.write_text(json.dumps({"mode": "completed", "commands": []}))
    return asb, cloud_file, guest, record.stem


@pytest.mark.parametrize("after_dependencies", [False, True])
def test_setup_restarts_before_agent_install_and_verifies_new_boot(
    unpinned_hetzner, after_dependencies
):
    asb, cloud, guest, machine_id = unpinned_hetzner
    state = json.loads(guest.read_text())
    state.update(
        boot_id="12345678-1234-4234-8234-123456789abc",
        reboot_pending=not after_dependencies,
        reboot_after_dependencies=after_dependencies,
        agent_ready=False,
        ssh_errors={"reboot": "Connection closed by remote host"},
    )
    guest.write_text(json.dumps(state))
    code, stdout, stderr = asb("create", "--resume", "sandbox")
    assert code == 0, stdout + stderr
    commands = json.loads(guest.read_text())["commands"]
    assert commands.count("reboot") == commands.count("keyscan") == 1
    restart = commands.index("reboot")
    assert (restart > commands.index("agent-dependencies")) is after_dependencies
    assert commands[restart + 1 : restart + 5] == [
        "boot-id",
        "observe",
        "admin-policy",
        "agent-policy",
    ]
    assert restart < commands.index("agent-install")
    assert commands[-1] == "agent-readiness"
    record, _ = _deletion_paths(cloud, machine_id)
    saved = json.loads(record.read_text())
    assert saved["readiness"] == "ready"
    assert saved["hetzner"]["reboot_boot_id"] is None
    assert saved["hetzner"]["reboot_pending"] is False


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("persistent", "still requires a reboot"),
        ("swap_key", "Host key verification failed"),
        ("stuck", "did not restart"),
    ],
)
def test_resume_waits_for_an_authenticated_new_boot_without_requesting_another(
    unpinned_hetzner, case, message
):
    asb, cloud, guest, machine_id = unpinned_hetzner
    state = json.loads(guest.read_text())
    old_id = "12345678-1234-4234-8234-123456789abc"
    state.update(boot_id=old_id, reboot_pending=True)
    state[case] = True
    guest.write_text(json.dumps(state))
    for _ in range(2):
        code, stdout, stderr = asb("create", "--resume", "sandbox")
        assert code == 1, stdout + stderr
        assert message in stderr
        record, _ = _deletion_paths(cloud, machine_id)
        saved = json.loads(record.read_text())
        assert saved["readiness"] == "unknown"
        assert saved["hetzner"]["reboot_boot_id"] == old_id
        assert saved["hetzner"]["reboot_pending"] is True
        state = json.loads(guest.read_text())
        assert "agent-readiness" not in state["commands"]
    state.update(boot_id="00000000-1111-4222-8333-444444444444", reboot_pending=False)
    state.pop("host_key", None)
    guest.write_text(json.dumps(state))
    code, stdout, stderr = asb("create", "--resume", "sandbox")
    assert code == 0, stdout + stderr
    commands = json.loads(guest.read_text())["commands"]
    assert commands.count("reboot") == commands.count("keyscan") == 1
    assert json.loads(cloud.read_text())["applies"] == 1


def test_running_unpinned_legacy_record_shows_pending_and_can_resume(unpinned_hetzner):
    asb, cloud_file, guest, machine_id = unpinned_hetzner
    record, _ = _deletion_paths(cloud_file, machine_id)
    legacy = json.loads(record.read_text())
    legacy["context"] = "old-local-project-label"
    legacy["hetzner"].pop("project_token_digest")
    legacy["hetzner"].pop("setup_issue")
    legacy["error"] = (
        "Open this server in the authenticated Hetzner Console. Save the two "
        "login banner lines beginning 'ASB machine' and 'ASB host key' in a file "
        "and pass it with --host-key-console. Wait for the banner on first boot."
    )
    record.write_text(json.dumps(legacy))
    allocated = cloud_file.read_bytes()

    code, stdout, stderr = asb("status", "sandbox")
    assert code == 0, stdout + stderr
    assert "Running" in stdout
    assert "First SSH connection pending. Guest health is unknown." in stdout
    assert "Last readiness check  Not checked" in stdout
    resume_line = next(
        line for line in stdout.splitlines() if line.startswith("Resume with: ")
    )
    command = shlex.split(resume_line.removeprefix("Resume with: "))
    assert command[-4:] == ["machine", "create", "--resume", "sandbox"]

    code, stdout, stderr = asb("status", machine_id, "--json")
    assert code == 0, stdout + stderr
    status = json.loads(stdout)
    assert status["setup_step"] == "allocated"
    assert (
        status["setup_detail"]
        == "First SSH connection pending. Guest health is unknown."
    )
    assert status["readiness"] == "unknown"
    assert status["checked_at"] is None
    assert json.loads(guest.read_text())["commands"] == []

    code, stdout, stderr = asb("ls")
    assert code == 0, stdout + stderr
    assert "Running" in stdout
    assert "First SSH connection" in stdout
    assert "Guest health is unknown." in " ".join(stdout.split())
    assert machine_id in stdout
    with asb.dashboard(width=118, height=28) as terminal:
        terminal.wait_for("First SSH connection pending.", "Resume setup", frame=True)
        terminal.click("Resume setup")
        terminal.wait_for("create --resume sandbox")
        assert terminal.process.wait(timeout=5) == 0
    assert json.loads(guest.read_text())["commands"] == []

    code, stdout, stderr = asb(*command[-3:], input="")
    assert code == 0, stdout + stderr
    assert "Host ready" in stdout
    assert "Agent environment ready" in stdout
    assert cloud_file.read_bytes() == allocated


def test_missing_ssh_keyscan_explains_how_to_continue(unpinned_hetzner):
    asb, cloud_file, guest, machine_id = unpinned_hetzner
    cloud = cloud_file.read_bytes()
    (guest.parent / "ssh-keyscan").unlink()

    code, stdout, stderr = asb("create", "--resume", "sandbox", path=guest.parent)
    assert code == 1, stdout + stderr
    action = "Install the OpenSSH client and put ssh-keyscan on PATH."
    assert action in stderr
    assert "create --resume sandbox" in stderr

    code, stdout, stderr = asb("status", machine_id, "--json", path=guest.parent)
    assert code == 0, stdout + stderr
    assert action in json.loads(stdout)["setup_detail"]
    assert json.loads(guest.read_text())["commands"] == []
    assert cloud_file.read_bytes() == cloud


def test_resume_action_uses_the_stable_id_and_explicit_inventory(unpinned_hetzner):
    asb, cloud_file, guest, machine_id = unpinned_hetzner
    record, _ = _deletion_paths(cloud_file, machine_id)
    project = guest.parent / "other inventory"
    machines = project / ".asb" / "machines"
    machines.mkdir(parents=True)
    identity = record.parent.parent / "inventory.json"
    (machines.parent / identity.name).write_bytes(identity.read_bytes())
    intent = json.loads(record.read_text())
    target = "a" * 32
    other = "b" * 32
    intent.update(id=target, name=other, step="intent", provider_id=None, error=None)
    intent["hetzner"].update(purchase_state="applying", project_token_digest=None)
    (machines / f"{target}.json").write_text(json.dumps(intent))
    (machines / f"{other}.json").write_text(
        json.dumps({**intent, "id": other, "name": "other-machine"})
    )

    code, stdout, stderr = asb("--project", str(project), "status", target)
    assert code == 0, stdout + stderr
    line = next(
        line for line in stdout.splitlines() if line.startswith("Resume with: ")
    )
    command = shlex.split(line.removeprefix("Resume with: "))
    assert command[-6:] == [
        "machine",
        "--project",
        str(project),
        "create",
        "--resume",
        target,
    ]

    cloud = cloud_file.read_bytes()
    code, stdout, stderr = asb(*command[-5:], input="")
    assert code == 1, stdout + stderr
    assert f"ASB ID {target}" in stderr
    assert "Cannot establish ownership" in stderr
    assert json.loads(guest.read_text())["commands"] == []
    assert cloud_file.read_bytes() == cloud

    (machines / f"{other}.json").write_text(
        json.dumps({**intent, "id": other, "name": target})
    )
    code, stdout, stderr = asb(
        "--project", str(project), "create", "--resume-id", target
    )
    assert code == 1, stdout + stderr
    assert f"ASB ID {target}" in stderr
    assert cloud_file.read_bytes() == cloud


def test_hetzner_resume_requires_an_existing_opentofu_binding(unpinned_hetzner):
    asb, cloud_file, guest, machine_id = unpinned_hetzner
    record, tofu = _deletion_paths(cloud_file, machine_id)
    state = tofu / "terraform.tfstate"
    state.unlink()

    code, stdout, stderr = asb("create", "--resume", "sandbox")
    assert code == 1, stdout + stderr
    assert "OpenTofu state differs from the recorded allocation" in stderr
    assert not state.exists()
    assert json.loads(guest.read_text())["commands"] == []
    assert json.loads(record.read_text())["hetzner"]["host_public_key"] is None
    assert json.loads(cloud_file.read_text())["applies"] == 1


@pytest.mark.parametrize(
    ("changed_field", "message"),
    [("labels", "ownership is ambiguous"), ("address", "SSH address differs")],
)
def test_hetzner_resume_verifies_provider_ownership_and_address_before_ssh(
    unpinned_hetzner, changed_field, message
):
    asb, cloud_file, guest, machine_id = unpinned_hetzner
    original_cloud = cloud_file.read_text()
    cloud = json.loads(original_cloud)
    [server] = cloud["servers"]
    if changed_field == "labels":
        server["labels"]["dev.asb.machine"] = "0" * 32
    else:
        server["public_net"]["ipv4"]["ip"] = "192.0.2.90"
    cloud_file.write_text(json.dumps(cloud))

    code, stdout, stderr = asb("create", "--resume", "sandbox")
    assert code == 1, stdout + stderr
    assert message in stderr
    assert "Check the original Hetzner project and OpenTofu state." in stderr
    assert "Resume with:" not in stderr
    assert json.loads(guest.read_text())["commands"] == []
    record, _ = _deletion_paths(cloud_file, machine_id)
    assert json.loads(record.read_text())["hetzner"]["host_public_key"] is None

    cloud_file.write_text(original_cloud)
    code, stdout, stderr = asb("create", "--resume", "sandbox")
    assert code == 0, stdout + stderr
    assert "Agent environment ready" in stdout
    assert cloud_file.read_text() == original_cloud


def test_hetzner_key_swap_after_discovery_rejects_the_first_login(unpinned_hetzner):
    asb, cloud_file, guest, machine_id = unpinned_hetzner
    other_key = " ".join(
        (guest.parent / ".ssh" / "id_ed25519.pub").read_text().split()[:2]
    )
    guest.write_text(
        json.dumps({"mode": "completed", "commands": [], "host_key": other_key})
    )
    record, _ = _deletion_paths(cloud_file, machine_id)

    code, stdout, stderr = asb("create", "--resume", "sandbox")
    assert code == 1, stdout + stderr
    assert "Host key verification failed" in stderr
    assert (
        "Check the selected SSH login key and the host key in Hetzner Console."
        in stderr
    )
    assert "Resume with:" not in stderr
    original_pin = json.loads(record.read_text())["hetzner"]["host_public_key"]
    assert original_pin and original_pin != other_key
    assert json.loads(guest.read_text())["commands"] == ["keyscan", "host-key-rejected"]

    code, stdout, stderr = asb("create", "--resume", "sandbox")
    assert code == 1, stdout + stderr
    assert "Host key verification failed" in stderr
    assert json.loads(guest.read_text())["commands"] == [
        "keyscan",
        "host-key-rejected",
        "host-key-rejected",
    ]
    assert json.loads(record.read_text())["hetzner"]["host_public_key"] == original_pin
    assert json.loads(cloud_file.read_text())["applies"] == 1


def test_review_single_agent_key_and_resize_do_not_authorize_creation(
    tmp_path, subprocess_cloud
):
    asb, cloud = subprocess_cloud
    disk_key = tmp_path / ".ssh" / "id_ed25519.pub"
    public = " ".join(disk_key.read_text().split()[:2])
    socket = tmp_path / "ambient agent.sock"
    socket.write_text(f"{public} Personal SSH\n")
    with asb.dashboard(
        "create", "--backend", "hetzner", "--name", "sandbox", width=80, height=17
    ) as terminal:
        terminal.wait_for("Monthly incl. public IPs", frame=True)
        terminal.send(b"\r")
        frame = terminal.wait_for(
            "Local OpenSSH agent · Personal SSH",
            "SHA256:",
            "admin and agent",
            "private key stays local",
            "host key identifies",
            "starts billing",
            "Release Enter",
            frame=True,
        )
        assert "Choose an SSH key" not in frame
        assert public not in frame and str(socket) not in frame
        terminal.click("▸ Create machine")
        fcntl.ioctl(
            terminal.master, termios.TIOCSWINSZ, struct.pack("HHHH", 9, 60, 0, 0)
        )
        terminal.wait_for("Enlarge terminal", frame=True)
        sleep(1.1)
        fcntl.ioctl(
            terminal.master, termios.TIOCSWINSZ, struct.pack("HHHH", 28, 120, 0, 0)
        )
        terminal.wait_for(
            "Estimated total",
            "11.80 USD/month",
            "starts billing",
            "Release Enter",
            frame=True,
        )
        terminal.send(b"\t")
        terminal.wait_for("▸ Change offer", frame=True)
        terminal.send(b"\t\r")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    assert json.loads(cloud.read_text())["applies"] == 0
    assert not (tmp_path / ".asb").exists()


@pytest.mark.parametrize(
    ("width", "height", "label", "filename", "visible_label", "name"),
    [
        (72, 12, "Work SSH key", None, None, "sandbox"),
        (72, 12, "Work SSH key", None, None, "a" * 44),
        (72, 13, "Work SSH key", None, None, "sandbox"),
        (78, 12, "Work SSH key", None, None, "sandbox"),
        (80, 12, "workstation-" * 4 + "desk", None, None, "sandbox"),
        (80, 12, None, "workstation-" * 4 + "team-access.pub", None, "sandbox"),
        (
            80,
            17,
            "Work SSH key " + "workstation-" * 24,
            None,
            "Work SSH key",
            "sandbox",
        ),
        (80, 18, "Work SSH key " + "界" * 220, None, "Work SSH key", "sandbox"),
    ],
)
def test_short_hetzner_review_keeps_the_create_action_available(
    tmp_path, subprocess_cloud, width, height, label, filename, visible_label, name
):
    asb, cloud_file = subprocess_cloud
    before = cloud_file.read_bytes()
    disk_key = tmp_path / ".ssh" / "id_ed25519.pub"
    args = ("create", "--backend", "hetzner", "--name", name)
    if filename is not None:
        key_file = disk_key.with_name(filename)
        key_file.write_bytes(disk_key.read_bytes())
        args += ("--ssh-key", str(key_file))
        source = f"--ssh-key · {filename}"
    else:
        public_key = " ".join(disk_key.read_text().split()[:2])
        (tmp_path / "ambient agent.sock").write_text(f"{public_key} {label}\n")
        source = f"Local OpenSSH agent · {visible_label or label}"

    with asb.dashboard(*args, width=width, height=height) as terminal:
        terminal.wait_for("Monthly incl. public IPs", "Review", frame=True)
        terminal.click("Review")
        terminal.wait_for(
            "Review machine",
            name,
            source,
            "SHA256:ZkAslGjFiUHdGf/WUL8rQvkib4PTvQatUV0OUQSncCA",
            "11.80 USD/month",
            "Adds admin/agent public key.",
            "Keep private key.",
            "Host key identifies VPS.",
            "SSH TCP 22 IPv4+IPv6",
            "starts billing",
            "HCLOUD_TOKEN",
            "[Enter] Select",
            frame=True,
        )
        terminal.click("Cancel")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0

    assert cloud_file.read_bytes() == before
    assert not (tmp_path / ".asb").exists()


def test_plain_similar_key_labels_are_distinguished_by_fingerprint(
    tmp_path, subprocess_cloud
):
    asb, _ = subprocess_cloud
    disk_key = tmp_path / ".ssh" / "id_ed25519.pub"
    public = " ".join(disk_key.read_text().split()[:2])
    second = (
        "ssh-ed25519 "
        "AAAAC3NzaC1lZDI1NTE5AAAAIB8eHRwbGhkYFxYVFBMSERAPDg0MCwoJCAcGBQQDAgEA"
    )
    socket = tmp_path / "ambient agent.sock"
    socket.write_text(f"{public} Personal SSH\n{second} Personal SSH\n")
    code, transcript, _ = asb(
        "create", "--backend", "hetzner", "--name", "sandbox", answers="\n2\nn\n"
    )
    assert code == 0, transcript
    assert "local OpenSSH agent" in transcript
    assert "Local OpenSSH agent · Personal SSH" in transcript
    assert public not in transcript and second not in transcript
    assert str(socket) not in transcript
    first, other, reviewed = re.findall(r"SHA256:\S+", transcript)
    assert first != other == reviewed
    assert not (tmp_path / ".asb").exists()


def test_missing_login_key_explains_local_sources(tmp_path, subprocess_cloud):
    asb, _ = subprocess_cloud
    (tmp_path / ".ssh" / "id_ed25519.pub").unlink()
    code, transcript, _ = asb(
        "create", "--backend", "hetzner", "--name", "sandbox", answers="\n"
    )
    assert code == 1, transcript
    assert "local OpenSSH agent" in transcript
    assert "id_ed25519.pub" in transcript
    assert "--ssh-key" in transcript
    assert "Create machine?" not in transcript
    assert not (tmp_path / ".asb").exists()


def test_review_changes_offer_and_cancels_with_one_compact_screen(
    tmp_path, subprocess_cloud
):
    asb, cloud_file = subprocess_cloud
    with asb.dashboard(
        "create",
        "--backend",
        "hetzner",
        "--name",
        "sandbox",
        "--no-public-ipv4",
        width=80,
        height=17,
    ) as terminal:
        for action in ("Change offer", "Cancel"):
            terminal.wait_for("Monthly incl. public IPs", "Review", frame=True)
            terminal.click("Review")
            terminal.wait_for(
                "Review machine",
                "11.20 USD/month",
                "IPv4 off",
                "Local file · id_ed25519.pub  (fallback)",
                "Creating this machine starts billing.",
                "Ingress · SSH (TCP 22) over IPv6",
                "Hetzner bills the project that issued HCLOUD_TOKEN.",
                "▸ Create machine",
                "Change offer",
                "Cancel",
                frame=True,
            )
            terminal.click(action)
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
        assert terminal.output.count(b"\x1b[?1049h") == 1
        assert terminal.output.count(b"\x1b[?1049l") == 1
    assert not (tmp_path / ".asb").exists()
    assert json.loads(cloud_file.read_text())["applies"] == 0


@pytest.mark.parametrize(
    ("agent_option", "explicit_key", "query_count", "expected_source"),
    [
        ("none", False, 0, "disk"),
        ("SSH_AUTH_SOCK", False, 1, "agent"),
        (None, False, 1, "agent"),
        ("SSH_AUTH_SOCK", True, 0, "disk"),
    ],
)
def test_hetzner_agent_defaults_and_explicit_key_precedence(
    tmp_path, subprocess_cloud, agent_option, explicit_key, query_count, expected_source
):
    asb, _ = subprocess_cloud
    disk_key = tmp_path / ".ssh" / "id_ed25519.pub"
    ambient = tmp_path / "ambient agent.sock"
    ambient.write_text(
        f"{' '.join(disk_key.read_text().split()[:2])} Default agent key\n"
    )
    if agent_option is not None:
        (tmp_path / "ssh_config").write_text(
            f"Host sandbox\n  IdentityAgent {agent_option}\n"
        )
    options = ["--ssh-key", str(disk_key)] if explicit_key else []
    code, stdout, stderr = asb(
        "create", "--backend", "hetzner", "--name", "sandbox", *options, answers="\nn\n"
    )
    assert code == 0, stdout + stderr
    assert "SSH key fingerprint" in stdout
    if expected_source == "agent":
        assert "Local OpenSSH agent · Default agent key" in stdout
    else:
        source = "--ssh-key" if explicit_key else "fallback"
        assert f"Local file · id_ed25519.pub  ({source})" in stdout
        assert "Default agent key" not in stdout
    assert "private key stays local" in stdout
    assert "Cancelled." in stdout
    assert not (tmp_path / ".asb").exists()
    queries = tmp_path / "agent-queries"
    assert queries.exists() == (query_count > 0)
    if query_count:
        assert queries.read_text().splitlines() == [str(ambient)]


@pytest.fixture
def ready_hetzner(tmp_path, subprocess_cloud):
    asb, cloud_file = subprocess_cloud
    cloud = json.loads(cloud_file.read_text())
    cloud_file.write_text(json.dumps({**cloud, "mode": "success"}))
    code, transcript, _ = asb(
        "create", "--backend", "hetzner", "--name", "sandbox", answers="\ny\n"
    )
    assert code == 0, transcript
    cloud = json.loads(cloud_file.read_text())
    machine_id = cloud["servers"][0]["labels"]["dev.asb.machine"]
    assert "Agent environment ready" in transcript
    return asb, cloud_file, tmp_path / "guest.json", machine_id


@pytest.mark.parametrize("requires_signal_cli", [True, False])
def test_hetzner_signal_cli_follows_the_recorded_baseline(
    ready_hetzner, requires_signal_cli
):
    asb, cloud_file, guest, machine_id = ready_hetzner
    path, _ = _deletion_paths(cloud_file, machine_id)
    record = json.loads(path.read_text())
    assert record["baseline"] == machine.HETZNER_BASELINE
    if not requires_signal_cli:
        record["baseline"] = machine.BASELINE
        path.write_text(json.dumps(record))

    state = json.loads(guest.read_text())
    guest.write_text(json.dumps({**state, "commands": [], "signal_cli_ready": False}))
    code, stdout, stderr = asb("doctor", "sandbox")
    assert code == int(requires_signal_cli), stdout + stderr
    assert ("signal-cli pin differs." in stdout) is requires_signal_cli
    assert asb("shell", "sandbox", input="exit\n")[0] == 0

    state = json.loads(guest.read_text())
    guest.write_text(json.dumps({**state, "agent_ready": False}))
    code, stdout, stderr = asb("create", "--resume", machine_id)
    assert code == 0, stdout + stderr
    state = json.loads(guest.read_text())
    assert "agent-install" in state["commands"]
    assert state["signal_cli_ready"] is requires_signal_cli
    assert json.loads(path.read_text())["baseline"] == record["baseline"]


def test_reused_hetzner_name_and_address_get_a_new_pin(ready_hetzner):
    asb, cloud_file, guest, old_id = ready_hetzner
    old_record, _ = _deletion_paths(cloud_file, old_id)
    old = json.loads(old_record.read_text())["hetzner"]
    code, stdout, stderr = asb("delete", old_id, "--yes")
    assert code == 0, stdout + stderr
    other_key = " ".join(
        (guest.parent / ".ssh" / "id_ed25519.pub").read_text().split()[:2]
    )
    guest.write_text(
        json.dumps(
            {
                "mode": "completed",
                "commands": [],
                "scan_key": other_key,
                "host_key": other_key,
            }
        )
    )
    code, transcript, _ = asb(
        "create", "--backend", "hetzner", "--name", "sandbox", answers="\ny\n"
    )
    assert code == 0, transcript
    assert "Agent environment ready" in transcript
    cloud = json.loads(cloud_file.read_text())
    assert cloud["applies"] == 2
    [server] = cloud["servers"]
    new_id = server["labels"]["dev.asb.machine"]
    assert new_id != old_id
    new_record, _ = _deletion_paths(cloud_file, new_id)
    new = json.loads(new_record.read_text())["hetzner"]
    assert new["address"] == old["address"]
    assert new["host_public_key"] == other_key != old["host_public_key"]


def test_codex_device_login_streams_guest_output_and_exit_status(ready_hetzner):
    asb, _, guest, machine_id = ready_hetzner
    state = json.loads(guest.read_text())
    guest.write_text(json.dumps({**state, "login_exit": 7}))
    code, stdout, stderr = asb("codex-login", machine_id)
    assert code == 7, stderr
    assert "Follow the device sign-in instructions" in stdout


def test_ready_screen_click_opens_shell_on_narrow_terminal(ready_hetzner):
    asb, _, guest, _ = ready_hetzner
    with asb.dashboard(
        "create", "--resume", "sandbox", width=32, height=12
    ) as terminal:
        frame = terminal.wait_for(
            "[Enter] Open agent shell", "[Esc] Finish", frame=True
        )
        assert frame.lower().count("finish") == 1
        terminal.click("Open agent shell")
        terminal.wait_for("agent /home/agent sandbox")
        terminal.send(b"exit\n")
        assert terminal.process.wait(timeout=5) == 0
    assert json.loads(guest.read_text())["commands"].count("agent-shell") == 1


def test_text_setup_points_to_the_agent_shell_without_prompting(ready_hetzner):
    asb, _, guest, _ = ready_hetzner
    with asb.dashboard("create", "--resume", "sandbox", term="dumb") as terminal:
        transcript = terminal.wait_for(
            "Agent environment ready", "asb machine shell sandbox"
        )
        assert "Server ID" not in transcript
        assert "OpenTofu" not in transcript
        assert "Finish" not in transcript
        assert terminal.process.wait(timeout=5) == 0
        assert b"\x1b[?1049h" not in terminal.output
    before = json.loads(guest.read_text())["commands"]
    assert "agent-shell" not in before
    code, stdout, stderr = asb("shell", "sandbox", input="exit\n")
    assert code == 0, stdout + stderr
    assert stdout == "agent /home/agent sandbox\n"


def test_text_setup_shell_hint_uses_id_when_name_collides(subprocess_cloud):
    asb, cloud_file = subprocess_cloud
    cloud = json.loads(cloud_file.read_text())
    cloud_file.write_text(json.dumps({**cloud, "mode": "success"}))
    name = "a" * 32
    code, transcript, _ = asb(
        "create", "--backend", "hetzner", "--name", name, answers="\ny\n"
    )
    assert code == 0, transcript
    [server] = json.loads(cloud_file.read_text())["servers"]
    machine_id = server["labels"]["dev.asb.machine"]
    record, _ = _deletion_paths(cloud_file, machine_id)
    other = machine.MachineRecord(
        id=name,
        name="another",
        context="fixture",
        daemon_id="fixture-engine",
        endpoint="unix:///fixture.sock",
        inventory_id=json.loads(record.read_text())["inventory_id"],
        root=cloud_file.parent,
    )
    saved = asdict(other)
    del saved["root"]
    other.path.write_text(json.dumps(saved))

    with asb.dashboard("create", "--resume-id", machine_id, term="dumb") as terminal:
        transcript = terminal.wait_for("Enter it with: ")
        assert terminal.process.wait(timeout=5) == 0
    command = next(
        line for line in transcript.splitlines() if "Enter it with: " in line
    )
    args = shlex.split(command.split("Enter it with: ", 1)[1])
    assert args[-3:] == ["machine", "shell", machine_id]
    code, stdout, stderr = asb(*args[-2:], input="exit\n")
    assert code == 0, stdout + stderr
    assert stdout == "agent /home/agent sandbox\n"


def test_hetzner_selector_opens_the_saved_agent_login_in_a_fresh_process(ready_hetzner):
    asb, _, _, machine_id = ready_hetzner
    for selector in ("sandbox", machine_id):
        code, stdout, stderr = asb(
            "shell",
            selector,
            input='printf "%s %s %s\\n" "$(id -un)" "$HOME" "$(hostname)"\nexit 7\n',
        )
        assert code == 7, stdout + stderr
        assert stdout == "agent /home/agent sandbox\n"
        assert stderr == ""


@pytest.mark.parametrize("recorded_pending", [False, True])
def test_resume_never_restarts_a_previously_completed_machine(
    ready_hetzner, recorded_pending
):
    asb, cloud, guest, machine_id = ready_hetzner
    path, _ = _deletion_paths(cloud, machine_id)
    legacy = json.loads(path.read_text())
    legacy["hetzner"]["reboot_pending"] = recorded_pending
    legacy["hetzner"].pop("agent_verified_at")
    path.write_text(json.dumps(legacy))
    guest.write_text(
        json.dumps({"mode": "completed", "commands": [], "reboot_pending": True})
    )
    code, stdout, stderr = asb("create", "--resume", "sandbox")
    assert code == 1, stdout + stderr
    assert "machine doctor sandbox" in stderr
    assert "Restarting the machine" not in stderr
    assert json.loads(guest.read_text())["commands"] == ["observe"]
    saved = json.loads(path.read_text())
    assert saved["step"] == "ready"
    assert saved["hetzner"]["reboot_pending"] is True
    assert saved["error"] is None


def test_legacy_reboot_pending_blocks_shell_until_verified(ready_hetzner):
    asb, cloud, guest, machine_id = ready_hetzner
    path = cloud.parent / ".asb" / "machines" / f"{machine_id}.json"
    legacy = json.loads(path.read_text())
    legacy["hetzner"]["reboot_pending"] = True
    legacy["hetzner"].pop("reboot_boot_id", None)
    path.write_text(json.dumps(legacy))
    guest.write_text(
        json.dumps({"mode": "completed", "commands": [], "reboot_pending": True})
    )

    for args in (("ls",), ("status", "sandbox")):
        code, stdout, stderr = asb(*args)
        assert code == 0, stderr
        assert "Running" in stdout
        assert "Reboot pending" in stdout
        assert "Passed" not in stdout and "Completed" not in stdout
    assert "machine doctor sandbox" in stdout
    code, stdout, stderr = asb("--project", str(cloud.parent), "status", "sandbox")
    assert code == 0, stderr
    assert f"--project {shlex.quote(str(cloud.parent))} doctor sandbox" in stdout
    code, stdout, stderr = asb("status", "sandbox", "--json")
    assert code == 0, stderr
    status = json.loads(stdout)
    assert status["setup_step"] == "ready"
    assert status["readiness"] == "unknown"
    assert "Reboot pending" in status["setup_detail"]

    for options in ((), ("--admin",)):
        code, stdout, stderr = asb("shell", "sandbox", *options, input="exit\n")
        assert code == 1
        assert "machine doctor sandbox" in stderr
        assert json.loads(guest.read_text())["commands"] == []
    with asb.dashboard() as terminal:
        frame = terminal.wait_for("Reboot pending", "Check again", frame=True)
        assert "Resume setup" not in frame
        assert "Open agent shell" not in frame
        assert "Ready for agent shell" not in frame
        terminal.send(b"\x1b")
    code, stdout, stderr = asb("doctor", "sandbox")
    assert code == 1, stdout + stderr
    assert "FAIL  Host" in stdout
    assert "machine doctor sandbox" in stderr
    assert "reboot" not in json.loads(guest.read_text())["commands"]
    guest.write_text(json.dumps({"mode": "timeout", "commands": []}))
    assert asb("doctor", "sandbox")[0] == 1
    assert json.loads(path.read_text())["hetzner"]["reboot_pending"]

    stale = json.loads(path.read_text())
    stale["error"] = "Could not verify reboot."
    path.write_text(json.dumps(stale))
    guest.write_text(json.dumps({"mode": "completed", "commands": []}))
    code, stdout, stderr = asb("doctor", "sandbox")
    assert code == 0, stdout + stderr
    assert not json.loads(path.read_text())["hetzner"]["reboot_pending"]
    assert json.loads(path.read_text())["error"] is None
    assert "Passed" in asb("status", "sandbox")[1]
    assert asb("shell", "sandbox", input="exit\n")[0] == 0


def test_dashboard_detects_reboot_during_interrupted_furnishing(ready_hetzner):
    asb, cloud, guest, machine_id = ready_hetzner
    path, _ = _deletion_paths(cloud, machine_id)
    interrupted = json.loads(path.read_text())
    interrupted.update(step="baseline", readiness="unknown")
    interrupted["hetzner"].update(agent_verified_at=None, reboot_pending=False)
    path.write_text(json.dumps(interrupted))
    guest.write_text(
        json.dumps({"mode": "completed", "commands": [], "reboot_pending": True})
    )
    with asb.dashboard() as terminal:
        frame = terminal.wait_for("Reboot pending", "Resume setup", frame=True)
        assert "Open agent shell" not in frame
        assert "Ready for agent shell" not in frame
        terminal.send(b"\x1b")

    assert json.loads(path.read_text())["hetzner"]["reboot_pending"]
    assert "create --resume sandbox" in asb("status", machine_id)[1]
    code, stdout, stderr = asb("shell", machine_id, input="exit\n")
    assert code == 1, stdout + stderr
    assert "create --resume sandbox" in stderr
    assert "reboot" not in json.loads(guest.read_text())["commands"]


def test_doctor_records_new_reboot_requirement_without_restarting(ready_hetzner):
    asb, _, guest, machine_id = ready_hetzner
    guest.write_text(
        json.dumps({"mode": "completed", "commands": [], "reboot_pending": True})
    )
    code, stdout, stderr = asb("doctor", machine_id)
    assert code == 1, stdout + stderr
    assert "machine doctor sandbox" in stderr
    assert "Reboot pending" in asb("status", machine_id)[1]
    assert asb("shell", machine_id, input="exit\n")[0] == 1
    assert "reboot" not in json.loads(guest.read_text())["commands"]


def test_hetzner_return_checks_are_independent_and_status_keeps_its_json(ready_hetzner):
    asb, _, guest, machine_id = ready_hetzner
    ready = json.loads(guest.read_text())
    guest.write_text(json.dumps({**ready, "gateway": "failed"}))
    code, stdout, stderr = asb("doctor", machine_id)

    assert code == 1, stdout + stderr
    assert "PASS  SSH as agent" in stdout
    assert "PASS  Host" in stdout
    assert "PASS  Agent environment" in stdout
    assert "FAIL  OpenClaw gateway" in stdout
    assert "asb openclaw install sandbox" in stderr
    assert "machine create --resume" not in stderr

    code, stdout, stderr = asb("status", "sandbox", "--json")
    assert code == 0, stderr
    status = json.loads(stdout)
    assert set(status) == {
        "name",
        "id",
        "backend",
        "context",
        "provider_id",
        "state",
        "setup_step",
        "setup_detail",
        "readiness",
        "checked_at",
        "openclaw",
    }
    assert status["id"] == machine_id
    assert status["provider_id"] == "914"


def test_doctor_guides_interrupted_install(ready_hetzner):
    import fcntl

    asb, cloud, guest, machine_id = ready_hetzner
    guest.write_text(
        json.dumps({**json.loads(guest.read_text()), "fresh_openclaw": True})
    )
    simulation = Path(__file__).parent / "fixtures/hetzner/openclaw.py"
    shutil.copyfile(simulation, cloud.parent / "openclaw.py")
    runtime = cloud.parent / ".openclaw"
    runtime.mkdir()
    (runtime / ".asb-managed").write_text("requested 2026.8.2-beta.4")
    lock = cloud.parent / ".local/share/asb/openclaw/install.lock"
    lock.parent.mkdir(parents=True)
    with lock.open("a") as busy:
        fcntl.flock(busy, fcntl.LOCK_EX)
        code, stdout, stderr = asb("doctor", machine_id)
        assert code == 1 and "Wait" in stdout, stdout + stderr
        assert "openclaw install" not in stderr
    code, stdout, stderr = asb("doctor", machine_id)
    assert code == 1 and "interrupted" in stdout, stdout + stderr
    assert "openclaw install sandbox --version 2026.8.2-beta.4" in stderr
    code, report, _ = asb("status", machine_id, answers="")
    assert code == 0 and "Running" in report
    assert "requested 2026.8.2-beta.4" in report
    assert "openclaw install sandbox --version 2026.8.2-beta.4" in report


def test_doctor_does_not_suggest_install_on_gateway_access_failure(ready_hetzner):
    asb, _, guest, machine_id = ready_hetzner
    ready = json.loads(guest.read_text())
    guest.write_text(json.dumps({**ready, "gateway": "inaccessible"}))
    code, stdout, stderr = asb("doctor", machine_id)
    assert code == 1
    assert "PASS  Agent environment" in stdout
    assert "FAIL  OpenClaw gateway" in stdout
    assert "openclaw install" not in stderr
    status = json.loads(asb("status", machine_id, "--json")[1])
    assert status["readiness"] == "ready"
    assert status["openclaw"]["installed"] is None


def test_doctor_succeeds_when_optional_openclaw_is_absent(ready_hetzner):
    asb, _, guest, machine_id = ready_hetzner
    ready = json.loads(guest.read_text())
    guest.write_text(json.dumps({**ready, "gateway": "absent"}))

    code, stdout, stderr = asb("doctor", machine_id)
    assert code == 0, stdout + stderr
    assert "PASS  Agent environment" in stdout
    assert "SKIP  OpenClaw gateway" in stdout
    assert "has not been installed" in stdout
    assert stderr == ""


def test_hetzner_commands_keep_saved_status_during_an_ssh_timeout(ready_hetzner):
    asb, cloud_file, guest, machine_id = ready_hetzner
    code, stdout, stderr = asb("doctor", machine_id)
    assert code == 0, stdout + stderr
    assert "PASS  SSH as agent" in stdout

    code, stdout, stderr = asb("status", "sandbox", "--json")
    assert code == 0, stderr
    saved = json.loads(stdout)
    assert (saved["id"], saved["provider_id"], saved["state"]) == (
        machine_id,
        "914",
        "running",
    )
    assert saved["setup_step"] == "ready"
    assert saved["checked_at"] is not None
    cloud = cloud_file.read_text()

    ready = json.loads(guest.read_text())
    guest.write_text(json.dumps({**ready, "mode": "timeout"}))
    code, stdout, stderr = asb("doctor", machine_id)
    assert code == 1, stdout + stderr
    assert "PASS  Hetzner · Running" in stdout
    assert "FAIL  SSH as agent · Unreachable" in stdout
    assert "Operation timed out" in stdout
    for check in ("Host", "Agent environment", "OpenClaw gateway"):
        assert f"SKIP  {check} · A verified SSH connection is required." in stdout
    assert "Check the network path or Hetzner Console." in stderr
    assert "create --resume" not in stderr

    code, stdout, stderr = asb("shell", "sandbox")
    assert code == 1
    assert stdout == ""
    assert "Operation timed out" in stderr
    assert "Check the network path or Hetzner Console." in stderr
    during_outage = json.loads(guest.read_text())
    assert during_outage["commands"] == ready["commands"] + ["ssh-timeout"] * 2
    code, stdout, stderr = asb("status", machine_id, "--json")
    assert code == 0, stderr
    outage = json.loads(stdout)
    assert saved.pop("openclaw")["gateway"] == "healthy"
    runtime = outage.pop("openclaw")
    assert runtime["installed"] is None
    assert runtime["gateway"] == "unknown"
    assert "Operation timed out" in runtime["detail"]
    assert outage == saved

    guest.write_text(json.dumps({**during_outage, "mode": "completed"}))
    code, stdout, stderr = asb("doctor", "sandbox")
    assert code == 0, stdout + stderr
    assert "PASS  SSH as agent" in stdout
    assert "PASS  Host" in stdout
    code, stdout, stderr = asb("shell", machine_id, input="exit\n")
    assert code == 0, stderr
    assert stdout == "agent /home/agent sandbox\n"
    assert cloud_file.read_text() == cloud


def test_shell_requires_a_nonempty_host_verification_timestamp(tmp_path, ready_hetzner):
    asb, _, guest, machine_id = ready_hetzner
    record = tmp_path / ".asb" / "machines" / f"{machine_id}.json"
    value = json.loads(record.read_text())
    value["hetzner"]["host_verified_at"] = ""
    record.write_text(json.dumps(value))
    previous = guest.read_text()

    code, stdout, stderr = asb("shell", "sandbox")
    assert code == 1, stdout + stderr
    assert "machine create --resume" in stderr
    assert guest.read_text() == previous


def test_hetzner_admin_shell_uses_the_verified_guest_login(ready_hetzner):
    asb, cloud, guest, machine_id = ready_hetzner
    before = json.loads(guest.read_text())["commands"]
    code, stdout, stderr = asb(
        "--project", str(cloud.parent), "shell", machine_id, "--admin", input="exit 7\n"
    )

    assert code == 7, stdout + stderr
    assert stdout == "admin /home/admin sandbox\n"
    assert "sandbox" in stderr
    assert "as admin" in stderr
    assert json.loads(guest.read_text())["commands"] == [
        *before,
        "admin-policy",
        "admin-shell",
    ]


@pytest.mark.parametrize(
    ("guest_state", "diagnostic", "attempt"),
    [
        (
            {"host_key": "different-host-key"},
            "Host key verification failed.",
            "host-key-rejected",
        ),
        (
            {"ssh_errors": {"admin-policy": "Permission denied (publickey)."}},
            "Permission denied (publickey).",
            "admin-policy",
        ),
    ],
)
def test_hetzner_admin_shell_stops_when_ssh_rejects_identity(
    ready_hetzner, guest_state, diagnostic, attempt
):
    asb, _, guest, machine_id = ready_hetzner
    state = json.loads(guest.read_text())
    guest.write_text(json.dumps({**state, **guest_state}))

    code, stdout, stderr = asb("shell", machine_id, "--admin", input="exit\n")

    assert code == 1, stdout + stderr
    assert stdout == ""
    assert diagnostic in stderr
    assert "Check the selected SSH login key" in stderr
    assert json.loads(guest.read_text())["commands"] == [*state["commands"], attempt]


def test_hetzner_shell_checks_the_recorded_network_before_ssh(ready_hetzner):
    asb, cloud_file, guest, machine_id = ready_hetzner
    cloud = json.loads(cloud_file.read_text())
    cloud["servers"][0]["public_net"]["ipv4"]["ip"] = "192.0.2.21"
    cloud_file.write_text(json.dumps(cloud))
    previous_guest_state = guest.read_text()

    for options in ((), ("--admin",)):
        code, stdout, stderr = asb("shell", machine_id, *options)

        assert code == 1
        assert stdout == ""
        assert "Owned guest networking differs from the verified host record" in stderr
        assert guest.read_text() == previous_guest_state


def test_fresh_terminal_finds_hetzner_and_returns_from_agent_shell(ready_hetzner):
    asb, cloud_file, _, machine_id = ready_hetzner
    path = cloud_file.parent / ".asb" / "machines"
    original = json.loads((path / f"{machine_id}.json").read_text())
    second = {
        **original,
        "id": "0" * 32,
        "name": "another-machine",
        "provider_id": None,
        "step": "intent",
        "readiness": "unknown",
        "checks": [],
        "checked_at": None,
        "hetzner": {
            **original["hetzner"],
            "host_verified_at": None,
            "purchase_state": "confirmed",
            "firewall_id": None,
            "address": None,
        },
    }
    (path / f"{second['id']}.json").write_text(json.dumps(second))
    with asb.dashboard() as terminal:
        terminal.wait_for(
            "another-machine", "sandbox", "Pending allocation", "Esc", frame=True
        )
        start = len(terminal.output)
        terminal.click("sandbox")
        terminal.wait_for(
            "Ready for agent shell",
            "Running",
            "SSH as agent",
            "Host",
            "Agent environment",
            "OpenClaw gateway",
            "Last successful check",
            "Saved setup",
            "Verified agent at /home/agent on sandbox",
            from_byte=start,
        )
        start = len(terminal.output)
        terminal.send(b"\x1b[A")
        terminal.wait_for("Pending allocation", from_byte=start)
        start = len(terminal.output)
        terminal.send(b"\x1b[B")
        terminal.wait_for("Ready for agent shell", from_byte=start)

        start = len(terminal.output)
        terminal.send(b"\r")
        terminal.wait_for("agent /home/agent sandbox", from_byte=start)
        start = len(terminal.output)
        terminal.send(b"exit\n")
        terminal.wait_for("Disconnected from agent shell", "Running", from_byte=start)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0


@pytest.mark.parametrize("check", ["observe", "agent-readiness", "gateway"])
@pytest.mark.parametrize(
    ("error", "title", "diagnostic"),
    [
        ("Connection closed by remote host", "SSH unreachable", "Retry SSH"),
        (
            "Host key verification failed.",
            "Agent shell unavailable",
            "Check the selected SSH login key",
        ),
    ],
)
def test_dashboard_blocks_shell_after_ssh_fails_during_readiness_checks(
    ready_hetzner, check, error, title, diagnostic
):
    asb, cloud_file, guest, machine_id = ready_hetzner
    record, _ = _deletion_paths(cloud_file, machine_id)
    saved = record.read_bytes()
    ready = json.loads(guest.read_text())
    guest.write_text(json.dumps({**ready, "ssh_errors": {check: error}}))

    with asb.dashboard() as terminal:
        frame = terminal.wait_for("Last successful check", "[Esc] Close", frame=True)
        assert title in frame
        assert diagnostic in frame
        assert "Open agent shell" not in frame
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0

    assert record.read_bytes() == saved
    commands = json.loads(guest.read_text())["commands"][len(ready["commands"]) :]
    assert commands[0] == "agent-policy"
    assert commands[-1] == check
    assert "agent-shell" not in commands


@pytest.mark.parametrize("height", [18, 20, 25])
def test_dashboard_retries_unreachable_ssh_without_opening_a_shell(
    ready_hetzner, height
):
    asb, cloud_file, guest, _ = ready_hetzner
    with asb.dashboard() as terminal:
        healthy = terminal.wait_for(
            "sandbox",
            "Ready for agent shell",
            "Last successful check",
            "Open agent shell",
            frame=True,
        )
        last_success = re.search(r"Last successful check +([^\s]+)", healthy)[1]
        assert last_success != "Pending"
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0

    before_outage = json.loads(guest.read_text())
    guest.write_text(json.dumps({**before_outage, "mode": "timeout"}))
    with asb.dashboard(width=80, height=height) as terminal:
        unreachable = (
            "sandbox",
            "SSH unreachable",
            "Retry SSH",
            "Check the network path or Hetzner Console.",
        )
        first = terminal.wait_for(*unreachable, frame=True)
        assert re.search(r"Hetzner +Running", first)
        for check in ("Host", "Agent environment", "OpenClaw gateway"):
            assert re.search(rf"{check} +Unknown", first)
        assert re.search(r"Saved setup +Completed", first)
        assert re.search(r"Last successful check +" + re.escape(last_success), first)

        start = len(terminal.output)
        terminal.click("Retry SSH")
        again = terminal.wait_for(*unreachable, from_byte=start, frame=True)
        assert re.search(r"Last successful check +" + re.escape(last_success), again)
        after_retry = json.loads(guest.read_text())
        assert (
            after_retry["commands"] == before_outage["commands"] + ["ssh-timeout"] * 2
        )

        guest.write_text(json.dumps({**after_retry, "mode": "completed"}))
        start = len(terminal.output)
        terminal.send(b"\r")
        recovered = terminal.wait_for(
            "sandbox",
            "Ready for agent shell",
            "Verified agent at /home/agent on sandbox",
            "Updates verified",
            "Verified in a fresh agent login.",
            "OpenClaw 2026.11.12",
            "Open agent shell",
            from_byte=start,
            frame=True,
        )
        assert "SSH unreachable" not in recovered
        assert "agent-shell" not in json.loads(guest.read_text())["commands"]

        start = len(terminal.output)
        terminal.send(b"\r")
        terminal.wait_for("agent /home/agent sandbox", from_byte=start)
        start = len(terminal.output)
        terminal.send(b"exit\n")
        terminal.wait_for(
            "Disconnected from agent shell", "Running", from_byte=start, frame=True
        )
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0

    cloud = json.loads(cloud_file.read_text())
    assert cloud["applies"] == len(cloud["servers"]) == 1


def test_setup_shows_safe_progress_and_preserves_access_during_furnishing(
    tmp_path, subprocess_cloud
):
    asb, cloud_file = subprocess_cloud
    cloud = json.loads(cloud_file.read_text())
    cloud_file.write_text(json.dumps({**cloud, "mode": "progress"}))
    guest = tmp_path / "guest.json"
    guest.write_text(
        json.dumps(
            {
                "mode": "completed",
                "commands": [],
                "agent_ready": False,
                "progress": True,
            }
        )
    )
    with asb.dashboard(
        "create", "--backend", "hetzner", "--name", "sandbox", "--verbose", term="dumb"
    ) as terminal:
        terminal.wait_for("Review this offer?")
        terminal.send(b"\n")
        terminal.wait_for("Create machine?")
        terminal.send(b"y\n")
        terminal.wait_for("Creating Hetzner SSH firewall")
        assert terminal.process.poll() is None
        (tmp_path / "allow-apply").touch()
        terminal.wait_for("Installing yq 4.52.2.")
        assert terminal.process.poll() is None
        code, stdout, stderr = asb("create", "--resume", "sandbox")
        assert code == 1, stdout + stderr
        assert "Machine inventory is busy" in stderr
        code, stdout, stderr = asb("status", "sandbox", "--json")
        assert code == 0, stdout + stderr
        status = json.loads(stdout)
        assert status["setup_step"] == "baseline"
        assert "Agent environment setup has not completed" in status["setup_detail"]
        code, stdout, stderr = asb("shell", "sandbox", input="exit\n")
        assert code == 0, stdout + stderr
        assert stdout == "agent /home/agent sandbox\n"

        (tmp_path / "allow-furnish").touch()
        terminal.wait_for("yq 4.52.2 installed.", "Agent environment ready")
        assert terminal.process.wait(timeout=5) == 0
        assert b"guest-private-secret" not in terminal.output
        assert b"fixture-token" not in terminal.output


def test_uncertain_purchase_can_reconcile_owned_resources_with_a_rotated_token(
    subprocess_cloud,
):
    asb, cloud_file = subprocess_cloud
    code, transcript, _ = asb(
        "create", "--backend", "hetzner", "--name", "sandbox", answers="\ny\n"
    )
    assert code == 1, transcript
    assert "Hetzner bills the project that issued HCLOUD_TOKEN." in transcript
    cloud = cloud_file.read_text()
    (record,) = (cloud_file.parent / ".asb" / "machines").glob("*.json")
    legacy_label = "misleading-saved-project"
    record.write_text(
        json.dumps({**json.loads(record.read_text()), "context": legacy_label})
    )

    code, stdout, stderr = asb(
        "create", "--resume", "sandbox", token="other-project-token"
    )
    assert code == 1, stdout + stderr
    assert "Cannot establish ownership of an allocated server" in stderr
    assert "other-project-token" not in stdout + stderr
    assert legacy_label not in stdout + stderr

    code, stdout, stderr = asb("create", "--resume", "sandbox", token="rotated-token")
    assert code == 0, stdout + stderr
    assert "Agent environment ready" in stdout
    code, stdout, stderr = asb("status", "sandbox", "--json", token="rotated-token")
    assert code == 0, stdout + stderr
    status = json.loads(stdout)
    assert (status["provider_id"], status["setup_step"]) == ("914", "ready")
    assert status["context"] == legacy_label

    code, stdout, stderr = asb("status", "sandbox", token="rotated-token")
    assert code == 0, stdout + stderr
    assert legacy_label not in stdout + stderr
    assert cloud_file.read_text() == cloud


def test_legacy_pending_purchase_requires_its_original_token(
    subprocess_cloud,
):
    asb, cloud_file = subprocess_cloud
    cloud = json.loads(cloud_file.read_text())
    cloud_file.write_text(json.dumps({**cloud, "mode": "price-after-plan"}))
    args = ("create", "--backend", "hetzner", "--name", "sandbox")
    code, transcript, _ = asb(*args, answers="\ny\n\nn\n")
    assert code == 0, transcript
    assert "Offer changed" in transcript
    assert "Cancelled." in transcript

    (record,) = (cloud_file.parent / ".asb" / "machines").glob("*.json")
    legacy_label = "misleading-saved-project"
    record.write_text(
        json.dumps({**json.loads(record.read_text()), "context": legacy_label})
    )

    before = record.read_bytes()
    code, stdout, stderr = asb("create", "--resume", record.stem, input="y\n")
    assert code == 1, stdout + stderr
    assert "review and confirm a current offer" in stderr
    assert record.read_bytes() == before
    assert json.loads(cloud_file.read_text())["applies"] == 0

    code, transcript, _ = asb(
        *args, token="other-project-token", answers="\ny\n", project_label=legacy_label
    )
    assert code == 1, transcript
    assert "Restore the HCLOUD_TOKEN used for the purchase review" in transcript
    assert "review a current offer" in " ".join(transcript.split())
    assert "other-project-token" not in transcript
    assert legacy_label not in transcript
    assert json.loads(cloud_file.read_text())["applies"] == 0

    cloud_file.write_text(json.dumps({**cloud, "mode": "success"}))
    code, transcript, _ = asb(*args, answers="\ny\n", project_label="wrong-new-label")
    assert code == 0, transcript
    assert legacy_label not in transcript
    assert "wrong-new-label" not in transcript
    cloud = json.loads(cloud_file.read_text())
    assert cloud["applies"] == 1
    assert len(cloud["servers"]) == 1
    assert cloud["servers"][0]["labels"]["dev.asb.machine"] == record.stem


def test_legacy_pending_purchase_with_only_a_label_cannot_authorize_billing(
    subprocess_cloud,
):
    asb, cloud_file = subprocess_cloud
    cloud = json.loads(cloud_file.read_text())
    cloud_file.write_text(json.dumps({**cloud, "mode": "price-after-plan"}))
    args = ("create", "--backend", "hetzner", "--name", "sandbox")
    code, transcript, _ = asb(*args, answers="\ny\n\nn\n")
    assert code == 0 and "Offer changed" in transcript, transcript

    (record,) = (cloud_file.parent / ".asb" / "machines").glob("*.json")
    legacy = json.loads(record.read_text())
    legacy["context"] = "misleading-saved-project"
    legacy["hetzner"].pop("purchase_token_digest")
    record.write_text(json.dumps(legacy))
    cloud_file.write_text(json.dumps({**cloud, "mode": "success"}))
    before = cloud_file.read_bytes()

    code, transcript, _ = asb(
        *args,
        token="other-project-token",
        answers="\ny\n",
        project_label="misleading-saved-project",
    )
    assert code == 1, transcript
    assert "no recorded token binding" in transcript
    assert json.loads(record.read_text()) == legacy
    assert cloud_file.read_bytes() == before


def test_hetzner_pty_resumes_interrupted_first_contact_and_furnishing(
    tmp_path, subprocess_cloud
):
    asb, cloud_file = subprocess_cloud
    cloud = json.loads(cloud_file.read_text())
    cloud_file.write_text(json.dumps({**cloud, "mode": "success"}))
    guest = tmp_path / "guest.json"
    key = tmp_path / ".ssh" / "selected.pub"
    key.write_bytes((key.parent / "id_ed25519.pub").read_bytes())
    guest_state = {
        "mode": "completed",
        "commands": [],
        "address": "2001:db8:0:1::1",
        "identity_path": str(key),
        "unavailable_scans": 1000,
    }
    guest.write_text(json.dumps(guest_state))

    with asb.dashboard(
        "create",
        "--backend",
        "hetzner",
        "--name",
        "sandbox",
        "--ssh-key",
        str(key),
        "--no-public-ipv4",
    ) as terminal:
        terminal.wait_for("Monthly incl. public IPs", "Review", frame=True)
        terminal.click("Review")
        terminal.wait_for("Review machine", "[Enter] Select", frame=True)
        terminal.click("▸ Create machine")
        terminal.wait_for("Waiting for SSH to accept connections")
        # The heading can paint before the scanner writes its first result.
        # Interrupt between scans so the child cannot overwrite the resume fixture.
        deadline = monotonic() + 5
        while not json.loads(guest.read_text())["commands"]:
            assert monotonic() < deadline, "Expected an initial SSH key scan"
            sleep(0.01)
        terminal.process.send_signal(signal.SIGINT)
        output = terminal.wait_for(
            "Setup paused for sandbox",
            "Billing: Hetzner allocation is billable",
            "Last verified: Hetzner allocation",
            "Cloud-init and Ubuntu security updates run on the guest",
            "Resume with:",
        )
        assert "Setup failed" not in output
        assert "Hetzner server:" not in output and "Record:" not in output
        assert "create --resume sandbox" in output
        assert terminal.output.count(b"\x1b[?1049l") == 1
        assert terminal.process.wait(timeout=5) == 1

    allocated = cloud_file.read_bytes()
    cloud = json.loads(allocated)
    [server] = cloud["servers"]
    [firewall] = cloud["firewalls"]
    assert cloud["applies"] == 1
    machine_id = server["labels"]["dev.asb.machine"]
    record, tofu = _deletion_paths(cloud_file, machine_id)
    binding = (tofu / "terraform.tfstate").read_bytes()
    paused = json.loads(record.read_text())
    assert paused["step"] == "allocated"
    assert paused["provider_id"] == str(server["id"])
    assert paused["hetzner"]["firewall_id"] == str(firewall["id"])
    assert paused["hetzner"]["host_public_key"] is None
    assert paused["hetzner"]["ssh_public_key_path"] == str(key)
    assert paused["hetzner"]["address"] == guest_state["address"]

    # Older paused inventories may lack the verified project digest.
    paused["context"] = "old-local-project-label"
    paused["hetzner"].pop("project_token_digest")
    record.write_text(json.dumps(paused))
    guest_state = json.loads(guest.read_text())
    interrupted_commands = guest_state["commands"]
    assert all(command == "keyscan" for command in interrupted_commands)
    guest_state.update(mode="boot-active", unavailable_scans=0)
    guest.write_text(json.dumps(guest_state))
    with asb.dashboard("create", "--resume", "sandbox", "--verbose") as terminal:
        terminal.wait_for(
            "Setting up Hetzner machine · sandbox",
            "Server verified on Hetzner",
            "SSH identity verified",
            "Applying Ubuntu security updates",
        )
        assert b"Ubuntu security updates verified" not in terminal.output
        terminal.process.send_signal(signal.SIGINT)
        terminal.wait_for(
            "Last verified: SSH host key",
            "Last observed first boot: Applying Ubuntu security updates",
            "Resume with:",
        )
        assert terminal.process.wait(timeout=5) == 1

    pinned = json.loads(record.read_text())
    pin = pinned["hetzner"]["host_public_key"]
    assert pin.startswith("ssh-ed25519 ")
    assert pinned["hetzner"]["host_verified_at"] is None
    guest_state = json.loads(guest.read_text())
    first_observation = [*interrupted_commands, "keyscan", "observe"]
    assert guest_state["commands"][: len(first_observation)] == first_observation

    code, stdout, stderr = asb("status", "sandbox", "--json")
    assert code == 0, stdout + stderr
    status = json.loads(stdout)
    assert (
        status["setup_detail"]
        == "Last observed first boot: Applying Ubuntu security updates"
    )
    assert status["readiness"] == "unknown"
    assert status["checked_at"] is None
    assert json.loads(guest.read_text()) == guest_state

    guest.write_text(json.dumps({**guest_state, "mode": "timeout"}))
    with asb.dashboard(
        "create", "--resume", machine_id, width=80, height=18
    ) as terminal:
        output = terminal.wait_for(
            "Setup failed for sandbox",
            "Operation timed out",
            "Last verified: SSH host key",
            "Resume with:",
        )
        assert terminal.process.wait(timeout=5) == 1
        assert terminal.output.count(b"\x1b[?1049l") == 1
        assert "Open agent shell" not in output
        assert "Create machine?" not in output
    assert json.loads(guest.read_text())["commands"] == [
        *guest_state["commands"],
        "ssh-timeout",
    ]
    code, stdout, stderr = asb("status", "sandbox", "--json")
    assert code == 0, stdout + stderr
    status = json.loads(stdout)
    assert status["setup_detail"].startswith("SSH unreachable when last checked.")
    assert status["readiness"] == "unknown"
    assert status["checked_at"] is None

    legacy = json.loads(record.read_text())
    legacy["hetzner"].pop("setup_issue")
    record.write_text(json.dumps(legacy))
    code, stdout, stderr = asb("status", "sandbox", "--json")
    assert code == 0, stdout + stderr
    assert json.loads(stdout) == status

    guest_state = json.loads(guest.read_text())
    guest.write_text(json.dumps({**guest_state, "mode": "failed"}))
    with asb.dashboard("create", "--resume", machine_id) as terminal:
        output = terminal.wait_for(
            "Setup failed for sandbox",
            "Guest first boot failed",
            "Unable to refresh the Ubuntu security package index",
            "Resume with:",
        )
        assert terminal.process.wait(timeout=5) == 1
        assert "Ubuntu security updates verified" not in output
        assert "Open agent shell" not in output

    guest_state = json.loads(guest.read_text())
    guest.write_text(
        json.dumps(
            {**guest_state, "mode": "completed", "agent_ready": False, "progress": True}
        )
    )
    with asb.dashboard("create", "--resume", machine_id, "--verbose") as terminal:
        terminal.wait_for("Updates verified", "Installing yq 4.52.2.")
        current = terminal.wait_for("Installing yq 4.52.2.", frame=True)
        assert "Updates verified" not in current
        assert "Ubuntu security updates verified" in current
        terminal.process.send_signal(signal.SIGINT)
        terminal.wait_for(
            "Setup paused for sandbox",
            "furnishing was interrupted",
            "Last verified: Host ready",
            "Resume to continue agent furnishing",
        )
        assert terminal.process.wait(timeout=5) == 1

    furnished = json.loads(record.read_text())
    assert furnished["step"] == "baseline"
    assert furnished["hetzner"]["host_verified_at"] is not None
    assert furnished["hetzner"]["agent_verified_at"] is None
    assert furnished["hetzner"]["host_public_key"] == pin
    guest_state = json.loads(guest.read_text())
    guest.write_text(json.dumps({**guest_state, "progress": False}))
    with asb.dashboard("create", "--resume", machine_id) as terminal:
        terminal.wait_for(
            "sandbox is ready",
            "Host ready",
            "Agent environment ready",
            "Open agent shell",
            "Finish",
            frame=True,
        )
        assert b"Ubuntu security updates verified" in terminal.output
        assert b"Server ID" not in terminal.output
        assert b"\x1b[?1049l" not in terminal.output
        terminal.send(b"\rexit 79\r")
        terminal.wait_for("agent /home/agent sandbox")
        assert terminal.output.count(b"\x1b[?1049h") == 1
        assert terminal.output.count(b"\x1b[?1049l") == 1
        assert terminal.output.index(b"\x1b[?1049l") < terminal.output.index(
            b"agent /home/agent sandbox"
        )
        assert termios.tcgetattr(terminal.master)[3] & termios.ICANON
        terminal.send(b"exit\n")
        assert terminal.process.wait(timeout=5) == 0

    with asb.dashboard("shell", "sandbox") as terminal:
        terminal.wait_for("agent /home/agent sandbox")
        terminal.send(b"exit\n")
        assert terminal.process.wait(timeout=5) == 0

    # A subsequent resume observes the ready guest without reinstalling.
    before = json.loads(guest.read_text())["commands"]
    code, stdout, stderr = asb("create", "--resume", machine_id, input="")
    assert code == 0, stdout + stderr
    assert "Agent environment ready" in stdout
    assert json.loads(guest.read_text())["commands"] == [
        *before,
        "observe",
        "admin-policy",
        "agent-policy",
        "agent-readiness",
    ]
    ready = json.loads(record.read_text())
    assert ready["hetzner"]["host_public_key"] == pin
    assert ready["hetzner"]["agent_verified_at"] is not None
    assert (tofu / "terraform.tfstate").read_bytes() == binding
    assert cloud_file.read_bytes() == allocated


def test_purchase_resume_recovers_host_and_agent_across_processes(
    tmp_path, subprocess_cloud
):
    asb, cloud_file = subprocess_cloud
    code, transcript, _ = asb(
        "create",
        "--backend",
        "hetzner",
        "--name",
        "sandbox",
        "--no-public-ipv4",
        answers="\ny\n",
    )
    assert code == 1, transcript
    assert "Resume with:" in transcript
    assert "fixture-token" not in transcript
    cloud = json.loads(cloud_file.read_text())
    assert cloud["applies"] == 1
    assert len(cloud["servers"]) == 1
    assert cloud["rules"] == [
        {"direction": "in", "protocol": "tcp", "port": "22", "source_ips": ["::/0"]}
    ]

    machine_id = cloud["servers"][0]["labels"]["dev.asb.machine"]
    console = tmp_path / "host-key.txt"
    console.write_text(
        f"ASB machine {machine_id}\n"
        "ASB host key SHA256:yHw/12f/yeZbRWRA82CRAFX9qvonoe38vGbXYb2Fc/s\n"
    )
    guest = tmp_path / "guest.json"
    guest.write_text(json.dumps({"mode": "disconnect", "commands": []}))
    code, stdout, stderr = asb(
        "create", "--resume", "sandbox", "--host-key-console", str(console)
    )
    assert code == 1, stdout + stderr
    assert "Connection closed during package verification" in stderr
    assert "Last verified: SSH host key" in stderr
    assert "machine create --resume sandbox" in stderr

    previous = json.loads(guest.read_text())
    assert previous["commands"] == ["keyscan", "observe", "observe"]
    failure = "yq release checksum mismatch."
    guest.write_text(
        json.dumps(
            {
                **previous,
                "mode": "completed",
                "agent_ready": False,
                "furnish_error": failure,
            }
        )
    )
    code, stdout, stderr = asb("create", "--resume", "sandbox")
    assert code == 1, stdout + stderr
    assert "Agent environment incomplete" in stderr
    assert failure in stderr
    assert "Last verified: Host ready" in stderr
    resume_line = next(
        line for line in stderr.splitlines() if line.startswith("Resume with:")
    )
    assert resume_line.endswith("asb machine create --resume sandbox")
    code, stdout, stderr = asb("status", "sandbox", "--json")
    assert code == 0, stderr
    incomplete = json.loads(stdout)
    assert incomplete["provider_id"] == "914"
    assert incomplete["setup_step"] == "baseline"
    assert incomplete["readiness"] == "failed"
    assert "Saved setup failure:" in incomplete["setup_detail"]
    assert failure in incomplete["setup_detail"]
    code, stdout, stderr = asb("status", "sandbox")
    assert code == 0, stdout + stderr
    record, _ = _deletion_paths(cloud_file, machine_id)
    host_verified = json.loads(record.read_text())["hetzner"]["host_verified_at"]
    assert f"Last successful check {host_verified}" in stdout
    assert incomplete["checked_at"] > host_verified
    assert f"Last readiness check  Failed · {incomplete['checked_at']}" in stdout
    assert "create --resume sandbox" in stdout

    previous = json.loads(guest.read_text())
    guest.write_text(json.dumps({**previous, "furnish_error": None}))
    code, stdout, stderr = asb("create", "--resume", "sandbox", "--verbose")
    assert code == 0, stdout + stderr
    assert "914" in stdout
    assert "Host ready" in stdout
    assert "Agent environment ready" in stdout
    assert "Reboot pending" not in stdout
    assert "yq 4.52.2 installed." in stderr

    code, stdout, stderr = asb("create", "--resume", "sandbox")
    assert code == 0, stdout + stderr
    assert "Agent environment ready" in stdout
    assert "Installing agent tools" not in stderr
    assert json.loads(guest.read_text())["commands"] == [
        "keyscan",
        "observe",
        "observe",
        "observe",
        "admin-policy",
        "agent-policy",
        "agent-readiness",
        "agent-dependencies",
        "observe",
        "agent-install",
        "gateway",
        "gateway",
        "observe",
        "admin-policy",
        "agent-policy",
        "agent-readiness",
        "agent-dependencies",
        "observe",
        "agent-install",
        "agent-readiness",
        "observe",
        "admin-policy",
        "agent-policy",
        "agent-readiness",
    ]
    code, stdout, stderr = asb("status", "sandbox", "--json")
    assert code == 0, stderr
    status = json.loads(stdout)
    assert status["backend"] == "hetzner"
    assert status["context"] == "hetzner"
    assert status["provider_id"] == "914"
    assert status["state"] == "running"
    assert status["setup_step"] == "ready"
    assert status["readiness"] == "ready"
    assert status["checked_at"] is not None
    assert json.loads(cloud_file.read_text()) == cloud
    for path in (tmp_path / ".asb").rglob("*"):
        if path.is_file():
            assert b"fixture-token" not in path.read_bytes()


def test_resume_with_wrong_project_preserves_the_previous_setup_result(
    unpinned_hetzner,
):
    asb, cloud_file, guest, machine_id = unpinned_hetzner
    failure = "yq release checksum mismatch."
    guest.write_text(
        json.dumps(
            {
                "mode": "completed",
                "commands": [],
                "agent_ready": False,
                "furnish_error": failure,
            }
        )
    )
    code, stdout, stderr = asb("create", "--resume", "sandbox")
    assert code == 1, stdout + stderr
    assert failure in stderr
    record, _ = _deletion_paths(cloud_file, machine_id)
    evidence = record.read_bytes()
    guest_before = guest.read_bytes()
    cloud_before = cloud_file.read_bytes()

    code, stdout, stderr = asb(
        "create", "--resume", machine_id, token="other-project-token"
    )
    assert code == 1, stdout + stderr
    assert "original Hetzner project" in stderr
    assert record.read_bytes() == evidence
    assert guest.read_bytes() == guest_before
    assert cloud_file.read_bytes() == cloud_before


def test_provider_sellout_requires_another_purchase_confirmation(subprocess_cloud):
    asb, cloud_file = subprocess_cloud
    cloud = json.loads(cloud_file.read_text())
    cloud["mode"] = "sellout"
    cloud_file.write_text(json.dumps(cloud))
    catalog_file = cloud_file.parent / "catalog.json"
    catalog = json.loads(catalog_file.read_text())
    earlier = catalog["/server_types?per_page=50&page=1"]["server_types"][0]
    earlier["locations"][0]["available"] = True
    catalog_file.write_text(json.dumps(catalog))

    code, transcript, _ = asb(
        "create",
        "--backend",
        "hetzner",
        "--name",
        "sandbox",
        answers="\ny\n\nn\n",
    )
    assert code == 0, transcript
    assert "sold out" in transcript
    assert "cx23" in transcript and "cx33" in transcript
    assert transcript.count("Create machine?") == 2
    assert "Cancelled." in transcript
    cloud = json.loads(cloud_file.read_text())
    assert cloud["applies"] == 1
    assert cloud["servers"] == []
    recorded = list((cloud_file.parent / ".asb" / "machines").glob("*.json"))
    original_id = recorded[0].stem

    catalog["/server_types?per_page=50&page=1"]["server_types"][0]["locations"][0][
        "available"
    ] = False
    catalog_file.write_text(json.dumps(catalog))
    code, transcript, _ = asb(
        "create", "--backend", "hetzner", "--name", "sandbox", answers="\ny\n"
    )
    assert code == 0, transcript
    cloud = json.loads(cloud_file.read_text())
    assert cloud["applies"] == 2
    assert len(cloud["servers"]) == len(cloud["firewalls"]) == 1
    assert cloud["servers"][0]["labels"]["dev.asb.machine"] == original_id
    assert cloud["servers"][0]["server_type"]["name"] == "cx33"
    assert cloud["rules"][0]["source_ips"] == ["0.0.0.0/0", "::/0"]


def test_resume_stops_when_ownership_evidence_is_ambiguous(subprocess_cloud):
    asb, cloud_file = subprocess_cloud
    code, transcript, _ = asb(
        "create", "--backend", "hetzner", "--name", "sandbox", answers="\ny\n"
    )
    assert code == 1
    assert "Resume with:" in transcript
    cloud = json.loads(cloud_file.read_text())
    original = cloud["servers"][0]
    cloud["servers"].append({**original, "name": "other", "id": 915})
    cloud_file.write_text(json.dumps(cloud))

    for _ in range(2):
        code, stdout, stderr = asb("create", "--resume", "sandbox")
        assert code == 1, stdout + stderr
        assert "ownership is ambiguous" in stderr
        assert "Check the original Hetzner project and OpenTofu state." in stderr
        assert "Resume with:" not in stderr
    assert json.loads(cloud_file.read_text()) == cloud


def test_price_change_during_opentofu_plan_requires_another_confirmation(
    subprocess_cloud,
):
    asb, cloud_file = subprocess_cloud
    cloud = json.loads(cloud_file.read_text())
    cloud["mode"] = "price-after-plan"
    cloud_file.write_text(json.dumps(cloud))

    code, transcript, _ = asb(
        "create",
        "--backend",
        "hetzner",
        "--name",
        "sandbox",
        answers="\ny\n\nn\n",
    )
    assert code == 0, transcript
    assert "Offer changed while preparing" in transcript
    assert "12.80 USD" in transcript
    assert transcript.count("Create machine?") == 2
    assert "Cancelled." in transcript
    assert json.loads(cloud_file.read_text()) == cloud


def test_first_boot_failure_preserves_the_console_verified_pin(unpinned_hetzner):
    asb, cloud_file, guest, machine_id = unpinned_hetzner
    cloud = json.loads(cloud_file.read_text())
    guest.write_text(json.dumps({"mode": "failed", "commands": []}))
    tmp_path = cloud_file.parent
    console = tmp_path / "host-key.txt"
    console.write_text(
        f"ASB machine {machine_id}\n"
        "ASB host key SHA256:ZHw/12f/yeZbRWRA82CRAFX9qvonoe38vGbXYb2Fc/s\n"
    )
    code, stdout, stderr = asb(
        "create", "--resume", machine_id, "--host-key-console", str(console)
    )
    assert code == 1, stdout + stderr
    assert "host key fingerprint mismatch" in stderr
    assert f"--host-key-console {console}" in stderr
    assert json.loads(guest.read_text())["commands"] == ["keyscan"]

    console.write_text(console.read_text().replace("SHA256:Z", "SHA256:y"))
    for args in (("--host-key-console", str(console)), ()):
        code, stdout, stderr = asb("create", "--resume", machine_id, *args)
        assert code == 1, stdout + stderr
        assert "Guest first boot failed" in stderr
        assert "Unable to refresh the Ubuntu security package index" in stderr
        assert "Last verified: SSH host key" in stderr
        assert "Host ready" not in stdout
    assert json.loads(guest.read_text())["commands"] == [
        "keyscan",
        "keyscan",
        "observe",
        "observe",
    ]
    record, _ = _deletion_paths(cloud_file, machine_id)
    pin = json.loads(record.read_text())["hetzner"]["host_public_key"]
    before = guest.read_bytes()
    console.write_text(console.read_text().replace("SHA256:y", "SHA256:Z"))
    code, stdout, stderr = asb(
        "create", "--resume", machine_id, "--host-key-console", str(console)
    )
    assert code == 1, stdout + stderr
    assert "host key fingerprint mismatch" in stderr
    assert f"--host-key-console {console}" in stderr
    assert guest.read_bytes() == before
    assert json.loads(record.read_text())["hetzner"]["host_public_key"] == pin
    assert json.loads(cloud_file.read_text()) == cloud


def _deletion_paths(cloud_file, machine_id):
    inventory = cloud_file.parent / ".asb"
    return (
        inventory / "machines" / f"{machine_id}.json",
        inventory / "hetzner" / machine_id,
    )


def test_machine_listing_and_docker_review_are_compact_and_cancellable(
    status_inventory,
):
    asb, cloud, docker, _ = status_inventory
    project = ("--project", str(docker.root))
    (docker.root / ".asb" / "inventory.json").write_text(
        json.dumps({"id": docker.inventory_id})
    )
    before = docker.path.read_bytes()
    trace = cloud.parent / "provider-requests"
    code, stdout, stderr = asb(*project, "ls", "--ids")
    assert code == 0, stderr
    assert f"stopped\t{docker.id}" in stdout
    assert not trace.read_text()
    with asb.dashboard(*project, "ls", width=100) as terminal:
        output = terminal.wait_for(
            "Machines", "Falkenstein", "recorded", "Stopped", "ls --ids"
        )
        assert "LAST SUCCESSFUL CHECK" not in output
        assert terminal.process.wait(timeout=5) == 0
    with asb.dashboard(*project, "delete", width=80, height=18) as terminal:
        terminal.wait_for("Select a machine", "stopped", frame=True)
        terminal.click("stopped")
        review = terminal.wait_for(
            "Review deletion", "▸ Cancel", "Docker", "bind-mounted", frame=True
        )
        assert docker.id not in review
        assert docker.provider_id not in review
        assert str(docker.root) not in review
        terminal.click("Details")
        terminal.wait_for("Machine details", docker.id, docker.provider_id, frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Review deletion", "▸ Cancel", frame=True)
        terminal.send(b"\r\r")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
        assert terminal.output.count(b"\x1b[?1049h") == 1
    assert docker.path.read_bytes() == before
    assert "container rm" not in trace.read_text()


def test_hetzner_delete_review_resizes_and_requires_deliberate_confirmation(
    ready_hetzner,
):
    asb, cloud, _, machine_id = ready_hetzner
    record, _ = _deletion_paths(cloud, machine_id)
    before = cloud.read_bytes(), record.read_bytes()
    with asb.dashboard("delete", width=80, height=18) as terminal:
        review = terminal.wait_for(
            "Review deletion", "▸ Cancel", "Hetzner Backups", "Primary IPV4", frame=True
        )
        assert machine_id not in review
        terminal.send(b"\t")
        terminal.wait_for("▸ Delete", frame=True)
        fcntl.ioctl(
            terminal.master, termios.TIOCSWINSZ, struct.pack("HHHH", 8, 24, 0, 0)
        )
        terminal.wait_for("Enlarge window", frame=True)
        terminal.send(b"\r")
        fcntl.ioctl(
            terminal.master, termios.TIOCSWINSZ, struct.pack("HHHH", 20, 84, 0, 0)
        )
        terminal.wait_for("▸ Cancel", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    assert (cloud.read_bytes(), record.read_bytes()) == before
    with asb.dashboard("delete", "sandbox") as terminal:
        terminal.wait_for("Review deletion", "▸ Cancel", frame=True)
        terminal.send(b"\t")
        terminal.wait_for("▸ Delete", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Deleted sandbox.")
        assert terminal.process.wait(timeout=5) == 0
    assert not record.exists()
    assert not json.loads(cloud.read_text())["servers"]


def test_delete_review_limits_missing_guest_to_local_cleanup(ready_hetzner):
    asb, cloud, _, machine_id = ready_hetzner
    record, _ = _deletion_paths(cloud, machine_id)
    state = json.loads(cloud.read_text())
    state.update(servers=[], firewalls=[], primary_ips=[])
    cloud.write_text(json.dumps(state))
    before = cloud.read_bytes()
    with asb.dashboard("delete", "sandbox") as terminal:
        frame = terminal.wait_for(
            "The server is already gone.", "Finish cleanup", frame=True
        )
        assert "Hetzner Backups" not in frame
        terminal.send(b"d")
        terminal.wait_for("Machine details", machine_id, frame=True)
        terminal.click("Back")
        terminal.wait_for("▸ Cancel", "Finish cleanup", frame=True)
        terminal.click("Finish cleanup")
        terminal.wait_for("▸ Finish cleanup", "click again", frame=True)
        assert record.exists() and cloud.read_bytes() == before
        terminal.click("Finish cleanup")
        terminal.wait_for("Removed the inventory record for sandbox.")
        assert terminal.process.wait(timeout=5) == 0
    assert not record.exists()
    assert cloud.read_bytes() == before


def test_hetzner_delete_previews_exact_resources_and_bare_delete_defaults_to_no(
    ready_hetzner,
):
    asb, cloud_file, _, machine_id = ready_hetzner
    record, tofu = _deletion_paths(cloud_file, machine_id)
    legacy_label = "misleading-saved-project"
    record.write_text(
        json.dumps({**json.loads(record.read_text()), "context": legacy_label})
    )
    files = [cloud_file, record, tofu / "terraform.tfstate", tofu / "machine.tf.json"]
    before = [path.read_bytes() for path in files]

    code, stdout, stderr = asb("delete", "sandbox", "--plan")
    assert code == 0, stdout + stderr
    assert legacy_label not in stdout + stderr
    for expected in (
        machine_id,
        str(tofu),
        "Server      914 · running",
        "Firewall    724 · present",
        "Primary IPV4  110",
        "Primary IPV6  112",
        "erases its disk",
        "Preview only",
        f"delete {machine_id} --yes",
    ):
        assert expected in stdout
    code, transcript, stderr = asb("delete", answers="\n")
    assert code == 0, transcript + stderr
    assert "Permanently delete sandbox" in transcript
    assert legacy_label not in transcript
    assert "Cancelled." in transcript
    assert [path.read_bytes() for path in files] == before
    assert not list(tofu.glob("*destroy*"))


def test_hetzner_delete_by_stable_id_retires_cloud_resources_and_local_state(
    ready_hetzner,
):
    asb, cloud_file, _, machine_id = ready_hetzner
    record, tofu = _deletion_paths(cloud_file, machine_id)
    legacy_label = "misleading-saved-project"
    record.write_text(
        json.dumps({**json.loads(record.read_text()), "context": legacy_label})
    )
    note = tofu / "notes.txt"
    note.write_text("operator notes")
    code, stdout, stderr = asb("delete", "sandbox", "--yes")
    assert code == 2, stdout + stderr
    assert "requires the stable ASB ID" in stderr

    code, stdout, stderr = asb("delete", machine_id, "--yes")
    assert code == 0, stdout + stderr
    assert f"Deleted sandbox ({machine_id})" in stdout
    assert legacy_label not in stdout + stderr
    cloud = json.loads(cloud_file.read_text())
    assert cloud["destroyed"] == [
        ["hcloud_server.machine", "914"],
        ["hcloud_firewall.ssh", "724"],
    ]
    assert cloud["servers"] == cloud["firewalls"] == cloud["primary_ips"] == []
    assert not record.exists()
    assert not (tofu / "terraform.tfstate").exists()
    assert not (tofu / "machine.tf.json").exists()
    assert not (tofu / "purchase.tfplan").exists()
    assert note.read_text() == "operator notes"
    code, stdout, stderr = asb("delete", machine_id, "--yes")
    assert code == 0, stdout + stderr
    assert "already absent" in stdout


def test_hetzner_delete_picker_confirms_the_selected_machine(ready_hetzner):
    asb, cloud_file, _, machine_id = ready_hetzner
    record, _ = _deletion_paths(cloud_file, machine_id)
    another_id = "0" * 32
    another = record.with_name(f"{another_id}.json")
    other = {**json.loads(record.read_text()), "id": another_id, "name": "second"}
    another.write_text(json.dumps(other))
    code, transcript, stderr = asb("delete", answers="2\ny\n")
    assert code == 0, transcript + stderr
    assert "1. second · Hetzner" in transcript
    assert "2. sandbox · Hetzner" in transcript
    assert f"Deleted sandbox ({machine_id})" in transcript
    assert not record.exists()
    assert json.loads(another.read_text()) == other


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("wrong-token", "Cannot verify absence"),
        ("wrong-server", "ownership is ambiguous"),
        ("renamed-unlabeled-firewall", "firewall 724"),
        ("shared-firewall", "Firewall 724 has unverified attachments"),
        ("protected", "Server 914 has Hetzner deletion protection enabled"),
        ("reassigned-ip", "Attached Primary IPs differ"),
        ("wrong-destroy-id", "OpenTofu deletion plan differs"),
        ("extra-destroy-action", "OpenTofu deletion plan differs"),
    ],
)
def test_hetzner_delete_preserves_ambiguous_allocations(ready_hetzner, case, expected):
    asb, cloud_file, _, machine_id = ready_hetzner
    record, tofu = _deletion_paths(cloud_file, machine_id)
    cloud = json.loads(cloud_file.read_text())
    if case == "wrong-server":
        cloud["servers"][0]["labels"]["dev.asb.inventory"] = "0" * 32
    elif case == "renamed-unlabeled-firewall":
        cloud["firewalls"][0].update(name="changed", labels={})
    elif case == "shared-firewall":
        cloud["firewalls"][0]["applied_to"].append(
            {"type": "server", "server": {"id": 800}}
        )
    elif case == "protected":
        cloud["servers"][0]["protection"]["delete"] = True
    elif case == "reassigned-ip":
        cloud["servers"][0]["public_net"]["ipv4"]["id"] = 999
    else:
        cloud["mode"] = case
    cloud_file.write_text(json.dumps(cloud))
    files = [cloud_file, record, tofu / "terraform.tfstate", tofu / "machine.tf.json"]
    before = [path.read_bytes() for path in files]
    token = "other-project-token" if case == "wrong-token" else None

    code, stdout, stderr = asb("delete", machine_id, "--yes", token=token)
    assert code == 1, stdout + stderr
    assert expected in stderr
    assert [path.read_bytes() for path in files] == before


@pytest.mark.parametrize(
    "mode", ["partial-destroy", "timeout-destroy", "lost-destroy-state"]
)
def test_hetzner_delete_retries_after_incomplete_apply(ready_hetzner, mode):
    asb, cloud_file, _, machine_id = ready_hetzner
    record, tofu = _deletion_paths(cloud_file, machine_id)
    cloud = json.loads(cloud_file.read_text())
    cloud["mode"] = mode
    cloud_file.write_text(json.dumps(cloud))

    code, stdout, stderr = asb("delete", machine_id, "--yes")
    assert code == 1, stdout + stderr
    assert "Record preserved" in stderr
    if mode == "timeout-destroy":
        assert "OpenTofu apply timed out" in stderr
    assert record.is_file()
    assert (tofu / "terraform.tfstate").is_file()
    cloud = json.loads(cloud_file.read_text())
    assert cloud["servers"] == cloud["primary_ips"] == []
    code, stdout, stderr = asb(
        "delete", machine_id, "--yes", token="other-project-token"
    )
    assert code == 1 and "Cannot verify absence" in stderr, stdout + stderr

    cloud["mode"] = "success"
    cloud_file.write_text(json.dumps(cloud))
    code, stdout, stderr = asb("delete", machine_id, "--yes")
    assert code == 0, stdout + stderr
    assert "Server      914 · missing" in stdout
    cloud = json.loads(cloud_file.read_text())
    assert cloud["destroyed"] == [
        ["hcloud_server.machine", "914"],
        ["hcloud_firewall.ssh", "724"],
    ]
    assert not record.exists()


def test_hetzner_delete_reports_retained_primary_ip_and_preserves_state(ready_hetzner):
    asb, cloud_file, _, machine_id = ready_hetzner
    record, tofu = _deletion_paths(cloud_file, machine_id)
    cloud = json.loads(cloud_file.read_text())
    cloud["primary_ips"][0]["auto_delete"] = False
    cloud_file.write_text(json.dumps(cloud))

    code, stdout, stderr = asb("delete", machine_id, "--yes")
    assert code == 1, stdout + stderr
    assert "Primary IPV4  110 · retained" in stdout
    assert "Primary IPs still present: IPV4 110" in stderr
    assert "Hetzner project in the Console" in stderr
    assert record.is_file() and (tofu / "terraform.tfstate").is_file()
    cloud = json.loads(cloud_file.read_text())
    assert cloud["servers"] == cloud["firewalls"] == []
    assert [item["id"] for item in cloud["primary_ips"]] == [110]

    cloud["primary_ips"] = []
    cloud_file.write_text(json.dumps(cloud))
    code, stdout, stderr = asb("delete", machine_id, "--yes")
    assert code == 0, stdout + stderr
    assert "Removed the inventory record" in stdout
    assert not record.exists()


def test_hetzner_delete_forgets_missing_resources_with_the_verified_token(
    ready_hetzner,
):
    asb, cloud_file, _, machine_id = ready_hetzner
    record, _ = _deletion_paths(cloud_file, machine_id)
    cloud = json.loads(cloud_file.read_text())
    for key in ("servers", "firewalls", "primary_ips"):
        cloud[key] = []
    cloud_file.write_text(json.dumps(cloud))
    before = cloud_file.read_bytes()

    code, stdout, stderr = asb("delete", machine_id, "--plan")
    assert code == 0, stdout + stderr
    assert "Server      914 · missing" in stdout
    assert "Firewall    724 · missing" in stdout
    assert record.exists()
    code, stdout, stderr = asb("delete", machine_id, "--yes")
    assert code == 0, stdout + stderr
    assert "Removed the inventory record" in stdout
    assert not record.exists()
    assert cloud_file.read_bytes() == before


def test_hetzner_delete_rechecks_firewall_after_interactive_confirmation(ready_hetzner):
    asb, cloud_file, _, machine_id = ready_hetzner
    record, _ = _deletion_paths(cloud_file, machine_id)
    with asb.dashboard("delete", "sandbox", term="dumb") as terminal:
        terminal.wait_for("Permanently delete sandbox")
        cloud = json.loads(cloud_file.read_text())
        cloud["firewalls"][0]["applied_to"].append(
            {"type": "server", "server": {"id": 999}}
        )
        cloud_file.write_text(json.dumps(cloud))
        terminal.send(b"y\n")
        terminal.wait_for("Firewall 724 has unverified attachments", "Record preserved")
        assert terminal.process.wait(timeout=3) == 1
    assert record.exists()
    assert json.loads(cloud_file.read_text()) == cloud


@pytest.mark.parametrize("swapped_ipv6", [False, True])
def test_hetzner_delete_verifies_primary_ips_on_a_legacy_record(
    ready_hetzner, swapped_ipv6
):
    asb, cloud_file, _, machine_id = ready_hetzner
    record, _ = _deletion_paths(cloud_file, machine_id)
    legacy = json.loads(record.read_text())
    for key in ("primary_ip_ids", "project_token_digest", "deletion"):
        legacy["hetzner"].pop(key)
    record.write_text(json.dumps(legacy))
    if swapped_ipv6:
        cloud = json.loads(cloud_file.read_text())
        cloud["servers"][0]["public_net"]["ipv6"] = {
            "id": 555,
            "ip": "2001:db8:0:2::/64",
        }
        cloud_file.write_text(json.dumps(cloud))

    code, stdout, stderr = asb("create", "--resume", machine_id)
    assert code == 0, stdout + stderr
    assert not json.loads(record.read_text())["hetzner"]["primary_ip_ids"]

    code, stdout, stderr = asb("delete", machine_id, "--yes", token="rotated-token")
    if swapped_ipv6:
        assert code == 1 and "differ from the recorded addresses" in stderr
        assert record.exists()
        assert json.loads(cloud_file.read_text()) == cloud
        return
    assert code == 0, stdout + stderr
    assert "Primary IPV4  110" in stdout
    assert "Primary IPV6  112" in stdout
    assert not record.exists()


def test_hetzner_delete_holds_the_machine_lock_for_confirmation(ready_hetzner):
    asb, cloud_file, _, machine_id = ready_hetzner
    record, _ = _deletion_paths(cloud_file, machine_id)
    before = cloud_file.read_bytes()
    with record.with_suffix(".lock").open("a+") as held_lock:
        fcntl.flock(held_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        code, stdout, stderr = asb("delete", machine_id, "--yes")
        assert code == 1, stdout + stderr
        assert "Machine inventory is busy" in stderr
    assert record.is_file()
    assert cloud_file.read_bytes() == before


def test_hetzner_delete_preserves_the_firewall_of_an_unresolved_purchase(ready_hetzner):
    asb, cloud_file, _, machine_id = ready_hetzner
    record, tofu = _deletion_paths(cloud_file, machine_id)
    state_file = tofu / "terraform.tfstate"
    state = json.loads(state_file.read_text())
    state["values"]["root_module"]["resources"] = [
        item
        for item in state["values"]["root_module"]["resources"]
        if item["address"] == "hcloud_firewall.ssh"
    ]
    state_file.write_text(json.dumps(state))
    cloud = json.loads(cloud_file.read_text())
    cloud["servers"] = []
    cloud["primary_ips"] = []
    cloud["firewalls"][0]["applied_to"] = []
    cloud_file.write_text(json.dumps(cloud))
    pending = json.loads(record.read_text())
    pending.update(provider_id=None, step="intent")
    pending["hetzner"].update(purchase_state="applying", primary_ip_ids={})
    record.write_text(json.dumps(pending))

    code, stdout, stderr = asb("delete", machine_id, "--yes")
    assert code == 1, stdout + stderr
    assert "prior Hetzner purchase may still be unresolved" in stderr
    assert json.loads(cloud_file.read_text()) == cloud
    assert json.loads(record.read_text()) == pending
    assert json.loads(state_file.read_text()) == state


def test_status_checks_only_running_docker_guests(tmp_path, status_inventory):
    asb, _, docker, _ = status_inventory
    args = ("--project", str(docker.root), "status", docker.name, "--json")
    trace = tmp_path / "provider-requests"
    code, stdout, stderr = asb(*args)
    assert code == 0, stderr
    stopped = json.loads(stdout)
    assert stopped["openclaw"]["installed"] is None
    assert stopped["openclaw"]["gateway"] == "unknown"
    assert " exec" not in trace.read_text()
    assert " start " not in trace.read_text()

    fixture = tmp_path / "docker-status.json"
    container = json.loads(fixture.read_text())
    container["State"]["Status"] = "running"
    container["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    fixture.write_text(json.dumps(container))
    code, stdout, stderr = asb(*args)
    assert code == 0, stderr
    running = json.loads(stdout)
    assert running["openclaw"]["gateway"] == "healthy"
    assert running["readiness"] == stopped["readiness"]
    assert " exec" in trace.read_text()
    assert " start " not in trace.read_text()


def test_cpx02_driver_refuses_other_offers_before_purchase(
    tmp_path, subprocess_cloud, monkeypatch
):
    from disposable import create_cloud

    asb, cloud_file = subprocess_cloud
    for key, value in asb.environment.items():
        monkeypatch.setenv(key, value)
    executable = Path(sys.executable).with_name("asb")
    with pytest.raises(RuntimeError, match="Expected 1 GB CPX02"):
        create_cloud(executable, tmp_path, "oc-offer", cpx02=True)
    cloud = json.loads(cloud_file.read_text())
    assert cloud["servers"] == cloud["firewalls"] == []


def test_billable_driver_creates_and_deletes_simulated_guest(
    tmp_path, subprocess_cloud, monkeypatch, capsys
):
    from disposable import create_cloud, delete_disposable

    _, cloud_file = subprocess_cloud
    cloud = json.loads(cloud_file.read_text())
    cloud_file.write_text(json.dumps({**cloud, "mode": "success"}))
    for key, value in subprocess_cloud[0].environment.items():
        monkeypatch.setenv(key, value)
    executable = Path(sys.executable).with_name("asb")
    create_cloud(executable, tmp_path, "oc-fixture")
    assert len(json.loads(cloud_file.read_text())["servers"]) == 1
    cloud = json.loads(cloud_file.read_text())
    cloud_file.write_text(json.dumps({**cloud, "mode": "wrong-destroy-id"}))
    with pytest.raises(subprocess.CalledProcessError):
        delete_disposable(executable, tmp_path)
    error = capsys.readouterr().err
    assert "OpenTofu deletion plan differs" in error
    assert "uv run --locked asb machine" in error
    assert "provider=914" in error and "firewall=724" in error
    assert "110" in error and "112" in error
    machine_id = cloud["servers"][0]["labels"]["dev.asb.machine"]
    assert f"delete {machine_id} --yes" in error
    cloud_file.write_text(json.dumps(cloud))
    delete_disposable(executable, tmp_path)
    cloud = json.loads(cloud_file.read_text())
    assert cloud["servers"] == cloud["firewalls"] == []


@pytest.mark.parametrize("wrong_token", [False, True])
def test_billable_driver_recovers_lost_apply_response(
    tmp_path, subprocess_cloud, monkeypatch, wrong_token
):
    from disposable import cloud_project, create_cloud, delete_disposable

    asb, cloud_file = subprocess_cloud
    for key, value in asb.environment.items():
        monkeypatch.setenv(key, value)
    executable = Path(sys.executable).with_name("asb")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    project = cloud_project()
    assert project.stat().st_mode & 0o077 == 0
    with pytest.raises(pytest.fail.Exception, match="OpenTofu apply exited"):
        create_cloud(executable, project, "oc-interrupted")
    assert len(json.loads(cloud_file.read_text())["servers"]) == 1
    if wrong_token:
        monkeypatch.setenv("HCLOUD_TOKEN", "rotated-token")
        before = cloud_file.read_bytes()
        with pytest.raises(
            subprocess.CalledProcessError, match="Restore the HCLOUD_TOKEN"
        ):
            delete_disposable(executable, project)
        assert cloud_file.read_bytes() == before
        assert list((project / ".asb/machines").glob("*.json"))
        return
    delete_disposable(executable, project)
    cloud = json.loads(cloud_file.read_text())
    assert cloud["applies"] == 1
    assert cloud["servers"] == cloud["firewalls"] == cloud["primary_ips"] == []
    assert json.loads((tmp_path / "guest.json").read_text())["commands"] == []


@pytest.mark.parametrize(
    ("mode", "reason"),
    [
        ("apply-diagnostic", "connection reset by peer"),
        ("plan-diagnostic", "rate_limit_exceeded"),
        ("init-diagnostic", "Failed to install provider"),
    ],
)
def test_tofu_diagnostic_survives_in_status_without_secrets(
    subprocess_cloud, mode, reason
):
    asb, cloud_file = subprocess_cloud
    cloud = json.loads(cloud_file.read_text())
    cloud_file.write_text(json.dumps({**cloud, "mode": mode}))
    code, transcript, _ = asb(
        "create", "--backend", "hetzner", "--name", "sandbox", answers="\ny\n"
    )
    assert code == 1, transcript
    assert reason in transcript
    if mode == "apply-diagnostic":
        assert "Resume with:" in transcript
    else:
        assert "Review and confirm" in transcript
    code, stdout, stderr = asb("status", "sandbox", "--json")
    assert code == 0, stderr
    detail = json.loads(stdout)["setup_detail"]
    assert reason in detail
    if mode == "apply-diagnostic":
        assert "hcloud_server.machine" in detail
        assert "Server creation failed" in detail
    (record,) = (cloud_file.parent / ".asb/machines").glob("*.json")
    for secret in ("fixture-token", "private-value", "ignore-me", "secret.example"):
        assert secret not in transcript + stdout + stderr + record.read_text()
    assert len(json.loads(record.read_text())["error"]) < 600


def test_slow_list_clears_the_wait_before_showing_results(status_inventory):
    asb, cloud_file, docker, _ = status_inventory
    asb.environment.pop("CI", None)
    cloud_file.write_text(json.dumps({"delay": 0.9}))
    args = ("--project", str(docker.root), "ls")
    with asb.dashboard(*args, width=80, height=18) as terminal:
        terminal.wait_for("Checking machine power", "0:01")
        assert terminal.process.poll() is None
        terminal.wait_for("Machines", "Stopped", "Pending")
        assert terminal.process.wait(timeout=5) == 0
        before, results = terminal.output.split(b"Machines", 1)
        assert b"\x1b[2K" in before.rsplit(b"Checking machine power", 1)[-1]
        assert b"Checking machine power" not in results


def test_slow_doctor_clears_the_wait_before_a_failed_check(status_inventory):
    asb, cloud_file, _, hetzner = status_inventory
    asb.environment.pop("CI", None)
    cloud_file.write_text(json.dumps({"delay": 0.3}))
    args = ("--project", str(hetzner.root), "doctor", hetzner.id)
    with asb.dashboard(*args, width=152, height=44) as terminal:
        transcript = terminal.wait_for("FAIL", "Pending allocation", "needs setup")
        assert terminal.process.wait(timeout=5) == 1
        assert f"Checking readiness for {hetzner.name}" in transcript
        before, results = terminal.output.split(b"Readiness checks for", 1)
        assert b"\x1b[2K" in before.rsplit(b"Checking readiness", 1)[-1]
        assert b"Checking readiness" not in results


def test_interrupt_during_listing_restores_the_terminal(status_inventory):
    asb, cloud_file, docker, _ = status_inventory
    asb.environment.pop("CI", None)
    cloud_file.write_text(json.dumps({"delay": 10}))
    with asb.dashboard("--project", str(docker.root), "ls") as terminal:
        mode = termios.tcgetattr(terminal.master)
        terminal.wait_for("Checking machine power", timeout=3)
        terminal.process.send_signal(signal.SIGINT)
        code = terminal.process.wait(timeout=3)
        while select.select([terminal.master], [], [], 0)[0]:
            terminal.output.extend(os.read(terminal.master, 65536))
        assert code == 130
        tail = terminal.output.rsplit(b"Checking machine power", 1)[-1]
        assert b"\x1b[2K" in tail and b"\x1b[?25h" in tail
        assert termios.tcgetattr(terminal.master) == mode


@pytest.mark.parametrize("mode", ["fast", "ci", "redirected"])
def test_doctor_skips_animation_when_unneeded(status_inventory, mode):
    asb, cloud_file, _, hetzner = status_inventory
    asb.environment.pop("CI", None)
    if mode == "ci":
        asb.environment["CI"] = "true"
    if mode != "fast":
        cloud_file.write_text(json.dumps({"delay": 0.2}))
    args = ("--project", str(hetzner.root), "doctor", hetzner.id)
    with asb.dashboard(*args, capture_stdout=mode == "redirected") as terminal:
        terminal.wait_for("needs setup")
        stdout, _ = terminal.process.communicate(timeout=5)
        assert terminal.process.returncode == 1
        transcript = terminal.output + (stdout or b"")
        assert b"Readiness checks for" in transcript
        assert b"Checking readiness" not in transcript
        assert b"\x1b" not in transcript


def test_slow_list_clears_the_wait_before_a_provider_error(status_inventory):
    asb, cloud_file, docker, hetzner = status_inventory
    asb.environment.pop("CI", None)
    cloud_file.write_text(
        json.dumps({"delay": 0.3, "servers": [{"name": hetzner.name, "labels": {}}]})
    )
    later = json.loads(hetzner.path.read_text())
    later.update(name="zulu", id="e" * 32)
    hetzner.path.with_name(later["id"] + ".json").write_text(json.dumps(later))
    with asb.dashboard("--project", str(docker.root), "ls") as terminal:
        terminal.wait_for("Checking machine power", "ownership is ambiguous", "Stopped")
        assert terminal.process.wait(timeout=5) == 0
        before, after = terminal.output.split(b"ownership is ambiguous", 1)
        assert b"\x1b[2K" in before.rsplit(b"Checking machine power", 1)[-1]
        assert b"Checking machine power" in after


def test_slow_shell_connection_hands_input_and_exit_status_to_shell(ready_hetzner):
    asb, cloud, _, machine_id = ready_hetzner
    asb.environment.pop("CI", None)
    cloud.write_text(json.dumps({**json.loads(cloud.read_text()), "delay": 0.4}))
    with asb.dashboard("shell", machine_id, width=80, height=18) as terminal:
        terminal.wait_for("agent /home/agent sandbox")
        before, _ = terminal.output.split(b"agent /home/agent sandbox")
        assert b"Connecting to sandbox" in before
        tail = before.rsplit(b"Connecting to sandbox", 1)[-1]
        assert b"\x1b[2K" in tail and b"\x1b[?25h" in tail
        assert not select.select([terminal.master], [], [], 0.35)[0]
        terminal.send(b"exit 7\n")
        assert terminal.process.wait(timeout=5) == 7


def test_slow_docker_shell_clears_the_wait_before_start_confirmation(status_inventory):
    asb, cloud, docker, _ = status_inventory
    asb.environment.pop("CI", None)
    state = cloud.parent / "docker-status.json"
    state.write_text(json.dumps({**json.loads(state.read_text()), "delay": 0.4}))
    with asb.dashboard("--project", str(docker.root), "shell", docker.name) as terminal:
        terminal.wait_for("Start stopped and open a shell?", "▸ Cancel", frame=True)
        before, prompt = terminal.output.split(b"Start stopped and open a shell?", 1)
        assert b"Checking power for stopped" in before
        assert b"\x1b[2K" in before.rsplit(b"Checking power for stopped", 1)[-1]
        assert b"Checking power" not in prompt
        terminal.send(b"\r")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0


@pytest.fixture
def terminal_logs(status_inventory, docker_log_launcher):
    asb, cloud, docker, _ = status_inventory
    asb.environment.pop("CI", None)
    root = cloud.parent
    state = root / "docker-status.json"
    data = json.loads(state.read_text())
    data.update(State={"Status": "running"}, delay=0.4)
    state.write_text(json.dumps(data))
    simulation = Path(__file__).parent / "fixtures/hetzner/openclaw.py"
    shutil.copyfile(simulation, root / "openclaw.py")

    def logs(*options, ci=False, **kwargs):
        if ci:
            asb.environment["CI"] = "true"
        return asb.dashboard(
            "--project",
            str(docker.root),
            "logs",
            docker.name,
            *options,
            group="openclaw",
            **kwargs,
        )

    return logs, docker_log_launcher


def test_slow_log_snapshot_clears_the_wait_before_the_first_line(terminal_logs):
    logs, launcher = terminal_logs
    launcher.write_text("#!/bin/sh\necho 'first guest-only-secret'\n")
    with logs(width=80, height=18) as terminal:
        terminal.wait_for("first [redacted]")
        assert terminal.process.wait(timeout=5) == 0
        before, _ = terminal.output.split(b"first [redacted]")
        assert b"Fetching gateway logs" in before
        assert b"\x1b[2K" in before.rsplit(b"Fetching gateway logs", 1)[-1]
        assert b"guest-only-secret" not in terminal.output


def test_quiet_follow_clears_the_wait_and_streams_until_interrupt(
    terminal_logs, tmp_path
):
    logs, launcher = terminal_logs
    launcher.write_text(
        """#!/bin/sh
test "$*" = "logs --plain --follow" || exit 1
for i in $(seq 100); do
    if test -f "$HOME/continue"; then
        echo 'first guest-only-secret'
        exec sleep 5
    fi
    sleep 0.05
done
"""
    )
    with logs("--follow", width=152, height=44) as terminal:
        mode = termios.tcgetattr(terminal.master)
        terminal.wait_for("Fetching gateway logs")
        deadline = monotonic() + 2
        while b"\x1b[?25h" not in terminal.output and monotonic() < deadline:
            if select.select([terminal.master], [], [], 0.2)[0]:
                terminal.output.extend(os.read(terminal.master, 65536))
        assert b"\x1b[?25h" in terminal.output
        assert not select.select([terminal.master], [], [], 0.35)[0]
        (tmp_path / "continue").touch()
        terminal.wait_for("first [redacted]", timeout=2)
        assert terminal.process.poll() is None
        assert b"\0" not in terminal.output
        assert not select.select([terminal.master], [], [], 0.35)[0]
        terminal.process.send_signal(signal.SIGINT)
        assert terminal.process.wait(timeout=3) == 130
        assert termios.tcgetattr(terminal.master) == mode


def test_slow_log_failure_clears_the_wait_before_fallback(terminal_logs, tmp_path):
    logs, launcher = terminal_logs
    launcher.write_text("#!/bin/sh\nexit 1\n")
    startup = tmp_path / "services/openclaw/log/main/current"
    startup.parent.mkdir(parents=True)
    startup.write_text("bind failed guest-only-secret\n")
    with logs() as terminal:
        terminal.wait_for("bind failed [redacted]")
        assert terminal.process.wait(timeout=5) == 1
        before, fallback = terminal.output.split(b"Gateway logs unavailable.", 1)
        assert b"Fetching gateway logs" in before
        assert b"\x1b[2K" in before.rsplit(b"Fetching gateway logs", 1)[-1]
        assert b"\x1b" not in fallback
        assert b"guest-only-secret" not in terminal.output


@pytest.mark.parametrize("redirect", [True, False])
def test_slow_follow_skips_animation_in_pipes_and_ci(terminal_logs, redirect):
    logs, launcher = terminal_logs
    launcher.write_text("#!/bin/sh\necho 'first guest-only-secret'\n")
    with logs("--follow", capture_stdout=redirect, ci=not redirect) as terminal:
        if redirect:
            stdout, _ = terminal.process.communicate(timeout=5)
            assert stdout == b"first [redacted]\n"
            assert not select.select([terminal.master], [], [], 0)[0]
        else:
            terminal.wait_for("first [redacted]")
            assert terminal.process.wait(timeout=5) == 0
            assert terminal.output == b"first [redacted]\r\n"
        assert terminal.process.returncode == 0


@pytest.fixture
def docker_install(status_inventory):
    asb, cloud, docker, _ = status_inventory
    asb.environment.pop("CI", None)
    (docker.root / ".asb" / "inventory.json").write_text(
        json.dumps({"id": docker.inventory_id})
    )
    state = cloud.parent / "docker-status.json"
    data = json.loads(state.read_text())
    data["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    data["State"]["Status"] = "running"
    state.write_text(json.dumps(data))

    def install(*options, **kwargs):
        return asb.dashboard(
            "--project",
            str(docker.root),
            "install",
            docker.name,
            *options,
            group="openclaw",
            **kwargs,
        )

    return install


def test_explicit_docker_install_is_inline_and_exits_after_verification(
    tmp_path, docker_install
):
    gate = tmp_path / "hold-install"
    gate.touch()
    with docker_install("--version", "2026.11.12", width=80, height=18) as terminal:
        terminal.wait_for(
            "✓ Checking OpenClaw ownership",
            "✓ Checking the OpenClaw runtime",
            "Starting the OpenClaw gateway",
            "Waiting for gateway health",
            "0:01",
        )
        assert terminal.process.poll() is None
        assert b"private-credential" not in terminal.output
        gate.unlink()
        terminal.wait_for("✓ Verifying the OpenClaw gateway", "gateway is ready.")
        assert terminal.process.wait(timeout=5) == 0
        assert b"\x1b[?1049h" not in terminal.output
        assert b"\x1b[?25h" in terminal.output


def test_guided_docker_install_preserves_verified_steps_on_resize_and_interrupt(
    tmp_path, docker_install
):
    gate = tmp_path / "hold-install"
    gate.touch()
    with docker_install(width=152, height=44) as terminal:
        terminal.wait_for(
            "✓  Checking OpenClaw ownership",
            "Waiting for gateway health",
            "Ctrl+C",
            frame=True,
        )
        position = len(terminal.output)
        termios.tcsetwinsize(terminal.master, (18, 80))
        terminal.wait_for(
            "✓  Checking OpenClaw ownership", "Ctrl+C", from_byte=position, frame=True
        )
        terminal.wait_for("0:01")
        terminal.process.send_signal(signal.SIGINT)
        terminal.wait_for(
            "Last verified: Checking the OpenClaw runtime",
            "Remote work may continue.",
            "--version 2026.11.12",
        )
        assert b"private-credential" not in terminal.output
        gate.unlink()
        assert terminal.process.wait(timeout=5) == 130
        assert b"gateway is ready" not in terminal.output
        assert b"\x1b[?25h" in terminal.output
        assert b"\x1b[?1049l" in terminal.output
        assert termios.tcgetattr(terminal.master)[3] & termios.ECHO


def test_guided_verbose_install_clears_activity_and_hands_off_to_the_agent(
    ready_hetzner, tmp_path
):
    asb, _, guest, _ = ready_hetzner
    asb.environment.pop("CI", None)
    guest.write_text(
        json.dumps({**json.loads(guest.read_text()), "fresh_openclaw": True})
    )
    simulation = Path(__file__).parent / "fixtures/hetzner/openclaw.py"
    shutil.copyfile(simulation, tmp_path / "openclaw.py")
    runtime = tmp_path / "hold-runtime"
    service = tmp_path / "hold-start"
    runtime.touch()
    service.touch()
    with asb.dashboard(
        "install",
        "--version",
        "2026.11.12",
        "--verbose",
        group="openclaw",
        width=80,
        height=18,
    ) as terminal:
        terminal.wait_for(
            "Verified install-cli.sh checksum",
            "Installing runtime with npm",
            frame=True,
        )
        assert terminal.process.poll() is None
        runtime.unlink()
        frame = terminal.wait_for(
            "✓  Installing the OpenClaw runtime",
            "Starting the OpenClaw gateway",
            "Installing the systemd user service",
            frame=True,
        )
        assert "Installing runtime with npm" not in frame
        service.unlink()
        terminal.wait_for("✓  Verifying the OpenClaw gateway")
        terminal.wait_for(
            "sandbox · Hetzner",
            "OpenClaw gateway is ready",
            "OpenClaw 2026.11.12",
            "agent · loopback port 18789 · enabled at boot",
            "▸ Open agent shell",
            frame=True,
        )
        position = len(terminal.output)
        termios.tcsetwinsize(terminal.master, (44, 152))
        terminal.wait_for("▸ Open agent shell", frame=True, from_byte=position)
        terminal.send(b"\r")
        terminal.wait_for("agent /home/agent sandbox")
        assert terminal.output.index(b"\x1b[?1049l") < terminal.output.index(
            b"agent /home/"
        )
        assert termios.tcgetattr(terminal.master)[3] & termios.ECHO
        terminal.send(b"exit 7\n")
        assert terminal.process.wait(timeout=5) == 7
        assert b"private-credential" not in terminal.output
    assert asb("shell", "sandbox", input="exit\n")[0] == 0


def test_finish_after_initial_install_failure_leaves_exact_retry_in_scrollback(
    ready_hetzner, tmp_path
):
    asb, _, guest, _ = ready_hetzner
    asb.environment.pop("CI", None)
    state = json.loads(guest.read_text())
    state.update(fresh_openclaw=True)
    guest.write_text(json.dumps(state))
    simulation = Path(__file__).parent / "fixtures/hetzner/openclaw.py"
    shutil.copyfile(simulation, tmp_path / "openclaw.py")
    (tmp_path / "fail-installer").touch()
    with asb.dashboard(
        "install", "--version", "2026.11.12", group="openclaw"
    ) as terminal:
        terminal.wait_for("installer exited with 8", "[Esc] Finish", frame=True)
        position = len(terminal.output)
        terminal.click("[Esc] Finish")
        terminal.wait_for("Retry:", from_byte=position)
        assert terminal.process.wait(timeout=5) == 1
        scrollback = terminal.output.rsplit(b"\x1b[?1049l", 1)[-1]
        assert b"installer exited with 8" in scrollback
        assert scrollback.count(b"install sandbox --version 2026.11.12") == 1


def test_slow_boot_setup_failure_preserves_verified_access_and_redacts_credentials(
    ready_hetzner, tmp_path
):
    asb, _, guest, _ = ready_hetzner
    asb.environment.pop("CI", None)
    state = json.loads(guest.read_text())
    state.update(fail_linger=True, fresh_openclaw=True)
    guest.write_text(json.dumps(state))
    simulation = Path(__file__).parent / "fixtures/hetzner/openclaw.py"
    shutil.copyfile(simulation, tmp_path / "openclaw.py")
    gate = tmp_path / "hold-linger"
    gate.touch()
    with asb.dashboard(
        "install", "sandbox", "--version", "2026.11.12", group="openclaw"
    ) as terminal:
        terminal.wait_for("✓ Checking OpenClaw ownership", "at boot", "0:01")
        code, stdout, stderr = asb("status", "sandbox", "--json")
        assert code == 0, stderr
        detail = json.loads(stdout)["openclaw"]["detail"]
        assert "still running" in detail and "requested 2026.11.12" in detail
        gate.unlink()
        terminal.wait_for("✗ Enabling the agent user manager", "Retry:")
        assert terminal.process.wait(timeout=5) == 1
        assert b"private-credential" not in terminal.output
        assert b"gateway is ready" not in terminal.output
        assert b"\x1b[?25h" in terminal.output

    code, stdout, stderr = asb("status", "sandbox", "--json")
    assert code == 0, stderr
    assert "interrupted" in json.loads(stdout)["openclaw"]["detail"]


def test_text_install_has_plain_progress_and_no_screen(docker_install):
    with docker_install(term="dumb") as terminal:
        terminal.wait_for(
            "Completed: Verifying the OpenClaw gateway", "gateway is ready."
        )
        assert terminal.process.wait(timeout=5) == 0
        assert b"\x1b" not in terminal.output


def test_redirected_install_result_is_separate_from_plain_progress(docker_install):
    with docker_install("--version", "2026.11.12", capture_stdout=True) as terminal:
        terminal.wait_for("Completed: Verifying the OpenClaw gateway")
        stdout, _ = terminal.process.communicate(timeout=5)
        assert terminal.process.returncode == 0
        assert len(stdout.splitlines()) == 1
        assert b"gateway is ready" in stdout
        assert b"gateway is ready" not in terminal.output
        assert b"\x1b" not in terminal.output + stdout


def test_short_ready_menu_waits_for_visible_target_before_handoff(docker_install):
    with docker_install(width=80, height=8) as terminal:
        terminal.wait_for("Resize", "[Esc] Finish", frame=True)
        position = len(terminal.output)
        terminal.send(b"\r")
        terminal.wait_for("Resize", from_byte=position, frame=True)
        termios.tcsetwinsize(terminal.master, (18, 80))
        terminal.wait_for("stopped · Docker", "▸ Open agent shell", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0


def test_guided_docker_result_waits_for_fresh_input_and_finishes(
    tmp_path, docker_install
):
    gate = tmp_path / "hold-install"
    gate.touch()
    with docker_install(width=80, height=18) as terminal:
        terminal.wait_for("Waiting for gateway health", frame=True)
        terminal.send(b"\r")
        gate.unlink()
        terminal.wait_for("✓  Verifying the OpenClaw gateway")
        frame = terminal.wait_for(
            "OpenClaw gateway is ready",
            "stopped · Docker",
            "OpenClaw 2026.11.12",
            "agent · loopback port 18789 · enabled at boot",
            "▸ Open agent shell",
            "View logs",
            "[Esc] Finish",
            frame=True,
        )
        assert frame.count("Finish") == 1
        assert "stopped is ready" not in frame
        position = len(terminal.output)
        termios.tcsetwinsize(terminal.master, (44, 152))
        terminal.wait_for("▸ Open agent shell", frame=True, from_byte=position)
        terminal.send(b"\x1b")
        terminal.wait_for("stopped OpenClaw gateway is ready.")
        assert terminal.process.wait(timeout=5) == 0
        assert terminal.output.count(b"\x1b[?1049h") == 1
        assert termios.tcgetattr(terminal.master)[3] & termios.ECHO


def test_guided_failure_never_offers_gateway_actions(tmp_path, docker_install):
    state = tmp_path / "docker-status.json"
    state.write_text(
        json.dumps({**json.loads(state.read_text()), "failed_gateway": True})
    )
    with docker_install(width=80, height=18) as terminal:
        terminal.wait_for("Gateway health check failed", "Inspect logs:", "Retry:")
        assert terminal.process.wait(timeout=5) == 1
        assert b"Open agent shell" not in terminal.output
        assert b"gateway is ready" not in terminal.output
        assert termios.tcgetattr(terminal.master)[3] & termios.ECHO


def test_guided_docker_logs_return_after_the_snapshot(
    tmp_path, docker_install, docker_log_launcher
):
    simulation = Path(__file__).parent / "fixtures/hetzner/openclaw.py"
    shutil.copyfile(simulation, tmp_path / "openclaw.py")
    docker_log_launcher.write_text(
        '#!/bin/sh\ncase "$*" in *--follow*) exit 42;; esac\n'
        "echo 'recent entry guest-only-secret'\n"
    )
    with docker_install(width=152, height=44) as terminal:
        terminal.wait_for("▸ Open agent shell", "View logs", frame=True)
        terminal.click("View logs")
        terminal.wait_for("recent entry [redacted]", timeout=5)
        assert terminal.process.wait(timeout=5) == 0
        assert b"guest-only-secret" not in terminal.output
        assert terminal.output.index(b"\x1b[?1049l") < terminal.output.index(
            b"recent entry"
        )
        assert termios.tcgetattr(terminal.master)[3] & termios.ECHO
    with docker_install("--version", "2026.11.12") as retry:
        retry.wait_for("gateway is ready.")
        assert retry.process.wait(timeout=5) == 0


def test_approve_start_before_discovery_and_cancel_without_install(
    tmp_path, docker_install
):
    state = tmp_path / "docker-status.json"
    data = json.loads(state.read_text())
    data.update(State={"Status": "exited"}, fresh=True)
    state.write_text(json.dumps(data))
    (tmp_path / "npm.json").write_text(
        json.dumps(
            {"dist-tags": {"latest": "2026.11.12"}, "versions": {"2026.11.12": {}}}
        )
    )
    with docker_install(width=80, height=7) as terminal:
        terminal.wait_for("Resize", "[Esc] Cancel", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    with docker_install(width=80, height=18) as terminal:
        terminal.wait_for("▸ Cancel", "inspect", "leaves it running", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    assert json.loads(state.read_text())["State"]["Status"] == "exited"
    assert " exec" not in (tmp_path / "provider-requests").read_text()
    with docker_install(width=80, height=18) as terminal:
        terminal.wait_for("▸ Cancel", frame=True)
        terminal.send(b"\x1b[B\r")
        terminal.wait_for("✓  Starting", "✓  Checking OpenClaw ownership")
        terminal.wait_for("Fetching OpenClaw releases")
        terminal.wait_for("▸ 2026.11.12 · Latest stable", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
        assert b"Recording the requested" not in terminal.output
        assert terminal.output.count(b"\x1b[?1049h") == 1
        assert b"\x1b[?1049l" in terminal.output
        assert termios.tcgetattr(terminal.master)[3] & termios.ECHO
    assert json.loads(state.read_text())["State"]["Status"] == "running"


def test_ci_terminal_selects_machine_for_explicit_version_in_plain_text(
    status_inventory, docker_install
):
    asb, _, docker, _ = status_inventory
    asb.environment["CI"] = "true"
    copy = json.loads(docker.path.read_text())
    copy.update(name="zulu", id="e" * 32)
    docker.path.with_name(copy["id"] + ".json").write_text(json.dumps(copy))
    with asb.dashboard(
        "--project",
        str(docker.root),
        "install",
        "--version",
        "2026.11.12",
        group="openclaw",
    ) as terminal:
        terminal.wait_for("1. stopped", "2. zulu", "Machine")
        terminal.send(b"1\n")
        terminal.wait_for("gateway is ready.")
        assert terminal.process.wait(timeout=5) == 0
        assert b"\x1b" not in terminal.output


def test_offline_picker_accepts_a_pasted_release_after_resize(
    tmp_path, status_inventory, docker_install
):
    asb, _, docker, _ = status_inventory
    state = tmp_path / "docker-status.json"
    state.write_text(json.dumps({**json.loads(state.read_text()), "fresh": True}))
    with asb.dashboard(
        "--project", str(docker.root), "install", group="openclaw", width=152, height=44
    ) as terminal:
        terminal.wait_for("Could not fetch", "▸ Retry", frame=True)
        position = len(terminal.output)
        termios.tcsetwinsize(terminal.master, (18, 80))
        terminal.wait_for("Enter an exact version", frame=True, from_byte=position)
        terminal.click("Enter an exact version")
        terminal.wait_for("Exact OpenClaw version", frame=True)
        (tmp_path / "npm.json").write_text(
            json.dumps(
                {"dist-tags": {"latest": "2026.11.12"}, "versions": {"2026.11.12": {}}}
            )
        )
        terminal.send(b"\x1b")
        terminal.wait_for("▸ Retry", frame=True)
        terminal.click("Enter an exact version")
        terminal.wait_for("Exact OpenClaw version", frame=True)
        terminal.send(b"x\r")
        terminal.wait_for("Enter an exact release", frame=True)
        terminal.send(b"\x7f\x1b[200~2026.11.12\n\x1b[201~")
        terminal.wait_for("Exact OpenClaw version", "2026.11.12", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Recording the requested OpenClaw release 2026.11.12")
        terminal.wait_for("✓  Verifying the OpenClaw gateway")
        assert b"\x1b[?2004l" in terminal.output
        assert b"Choose a machine" not in terminal.output
        terminal.wait_for("▸ Open agent shell", frame=True)
        terminal.send(b"\x1b[B\x1b[B")
        terminal.wait_for("▸ [Esc] Finish", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("stopped OpenClaw gateway is ready.")
        assert terminal.process.wait(timeout=5) == 0
        assert terminal.output.count(b"\x1b[?1049h") == 1
