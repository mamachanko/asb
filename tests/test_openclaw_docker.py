import json
import shlex
import subprocess

import pytest
from simulated_guest import doctor_response, model_memory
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
            if (data := doctor_response(" ".join(args[-3:]))) is not None:
                return subprocess.CompletedProcess(args, 0, json.dumps(data), "")
            if not gateway and args[-1].startswith("/usr/bin/python3 -c "):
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


def test_status_explains_legacy_container_without_suggesting_doctor(
    tmp_path, container
):
    result = CliRunner().invoke(
        app, ["machine", "--project", str(tmp_path), "status", "sandbox", "--details"]
    )
    assert result.exit_code == 0
    assert "runit" in result.stdout and "Create a new machine" in result.stdout
    assert "Guest unreachable" not in result.stdout
    assert "doctor" not in result.stdout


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


@pytest.fixture
def guest_commands(tmp_path, container):
    info, gateway = container
    gateway.clear()
    info["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]

    def invoke(command, *args):
        return CliRunner().invoke(
            app, ["machine", "--project", str(tmp_path), command, "sandbox", *args]
        )

    return invoke


@pytest.fixture
def colliding_machine(tmp_path, container):
    info, _ = container
    record = Inventory(tmp_path).records()[0]
    state = json.loads(record.path.read_text())
    record.path.unlink()
    record.id = "a" * 32
    state.update(id=record.id)
    info["Config"]["Labels"]["dev.asb.machine"] = record.id
    shadow = record.path.with_name("b" * 32 + ".json")
    shadow.write_text(json.dumps({**state, "id": shadow.stem, "name": record.id}))
    record.path.write_text(json.dumps(state))
    return record


def recovery_id(root):
    [record] = Inventory(root).records()
    return f"{record.inventory_id}:{record.id}"


def test_colliding_name_and_id_retries_preserve_selection_and_start_consent(
    tmp_path, container, colliding_machine, monkeypatch
):
    monkeypatch.setattr("asb.machine_cli._terminal", lambda: True)
    record = colliding_machine
    state = json.loads(record.path.read_text())
    state.update(name="b" * 32)
    record.path.write_text(json.dumps(state))
    info, gateway = container
    info["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    info["State"]["Status"] = "exited"
    gateway.update(passed=False, detail="Failed gateway check")
    project = ["--project", str(tmp_path)]
    report = CliRunner().invoke(
        app, ["machine", *project, "status", "--details"], input="1\n"
    )
    assert report.exit_code == 0, report.output
    target = f"{record.inventory_id}:{record.id}"
    assert f"shell {target} --start" in report.stdout
    retry = CliRunner().invoke(
        app,
        ["openclaw", *project, "install", "--start", "--version", "2026.11.12"],
        input="1\n",
    )
    assert retry.exit_code == 1, retry.output
    assert f"install {target} --version 2026.11.12 --start" in retry.stderr
    command = shlex.split(retry.stderr.split("Retry: ")[-1])
    record.path.unlink()
    info["State"]["Status"] = "exited"
    missing = CliRunner().invoke(app, command[command.index("openclaw") :])
    assert missing.exit_code == 1
    assert "No unique recorded machine" in missing.stderr
    assert info["State"]["Status"] == "exited"


@pytest.mark.parametrize("options", [(), ("--details",)])
def test_suggested_doctor_reaches_the_machine_when_id_is_ambiguous(
    guest_commands, colliding_machine, options
):
    state = json.loads(colliding_machine.path.read_text())
    state.update(readiness="failed", checked_at="2025-01-02T03:04:05+00:00")
    colliding_machine.path.write_text(json.dumps(state))
    report = guest_commands("status", *options)
    assert "Complete" in report.stdout and "Failed" in report.stdout
    assert "openclaw --project" not in report.stdout
    command = shlex.split(report.stdout.strip().splitlines()[-1])
    assert command[-2:] == [
        "doctor",
        f"{colliding_machine.inventory_id}:{colliding_machine.id}",
    ]
    doctor = CliRunner().invoke(app, command[command.index("machine") :])
    assert doctor.exit_code == 0, doctor.output
    assert "sandbox is ready" in doctor.stdout


@pytest.mark.parametrize("power", ["running", "exited"])
def test_docker_baseline_needs_fresh_verification(
    tmp_path, guest_commands, container, power
):
    info, _ = container
    info["State"]["Status"] = power
    record = Inventory(tmp_path).records()[0]
    state = json.loads(record.path.read_text())
    state.update(
        step="baseline",
        readiness="ready",
        checked_at="2025-01-02T03:04:05+00:00",
        error="Previous verification interrupted",
    )
    record.path.write_text(json.dumps(state))
    before = record.path.read_bytes()
    target = recovery_id(tmp_path)
    action = "doctor" if power == "running" else "create --resume"
    for options in ((), ("--details",)):
        report = guest_commands("status", *options)
        assert report.exit_code == 0
        assert "Incomplete (baseline)" in report.stdout
        assert "Previous verification interrupted" in report.stdout
        assert f"{action} {target}" in report.stdout
        assert "openclaw --project" not in report.stdout
    saved = json.loads(guest_commands("status", "--json").stdout)
    assert saved["setup_detail"] is None and saved["setup_step"] == "baseline"
    assert saved["readiness"] == "ready"
    listing = CliRunner().invoke(app, ["machine", "--project", str(tmp_path), "ls"])
    assert "Verify" in listing.stdout and "Passed" in listing.stdout
    assert record.path.read_bytes() == before
    assert info["State"]["Status"] == power

    check = guest_commands("doctor")
    saved = json.loads(guest_commands("status", "--json").stdout)
    if power == "running":
        assert check.exit_code == 0, check.output
        assert saved["setup_step"] == "ready" and saved["readiness"] == "ready"
        assert json.loads(record.path.read_text())["error"] is None
    else:
        assert check.exit_code == 1
        assert f"create --resume {target}" in check.stderr
        assert saved["setup_step"] == "baseline" and saved["readiness"] == "failed"
        assert info["State"]["Status"] == "exited"


@pytest.mark.parametrize("power", ["paused", "dead", "restarting", "removing"])
def test_blocked_docker_baseline_needs_provider_attention(
    tmp_path, guest_commands, container, power
):
    info, _ = container
    info["State"]["Status"] = power
    [record] = Inventory(tmp_path).records()
    state = json.loads(record.path.read_text())
    record.path.write_text(json.dumps({**state, "step": "baseline"}))
    for args in (("status",), ("status", "--details"), ("doctor",)):
        result = guest_commands(*args)
        assert result.exit_code == int(args[0] == "doctor")
        assert "resolve it with Docker first" in result.output
        assert "create --resume" not in result.output
    assert info["State"]["Status"] == power


@pytest.mark.parametrize("step", ["baseline", "ready"])
def test_failed_machine_check_preserves_setup_and_takes_priority(
    tmp_path, guest_commands, container, step
):
    info, _ = container
    info["HostConfig"]["Privileged"] = True
    [record] = Inventory(tmp_path).records()
    state = json.loads(record.path.read_text())
    record.path.write_text(json.dumps({**state, "step": step}))

    check = guest_commands("doctor")
    assert check.exit_code == 1
    assert "FAIL  isolation" in check.stdout
    assert "openclaw --project" not in check.stderr
    saved = json.loads(guest_commands("status", "--json").stdout)
    assert saved["setup_step"] == step
    assert saved["readiness"] == "failed"
    for options in ((), ("--details",)):
        report = guest_commands("status", *options)
        assert f"doctor {record.qualified_id}" in report.stdout
        assert "openclaw --project" not in report.stdout


def test_status_and_doctor_wait_for_guest_installer_lock(tmp_path, guest_commands):
    import fcntl

    runtime = tmp_path / ".openclaw"
    runtime.mkdir()
    (runtime / ".asb-managed").write_text("requested 2026.8.2-beta.4")
    lock = tmp_path / ".local/share/asb/openclaw/install.lock"
    lock.parent.mkdir(parents=True)
    with lock.open("a") as busy:
        fcntl.flock(busy, fcntl.LOCK_EX)
        status = guest_commands("status", "--json")
        doctor = guest_commands("doctor")
    assert status.exit_code == 0 and not status.stderr
    gateway = json.loads(status.stdout)["openclaw"]
    assert gateway["installed"] is None and gateway["version"] is None
    assert gateway["gateway"] == "unknown"
    assert "still running" in gateway["detail"]
    assert "requested 2026.8.2-beta.4" in gateway["detail"]
    assert doctor.exit_code == 1
    assert "Wait" in doctor.stdout
    assert "openclaw --project" not in doctor.stderr


def test_interrupted_download_offers_resume_without_overriding_saved_release(
    tmp_path, guest_commands
):
    version = "2026.8.2-beta.4"
    (tmp_path / "interrupt-runtime").touch()
    install = ["openclaw", "--project", str(tmp_path), "install", "sandbox"]
    failed = CliRunner().invoke(app, [*install, "--version", version])
    assert failed.exit_code == 1
    status = guest_commands("status", "--json")
    assert status.exit_code == 0 and not status.stderr
    gateway = json.loads(status.stdout)["openclaw"]
    assert set(gateway) == {"installed", "version", "gateway", "detail"}
    assert gateway["installed"] is None and gateway["version"] is None
    assert gateway["gateway"] == "unknown"
    assert "interrupted" in gateway["detail"]
    assert f"requested {version}" in gateway["detail"]
    retry = f"openclaw --project {tmp_path} install {recovery_id(tmp_path)} --resume"
    assert retry in guest_commands("status", "--details").stdout
    assert retry in guest_commands("status").stdout
    assert "--version" not in guest_commands("status").stdout
    doctor = guest_commands("doctor")
    assert doctor.exit_code == 1
    assert retry in doctor.stderr
    assert "logs" not in doctor.stderr
    assert "PASS  Operator shell" in doctor.stdout
    assert not (tmp_path / ".local/bin/openclaw").exists()

    (tmp_path / "interrupt-runtime").unlink()
    (tmp_path / "services").mkdir()
    (tmp_path / "interrupt-runit").touch()
    corrected = CliRunner().invoke(app, [*install, "--resume", "--version", "2026.9.1"])
    assert corrected.exit_code == 1, corrected.output
    gateway = json.loads(guest_commands("status", "--json").stdout)["openclaw"]
    assert gateway["version"] == "2026.9.1"
    assert gateway["gateway"] == "unhealthy"


def test_legacy_partial_offers_release_selection(tmp_path, guest_commands):
    runtime = tmp_path / ".openclaw"
    runtime.mkdir()
    (runtime / ".asb-managed").touch()
    report = guest_commands("status", "--details")
    assert report.exit_code == 0
    assert "Choose a release" in report.stdout
    assert (
        f"openclaw --project {tmp_path} install {recovery_id(tmp_path)} --resume"
        in report.stdout
    )
    assert "--version None" not in report.stdout
    assert not (tmp_path / ".local").exists()


@pytest.mark.parametrize("damage", ["version", "ownership", "marker"])
def test_damaged_install_never_offers_a_new_release(tmp_path, guest_commands, damage):
    runtime = tmp_path / ".openclaw"
    wrapper = runtime / "bin/openclaw"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text("unreadable" if damage == "version" else "2026.8.2")
    if damage != "ownership":
        (runtime / ".asb-managed").write_text(
            "installed" if damage == "version" else "requested invalid"
        )
    status = guest_commands("status", "--json")
    gateway = json.loads(status.stdout)["openclaw"]
    assert gateway["version"] is None and gateway["gateway"] == "unknown"
    assert "interrupted" not in gateway["detail"]
    assert "openclaw --project" not in guest_commands("status", "--details").stdout
    doctor = guest_commands("doctor")
    assert doctor.exit_code == 1
    assert "openclaw --project" not in doctor.stderr


def test_doctor_waits_for_local_install_without_changing_readiness(tmp_path, container):
    inventory = Inventory(tmp_path)
    with inventory.locked_record("sandbox", "install OpenClaw on") as record:
        before = record.path.read_bytes()
        result = CliRunner().invoke(
            app, ["machine", "--project", str(tmp_path), "doctor", "sandbox"]
        )
        assert result.exit_code == 1
        assert "Wait" in result.stderr and "install OpenClaw" in result.stderr
        assert record.path.read_bytes() == before


def test_listener_conflict_blocks_interrupted_recovery(tmp_path, guest_commands):
    runtime = tmp_path / ".openclaw"
    runtime.mkdir()
    (runtime / ".asb-managed").write_text("requested 2026.8.2")
    (tmp_path / "starts").touch()
    report = guest_commands("status", "--details")
    assert "independent" in report.stdout
    assert "openclaw --project" not in report.stdout


@pytest.mark.parametrize(
    "issue", ["not listening", "launcher is missing", "service is missing"]
)
def test_failed_start_and_missing_launcher_keep_installed_release(
    tmp_path, guest_commands, issue
):
    (tmp_path / "services").mkdir()
    (tmp_path / "interrupt-runit").touch()
    install = ["openclaw", "--project", str(tmp_path), "install", "sandbox"]
    failed = CliRunner().invoke(app, [*install, "--version", "2026.8.2"])
    assert failed.exit_code == 1
    launcher = tmp_path / ".local/bin/openclaw"
    if issue == "launcher is missing":
        launcher.unlink()
    elif issue == "service is missing":
        (tmp_path / "services/openclaw").rename(tmp_path / "disabled")
    status = guest_commands("status", "--json")
    gateway = json.loads(status.stdout)["openclaw"]
    assert gateway["gateway"] == "unhealthy"
    assert gateway["installed"] is True and gateway["version"] == "2026.8.2"
    assert issue in gateway["detail"]
    doctor = guest_commands("doctor")
    assert doctor.exit_code == 1
    assert "2026.8.2" in doctor.stdout and "interrupted" not in doctor.stdout
    assert f"logs {recovery_id(tmp_path)}" in doctor.stderr
    assert launcher.exists() == (issue != "launcher is missing")


@pytest.mark.parametrize("step", ["baseline", "ready"])
def test_doctor_isolates_failed_gateway_from_machine_readiness(
    tmp_path, container, step
):
    [record] = Inventory(tmp_path).records()
    state = json.loads(record.path.read_text())
    record.path.write_text(json.dumps({**state, "step": step}))
    info, gateway = container
    info["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    gateway.update(installed=True, version="2026.11.12", passed=False, detail="Stopped")
    machine = ["machine", "--project", str(tmp_path)]
    result = CliRunner().invoke(app, [*machine, "doctor", "sandbox"])
    assert result.exit_code == 1, result.stdout
    assert "PASS  Operator shell" in result.stdout
    assert "FAIL  OpenClaw gateway · Stopped" in result.stdout
    assert "failed readiness checks" not in result.stderr
    assert (
        f"asb openclaw --project {tmp_path} install {recovery_id(tmp_path)} --resume"
        in result.stderr
    )
    assert (
        f"asb openclaw --project {tmp_path} logs {recovery_id(tmp_path)}"
        in result.stderr
    )
    status = CliRunner().invoke(app, [*machine, "status", "sandbox", "--json"])
    report = json.loads(status.stdout)
    assert report["setup_step"] == "ready"
    assert report["readiness"] == "ready"
    assert report["openclaw"]["gateway"] == "unhealthy"


def test_doctor_skips_confirmed_absence(tmp_path, container):
    info, gateway = container
    info["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    gateway.clear()  # Probe the empty guest for both OpenClaw and the local model.
    result = CliRunner().invoke(app, ["machine", "--project", str(tmp_path), "doctor"])
    assert result.exit_code == 0, result.stderr
    assert "SKIP  OpenClaw gateway" in result.stdout
    assert "SKIP  Local model" in result.stdout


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
    config = tmp_path / ".openclaw/openclaw.json"
    original_config = config.read_bytes()
    (tmp_path / "unhealthy").touch()
    assert runner.invoke(app, requested).exit_code == 0
    assert config.read_bytes() == original_config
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
        '{"token":\n  "gateway-private"}',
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


@pytest.fixture
def docker_model(tmp_path, guest_commands):
    runner = CliRunner()
    args = ["oc", "-p", str(tmp_path)]
    (tmp_path / "services").mkdir()
    interrupt = tmp_path / "interrupt-runit"
    interrupt.touch()
    gateway = [*args, "install", "sandbox", "--version", "2026.11.12"]
    assert runner.invoke(app, gateway).exit_code == 1
    interrupt.unlink()
    (tmp_path / "services/openclaw/supervise").mkdir()
    (tmp_path / "services/openclaw/supervise/ok").touch()
    (tmp_path / "proc/123").mkdir(parents=True)
    (tmp_path / "starts").touch()
    restored = runner.invoke(app, gateway)
    assert restored.exit_code == 0, restored.output
    model_memory(tmp_path)
    return lambda: runner.invoke(app, [*args, "local-model", "install", "sandbox"])


def test_login_before_install_does_not_create_openclaw(
    tmp_path, guest_commands, monkeypatch
):
    monkeypatch.setattr(subprocess, "call", lambda *a, **kw: 0)
    result = guest_commands("codex-login")
    assert result.exit_code == 0, result.output
    assert not (tmp_path / ".openclaw").exists()
    assert "failed" not in result.output


@pytest.mark.parametrize("existing", [None, "asb-local/lfm1200", "custom/model"])
def test_login_after_install_respects_the_default_agent(
    tmp_path, guest_commands, docker_model, codex_catalog, monkeypatch, existing
):
    config = tmp_path / ".openclaw/openclaw.json"
    initial = json.loads(config.read_text())
    agent = {"id": "personal", "default": True}
    if existing:
        agent["model"] = existing
    initial["agents"] = {"list": [{"id": "other", "model": "other/model"}, agent]}
    config.write_text(json.dumps(initial))
    before = config.read_bytes()

    def login(args, **kwargs):
        assert args[-3:] == ["codex", "login", "--device-auth"]
        (tmp_path / "codex-login").write_text("Logged in using ChatGPT")
        return 0

    monkeypatch.setattr(subprocess, "call", login)
    result = guest_commands("codex-login")
    assert result.exit_code == 0, result.output
    assert result.stdout == ""
    if existing:
        assert "Kept the existing" in result.stderr
        assert config.read_bytes() == before
        assert not (tmp_path / "codex-operations").exists()
    else:
        assert "OpenClaw uses openai/first-choice" in result.stderr
        state = json.loads(config.read_text())
        assert state["gateway"] == initial["gateway"]
        agent["model"] = {"primary": "openai/first-choice"}
        assert state["agents"] == initial["agents"]


def test_docker_model_connects_the_default_agent(tmp_path, docker_model):
    config = tmp_path / ".openclaw/openclaw.json"
    initial = json.loads(config.read_text())
    initial.update(
        agents={
            "defaults": {"workspace": "/some/workspace"},
            "list": [
                {"id": "other", "model": "other/model"},
                {"id": "personal", "default": True},
            ],
        },
        models={"providers": {"other": {"apiKey": "guest-local-secret"}}},
        tools={"profile": "full"},
        skills={"entries": {"example": {"enabled": True}}},
        channels={"signal": {"enabled": False}},
    )
    config.write_text(json.dumps(initial))
    result = docker_model()
    assert result.exit_code == 0, result.output
    assert "gateway" in result.stdout and "asb-local/lfm1200" in result.stdout
    assert "guest-local-secret" not in result.output
    assert (tmp_path / "services/asb-local-model/run").is_file()
    current = json.loads(config.read_text())
    provider = current["models"]["providers"].pop("asb-local")
    assert provider["baseUrl"] == "http://127.0.0.1:8081/v1"
    assert provider["models"][0]["contextWindow"] == 32768
    assert current["agents"]["list"][1].pop("model") == {"primary": "asb-local/lfm1200"}
    assert current == initial
    assert (tmp_path / "routed-agent").read_text() == "personal"


def test_docker_model_refuses_foreign_listener_on_start(tmp_path, docker_model):
    (tmp_path / "foreign-listener").touch()
    result = docker_model()
    assert result.exit_code == 1, result.output
    assert "8081" in result.stderr and not result.stdout
    assert not (tmp_path / "model-request").exists()


@pytest.mark.parametrize("failure", ["wrong-model", "empty-text", "load-failure"])
def test_failed_inference_keeps_verified_downloads(tmp_path, docker_model, failure):
    fault = tmp_path / failure
    fault.touch()
    config = tmp_path / ".openclaw/openclaw.json"
    before = config.read_bytes()
    result = docker_model()
    assert result.exit_code == 1, result.output
    assert "starter model" in result.stderr.lower() and "Retry:" in result.stderr
    assert not result.stdout
    assert "guest-local-secret" not in result.output
    assert config.read_bytes() == before
    assert next(tmp_path.rglob("*.gguf")).read_bytes() == b"weights"

    fault.unlink()
    (tmp_path / "downloads").unlink()
    retry = docker_model()
    assert retry.exit_code == 0, retry.output
    assert not (tmp_path / "downloads").exists()


@pytest.mark.parametrize("filename", ["run", "log/run", "log/main/config", "notes"])
def test_docker_model_refuses_changed_runit_service(tmp_path, docker_model, filename):
    (tmp_path / "empty-text").touch()
    assert docker_model().exit_code == 1
    (tmp_path / "empty-text").unlink()
    (tmp_path / "model-request").unlink()
    changed = tmp_path / "services/asb-local-model" / filename
    changed.write_text("operator file")
    retry = docker_model()
    assert retry.exit_code == 1, retry.output
    assert "ownership" in retry.stderr
    assert not (tmp_path / "model-request").exists()
    assert changed.read_text() == "operator file"


@pytest.mark.parametrize(
    "failure",
    [
        "invalid-config",
        "infer-timeout",
        {"outputs": [{"text": "  "}]},
        {"provider": "guest-local-secret"},
        {"model": "another"},
        {"attempts": [{"provider": "guest-local-secret"}]},
        {"transport": "direct"},
        {"ok": False},
    ],
)
def test_failed_route_restores_gateway_and_preserves_assets(
    tmp_path, docker_model, failure
):
    config = tmp_path / ".openclaw/openclaw.json"
    initial = json.loads(config.read_text())
    if isinstance(failure, str):
        (tmp_path / failure).touch()
    else:
        response = {
            "ok": True,
            "capability": "model.run",
            "transport": "gateway",
            "provider": "asb-local",
            "model": "lfm1200",
            "attempts": [],
            "outputs": [{"text": "guest-local-secret"}],
        }
        (tmp_path / "infer").write_text(json.dumps(response | failure))
    result = docker_model()
    assert result.exit_code == 1, result.output
    assert not result.stdout
    assert "guest-local-secret" not in result.output
    assert "gateway is healthy" in result.stderr
    assert f"local-model install {recovery_id(tmp_path)}" in result.stderr
    assert json.loads(config.read_text()) == initial
    assert next(tmp_path.rglob("*.gguf")).read_bytes() == b"weights"


@pytest.mark.parametrize("edit", ["provider", "primary", "reference", "unrelated"])
def test_activation_conflict_preserves_later_edits(tmp_path, docker_model, edit):
    config = tmp_path / ".openclaw/openclaw.json"
    initial = json.loads(config.read_text())
    (tmp_path / "edit").write_text(edit)
    if edit == "unrelated":
        (tmp_path / "infer").write_text("bad json")
    result = docker_model()
    assert result.exit_code == 1, result.output
    assert "operator-key" not in result.output
    assert not result.stdout
    assert f"logs {recovery_id(tmp_path)}" in result.stderr
    state = json.loads(config.read_text())
    assert state["tools"] == {"profile": "full"}
    assert state["gateway"] == initial["gateway"]
    model = state.get("agents", {}).get("defaults", {}).get("model")
    if edit == "primary":
        assert model == {"primary": "other/model"}
    else:
        assert model is None
    local = state.get("models", {}).get("providers", {}).get("asb-local")
    if edit == "provider":
        assert local["apiKey"] == "operator-key"
        assert "provider" in result.stderr
    elif edit == "reference":
        assert local["baseUrl"] == "http://127.0.0.1:8081/v1"
    else:
        assert local is None


@pytest.mark.parametrize(
    "change", ["invalid-original", "replace-gateway", "select-model"]
)
def test_activation_rechecks_gateway_before_edit(tmp_path, docker_model, change):
    (tmp_path / change).touch()
    config = tmp_path / ".openclaw/openclaw.json"
    initial = json.loads(config.read_text())
    result = docker_model()
    assert result.exit_code == 1, result.output
    assert "guest-local-secret" not in result.output
    if change == "invalid-original":
        assert not (tmp_path / "downloads").exists()
    if change == "select-model":
        initial["agents"] = {"defaults": {"model": "other/choice"}}
    assert json.loads(config.read_text()) == initial
    assert not (tmp_path / "routed-agent").exists()


def test_repair_restores_missing_server_from_verified_archive(tmp_path, docker_model):
    assert docker_model().exit_code == 0
    (tmp_path / "model-running").unlink()
    (tmp_path / "downloads").unlink()
    server = next(tmp_path.rglob("llama-server"))
    server.unlink()
    extra = server.parent / "operator-file"
    extra.touch()
    assert docker_model().exit_code == 1
    assert not server.exists()
    extra.unlink()
    retry = docker_model()
    assert retry.exit_code == 0, retry.output
    assert server.is_file()
    assert not (tmp_path / "downloads").exists()


def test_model_retry_verifies_route_without_touching_configuration(
    tmp_path, docker_model
):
    assert docker_model().exit_code == 0
    config = tmp_path / ".openclaw/openclaw.json"
    previous = config.stat().st_ino, config.read_bytes()
    (tmp_path / "routed-agent").unlink()
    (tmp_path / "downloads").unlink()

    result = docker_model()

    assert result.exit_code == 0, result.output
    assert "gateway verified" in result.stdout
    assert previous == (config.stat().st_ino, config.read_bytes())
    assert (tmp_path / "routed-agent").read_text() == "main"
    assert not (tmp_path / "downloads").exists()


@pytest.mark.parametrize("selection", ["replacement", "override", "removed", "unset"])
def test_model_repair_preserves_new_choice(tmp_path, docker_model, selection):
    assert docker_model().exit_code == 0
    config = tmp_path / ".openclaw/openclaw.json"
    changed = json.loads(config.read_text())
    agents = changed["agents"]
    if selection == "override":
        agents["entries"] = {"main": {"model": {"primary": "other/choice"}}}
    elif selection == "unset":
        del agents["defaults"]["model"]
    else:
        agents["defaults"]["model"] = "other/choice"
        if selection == "removed":
            del changed["models"]["providers"]["asb-local"]
    config.write_text(json.dumps(changed))
    (tmp_path / "routed-agent").unlink()
    (tmp_path / "model-running").unlink()
    (tmp_path / "model-request").unlink()
    (tmp_path / "downloads").unlink()

    result = docker_model()

    assert result.exit_code == 0, result.output
    assert "not selected" in result.stdout
    assert config.read_text() == json.dumps(changed)
    assert (tmp_path / "model-running").exists()
    assert (tmp_path / "model-request").exists()
    assert not (tmp_path / "routed-agent").exists()
    assert not (tmp_path / "downloads").exists()


def test_model_retry_keeps_uncertain_rollback_for_review(tmp_path, docker_model):
    (tmp_path / "edit").write_text("reference")
    assert docker_model().exit_code == 1
    (tmp_path / "edit").unlink()
    (tmp_path / "routed-agent").unlink()
    config = tmp_path / ".openclaw/openclaw.json"
    previous = config.read_bytes()

    result = docker_model()

    assert result.exit_code == 1, result.output
    assert "Review" in result.stderr
    assert not result.stdout
    assert not (tmp_path / "routed-agent").exists()
    assert config.read_bytes() == previous


@pytest.mark.parametrize("when", ["before-activation", "after-activation"])
def test_model_retry_resumes_interrupted_activation(tmp_path, docker_model, when):
    fault = tmp_path / when
    fault.touch()
    result = docker_model()
    assert result.exit_code == 1, result.output
    assert not result.stdout
    assert not (tmp_path / "routed-agent").exists()
    assert "Verified starter model service" in result.stderr
    assert "Gateway routing" in result.stderr
    assert f"local-model logs {recovery_id(tmp_path)}" in result.stderr
    assert f"local-model install {recovery_id(tmp_path)}" in result.stderr
    (tmp_path / "downloads").unlink()
    fault.unlink()

    retry = docker_model()
    assert retry.exit_code == 0, retry.output
    assert (tmp_path / "routed-agent").read_text() == "main"
    assert not (tmp_path / "downloads").exists()
    config = json.loads((tmp_path / ".openclaw/openclaw.json").read_text())
    assert config["agents"]["defaults"]["model"]["primary"] == "asb-local/lfm1200"


def test_failed_retry_reverts_interrupted_activation(tmp_path, docker_model):
    config = tmp_path / ".openclaw/openclaw.json"
    baseline = json.loads(config.read_text())
    fault = tmp_path / "after-activation"
    fault.touch()
    assert docker_model().exit_code == 1
    fault.unlink()
    (tmp_path / "infer").write_text("bad json")
    result = docker_model()
    assert result.exit_code == 1
    assert "gateway is healthy" in result.stderr
    assert json.loads(config.read_text()) == baseline


def test_model_retry_waits_for_guest_lock(tmp_path, docker_model):
    import fcntl

    with (tmp_path / ".local/share/asb/openclaw/install.lock").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = docker_model()
        assert result.exit_code == 1, result.output
        assert "busy" in result.stderr
        assert f"local-model install {recovery_id(tmp_path)}" in result.stderr
        assert "--resume" not in result.stderr
        assert not result.stdout
        assert not (tmp_path / "downloads").exists()

    assert docker_model().exit_code == 0


def test_agent_without_primary_inherits_the_starter_model(
    tmp_path, docker_model, guest_commands
):
    assert docker_model().exit_code == 0
    config = tmp_path / ".openclaw/openclaw.json"
    changed = json.loads(config.read_text())
    changed["agents"]["entries"] = {"main": {"model": {"fallbacks": []}}}
    config.write_text(json.dumps(changed))
    (tmp_path / "model-running").unlink()
    assert guest_commands("doctor").exit_code == 1
    assert json.loads(guest_commands("status", "--json").stdout)["local_model"][
        "selected"
    ]
    (tmp_path / "routed-agent").unlink()
    assert docker_model().exit_code == 0
    assert (tmp_path / "routed-agent").read_text() == "main"


def test_starter_model_status_is_read_only(tmp_path, docker_model, guest_commands):
    before = guest_commands("status", "--json")
    assert before.exit_code == 0 and not before.stderr
    absent = json.loads(before.stdout)
    assert absent["local_model"]["installation"] == "absent"
    assert absent["local_model"]["selected"] is False
    assert docker_model().exit_code == 0
    (tmp_path / "routed-agent").unlink()
    result = guest_commands("status", "--json")
    assert result.exit_code == 0 and not result.stderr
    report = json.loads(result.stdout)
    assert report["openclaw"] == absent["openclaw"]
    assert report["checked_at"] == absent["checked_at"]
    model = report["local_model"]
    assert model["id"] == "asb-local/lfm1200"
    assert model["installation"] == "installed"
    assert model["service"] == "healthy"
    assert model["selected"] is True
    assert not (tmp_path / "routed-agent").exists()


def test_selected_model_failure_is_separate_from_readiness(
    tmp_path, docker_model, guest_commands
):
    assert docker_model().exit_code == 0
    assert "PASS  Local model" in guest_commands("doctor").stdout
    (tmp_path / "wrong-model").touch()
    doctor = guest_commands("doctor")
    assert doctor.exit_code == 1
    assert "FAIL  Local model" in doctor.stdout
    assert "PASS  OpenClaw gateway" in doctor.stdout
    repair = (
        f"openclaw --project {tmp_path} local-model install {recovery_id(tmp_path)}"
    )
    assert repair in doctor.stderr
    assert "remove" not in doctor.stderr and "guest-local-secret" not in doctor.output
    for options in ((), ("--details",)):
        result = guest_commands("status", *options)
        assert result.exit_code == 0
        assert "asb-local/lfm1200" in result.stdout
        assert "installed · service unhealthy · selected" in result.stdout
        assert repair in result.stdout
    report = json.loads(guest_commands("status", "--json").stdout)
    assert report["local_model"]["service"] == "unhealthy"
    assert report["local_model"]["selected"] is True
    assert report["openclaw"]["gateway"] == "healthy"
    assert report["readiness"] == "ready" and report["setup_step"] == "ready"


def test_docker_starter_model_diagnostics(tmp_path, docker_model):
    from model_checks import check_model_diagnostics

    check_model_diagnostics(Inventory(tmp_path).records()[0], docker_model)


def test_absent_openclaw_does_not_hide_unverified_local_files(tmp_path, guest_commands):
    local = tmp_path / ".local/share/asb/openclaw/local-model"
    local.mkdir(parents=True)
    (local / "owner.json").write_text("guest-local-secret")
    result = guest_commands("status", "--json")
    assert result.exit_code == 0
    report = json.loads(result.stdout)
    assert report["openclaw"]["installed"] is False
    assert report["local_model"]["installation"] == "unknown"
    assert "guest-local-secret" not in result.output
    assert "local-model remove" not in guest_commands("doctor").output
