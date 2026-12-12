import errno
import io
import json
import os
import pty
import select
import subprocess
import sys
from pathlib import Path
from urllib import request

import pytest
from typer.testing import CliRunner

from asb import machine_cli
from asb.cli import app

runner = CliRunner()


@pytest.fixture
def catalog(monkeypatch, tmp_path):
    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    monkeypatch.setenv("HCLOUD_TOKEN", "simulated-token")
    monkeypatch.setenv("HCLOUD_PROJECT", "team-workbench")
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


def simulate_catalog(monkeypatch, catalog, *, change_after_review=False):
    paths = []

    def simulate_provider(req, *, timeout):
        path = req.full_url.removeprefix("https://api.hetzner.cloud/v1")
        assert req.get_method() == "GET"
        assert req.get_header("Authorization") == "Bearer simulated-token"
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
        "team-workbench",
        "HCLOUD_PROJECT",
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
    assert result.stdout.count("Purchase this VPS?") == 2
    assert "Cancelled." in result.stdout
    assert paths == list(catalog) * 2
    assert not (tmp_path / ".asb").exists()


@pytest.fixture
def subprocess_cloud(tmp_path, catalog):
    fixture_files = Path(__file__).parent / "fixtures" / "hetzner"
    for binary, fixture in (("tofu", "tofu"), ("ssh", "ssh"), ("ssh-keyscan", "ssh")):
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
    (tmp_path / "catalog.json").write_text(json.dumps(catalog))
    env = {
        **os.environ,
        "ASB_HETZNER_FIXTURE": str(tmp_path),
        "PYTHONPATH": str(fixture_files),
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "HCLOUD_TOKEN": "fixture-token",
        "COLUMNS": "120",
        "NO_COLOR": "1",
        "TERM": "dumb",
    }

    def asb(*args, answers=None):
        command = [sys.executable, "-m", "asb", "machine", *args]
        if answers is None:
            result = subprocess.run(
                command,
                cwd=tmp_path,
                env=env,
                text=True,
                capture_output=True,
                timeout=15,
            )
            return result.returncode, result.stdout, result.stderr

        terminal, child = pty.openpty()
        transcript = b""
        with subprocess.Popen(
            command, cwd=tmp_path, env=env, stdin=child, stdout=child, stderr=child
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

    return asb, cloud_file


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
    assert f"machine create --resume {machine_id}" in stderr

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
    assert resume_line.endswith(f"asb machine create --resume {machine_id}")
    code, stdout, stderr = asb("status", "sandbox", "--json")
    assert code == 0, stderr
    incomplete = json.loads(stdout)
    assert incomplete["provider_id"] == "914"
    assert incomplete["setup_step"] == "baseline"
    assert incomplete["readiness"] == "failed"
    assert failure in incomplete["setup_detail"]

    previous = json.loads(guest.read_text())
    guest.write_text(json.dumps({**previous, "furnish_error": None}))
    code, stdout, stderr = asb("create", "--resume", "sandbox", "--verbose")
    assert code == 0, stdout + stderr
    assert "914" in stdout
    assert "Host ready" in stdout
    assert "Agent environment ready" in stdout
    assert "Reboot pending" in stdout
    assert "yq 4.52.2 installed." in stderr

    code, stdout, stderr = asb("create", "--resume", "sandbox")
    assert code == 0, stdout + stderr
    assert "Agent environment ready" in stdout
    assert "Install agent tools" not in stderr
    assert json.loads(guest.read_text())["commands"] == [
        "keyscan",
        "observe",
        "observe",
        "observe",
        "admin-policy",
        "agent-policy",
        "agent-readiness",
        "agent-dependencies",
        "agent-install",
        "observe",
        "admin-policy",
        "agent-policy",
        "agent-readiness",
        "agent-dependencies",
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
    assert status["provider_id"] == "914"
    assert status["state"] == "running"
    assert status["setup_step"] == "ready"
    assert status["readiness"] == "ready"
    assert status["checked_at"] is not None
    assert json.loads(cloud_file.read_text()) == cloud
    for path in (tmp_path / ".asb").rglob("*"):
        if path.is_file():
            assert b"fixture-token" not in path.read_bytes()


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
    assert transcript.count("Purchase this VPS?") == 2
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
        assert "Resume with:" in stderr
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
    assert transcript.count("Purchase this VPS?") == 2
    assert "Cancelled." in transcript
    assert json.loads(cloud_file.read_text()) == cloud


def test_first_boot_failure_preserves_the_pinned_allocation(tmp_path, subprocess_cloud):
    asb, cloud_file = subprocess_cloud
    cloud = json.loads(cloud_file.read_text())
    cloud["mode"] = "success"
    cloud_file.write_text(json.dumps(cloud))
    code, transcript, _ = asb(
        "create", "--backend", "hetzner", "--name", "sandbox", answers="\ny\n"
    )
    assert code == 0, transcript
    assert "--host-key-console host-key.txt" in transcript
    cloud = json.loads(cloud_file.read_text())
    machine_id = cloud["servers"][0]["labels"]["dev.asb.machine"]
    code, stdout, stderr = asb("create", "--resume", machine_id)
    assert code == 1, stdout + stderr
    assert "--host-key-console host-key.txt" in stderr
    guest = tmp_path / "guest.json"
    guest.write_text(json.dumps({"mode": "failed", "commands": []}))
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
    assert json.loads(cloud_file.read_text()) == cloud
