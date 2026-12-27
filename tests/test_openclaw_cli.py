import json
import shlex

import pytest
from rich.text import Text
from simulated_guest import benchmark_content, benchmark_response, model_memory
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
    assert "status" not in help_result.stdout
    assert runner.invoke(app, ["openclaw", "status", "sandbox"]).exit_code == 2

    result = runner.invoke(
        app, ["openclaw", "--project", str(tmp_path), "install", "sandbox"]
    )
    assert result.exit_code == 1
    assert "No unique recorded machine matches 'sandbox'." in result.stderr


@pytest.fixture
def verified_machine(tmp_path, monkeypatch):
    from io import BytesIO
    from urllib import request

    from asb import doctor_benchmark
    from asb.machine import HETZNER_IMAGE, HetznerAllocation, Inventory, MachineRecord

    def scan(ssh, data, rules):
        return doctor_benchmark.parse_scan(json.dumps(benchmark_response()), rules)

    monkeypatch.setattr(doctor_benchmark, "load_content", benchmark_content)
    monkeypatch.setattr(doctor_benchmark, "evaluate", scan)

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
                ssh_key_fingerprint="SHA256:ZkAslGjFiUHdGf/WUL8rQvkib4PTvQatUV0OUQSncCA",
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

    return record, initial_inventory, public_key


def test_gateway_install_failure_preserves_host_status_and_retry_recovers(
    tmp_path, monkeypatch, verified_machine
):
    from subprocess import CompletedProcess

    from asb.hetzner_guest import GuestSSH

    record, initial_inventory, public_key = verified_machine
    fail_activation = True
    active = False
    installs = 0

    def guest(ssh, user, command, *, timeout=30, output=None):
        nonlocal installs, active
        assert ssh.address == "192.0.2.19"
        assert ssh.host_public_key == public_key
        operation = shlex.split(command)[3] if user == "agent" else "agent"
        if operation == "preflight":
            assert user == "agent"
            response = {"version": "2026.11.12" if installs else None}
            return CompletedProcess(command, 0, json.dumps(response), "")
        elif operation == "prepare":
            assert user == "agent"
        elif operation == "agent":
            assert user == "admin"
            assert "enable-linger" in command
        elif operation == "install":
            installs += 1
            output("asb:start-service")
            assert user == "agent"
            if fail_activation:
                return CompletedProcess(
                    command, 1, "", "Gateway service failed to start."
                )
            active = True
        elif operation in ("codex-setup", "signal-channel"):
            return CompletedProcess(command, 0, "skip", "")
        elif operation == "model-status":
            response = dict(installation="absent", service="absent", selected=False)
            return CompletedProcess(command, 0, json.dumps(response), "")
        elif operation in ("observe", "status"):
            assert user == "agent"
            detail = "OpenClaw 2026.11.12 · Node v24.22.1 · agent · loopback"
            response = {
                "installed": bool(installs),
                "version": "2026.11.12" if installs else None,
                "passed": active if installs else None,
                "detail": detail if active else "Gateway service is inactive.",
            }
            return CompletedProcess(command, 0, json.dumps(response), "")
        else:
            pytest.fail(f"Unexpected guest operation {operation!r}")
        return CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(GuestSSH, "run", guest)

    base = ["openclaw", "--project", str(tmp_path)]
    status = ["machine", "--project", str(tmp_path), "status", record.id, "--json"]
    before = runner.invoke(app, status)
    assert before.exit_code == 0, before.output
    assert json.loads(before.stdout)["openclaw"]["installed"] is False

    failed = runner.invoke(
        app, [*base, "install", "sandbox", "--version", "2026.11.12"]
    )
    assert failed.exit_code == 1, repr(failed.exception)
    assert "Gateway service failed to start." in failed.stderr
    assert "Starting the OpenClaw gateway…" in failed.stderr
    assert "Completed: Checking OpenClaw ownership" in failed.stderr
    assert "Starting the OpenClaw gateway: Gateway service failed" in failed.stderr
    assert (
        f"openclaw --project {shlex.quote(str(tmp_path))}"
        f" logs {record.inventory_id}:{record.id}" in failed.stderr
    )
    assert (
        f"openclaw --project {shlex.quote(str(tmp_path))}"
        f" install {record.inventory_id}:{record.id}"
        " --version 2026.11.12" in failed.stderr
    )
    assert record.path.read_bytes() == initial_inventory
    current = runner.invoke(app, status)
    assert current.exit_code == 0, repr(current.exception)
    assert json.loads(current.stdout)["openclaw"]["gateway"] == "unhealthy"

    fail_activation = False
    recovered = runner.invoke(app, [*base, "install", record.id])
    assert recovered.exit_code == 0, repr(recovered.exception)
    assert "OpenClaw gateway is ready" in recovered.stdout
    current = runner.invoke(app, status)
    assert current.exit_code == 0, repr(current.exception)
    assert json.loads(current.stdout)["openclaw"]["gateway"] == "healthy"
    assert json.loads(current.stdout)["openclaw"]["version"] == "2026.11.12"
    assert record.path.read_bytes() == initial_inventory
    assert installs == 2


@pytest.fixture
def simulated_agent(tmp_path, monkeypatch, openclaw_guest):
    import subprocess

    from simulated_guest import doctor_response

    from asb.hetzner_guest import GuestSSH

    def guest(ssh, user, command, *, timeout=30, output=None):
        if (response := doctor_response(command)) is not None:
            return subprocess.CompletedProcess(command, 0, json.dumps(response), "")
        if "$(hostname)" in command or command.startswith("/bin/bash --login"):
            return subprocess.CompletedProcess(command, 0, "", "")
        if command.endswith("observe /var/lib/asb/first-boot"):
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps(
                    dict(state="completed", detail="Ready", reboot_pending=False)
                ),
                "",
            )
        if user == "admin":
            assert command.endswith("loginctl enable-linger agent")
            if (tmp_path / "interrupt-boot").exists():
                raise KeyboardInterrupt
            (tmp_path / "linger").touch()
            if (tmp_path / "change-during-boot").exists():
                (tmp_path / ".openclaw/.asb-managed").write_text("requested 2026.1.1")
            return subprocess.CompletedProcess(command, 0, "", "")
        assert user == "agent"
        if command == "true":
            return subprocess.CompletedProcess(command, 0, "", "")
        return openclaw_guest(command, output)

    monkeypatch.setattr(GuestSSH, "run", guest)
    return tmp_path


def test_install_preserves_independent_openclaw(verified_machine, simulated_agent):
    record, _, _ = verified_machine
    config = simulated_agent / ".openclaw/openclaw.json"
    config.parent.mkdir()
    config.write_text('{"existing":true}')
    result = runner.invoke(
        app, ["openclaw", "--project", str(record.root), "install", record.id]
    )
    assert result.exit_code == 1
    assert "independent" in result.stderr
    assert config.read_text() == '{"existing":true}'
    assert not (simulated_agent / "linger").exists()


@pytest.fixture
def codex_install(verified_machine, simulated_agent, codex_catalog):
    record, _, _ = verified_machine
    (simulated_agent / "codex-login").write_text("Logged in using ChatGPT\n")
    command = ["oc", "-p", str(record.root), "install", record.name]

    def install(*extra):
        result = runner.invoke(app, [*command, "--version", "2026.12.15", *extra])
        assert result.exit_code == 0, result.output
        assert "OpenClaw gateway is ready" in result.stdout
        assert len(result.stdout.splitlines()) == 1
        assert "guest-local-secret" not in result.output
        return result

    return install


@pytest.mark.parametrize("installed", [False, True])
def test_install_after_login_uses_first_available_codex_recommendation(
    tmp_path, codex_install, installed
):
    if installed:
        (tmp_path / "codex-plugin").write_text("disabled")
    result = codex_install()
    assert (
        "Sharing the Codex login, settings, plugins and conversations" in result.stderr
    )
    assert "OpenClaw uses openai/first-choice" in result.stderr
    config = tmp_path / ".openclaw/openclaw.json"
    initial = config.read_bytes()
    state = json.loads(initial)
    assert state["agents"]["defaults"]["model"]["primary"] == "openai/first-choice"
    plugin = state["plugins"]["entries"]["codex"]
    assert plugin["config"]["appServer"]["homeScope"] == "user"
    operations = tmp_path / "codex-operations"
    first = operations.read_text()
    assert ("plugins install" in first) is not installed
    assert ("plugins enable" in first) is installed
    assert not (tmp_path / "routed-agent").exists()
    assert "Kept the existing" in codex_install().stderr
    assert config.read_bytes() == initial
    assert operations.read_text() == first


@pytest.mark.parametrize("login", ["Not logged in", "Logged in using an API key"])
def test_install_without_chatgpt_login_leaves_gateway_alone(
    tmp_path, codex_install, login
):
    (tmp_path / "codex-login").write_text(login)
    result = codex_install()
    assert "failed" not in result.stderr
    assert not (tmp_path / "codex-operations").exists()
    assert set(json.loads((tmp_path / ".openclaw/openclaw.json").read_text())) == {
        "gateway"
    }


@pytest.mark.parametrize(
    "fault",
    [
        "plugin-failure",
        "empty",
        "disappear",
        "choose-during-discovery",
        "stale-gateway",
    ],
)
def test_codex_setup_failure_is_separate_from_gateway_health(
    tmp_path, codex_install, codex_catalog, fault
):
    (tmp_path / fault).touch()
    if fault == "empty":
        codex_catalog.write_text('{"models":[]}')
    result = codex_install()
    assert "Check OpenClaw Models" in result.stderr
    config = json.loads((tmp_path / ".openclaw/openclaw.json").read_text())
    if fault == "choose-during-discovery":
        assert config["agents"]["defaults"]["model"] == "other/choice"
    else:
        assert "agents" not in config
    if fault == "plugin-failure":
        (tmp_path / fault).unlink()
        assert "openai/first-choice" in codex_install().stderr


def test_codex_setup_never_shares_login_with_untrusted_plugin(tmp_path, codex_install):
    plugin = tmp_path / "codex-plugin"
    plugin.write_text("untrusted")
    result = codex_install()
    assert "preparing the official Codex plugin" in result.stderr
    assert plugin.read_text() == "untrusted"
    assert "Sharing" not in result.stderr


def test_codex_setup_keeps_saved_api_credentials(tmp_path, codex_install):
    (tmp_path / "saved-api-key").touch()
    result = codex_install()
    assert "Kept the existing OpenAI settings" in result.stderr
    assert not (tmp_path / "codex-plugin").exists()
    assert set(json.loads((tmp_path / ".openclaw/openclaw.json").read_text())) == {
        "gateway"
    }


def test_install_checks_native_gateway(verified_machine, simulated_agent):
    record, _, _ = verified_machine
    result = runner.invoke(
        app,
        [
            "openclaw",
            "--project",
            str(record.root),
            "install",
            record.name,
            "--version",
            "2026.11.3-beta.1",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "OpenClaw gateway is ready" in result.stdout
    assert "Set up a local model" not in result.output
    assert not (simulated_agent / "downloads").exists()
    assert "2026.11.3-beta.1" in result.stdout
    activity = [
        "Downloading install-cli.sh",
        "Installing runtime with npm",
        "Completed: Installing the OpenClaw runtime",
        "Starting the OpenClaw gateway",
        "Waiting for gateway health",
        "Completed: Starting the OpenClaw gateway",
        "Verifying the OpenClaw gateway",
    ]
    positions = [result.stderr.index(line) for line in activity]
    assert positions == sorted(positions)
    assert "Downloading" not in result.stdout
    assert "Verified install-cli.sh checksum" not in result.stderr
    assert (simulated_agent / ".local/bin/openclaw").is_file()
    assert (simulated_agent / ".config/systemd/user/openclaw-gateway.service").is_file()
    assert (simulated_agent / "health").exists()
    assert (simulated_agent / "logs").exists()
    assert "guest-local-secret" not in result.output


@pytest.mark.parametrize(
    ("group", "accepted"),
    [
        ("/gateway/gateway", True),
        ("/gateway-other/gateway", False),
        ("/gateway/worker", False),
        ("/gateway/gateway/worker", False),
    ],
)
def test_delegated_gateway_listener(verified_machine, simulated_agent, group, accepted):
    record, _, _ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    installed = runner.invoke(app, [*command, "--version", "2026.11.12"])
    assert installed.exit_code == 0, installed.output
    (simulated_agent / "proc/123/cgroup").write_text(f"0::{group}\n")
    result = runner.invoke(app, command)
    if accepted:
        assert result.exit_code == 0, result.output
    else:
        assert result.exit_code == 1
        assert "outside the expected service" in result.stderr


def test_install_rejects_listener_shared_with_unrelated_process(
    verified_machine, simulated_agent
):
    record, _, _ = verified_machine
    (simulated_agent / "shared").touch()
    result = runner.invoke(
        app,
        [
            "openclaw",
            "--project",
            str(record.root),
            "install",
            record.name,
            "--version",
            "2026.11.12",
        ],
    )
    assert result.exit_code == 1
    assert "outside the expected service" in result.stderr
    assert not (simulated_agent / "logs").exists()


def test_repeat_install_keeps_healthy_version_and_process(
    verified_machine, simulated_agent
):
    record, _, _ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    first = runner.invoke(app, [*command, "--version", "2026.11.12"])
    assert first.exit_code == 0, first.output
    config = simulated_agent / ".openclaw/openclaw.json"
    original = config.read_bytes()
    (simulated_agent / ".openclaw/.asb-managed").write_text("installed")
    (simulated_agent / "version").write_text("2026.10.1")
    started = (simulated_agent / "starts").stat().st_mtime_ns
    refused = runner.invoke(app, [*command, "--version", "2026.11.12"])
    assert refused.exit_code == 1
    assert "2026.10.1" in refused.stderr
    second = runner.invoke(app, [*command, "--verbose"])
    assert second.exit_code == 0, second.output
    assert "2026.10.1" in second.stdout
    assert "Checking the running OpenClaw gateway" in second.stderr
    assert "Checking service ownership of the listener" in second.stderr
    assert "Starting the OpenClaw gateway" not in second.stderr
    assert config.read_bytes() == original
    assert (simulated_agent / "starts").stat().st_mtime_ns == started


def test_retry_recovers_only_a_verified_unhealthy_listener(
    verified_machine, simulated_agent
):
    record, _, _ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    installed = runner.invoke(app, [*command, "--version", "2026.11.12"])
    assert installed.exit_code == 0, installed.output
    config = simulated_agent / ".openclaw/openclaw.json"
    original = config.read_bytes()
    (simulated_agent / "unhealthy").touch()
    unrelated = simulated_agent / "shared"
    unrelated.touch()
    refused = runner.invoke(app, command)
    assert refused.exit_code == 1
    assert "outside the expected service" in refused.stderr
    unrelated.unlink()
    status = ["machine", "--project", str(record.root), "status", record.name, "--json"]
    assert (
        json.loads(runner.invoke(app, status).stdout)["openclaw"]["gateway"]
        == "unhealthy"
    )
    recovered = runner.invoke(app, command)
    assert recovered.exit_code == 0, recovered.output
    assert "2026.11.12" in recovered.stdout
    assert (
        json.loads(runner.invoke(app, status).stdout)["openclaw"]["gateway"]
        == "healthy"
    )
    assert config.read_bytes() == original


def test_retry_failed_and_stopped_gateway_preserves_credentials(
    verified_machine, simulated_agent
):
    record, _, _ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    failure = simulated_agent / "fail-start"
    failure.touch()
    failed = runner.invoke(app, [*command, "--version", "2026.11.12"])
    assert failed.exit_code == 1
    assert "exited with 7" in failed.stderr
    config = simulated_agent / ".openclaw/openclaw.json"
    original = config.read_bytes()
    failure.unlink()
    refused = runner.invoke(app, [*command, "--version", "2026.10.1"])
    assert refused.exit_code == 1, refused.output
    assert "2026.11.12" in refused.stderr
    assert "2026.10.1" in refused.stderr
    assert not (simulated_agent / "starts").exists()
    for _ in range(2):
        recovered = runner.invoke(app, command)
        assert recovered.exit_code == 0, recovered.output
        assert config.read_bytes() == original
        (simulated_agent / "starts").unlink()


def test_runtime_version_mismatch_is_not_completion(verified_machine, simulated_agent):
    record, *_ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    override = simulated_agent / "version"
    override.write_text("2026.1.1")
    failed = runner.invoke(app, [*command, "--version", "2026.6.1"])
    assert failed.exit_code == 1
    assert "Expected OpenClaw 2026.6.1, got 2026.1.1" in failed.stderr
    assert "Completed: Installing the OpenClaw runtime" not in failed.stderr
    assert not (simulated_agent / "starts").exists()
    status = runner.invoke(
        app, ["machine", "--project", str(record.root), "status", record.name, "--json"]
    )
    assert json.loads(status.stdout)["openclaw"]["version"] is None
    override.unlink()
    corrected = runner.invoke(app, [*command, "--version", "2026.6.2"])
    assert corrected.exit_code == 0, corrected.output
    assert "2026.6.2" in corrected.stdout


@pytest.mark.parametrize("damage", ["executable", "version", "marker", "config"])
def test_unverifiable_runtime_blocks_recovery(
    verified_machine, simulated_agent, damage
):
    record, *_ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    installed = runner.invoke(app, [*command, "--version", "2026.5.1"])
    assert installed.exit_code == 0, installed.output
    (simulated_agent / "starts").unlink()
    runtime = simulated_agent / ".openclaw"
    wrapper = runtime / "bin/openclaw"
    config = runtime / "openclaw.json"
    if damage == "executable":
        wrapper.unlink()
    elif damage == "version":
        (simulated_agent / "version").write_text("2025.9.4")
    elif damage == "config":
        config.unlink()
    else:
        (runtime / ".asb-managed").write_text("corrupt")
    retry = runner.invoke(app, command)
    assert retry.exit_code == 1, retry.output
    assert "verify" in retry.stderr
    assert not (simulated_agent / "starts").exists()
    assert wrapper.exists() == (damage != "executable")
    assert config.exists() == (damage != "config")


def test_interrupted_boot_setup_keeps_release_and_start_authorization(
    verified_machine, stopped_server, simulated_agent
):
    record, *_ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    interrupt = simulated_agent / "interrupt-boot"
    interrupt.touch()
    failed = runner.invoke(app, [*command, "--start", "--version", "2026.11.3-beta.1"])
    assert failed.exit_code == 130, failed.output
    assert "Last verified" in failed.stderr
    assert "may continue" in failed.stderr
    assert (
        f"openclaw --project {shlex.quote(str(record.root))}"
        f" install {record.inventory_id}:{record.id}"
        " --version 2026.11.3-beta.1 --start" in failed.stderr
    )
    interrupt.unlink()
    retried = runner.invoke(app, command)
    assert retried.exit_code == 0, retried.output
    assert "2026.11.3-beta.1" in retried.stdout


def test_guided_retry_can_correct_an_incomplete_release(
    verified_machine, simulated_agent, monkeypatch, npm
):
    from asb import machine_cli

    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    record, *_ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    failure = simulated_agent / "fail-installer"
    failure.touch()
    failed = runner.invoke(app, command, input="3\n2026.99.99\n3\n")
    assert failed.exit_code == 1, failed.output
    assert "Retry 2026.99.99" in failed.output
    assert "Choose another release" in failed.output
    assert "Finish" in failed.output
    failure.unlink()
    corrected = runner.invoke(app, command, input="2\n0\n2\n2\n")
    assert corrected.exit_code == 0, corrected.output
    assert "Latest beta" in corrected.output
    assert "2026.12.1-beta.2" in corrected.stdout
    assert "2026.99.99" in corrected.output
    again = runner.invoke(app, command)
    assert again.exit_code == 0, again.output
    assert "Choose another release" not in again.output


def test_legacy_partial_requires_a_choice_and_refuses_external_runtime(
    verified_machine, simulated_agent
):
    record, *_ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    runtime = simulated_agent / ".openclaw"
    runtime.mkdir()
    (runtime / ".asb-managed").touch()
    missing = runner.invoke(app, command)
    assert missing.exit_code == 2, missing.output
    assert "--version" in Text.from_ansi(missing.stderr).plain

    external = simulated_agent / "manual"
    external.mkdir()
    (external / "openclaw").write_text("independent")
    (runtime / "bin").symlink_to(external)
    chosen = [*command, "--version", "2026.11.3-beta.1"]
    refused = runner.invoke(app, chosen)
    assert refused.exit_code == 1, refused.output
    assert "independent" in refused.stderr
    assert (external / "openclaw").read_text() == "independent"

    (runtime / "bin").unlink()
    installed = runner.invoke(app, chosen)
    assert installed.exit_code == 0, installed.output
    assert "2026.11.3-beta.1" in installed.stdout


def test_interrupted_correction_supersedes_the_initial_request(
    verified_machine, simulated_agent
):
    record, *_ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    interrupt = simulated_agent / "interrupt-runtime"
    interrupt.touch()
    for version in ("2026.99.99", "2026.11.3-beta.1"):
        failed = runner.invoke(app, [*command, "--version", version])
        assert failed.exit_code == 1, failed.output
        assert (
            f"install {record.inventory_id}:{record.id} --version {version}"
            in failed.stderr
        )
        assert not (simulated_agent / "starts").exists()
    interrupt.unlink()
    retried = runner.invoke(app, command)
    assert retried.exit_code == 0, retried.output
    assert "2026.11.3-beta.1" in retried.stdout


def test_retry_partial_runtime(verified_machine, simulated_agent):
    record, _, _ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    failure = simulated_agent / "fail-installer"
    failure.touch()
    failed = runner.invoke(app, [*command, "--version", "2026.11.12", "--verbose"])
    assert failed.exit_code == 1
    assert "Verified install-cli.sh checksum" in failed.stderr
    assert "installer exited with 8" in failed.stderr
    assert (
        f"install {record.inventory_id}:{record.id} --version 2026.11.12"
        in failed.stderr
    )
    assert "Inspect logs:" not in failed.stderr
    failure.unlink()
    recovered = runner.invoke(app, command)
    assert recovered.exit_code == 0, recovered.output
    assert "2026.11.12" in recovered.stdout
    assert (simulated_agent / ".local/bin/openclaw").read_text() == "2026.11.12"


def test_retry_refuses_replaced_service(verified_machine, simulated_agent):
    record, _, _ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    installed = runner.invoke(app, [*command, "--version", "2026.11.12"])
    assert installed.exit_code == 0, installed.output
    service = simulated_agent / ".config/systemd/user/openclaw-gateway.service"
    service.write_text("[Service]\nExecStart=/bin/other")
    (simulated_agent / "starts").unlink()
    retry = runner.invoke(app, command)
    assert retry.exit_code == 1
    assert "independent" in retry.stderr
    assert not (simulated_agent / "starts").exists()


def test_contending_install_stops_before_enabling_boot(
    verified_machine, simulated_agent
):
    import fcntl

    record, _, _ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    lock = simulated_agent / ".local/share/asb/openclaw/install.lock"
    lock.parent.mkdir(parents=True)
    with lock.open("a") as busy:
        fcntl.flock(busy, fcntl.LOCK_EX)
        for options in ([], ["--resume"]):
            result = runner.invoke(app, [*command, *options, "--version", "2026.11.12"])
            assert result.exit_code == 1
            assert "still running" in result.stderr
            assert not (simulated_agent / "linger").exists()
    retry = runner.invoke(app, [*command, "--version", "2026.11.12"])
    assert retry.exit_code == 0, retry.output


def test_unrelated_listener_prevents_install(verified_machine, simulated_agent):
    record, _, _ = verified_machine
    (simulated_agent / "starts").touch()
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    result = runner.invoke(app, command)
    assert result.exit_code == 1
    assert "18789" in result.stderr
    assert not (simulated_agent / ".openclaw").exists()


@pytest.fixture
def logs_guest(tmp_path, monkeypatch, verified_machine):
    import os
    import sys

    def executable(name, body):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nset -eu\n" + body)
        path.chmod(0o755)

    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(tmp_path))
    import hashlib
    from pathlib import Path

    simulation = Path(__file__).parent / "simulated_guest.py"
    executable(
        "ssh",
        rf"""
while [ "$1" != -l ]; do shift; done
test "$2" = agent
case "$4" in
    *hostname*) exit 0 ;;
    *) exec "{sys.executable}" "{simulation}" "$4" ;;
esac
""",
    )
    (tmp_path / "starts").touch()
    unit = tmp_path / ".config/systemd/user/openclaw-gateway.service"
    unit.parent.mkdir(parents=True)
    unit.touch()
    receipt = tmp_path / ".local/share/asb/openclaw/service.sha256"
    receipt.parent.mkdir(parents=True)
    receipt.write_text(hashlib.sha256(b"").hexdigest())
    launcher = tmp_path / ".local/bin/openclaw"
    launcher.parent.mkdir(parents=True)
    wrapper = tmp_path / ".openclaw/bin/openclaw"
    wrapper.parent.mkdir(parents=True)
    launcher.symlink_to(wrapper)
    (tmp_path / ".openclaw/.asb-managed").touch()
    config = tmp_path / ".openclaw/openclaw.json"
    config.parent.mkdir(exist_ok=True)
    config.write_text('{"gateway":{"auth":{"token":"guest-only-secret"}}}')
    return executable


def test_gateway_logs_snapshot(tmp_path, logs_guest, capfd):
    logs_guest(
        ".local/bin/openclaw",
        """
test "$*" = "logs --plain"
echo 'gateway ready'
""",
    )
    result = runner.invoke(
        app, ["openclaw", "--project", str(tmp_path), "logs", "sandbox"]
    )

    assert result.exit_code == 0, result.output
    assert capfd.readouterr().out == "gateway ready\n"


def test_gateway_logs_failed_native_shows_safe_journal(tmp_path, logs_guest, capfd):
    logs_guest(".local/bin/openclaw", "echo guest-only-secret >&2; exit 1")
    logs_guest(
        "journalctl",
        """
test "$*" = "--user -u openclaw-gateway.service -n 100 --no-pager"
echo "startup failed guest-only-secret"
""",
    )
    result = runner.invoke(
        app, ["openclaw", "--project", str(tmp_path), "logs", "sandbox"]
    )

    assert result.exit_code == 1
    output = capfd.readouterr()
    assert "systemd" in output.err
    assert "startup failed" in output.err
    assert output.out == ""
    assert "guest-only-secret" not in output.err + result.output


def test_gateway_logs_follow_streams_before_exit(tmp_path, logs_guest, capfd):
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep

    logs_guest(
        ".local/bin/openclaw",
        """
test "$*" = "logs --plain --follow"
echo 'first guest-only-secret'
for i in $(seq 100); do
    if test -f "$HOME/continue"; then echo second; exit 0; fi
    sleep 0.05
done
exit 1
""",
    )
    args = ["openclaw", "--project", str(tmp_path), "logs", "--follow", "sandbox"]
    with ThreadPoolExecutor() as pool:
        future = pool.submit(runner.invoke, app, args)
        deadline = monotonic() + 4
        output = ""
        while not future.done() and monotonic() < deadline:
            output += capfd.readouterr().out
            if output:
                break
            sleep(0.02)
        (tmp_path / "continue").touch()
        result = future.result()
    assert result.exit_code == 0, result.output
    assert output == "first [redacted]\n"
    assert capfd.readouterr().out == "second\n"


def test_gateway_logs_terminal_uses_only_machine(
    tmp_path, logs_guest, capfd, monkeypatch
):
    from asb import machine_cli

    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    logs_guest(".local/bin/openclaw", "echo gateway")
    result = runner.invoke(app, ["openclaw", "--project", str(tmp_path), "logs"])

    assert result.exit_code == 0, result.output
    assert capfd.readouterr().out == "gateway\n"


def test_gateway_logs_requires_selector_outside_terminal(tmp_path):
    result = runner.invoke(app, ["openclaw", "--project", str(tmp_path), "logs"])
    assert result.exit_code == 2
    assert "Provide a machine name or ID outside a terminal." in result.stderr


def test_status_prioritizes_unfinished_setup_over_openclaw(
    verified_machine, simulated_agent
):
    record, initial, _ = verified_machine
    for options in ([], ["--details"]):
        result = runner.invoke(
            app,
            ["machine", "--project", str(record.root), "status", record.name, *options],
        )
        assert result.exit_code == 0, result.output
        assert f"create --resume {record.inventory_id}:{record.id}" in result.stdout
        assert "openclaw --project" not in result.stdout
    assert record.path.read_bytes() == initial


@pytest.fixture
def ready_machine(verified_machine):
    from asb.machine import _save

    record, _, _ = verified_machine
    record.step = "ready"
    record.hetzner.agent_verified_at = record.hetzner.host_verified_at
    _save(record)
    return record, record.path.read_bytes()


def test_status_confirms_missing_openclaw(ready_machine, simulated_agent):
    record, initial = ready_machine
    args = ["machine", "--project", str(record.root), "status", record.name]
    result = runner.invoke(app, [*args, "--json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["state"] == "running"
    assert report["openclaw"] == {
        "installed": False,
        "version": None,
        "gateway": "unknown",
        "detail": "Not installed",
    }
    text = runner.invoke(app, args)
    assert "Not installed" in text.stdout
    assert (
        f"openclaw --project {shlex.quote(str(record.root))}"
        f" install {record.inventory_id}:{record.id}" in text.stdout
    )
    assert record.path.read_bytes() == initial
    assert not (simulated_agent / ".openclaw").exists()


def test_status_checks_gateway_live_without_repair(ready_machine, simulated_agent):
    record, initial = ready_machine
    project = ["--project", str(record.root)]
    result = runner.invoke(
        app, ["openclaw", *project, "install", record.name, "--version", "2026.11.12"]
    )
    assert result.exit_code == 0, result.output
    args = ["machine", *project, "status", record.id]
    healthy = json.loads(runner.invoke(app, [*args, "--json"]).stdout)
    assert healthy["openclaw"]["installed"] is True
    assert healthy["openclaw"]["version"] == "2026.11.12"
    assert healthy["openclaw"]["gateway"] == "healthy"
    unit = simulated_agent / ".config/systemd/user/openclaw-gateway.service"
    unit.unlink()
    failed = json.loads(runner.invoke(app, [*args, "--json"]).stdout)
    assert failed["openclaw"]["gateway"] == "unhealthy"
    assert failed["openclaw"]["version"] == "2026.11.12"
    assert failed["readiness"] == healthy["readiness"]
    text = runner.invoke(app, args)
    assert "Unhealthy" in text.stdout
    assert "missing" in text.stdout
    assert f"logs {record.inventory_id}:{record.id}" in text.stdout
    assert not unit.exists()
    assert record.path.read_bytes() == initial


def test_status_preserves_running_provider_on_ssh_failure(
    verified_machine, monkeypatch
):
    from asb.hetzner_guest import GuestSSH, GuestSSHError

    def unavailable(*args, **kwargs):
        raise GuestSSHError("Host key changed.")

    monkeypatch.setattr(GuestSSH, "run", unavailable)
    record, initial, _ = verified_machine
    args = ["machine", "--project", str(record.root), "status", record.name]
    result = runner.invoke(app, [*args, "--json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["state"] == "running"
    assert report["openclaw"] == {
        "installed": None,
        "version": None,
        "gateway": "unknown",
        "detail": "Host key changed.",
    }
    text = runner.invoke(app, args)
    assert "Unknown" in text.stdout
    assert "Host key changed." in text.stdout
    assert "Not installed" not in text.stdout
    assert record.path.read_bytes() == initial


def test_status_never_executes_an_independent_launcher(
    verified_machine, simulated_agent
):
    record, _, _ = verified_machine
    launcher = simulated_agent / ".local/bin/openclaw"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("external")
    result = runner.invoke(
        app, ["machine", "--project", str(record.root), "status", record.name]
    )
    assert result.exit_code == 0, result.output
    assert "independent" in result.stdout
    assert launcher.read_text() == "external"


def test_redirected_install_requires_target_even_with_one_machine(verified_machine):
    record, *_ = verified_machine
    result = runner.invoke(app, ["openclaw", "--project", str(record.root), "install"])
    assert result.exit_code == 2
    assert result.stdout == ""
    assert "Provide a machine name or ID outside a terminal." in result.stderr


def test_fresh_script_requires_release(verified_machine, simulated_agent):
    record, *_ = verified_machine
    args = ["openclaw", "--project", str(record.root), "install", record.name]
    result = runner.invoke(app, args, input="2026.11.12\n")
    assert result.exit_code == 2, result.output
    assert "--version" in Text.from_ansi(result.stderr).plain
    assert result.stdout == ""
    assert not (simulated_agent / ".openclaw").exists()
    assert not (simulated_agent / "linger").exists()


def test_terminal_install_uses_sole_machine(
    verified_machine, simulated_agent, monkeypatch, npm
):
    from asb import machine_cli

    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    record, *_ = verified_machine
    result = runner.invoke(
        app,
        ["openclaw", "--project", str(record.root), "install"],
        input="3\n2026.8.9\n",
    )
    assert result.exit_code == 0, result.output
    assert "2026.8.9" in result.stdout.splitlines()[-1]
    assert "sandbox · Hetzner · Falkenstein" in result.stderr
    assert record.id not in result.output
    (simulated_agent / "unhealthy").touch()
    (simulated_agent / "shared").touch()
    retry = runner.invoke(
        app, ["openclaw", "--project", str(record.root), "install", record.name]
    )
    assert retry.exit_code == 1
    assert (
        f"install {record.inventory_id}:{record.id} --version 2026.8.9" in retry.stderr
    )
    assert record.id not in retry.stderr.splitlines()[0]


@pytest.fixture
def stopped_server(verified_machine, monkeypatch):
    from io import BytesIO
    from urllib import request

    original = request.urlopen
    starts = []

    def provider(req, *, timeout):
        if req.get_method() == "POST":
            assert (
                req.full_url
                == "https://api.hetzner.cloud/v1/servers/711/actions/poweron"
            )
            starts.append(req.full_url)
            return BytesIO(b'{"action":{"id":12,"status":"running"}}')
        data = json.load(original(req, timeout=timeout))
        if "servers" in data and not starts:
            data["servers"][0]["status"] = "off"
        return BytesIO(json.dumps(data).encode())

    monkeypatch.setattr(request, "urlopen", provider)
    return starts


@pytest.mark.parametrize(
    "version",
    [
        "next",
        "^1.2.3",
        "1.x",
        "1.2.3 || 2.3.4",
        "openclaw@1.2.3",
        "1.2.3-00",
        "1.02.3",
        "https://example.org",
        "file:local",
    ],
)
def test_invalid_release_rejected_before_start(
    verified_machine, stopped_server, simulated_agent, version
):
    record, *_ = verified_machine
    args = [
        "openclaw",
        "--project",
        str(record.root),
        "install",
        record.id,
        "--start",
        "--version",
        version,
    ]
    result = runner.invoke(app, args)
    assert result.exit_code == 2, result.output
    assert "--version" in Text.from_ansi(result.stderr).plain
    assert "exact" in result.stderr
    assert not stopped_server


def test_stopped_server_requires_consent(verified_machine, stopped_server, monkeypatch):
    from asb import machine_cli

    record, *_ = verified_machine
    args = ["openclaw", "--project", str(record.root), "install", record.id]
    redirected = runner.invoke(app, args, input="y\n")
    assert redirected.exit_code == 1
    assert f"install {record.inventory_id}:{record.id} --start" in redirected.stderr
    assert "Inspect logs:" not in redirected.stderr
    assert "Retry:" not in redirected.stderr
    manual = runner.invoke(app, [*args, "--version", "2026.8.9"])
    assert (
        f"install {record.inventory_id}:{record.id} --version 2026.8.9 --start"
        in manual.stderr
    )
    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    cancelled = runner.invoke(app, args, input="n\n")
    assert cancelled.exit_code == 0
    assert "Cancelled" in cancelled.stdout
    assert not stopped_server


def test_explicit_start_powers_on_once_before_install(
    verified_machine, stopped_server, simulated_agent
):
    record, *_ = verified_machine
    result = runner.invoke(
        app,
        [
            "openclaw",
            "--project",
            str(record.root),
            "install",
            record.id,
            "--start",
            "--version",
            "2026.11.12",
        ],
    )
    assert result.exit_code == 0, result.output
    assert len(stopped_server) == 1
    assert "Completed: Starting sandbox" in result.stderr
    assert "gateway is ready" in result.stdout


def test_retry_repairs_missing_launcher_on_live_gateway(
    verified_machine, simulated_agent
):
    record, _, _ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    assert runner.invoke(app, [*command, "--version", "2026.11.12"]).exit_code == 0
    launcher = simulated_agent / ".local/bin/openclaw"
    launcher.unlink()
    started = (simulated_agent / "starts").stat().st_mtime_ns
    retry = runner.invoke(app, command)
    assert retry.exit_code == 0, retry.output
    assert launcher.samefile(simulated_agent / ".openclaw/bin/openclaw")
    assert (simulated_agent / "starts").stat().st_mtime_ns == started


@pytest.mark.parametrize(
    ("option", "accepted"),
    [
        ("--max-old-space-size=2048", True),
        ("", True),
        ("--max-old-space-size=2048x", False),
        ("--require=/tmp/other.js", False),
    ],
)
def test_retry_interrupted_native_install(
    verified_machine, simulated_agent, option, accepted
):
    record, _, _ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    interrupt = simulated_agent / "interrupt"
    interrupt.touch()
    assert runner.invoke(app, [*command, "--version", "2026.11.12"]).exit_code == 1
    interrupt.unlink()
    unit = simulated_agent / ".config/systemd/user/openclaw-gateway.service"
    unit.write_text(unit.read_text().replace("--max-old-space-size=2048", option))
    result = runner.invoke(app, command)
    if accepted:
        assert result.exit_code == 0, result.output
    else:
        assert result.exit_code == 1
        assert "independent" in result.stderr
        assert not (simulated_agent / "starts").exists()


def test_loaded_unit_conflict_prevents_install(verified_machine, simulated_agent):
    record, _, _ = verified_machine
    (simulated_agent / "vendor-unit").touch()
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    result = runner.invoke(app, command)
    assert result.exit_code == 1
    assert "independent" in result.stderr
    assert not (simulated_agent / "linger").exists()


@pytest.mark.parametrize("fault", ["inactive", "config", "manual"])
def test_logs_bypass_untrusted_or_unhealthy_gateway(tmp_path, logs_guest, capfd, fault):
    logs_guest(".local/bin/openclaw", 'touch "$HOME/executed"; echo history')
    logs_guest("journalctl", "echo startup-failure")
    if fault == "inactive":
        (tmp_path / "starts").unlink(missing_ok=True)
    elif fault == "config":
        (tmp_path / ".openclaw/openclaw.json").unlink()
    else:
        launcher = tmp_path / ".local/bin/openclaw"
        launcher.unlink()
        launcher.write_text('#!/bin/sh\ntouch "$HOME/executed"\n')
        launcher.chmod(0o755)
    result = runner.invoke(
        app, ["openclaw", "--project", str(tmp_path), "logs", "sandbox"]
    )
    assert result.exit_code == 1
    assert "startup-failure" in capfd.readouterr().err
    assert not (tmp_path / "executed").exists()


def test_gateway_timeout_preserves_verified_ssh(verified_machine, monkeypatch):
    import subprocess

    from asb.hetzner_guest import GuestSSH, GuestSSHError

    record, _, _ = verified_machine

    def guest(ssh, user, command, *, timeout=30):
        if command.endswith(" status"):
            raise GuestSSHError("Guest SSH timed out.") from subprocess.TimeoutExpired(
                "ssh", timeout
            )
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(GuestSSH, "run", guest)
    result = runner.invoke(
        app, ["machine", "--project", str(record.root), "doctor", record.id]
    )
    assert "PASS  SSH as agent" in result.stdout, result.output
    assert "FAIL  OpenClaw gateway" in result.stdout
    assert "timed out" in result.stdout


def test_native_start_skips_already_active_service(verified_machine, simulated_agent):
    record, _, _ = verified_machine
    (simulated_agent / "auto-start").touch()
    (simulated_agent / "fail-start").touch()
    result = runner.invoke(
        app,
        [
            "openclaw",
            "--project",
            str(record.root),
            "install",
            record.name,
            "--version",
            "2026.11.12",
        ],
    )
    assert result.exit_code == 0, result.output
    assert (simulated_agent / "health").exists()
    assert (simulated_agent / "logs").exists()


@pytest.mark.parametrize("running", [True, False])
def test_native_start_timeout_checks_service(
    verified_machine, simulated_agent, running
):
    record, _, _ = verified_machine
    (simulated_agent / "timeout-start").touch()
    if not running:
        (simulated_agent / "oom").touch()
    result = runner.invoke(
        app,
        [
            "openclaw",
            "--project",
            str(record.root),
            "install",
            record.name,
            "--version",
            "2026.11.12",
        ],
    )
    assert "guest-local-secret" not in result.output
    if running:
        assert result.exit_code == 0, result.output
        assert (simulated_agent / "health").exists()
        assert (simulated_agent / "logs").exists()
    else:
        assert result.exit_code == 1
        assert "gateway start timed out" in result.stderr
        assert "oom-kill" in result.stderr
        assert "NRestarts=3" in result.stderr
        assert "gateway is ready" not in result.stdout


@pytest.fixture
def npm(verified_machine, monkeypatch):
    from io import BytesIO
    from urllib import request

    original = request.urlopen
    catalogue = {
        "dist-tags": {"latest": "2026.11.12", "beta": "2026.12.1-beta.2"},
        "versions": {"2026.11.12": {}, "2026.12.1-beta.2": {}},
    }

    def registry(req, *, timeout):
        if req.full_url != "https://registry.npmjs.org/openclaw":
            return original(req, timeout=timeout)
        assert not req.has_header("Authorization")
        return BytesIO(json.dumps(catalogue).encode())

    monkeypatch.setattr(request, "urlopen", registry)
    return catalogue


@pytest.mark.parametrize(
    ("tag", "release"), [("latest", "2026.11.12"), ("beta", "2026.12.1-beta.2")]
)
def test_install_resolves_tag_before_installing(
    verified_machine, simulated_agent, npm, tag, release
):
    record, *_ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    result = runner.invoke(app, [*command, "--version", tag])
    assert result.exit_code == 0, result.output
    assert result.stderr.index(f"{tag} resolved to {release}") < result.stderr.index(
        "Recording the requested OpenClaw release"
    )
    assert release in result.stdout


@pytest.mark.parametrize(
    "tags",
    [
        None,
        {"latest": "2026.11.12"},
        {"beta": 42},
        {"beta": "file:local"},
        {"beta": "2026.9.9-beta.1"},
    ],
)
def test_unavailable_beta_never_falls_back_to_latest(
    verified_machine, simulated_agent, npm, tags
):
    record, *_ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    npm["dist-tags"] = tags
    result = runner.invoke(app, [*command, "--version", "beta"])
    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    assert "npm" in result.stderr and "beta" in result.stderr
    assert "exact" in result.stderr and "--version" in result.stderr
    assert not (simulated_agent / ".openclaw").exists()
    assert not (simulated_agent / "linger").exists()


@pytest.mark.parametrize("offline", [True, False])
def test_registry_failure_keeps_start_guidance_and_exact_install_works(
    verified_machine, stopped_server, simulated_agent, monkeypatch, offline
):
    from io import BytesIO
    from urllib import request

    original = request.urlopen

    def registry(req, *, timeout):
        if req.full_url != "https://registry.npmjs.org/openclaw":
            return original(req, timeout=timeout)
        if offline:
            raise TimeoutError("secret proxy details")
        return BytesIO(b"<html>secret proxy details</html>")

    monkeypatch.setattr(request, "urlopen", registry)
    record, *_ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    result = runner.invoke(app, [*command, "--version", "latest", "--start"])
    assert result.exit_code == 1, result.output
    assert "npm" in result.stderr and "exact" in result.stderr
    assert (
        f"install {record.inventory_id}:{record.id} --version latest --start"
        in result.stderr
    )
    assert "secret" not in result.output
    assert not (simulated_agent / ".openclaw").exists()
    exact = runner.invoke(app, [*command, "--version", "2026.1.1"])
    assert exact.exit_code == 0, exact.output
    assert "2026.1.1" in exact.stdout


@pytest.mark.parametrize("repeat_tag", [True, False])
@pytest.mark.parametrize("resume", [[], ["--resume"]])
def test_interrupted_install_keeps_original_release_after_tag_moves(
    verified_machine, stopped_server, simulated_agent, npm, repeat_tag, resume
):
    record, *_ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    tagged = [*command, "--version", "latest", "--start"]
    interrupt = simulated_agent / "interrupt-boot"
    interrupt.touch()
    failed = runner.invoke(app, tagged)
    assert failed.exit_code == 130, failed.output
    assert (
        f"install {record.inventory_id}:{record.id} --version 2026.11.12 --start"
        in failed.stderr
    )

    interrupt.unlink()
    npm["dist-tags"]["latest"] = "2026.12.1"
    npm["versions"]["2026.12.1"] = {}
    recovered = runner.invoke(app, [*(tagged if repeat_tag else command), *resume])
    assert recovered.exit_code == 0, recovered.output
    assert "2026.11.12" in recovered.stdout
    assert "2026.12.1" not in recovered.output

    refused = runner.invoke(app, tagged)
    assert refused.exit_code == 1, refused.output
    assert "2026.11.12 is installed" in refused.stderr
    assert "Cannot change to 2026.12.1" in refused.stderr


def test_latest_cannot_silently_install_a_prerelease(
    verified_machine, simulated_agent, npm
):
    record, *_ = verified_machine
    npm["dist-tags"]["latest"] = "2026.12.1-beta.2"
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    result = runner.invoke(app, [*command, "--version", "latest"])
    assert result.exit_code == 1, result.output
    assert "latest" in result.stderr and "prerelease" in result.stderr
    assert not (simulated_agent / ".openclaw").exists()


def test_terminal_suggests_five_stable_releases_and_a_separate_beta(
    verified_machine, simulated_agent, npm, monkeypatch
):
    from asb import machine_cli

    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    record, *_ = verified_machine
    npm["versions"].update(
        {f"2026.11.{suffix}": {} for suffix in ("9", "8", "7", "11", "10", "13-rc.1")}
    )
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    result = runner.invoke(app, command, input="6\n")
    assert result.exit_code == 0, result.output
    assert "1. 2026.11.12 · Latest stable" in result.output
    assert "2. 2026.11.11" in result.output
    assert "5. 2026.11.8" in result.output
    assert "2026.11.7" not in result.output and "2026.11.13-rc.1" not in result.output
    assert "6. 2026.12.1-beta.2 · Latest beta" in result.output
    assert "2026.12.1-beta.2" in result.stdout.splitlines()[-1]


def test_terminal_can_retry_offline_catalogue_and_omit_missing_beta(
    verified_machine, simulated_agent, npm, monkeypatch
):
    from urllib import request

    from asb import machine_cli

    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    record, *_ = verified_machine
    del npm["dist-tags"]["beta"]
    online = request.urlopen

    def initially_offline(req, *, timeout):
        if req.full_url == "https://registry.npmjs.org/openclaw":
            monkeypatch.setattr(request, "urlopen", online)
            raise OSError("offline")
        return online(req, timeout=timeout)

    monkeypatch.setattr(request, "urlopen", initially_offline)
    command = ["openclaw", "--project", str(record.root), "install", record.name]
    result = runner.invoke(app, command, input="1\n\n")
    assert result.exit_code == 0, result.output
    assert "Retry" in result.output and "Enter an exact version" in result.output
    assert "Latest beta" not in result.output
    assert "2026.11.12" in result.stdout.splitlines()[-1]


def test_resume_cannot_create_a_fresh_installation(verified_machine, simulated_agent):
    record, *_ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", "--resume"]
    result = runner.invoke(app, [*command, record.id, "--version", "2026.11.12"])
    assert result.exit_code == 1, result.output
    assert "not installed" in result.stderr
    assert f"install {record.qualified_id} --version" in result.stderr
    assert not (simulated_agent / ".openclaw").exists()
    assert not (simulated_agent / "linger").exists()


def test_resume_retries_saved_release_directly_in_a_terminal(
    verified_machine, simulated_agent, monkeypatch
):
    record, *_ = verified_machine
    monkeypatch.setattr("asb.machine_cli._terminal", lambda: True)
    runtime = simulated_agent / ".openclaw"
    runtime.mkdir()
    (runtime / ".asb-managed").write_text("requested 2026.11.3-beta.1")
    command = ["openclaw", "--project", str(record.root), "install", record.name, "-r"]
    resumed = runner.invoke(app, command)
    assert resumed.exit_code == 0, resumed.output
    assert "2026.11.3-beta.1" in resumed.stdout
    assert "Choose another release" not in resumed.output


def test_resume_preserves_verified_runtime_and_skips_a_healthy_gateway(
    verified_machine, simulated_agent
):
    record, *_ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.id]
    installed = runner.invoke(app, [*command, "--version", "2026.11.12"])
    assert installed.exit_code == 0, installed.output
    config = simulated_agent / ".openclaw/openclaw.json"
    original = config.read_bytes()
    (simulated_agent / "unhealthy").touch()
    resume = [*command, "--resume"]
    refused = runner.invoke(app, [*resume, "--version", "2026.11.13"])
    assert refused.exit_code == 1, refused.output
    assert "Cannot change" in refused.stderr
    assert (simulated_agent / "unhealthy").exists()
    repaired = runner.invoke(app, resume)
    assert repaired.exit_code == 0, repaired.output
    assert "2026.11.12" in repaired.stdout
    assert config.read_bytes() == original
    assert not (simulated_agent / "unhealthy").exists()

    (simulated_agent / "interrupt-boot").touch()
    healthy = runner.invoke(app, resume)
    assert healthy.exit_code == 0, healthy.output
    assert "already healthy" in healthy.stdout
    assert "2026.11.12" in healthy.stdout
    assert config.read_bytes() == original


@pytest.mark.parametrize("change", ["removed", "release", "inventory", "machine"])
def test_resume_rechecks_legacy_install_after_release_selection(
    verified_machine, simulated_agent, npm, monkeypatch, change
):
    from urllib import request

    record, *_ = verified_machine
    runtime = simulated_agent / ".openclaw"
    runtime.mkdir()
    marker = runtime / ".asb-managed"
    marker.touch()
    original = request.urlopen

    def registry(req, *, timeout):
        if req.full_url == "https://registry.npmjs.org/openclaw":
            if change == "removed":
                marker.unlink()
                runtime.rmdir()
            elif change == "release":
                marker.write_text("requested 2026.1.1")
            elif change == "inventory":
                identity = record.root / ".asb/inventory.json"
                identity.write_text(json.dumps({"version": 1, "id": "a" * 32}))
            else:
                state = json.loads(record.path.read_text())
                state["provider_id"] = "712"
                record.path.write_text(json.dumps(state))
        return original(req, timeout=timeout)

    monkeypatch.setattr(request, "urlopen", registry)
    command = ["openclaw", "--project", str(record.root), "install", "-r", record.id]
    result = runner.invoke(app, [*command, "--version", "latest"])
    assert result.exit_code == 1, result.output
    assert "changed" in result.stderr
    assert not (runtime / "bin").exists()
    assert not (simulated_agent / "linger").exists()
    if change == "removed":
        assert not runtime.exists()
    else:
        assert marker.read_text() == (
            "requested 2026.1.1" if change == "release" else ""
        )


def test_resume_requires_target_and_separate_start_consent(
    verified_machine, stopped_server, simulated_agent
):
    record, *_ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", "--resume"]
    missing = runner.invoke(app, command)
    assert missing.exit_code == 2
    assert "machine name or ID" in missing.stderr
    stopped = runner.invoke(app, [*command, record.name])
    assert stopped.exit_code == 1
    assert f"install {record.qualified_id} --resume --start" in stopped.stderr
    assert not stopped_server
    runtime = simulated_agent / ".openclaw"
    runtime.mkdir()
    (runtime / ".asb-managed").write_text("requested 2026.1.1")
    started = runner.invoke(app, [*command, record.name, "--start"])
    assert started.exit_code == 0, started.output
    assert len(stopped_server) == 1
    assert "2026.1.1" in started.stdout


def test_interrupted_recheck_retries_resolved_release(
    verified_machine, simulated_agent, npm, monkeypatch
):
    from urllib import request

    record, *_ = verified_machine
    original = request.urlopen
    resolved = False

    def interrupt_after_lookup(req, *, timeout):
        nonlocal resolved
        if resolved:
            raise KeyboardInterrupt
        resolved = req.full_url == "https://registry.npmjs.org/openclaw"
        return original(req, timeout=timeout)

    monkeypatch.setattr(request, "urlopen", interrupt_after_lookup)
    command = ["openclaw", "--project", str(record.root), "install", record.id]
    result = runner.invoke(app, [*command, "--version", "latest"])
    assert result.exit_code == 130, result.output
    assert f"install {record.qualified_id} --version 2026.11.12" in result.stderr
    assert not (simulated_agent / ".openclaw").exists()


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("change", ["unfinished", "version", "health", "machine"])
def test_install_rechecks_runtime_after_tag_lookup(
    verified_machine, simulated_agent, npm, monkeypatch, change, resume
):
    from urllib import request

    record, *_ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.id]
    if change == "unfinished":
        (simulated_agent / "interrupt").touch()
    initial = runner.invoke(app, [*command, "--version", "2026.11.12"])
    assert initial.exit_code == (1 if change == "unfinished" else 0), initial.output
    (simulated_agent / "linger").unlink()
    original = request.urlopen

    def registry(req, *, timeout):
        if req.full_url == "https://registry.npmjs.org/openclaw":
            if change == "machine":
                state = json.loads(record.path.read_text())
                state["provider_id"] = "712"
                record.path.write_text(json.dumps(state))
            elif change == "health":
                (simulated_agent / "unhealthy").touch()
            else:
                (simulated_agent / ".openclaw/.asb-managed").write_text(
                    "installed 2026.1.1"
                )
                (simulated_agent / "version").write_text("2026.1.1")
        return original(req, timeout=timeout)

    monkeypatch.setattr(request, "urlopen", registry)
    options = ["--resume"] if resume else []
    recovery = runner.invoke(app, [*command, *options, "--version", "latest"])
    assert recovery.exit_code == 1, recovery.output
    assert "already healthy" not in recovery.output
    assert not (simulated_agent / "linger").exists()
    assert "changed" in recovery.stderr


def test_resume_requires_a_legacy_release_or_offers_a_terminal_choice(
    verified_machine, simulated_agent, npm, monkeypatch
):
    record, *_ = verified_machine
    runtime = simulated_agent / ".openclaw"
    runtime.mkdir()
    (runtime / ".asb-managed").touch()
    command = ["openclaw", "--project", str(record.root), "install", "-r", record.name]
    missing = runner.invoke(app, command)
    assert missing.exit_code == 2, missing.output
    assert "no saved release" in missing.stderr
    assert "--version" in Text.from_ansi(missing.stderr).plain
    assert not (simulated_agent / "linger").exists()
    monkeypatch.setattr("asb.machine_cli._terminal", lambda: True)
    resumed = runner.invoke(app, command, input="2\n")
    assert resumed.exit_code == 0, resumed.output
    assert "Latest beta" in resumed.output
    assert "2026.12.1-beta.2" in resumed.stdout


def test_resume_preserves_host_verification_on_ssh_identity_failure(
    verified_machine, monkeypatch
):
    from asb.hetzner_guest import GuestSSH, GuestSSHIdentityError

    def unavailable(*args, **kwargs):
        raise GuestSSHIdentityError("Host key verification failed.")

    monkeypatch.setattr(GuestSSH, "run", unavailable)
    record, initial, _ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", "-r", record.id]
    result = runner.invoke(app, command)
    assert result.exit_code == 1
    assert "Host key verification failed." in result.stderr
    assert "Hetzner Console" in result.stderr
    assert record.path.read_bytes() == initial


def test_resume_cannot_reinstall_a_runtime_lost_during_boot_setup(
    verified_machine, simulated_agent
):
    record, *_ = verified_machine
    command = ["openclaw", "--project", str(record.root), "install", record.id]
    runtime = simulated_agent / ".openclaw"
    wrapper = runtime / "bin/openclaw"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text("2026.1.1")
    (runtime / ".asb-managed").write_text("installed 2026.1.1")
    (simulated_agent / "change-during-boot").touch()
    result = runner.invoke(app, [*command, "--resume"])
    assert result.exit_code == 1, result.output
    assert "changed" in result.stderr
    assert (runtime / ".asb-managed").read_text() == "requested 2026.1.1"
    assert not (runtime / "openclaw.json").exists()


def test_local_model_requires_target_and_healthy_gateway(
    verified_machine, simulated_agent
):
    record, _, _ = verified_machine
    args = ["oc", "-p", str(record.root), "local-model", "install"]
    missing = runner.invoke(app, args)
    assert missing.exit_code == 2
    assert "machine name or ID" in missing.stderr

    result = runner.invoke(app, [*args, record.name])
    assert result.exit_code == 1
    assert not result.stdout
    assert (
        f"openclaw --project {record.root} install {record.qualified_id}"
        in result.stderr
    )
    assert not (simulated_agent / ".openclaw").exists()


@pytest.fixture
def model_target(verified_machine, simulated_agent):
    record, *_ = verified_machine
    args = ["oc", "-p", str(record.root)]
    result = runner.invoke(
        app, [*args, "install", record.name, "--version", "2026.11.12"]
    )
    assert result.exit_code == 0, result.output
    model_memory(simulated_agent, ram_limit=2**31, swap_limit=0)
    (simulated_agent / "libgomp.so.1").touch()
    return [*args, "local-model", "install", record.name]


@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        (
            {"agents": {"defaults": {"model": {"primary": "other/choice"}}}},
            "already selects",
        ),
        (
            {
                "agents": {
                    "list": [
                        {"id": "one"},
                        {"id": "two", "default": True, "model": "other/choice"},
                    ]
                }
            },
            "already selects",
        ),
        (
            {
                "agents": {
                    "list": [
                        {"id": "one", "default": True},
                        {"id": "two", "default": True},
                    ]
                }
            },
            "ambiguous",
        ),
        (
            {"models": {"providers": {"asb-local": {"apiKey": "existing-key"}}}},
            "provider",
        ),
        ({"$include": "another-file"}, "ambiguous"),
        (
            {"agents": {"entries": {"personal": {"model": "other/choice"}}}},
            "already selects",
        ),
        ({"agents": {"entries": {}}}, "ambiguous"),
        ({"agents": {"list": [{"id": "one"}, {"id": "two"}]}}, "ambiguous"),
    ],
)
def test_local_model_preserves_existing_choices(
    model_target, simulated_agent, extra, reason
):
    config = simulated_agent / ".openclaw/openclaw.json"
    original = json.dumps({**json.loads(config.read_text()), **extra})
    config.write_text(original)
    result = runner.invoke(app, model_target)
    assert result.exit_code == 1, result.output
    assert reason in result.stderr
    assert not result.stdout
    assert "existing-key" not in result.output
    assert config.read_text() == original
    assert not (simulated_agent / "downloads").exists()


def test_local_model_prepares_verified_files(model_target, simulated_agent):
    config = simulated_agent / ".openclaw/openclaw.json"
    previous = config.read_bytes()
    result = runner.invoke(app, model_target)
    assert result.exit_code == 0, result.output
    assert "gateway verified the starter model asb-local/lfm1200" in result.stdout
    assert "731 MB" in result.stderr and "ten minutes" in result.stderr
    assert "2048 MiB RAM" in result.stderr and "0 MiB swap" in result.stderr
    assert "4 GB" in result.stderr and "2 GiB" in result.stderr
    assert "guest-local-secret" not in result.output
    active = json.loads(config.read_bytes())
    assert active["gateway"] == json.loads(previous)["gateway"]
    assert active["agents"]["defaults"]["model"]["primary"] == "asb-local/lfm1200"
    assert next(simulated_agent.rglob("llama-server")).is_file()
    assert next(simulated_agent.rglob("*.gguf")).read_bytes() == b"weights"
    downloads = simulated_agent / "downloads"
    downloads.unlink()
    (simulated_agent / "space").write_text("2")
    repeat = runner.invoke(app, model_target)
    assert repeat.exit_code == 0, repeat.output
    assert json.loads(config.read_bytes()) == active
    assert not downloads.exists()


@pytest.mark.parametrize("failure", ["bad", "interrupted"])
def test_local_model_retries_interrupted_download(
    model_target, simulated_agent, failure
):
    fault = simulated_agent / failure
    fault.touch()
    result = runner.invoke(app, model_target)
    assert result.exit_code == 1, result.output
    assert "Retry:" in result.stderr
    if failure == "bad":
        assert "checksum mismatch" in result.stderr
    assert not list(simulated_agent.rglob("*.gguf"))
    fault.unlink()
    repeat = runner.invoke(app, model_target)
    assert repeat.exit_code == 0, repeat.output
    urls = (simulated_agent / "downloads").read_text()
    assert urls.count(".tar.gz") == 1
    assert urls.count(".gguf") == 2


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("unsupported", "Unsupported architecture"),
        ("space", "1 MiB available"),
        ("occupied", "8081"),
        (".local/share/asb/openclaw/local-model", "ownership"),
        (".config/systemd/user/asb-local-model.service", "service"),
        ("unhealthy", "--resume"),
    ],
)
def test_local_model_refuses_before_download(
    model_target, simulated_agent, fault, reason
):
    conflict = simulated_agent / fault
    conflict.write_text("1")
    result = runner.invoke(app, model_target)
    assert result.exit_code == 1, result.output
    assert reason in result.stderr
    assert not (simulated_agent / "downloads").exists()
    assert conflict.read_text() == "1"


def test_local_model_stopped_target(verified_machine, stopped_server, simulated_agent):
    record, *_ = verified_machine
    args = [
        "openclaw",
        "--project",
        str(record.root),
        "local-model",
        "install",
        record.id,
    ]
    stopped = runner.invoke(app, args)
    assert stopped.exit_code == 1
    assert f"local-model install {record.qualified_id} --start" in stopped.stderr
    assert not stopped_server
    started = runner.invoke(app, [*args, "--start"])
    assert started.exit_code == 1
    assert len(stopped_server) == 1
    assert "OpenClaw is not installed" in started.stderr


def test_local_model_rechecks_target_after_gateway_check(
    model_target, verified_machine, monkeypatch, simulated_agent
):
    from asb.hetzner_guest import GuestSSH

    record, *_ = verified_machine
    original = GuestSSH.run

    def change_target(*args, **kwargs):
        result = original(*args, **kwargs)
        if '"passed": true' in result.stdout:
            record.path.unlink()
        return result

    monkeypatch.setattr(GuestSSH, "run", change_target)
    result = runner.invoke(app, model_target)
    assert result.exit_code == 1, result.output
    assert not (simulated_agent / "downloads").exists()


def test_local_model_picker_prepares_private_openmp_if_missing(
    model_target, simulated_agent, monkeypatch
):
    from asb import machine_cli

    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    (simulated_agent / "libgomp.so.1").unlink()
    result = runner.invoke(app, model_target[:-1])
    assert result.exit_code == 0, result.output
    assert (
        next(simulated_agent.rglob("llama-server")).parent / "libgomp.so.1"
    ).is_file()


def test_model_download_reports_curl_error_without_urls(model_target, simulated_agent):
    (simulated_agent / "http-failure").touch()
    failure = runner.invoke(app, model_target)
    assert failure.exit_code == 1
    assert "curl exit 22" in failure.stderr
    assert (
        "guest-local-secret" not in failure.output and "https://" not in failure.output
    )


def test_hetzner_starter_model_diagnostics(
    ready_machine, model_target, simulated_agent
):
    from model_checks import check_model_diagnostics

    record, _ = ready_machine
    check_model_diagnostics(record, lambda: runner.invoke(app, model_target))
