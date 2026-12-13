import json
import shlex

import pytest
from typer.testing import CliRunner

from asb.cli import app

runner = CliRunner()


def test_openclaw_without_command_points_to_gateway_install_help():
    result = runner.invoke(app, ["openclaw"])

    assert result.exit_code == 2
    assert "openclaw install --help" in result.stderr
    assert "create a machine" not in result.stderr


def test_openclaw_is_a_separate_command_for_a_recorded_machine(tmp_path):
    help_result = runner.invoke(app, ["openclaw", "--help"])
    assert help_result.exit_code == 0
    assert "install" in help_result.stdout
    assert "status" in help_result.stdout

    result = runner.invoke(
        app, ["openclaw", "--project", str(tmp_path), "install", "sandbox"]
    )
    assert result.exit_code == 1
    assert "No unique recorded machine matches 'sandbox'." in result.stderr


def test_gateway_install_failure_preserves_host_status_and_retry_recovers(
    tmp_path, monkeypatch
):
    from io import BytesIO
    from subprocess import CompletedProcess
    from urllib import request

    from asb.hetzner_guest import GuestSSH
    from asb.machine import HETZNER_IMAGE, HetznerAllocation, Inventory, MachineRecord

    public_key = (
        "ssh-ed25519 "
        "AAAAC3NzaC1lZDI1NTE5AAAAIAABAgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4f"
    )
    key_path = tmp_path / "operator.pub"
    key_path.write_text(public_key)
    key_path.with_suffix("").touch()

    def make_record(machine_id, inventory_id):
        return MachineRecord(
            id=machine_id,
            name="sandbox",
            context="team-workbench",
            daemon_id=None,
            endpoint=None,
            inventory_id=inventory_id,
            root=tmp_path,
            backend="hetzner",
            provider_id="711",
            step="allocated",
            image=HETZNER_IMAGE,
            hetzner=HetznerAllocation(
                location="fsn1",
                server_type="cax11",
                architecture="arm",
                currency="EUR",
                server_monthly="10.00",
                ipv4_monthly="0.60",
                ipv6_monthly="0.00",
                ipv4_enabled=True,
                ipv6_enabled=False,
                ssh_public_key_path=str(key_path),
                ssh_key_fingerprint="fixture",
                firewall_id="7111",
                address="192.0.2.19",
                purchase_state="allocated",
                host_public_key=public_key,
                host_verified_at="2026-12-10T12:00:00+00:00",
            ),
        )

    with Inventory(tmp_path).reserve("sandbox", make_record) as record:
        initial_inventory = record.path.read_bytes()
    labels = {"dev.asb.inventory": record.inventory_id, "dev.asb.machine": record.id}
    server = {
        "id": 711,
        "name": record.name,
        "labels": labels,
        "status": "running",
        "location": {"name": "fsn1"},
        "server_type": {"name": "cax11", "architecture": "arm"},
        "image": {"name": HETZNER_IMAGE},
        "public_net": {
            "ipv4": {"ip": "192.0.2.19"},
            "ipv6": None,
            "firewalls": [{"id": 7111, "status": "applied"}],
        },
    }
    firewall = {
        "id": 7111,
        "name": f"asb-{record.id}-ssh",
        "labels": labels,
        "rules": [
            {
                "direction": "in",
                "protocol": "tcp",
                "port": "22",
                "source_ips": ["0.0.0.0/0"],
            }
        ],
    }

    def provider(req, *, timeout):
        assert req.get_header("Authorization") == "Bearer simulated-token"
        assert req.get_method() == "GET"
        resource = req.full_url.split("?")[0].split("/")[-1]
        response = {"servers": [server], "firewalls": [firewall]}
        return BytesIO(
            json.dumps(
                {
                    resource: response[resource],
                    "meta": {"pagination": {"next_page": None}},
                }
            ).encode()
        )

    monkeypatch.setenv("HCLOUD_TOKEN", "simulated-token")
    monkeypatch.setattr(request, "urlopen", provider)

    fail_activation = True
    active = False
    installs = 0

    def guest(ssh, user, command, *, timeout=30):
        nonlocal installs, active
        assert ssh.address == "192.0.2.19"
        assert ssh.host_public_key == public_key
        operation = shlex.split(command)[-1]
        if operation == "install":
            assert user == "agent"
            installs += 1
        elif operation == "agent":
            assert user == "admin"
            assert "enable-linger" in command
        elif operation == "activate":
            assert user == "agent"
            if fail_activation:
                return CompletedProcess(
                    command, 1, "", "Gateway service failed to start."
                )
            active = True
        elif operation == "observe":
            assert user == "agent"
            detail = "OpenClaw 2026.11.12 · Node v24.22.1 · agent · loopback"
            response = {
                "name": "OpenClaw gateway",
                "passed": active if installs else None,
                "detail": detail if active else "Gateway service is inactive.",
            }
            return CompletedProcess(command, 0, json.dumps(response), "")
        else:
            pytest.fail(f"Unexpected guest operation {operation!r}")
        return CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(GuestSSH, "run", guest)

    base = ["openclaw", "--project", str(tmp_path)]
    before = runner.invoke(app, [*base, "status", record.id, "--json"])
    assert before.exit_code == 0, before.output
    assert json.loads(before.stdout)["passed"] is None

    failed = runner.invoke(app, [*base, "install", "sandbox"])
    assert failed.exit_code == 1, repr(failed.exception)
    assert "Gateway service failed to start." in failed.stderr
    assert record.path.read_bytes() == initial_inventory
    current = runner.invoke(app, [*base, "status", "sandbox", "--json"])
    assert current.exit_code == 0, repr(current.exception)
    assert json.loads(current.stdout)["passed"] is False

    fail_activation = False
    recovered = runner.invoke(app, [*base, "install", record.id])
    assert recovered.exit_code == 0, repr(recovered.exception)
    assert "OpenClaw gateway is ready" in recovered.stdout
    current = runner.invoke(app, [*base, "status", "sandbox", "--json"])
    assert current.exit_code == 0, repr(current.exception)
    assert json.loads(current.stdout)["passed"] is True
    assert json.loads(current.stdout)["detail"].startswith("OpenClaw 2026.11.12")
    assert record.path.read_bytes() == initial_inventory
    assert installs == 2
