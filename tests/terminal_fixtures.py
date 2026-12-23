"""Run ASB in a terminal against simulated cloud and Docker providers."""

import errno
import fcntl
import json
import os
import pty
import select
import shutil
import struct
import subprocess
import sys
import termios
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

import pytest
from pty_terminal import Terminal

from asb import machine, machine_cli


def update_readiness(record, readiness, *, checked_at="2026-01-01T10:00:00+00:00"):
    saved = json.loads(record.path.read_text())
    saved.update(readiness=readiness, checked_at=checked_at)
    record.path.write_text(json.dumps(saved))


def recovery_id(root):
    [record] = (root / ".asb/machines").glob("*.json")
    return f"{json.loads(record.read_text())['inventory_id']}:{record.stem}"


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
        "BROWSER": "/usr/bin/false %s",
        "ASB_REAL_SSH": ssh,
        "PYTHONPATH": os.pathsep.join((str(fixture_files), str(Path(__file__).parent))),
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "HCLOUD_TOKEN": "fixture-token",
        "COLUMNS": "120",
        "NO_COLOR": "1",
        "TERM": "dumb",
        "SSH_AUTH_SOCK": str(tmp_path / "ambient agent.sock"),
    }

    def asb(*args, answers=None, input=None, token=None, project_label=None, path=None):
        # Rich needs both dimensions to honor COLUMNS on a forced dumb terminal.
        command_env = {**env, "LINES": "25"}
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
                replies = []
                if "create" in args:
                    replies = answers.splitlines(keepends=True)
                else:
                    os.write(terminal, answers.encode())
                prompt_start = 0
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
                    if replies and any(
                        prompt in transcript[prompt_start:]
                        for prompt in (
                            b"Review this offer? [Y/n]:",
                            b"Choose an SSH key (number, b to go back, q to cancel)",
                            b"Create machine? (y/N, b to go back, n to cancel):",
                        )
                    ):
                        os.write(terminal, replies.pop(0).encode())
                        prompt_start = len(transcript)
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
        entry_point=(sys.executable, "-m", "asb"),
        cwd=tmp_path,
        width=118,
        height=25,
        term="xterm-256color",
        mouse=True,
        prior_output=b"",
        capture_stdout=False,
        capture_stderr=False,
    ):
        master, child = pty.openpty()
        fcntl.ioctl(child, termios.TIOCSWINSZ, struct.pack("HHHH", height, width, 0, 0))
        if prior_output:
            os.write(child, prior_output)
        with subprocess.Popen(
            [*entry_point, *([group] if group else []), *args],
            cwd=cwd,
            env={**env, "TERM": term, "ASB_MOUSE": "1" if mouse else "0"},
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
    (project / ".asb" / "inventory.json").write_text(
        json.dumps({"id": docker.inventory_id, "version": 1})
    )
    for record in (docker, hetzner):
        persisted = asdict(record)
        del persisted["root"]
        record.path.write_text(json.dumps(persisted))
    docker_bin = tmp_path / "docker"
    fixture = Path(__file__).parent / "fixtures" / "docker_status.py"
    # The Docker stub doesn't need the Hetzner sitecustomize hooks on every call.
    docker_bin.write_text(f"#!{sys.executable} -S\n" + fixture.read_text())
    docker_bin.chmod(0o700)
    docker_state = {
        "Id": docker.provider_id,
        "HostConfig": {},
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


@pytest.fixture(params=["machine", "inventory"])
def replace_target(request):
    """Replace the selected machine or the project that owns it."""

    def replace(record):
        replacement = "f" * 32
        if request.param == "machine":
            data = json.loads(record.path.read_text())
            record.path.unlink()
            record.path.with_name(f"{replacement}.json").write_text(
                json.dumps({**data, "id": replacement})
            )
        else:
            (record.root / ".asb/inventory.json").write_text(
                json.dumps({"id": replacement, "version": 1})
            )

    return replace
