import json
import shlex
import subprocess
from pathlib import Path
from uuid import UUID

import pytest
from terminal_fixtures import update_readiness
from typer.testing import CliRunner

from asb import machine
from asb.cli import app

TARGET = machine.DockerTarget("recorded", "engine-one", "unix:///recorded.sock")


class Docker:
    def __init__(self):
        self.containers = {}
        self.calls = []
        self.engine = TARGET.daemon_id
        self.endpoint = TARGET.endpoint
        self.fail_exec = None
        self.lose_allocation_response = False

    def run(self, args, *, timeout=60):
        self.calls.append(args)
        if args[1:3] == ["context", "inspect"]:
            return json.dumps([{"Endpoints": {"docker": {"Host": self.endpoint}}}])
        assert args[:3] == ["docker", "--context", TARGET.context]
        command = args[3:]
        if command[0] == "info":
            return self.engine
        if command[:2] == ["container", "ls"]:
            containers = list(self.containers.values())
            for index, arg in enumerate(command):
                if arg != "--filter":
                    continue
                value = command[index + 1]
                if value.startswith("name="):
                    name = value.removeprefix("name=^/").removesuffix("$")
                    containers = [c for c in containers if c["Name"] == f"/{name}"]
                else:
                    key, expected = value.removeprefix("label=").split("=", 1)
                    containers = [
                        c
                        for c in containers
                        if c["Config"]["Labels"].get(key) == expected
                    ]
            return "\n".join(c["Id"] for c in containers)
        if command[:2] == ["container", "create"]:
            cid = f"{len(self.containers) + 1:064x}"
            labels = {}
            for index, arg in enumerate(command):
                if arg == "--label":
                    key, value = command[index + 1].split("=", 1)
                    labels[key] = value
            self.containers[cid] = {
                "Id": cid,
                "Name": "/" + command[command.index("--name") + 1],
                "Config": {
                    "Labels": labels,
                    "Image": machine.IMAGE,
                    "Cmd": command[command.index(machine.IMAGE) + 1 :],
                    "User": "1001:1001",
                },
                "State": {"Status": "created", "Running": False},
                "HostConfig": {},
                "Mounts": [],
            }
            if self.lose_allocation_response:
                self.lose_allocation_response = False
                raise machine.MachineError("Connection lost after allocation")
            return cid
        if command[:2] == ["container", "inspect"]:
            return json.dumps([self.containers[command[2]]])
        if command[:2] == ["container", "start"]:
            self.containers[command[2]]["State"] = {
                "Status": "running",
                "Running": True,
            }
            return command[2]
        if command[:2] == ["container", "stop"]:
            self.containers[command[-1]]["State"] = {
                "Status": "exited",
                "Running": False,
            }
            return command[-1]
        if command[:2] == ["container", "rm"]:
            if self.containers[command[-1]]["State"]["Status"] == "running":
                raise machine.MachineError("Container is running")
            del self.containers[command[-1]]
            return command[-1]
        if command[0] == "exec":
            if self.fail_exec and self.fail_exec in command[-1]:
                raise machine.MachineError("Fixture provisioning failure")
            return ""
        raise AssertionError(command)

    def allocations(self):
        return [c for c in self.calls if c[3:5] == ["container", "create"]]


@pytest.fixture
def docker(monkeypatch):
    fixture = Docker()
    monkeypatch.setattr(machine, "_run", fixture.run)
    return fixture


@pytest.fixture
def inventory(tmp_path):
    return machine.Inventory.discover(tmp_path)


def test_create_records_verified_baseline_and_pins_every_operation(inventory, docker):
    record = machine.create_machine(inventory, "sandbox", TARGET)

    assert record.step == "ready"
    assert record.readiness == "ready"
    assert record.provisioned
    persisted = json.loads(record.path.read_text())
    assert persisted["provider_id"] == record.provider_id
    assert persisted["image"] == machine.IMAGE
    assert persisted["baseline"] == machine.BASELINE
    assert all(check["passed"] for check in persisted["checks"])
    allocation = docker.allocations()[0]
    assert f"{machine.INVENTORY_LABEL}={record.inventory_id}" in allocation
    assert f"{machine.MACHINE_LABEL}={record.id}" in allocation
    assert "1001:1001" in allocation
    assert "--publish" not in allocation
    assert "--privileged" not in allocation
    assert "--volume" not in allocation
    provider_calls = [c for c in docker.calls if c[1:3] != ["context", "inspect"]]
    assert all(c[:3] == ["docker", "--context", TARGET.context] for c in provider_calls)
    assert inventory.resolve(record.name).id == record.id
    assert inventory.resolve(record.id).id == record.id


def test_allocation_failure_keeps_intent_and_recovers_same_renamed_resource(
    inventory,
    docker,
):
    docker.lose_allocation_response = True
    with pytest.raises(machine.ProvisionError) as failure:
        machine.create_machine(inventory, "sandbox", TARGET)
    record = failure.value.record
    assert record.provider_id is None
    assert record.step == "intent"
    assert inventory.resolve(record.id).readiness == "failed"
    container = next(iter(docker.containers.values()))
    container["Name"] = "/renamed-after-allocation"

    resumed = machine.resume_machine(inventory, record.name)

    assert resumed.provider_id == container["Id"]
    assert resumed.step == "ready"
    assert len(docker.allocations()) == 1


@pytest.mark.parametrize(
    ("baseline", "login", "coding_tools"),
    [
        (machine.BASELINE, "agent", True),
        (machine.SHARED_AGENT_BASELINE, "agent", False),
        (machine.LEGACY_BASELINE, "operator", False),
    ],
)
def test_setup_failure_is_running_incomplete_and_resumes_same_resource(
    inventory, docker, baseline, login, coding_tools
):
    docker.fail_exec = "apt-get upgrade"
    with pytest.raises(machine.ProvisionError) as failure:
        machine.create_machine(inventory, "sandbox", TARGET)
    record = failure.value.record
    assert record.step == "allocated"
    assert not record.provisioned
    assert machine.observe_machine(record) == "running"
    record.baseline = baseline
    machine._save(record)
    docker.fail_exec = None

    resumed = machine.resume_machine(inventory, record.id)

    assert resumed.provider_id == record.provider_id
    assert resumed.step == "ready"
    assert resumed.shell_user == login
    assert resumed.shell_home == f"/home/{login}"
    assert len(docker.allocations()) == 1
    checks = {check["name"] for check in resumed.checks}
    for tool, name in (("claude", "Claude Code"), ("t3", "T3 Code")):
        assert (
            any(
                c[3] == "exec" and f"install_tool {tool} " in c[-1]
                for c in docker.calls
            )
            is coding_tools
        )
        assert (name in checks) is coding_tools


def test_native_tool_install_failure_resumes_before_readiness(inventory, docker):
    docker.fail_exec = "install_tool t3 0.1.18"
    with pytest.raises(
        machine.ProvisionError, match="Installing Claude Code and T3 Code"
    ) as failure:
        machine.create_machine(inventory, "sandbox", TARGET)
    record = failure.value.record
    assert record.step == "packages"
    assert record.checked_at is None

    docker.fail_exec = None
    resumed = machine.resume_machine(inventory, record.id)
    assert resumed.step == "ready"
    assert resumed.provider_id == record.provider_id
    assert len(docker.allocations()) == 1


@pytest.mark.parametrize(
    ("step", "setup_check"),
    [("allocated", "Package setup"), ("packages", "Baseline setup")],
)
@pytest.mark.parametrize("status", ["running", "exited"])
def test_doctor_reports_saved_setup_failure_without_guest_exec(
    inventory, docker, step, setup_check, status
):
    docker.fail_exec = "apt-get upgrade"
    with pytest.raises(machine.ProvisionError) as failure:
        machine.create_machine(inventory, "sandbox", TARGET)
    record = failure.value.record
    record.step = step
    record.error = (
        "\n  docker failed: E: Ubuntu repository connection timed out\nmore output"
    )
    machine._save(record)
    docker.containers[record.provider_id]["State"]["Status"] = status
    docker.calls.clear()

    checks = machine.doctor_machine(inventory, record.id).checks

    assert next(c for c in checks if c.name == setup_check) == machine.ReadinessCheck(
        setup_check, False, "docker failed: E: Ubuntu repository connection timed out"
    )
    assert checks[-1].passed is None
    assert "Claude Code, T3 Code" in checks[-1].name
    assert checks[-1].detail == "waiting for setup"
    assert not any(c[3] == "exec" for c in docker.calls)
    assert not any(c[3:5] == ["container", "start"] for c in docker.calls)
    saved = inventory.resolve(record.id)
    assert saved.error == record.error
    assert saved.step == step
    assert saved.readiness == "failed"
    assert all(type(c["passed"]) is bool for c in saved.checks)
    assert not any(c["name"] == checks[-1].name for c in saved.checks)


def test_doctor_uses_root_workdir_for_markers_and_checks_live_guest(inventory, docker):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    docker.fail_exec = "test -f /var/lib/asb/packages-updated"
    docker.calls.clear()

    checks = machine.doctor_machine(inventory, record.id).checks

    assert next(c for c in checks if c.name == "packages").passed is False
    assert next(c for c in checks if c.name == "baseline").passed is True
    guest_calls = [c for c in docker.calls if c[3] == "exec"]
    assert len(guest_calls) == 7
    for tool, version in (("claude", "2.1.352 (Claude Code)"), ("t3", "t3 v0.1.18")):
        assert any(
            f"{tool} --version" in c[-1] and version in c[-1] for c in guest_calls
        )
    for call in guest_calls[:2]:
        assert call[call.index("--user") + 1] == "0"
        assert call[call.index("--env") + 1] == "HOME=/root"
        assert call[call.index("--workdir") + 1] == "/"
    for call in guest_calls[2:]:
        assert call[call.index("--user") + 1] == "agent"
        assert call[call.index("--env") + 1] == "HOME=/home/agent"
        assert call[call.index("--workdir") + 1] == "/home/agent"


@pytest.mark.parametrize("container_exists", [True, False])
def test_doctor_diagnoses_intent_without_recovering_allocation(
    inventory, docker, container_exists
):
    docker.lose_allocation_response = True
    with pytest.raises(machine.ProvisionError) as failure:
        machine.create_machine(inventory, "sandbox", TARGET)
    record = failure.value.record
    if not container_exists:
        docker.containers.clear()
    docker.calls.clear()

    checks = machine.doctor_machine(inventory, record.id).checks

    assert next(c for c in checks if c.name == "Allocation").detail == record.error
    assert checks[-1].passed is None
    saved = inventory.resolve(record.id)
    assert saved.step == "intent"
    assert saved.provider_id is None
    assert not any(c[3] == "exec" for c in docker.calls)
    assert not any(c[3:5] == ["container", "start"] for c in docker.calls)


def test_incomplete_doctor_refuses_changed_identity_before_setup_checks(
    inventory, docker
):
    docker.fail_exec = "apt-get upgrade"
    with pytest.raises(machine.ProvisionError) as failure:
        machine.create_machine(inventory, "sandbox", TARGET)
    record = failure.value.record
    docker.containers[record.provider_id]["Config"]["Labels"] = {}
    docker.calls.clear()

    checks = machine.doctor_machine(inventory, record.id).checks

    assert len(checks) == 1
    assert checks[0].name == "identity"
    assert checks[0].passed is False
    assert "ownership" in checks[0].detail
    assert not any(c[3] == "exec" for c in docker.calls)


def test_setup_detail_is_compact_and_has_stage_fallbacks(inventory, docker):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    record.error = "\n \t" + "connection timed out " * 30 + "\nsecond error"
    assert record.setup_detail.startswith("connection timed out connection")
    assert len(record.setup_detail) == 220
    assert record.setup_detail.endswith("...")
    record.error = " \n "
    for step, stage in [
        ("intent", "Allocation"),
        ("allocated", "Package setup"),
        ("packages", "Baseline setup"),
    ]:
        record.step = step
        assert record.setup_detail == f"{stage} has not completed."


def test_provision_failure_does_not_treat_skipped_checks_as_failures(
    inventory, docker, monkeypatch
):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    monkeypatch.setattr(
        machine,
        "_readiness",
        lambda record: (
            "running",
            [
                machine.ReadinessCheck("packages", False, "marker missing"),
                machine.ReadinessCheck("Operator shell, Codex, Vim", None, "waiting"),
            ],
        ),
    )

    with pytest.raises(machine.ProvisionError) as failure:
        machine.resume_machine(inventory, record.id)

    assert str(failure.value) == "Checking machine readiness: packages: marker missing"
    assert inventory.resolve(record.id).readiness == "failed"


def test_engine_change_prevents_inspect_start_exec_or_allocation(inventory, docker):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    docker.engine = "another-engine"
    docker.calls.clear()

    with pytest.raises(machine.MachineError, match="recorded engine"):
        machine.machine_shell(record, start=True, terminal=False)
    with pytest.raises(machine.ProvisionError, match="recorded engine"):
        machine.resume_machine(inventory, record.name)

    assert all(c[1:3] == ["context", "inspect"] or c[3] == "info" for c in docker.calls)


def test_missing_recorded_container_never_allocates_replacement(inventory, docker):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    docker.containers.clear()
    with pytest.raises(machine.ProvisionError, match="refusing to replace"):
        machine.resume_machine(inventory, record.id)
    assert len(docker.allocations()) == 1
    assert machine.observe_machine(record) == "missing"


@pytest.mark.parametrize("passed", [True, False])
def test_status_retains_last_checks_after_later_provision_error(
    inventory, docker, passed
):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    machine._record_checks(record, [machine.ReadinessCheck("running", passed, "")])
    timestamp = record.checked_at
    docker.engine = "another-engine"
    with pytest.raises(machine.ProvisionError):
        machine.resume_machine(inventory, record.id)
    docker.engine = TARGET.daemon_id
    assert inventory.resolve(record.id).readiness == "failed"
    before = record.path.read_bytes()

    status = machine.status_machine(inventory, record.id)

    assert status.readiness == ("ready" if passed else "failed")
    assert status.checked_at == timestamp
    assert record.path.read_bytes() == before


def test_status_marks_baseline_complete_even_when_verification_failed(
    inventory, docker
):
    docker.fail_exec = f"test -f /var/lib/asb/{machine.BASELINE}"
    with pytest.raises(machine.ProvisionError) as failure:
        machine.create_machine(inventory, "sandbox", TARGET)
    record = failure.value.record

    status = machine.status_machine(inventory, record.id)

    assert status.setup_step == "baseline"
    assert status.setup_detail is None
    assert status.readiness == "failed"
    assert status.checked_at is not None


@pytest.mark.parametrize("problem", ["missing", "ownership", "engine"])
def test_status_fails_closed_on_missing_or_changed_resource(inventory, docker, problem):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    before = record.path.read_bytes()
    if problem == "missing":
        docker.containers.clear()
    elif problem == "ownership":
        docker.containers[record.provider_id]["Config"]["Labels"] = {}
    else:
        docker.engine = "another-engine"
    docker.calls.clear()

    with pytest.raises(
        machine.MachineError, match=r"missing|ownership|recorded engine"
    ):
        machine.status_machine(inventory, record.id)

    assert record.path.read_bytes() == before
    assert not any(c[3] == "exec" for c in docker.calls)
    assert not any(c[3:5] == ["container", "start"] for c in docker.calls)


@pytest.mark.parametrize("corruption", ["duplicate", "occupied", "ownership"])
def test_recovery_fails_closed_on_uncertain_ownership(inventory, docker, corruption):
    docker.lose_allocation_response = True
    with pytest.raises(machine.ProvisionError) as failure:
        machine.create_machine(inventory, "sandbox", TARGET)
    record = failure.value.record
    original = next(iter(docker.containers.values()))
    if corruption == "duplicate":
        duplicate = json.loads(json.dumps(original))
        duplicate["Id"] = "f" * 64
        duplicate["Name"] = "/duplicate"
        docker.containers[duplicate["Id"]] = duplicate
    else:
        original["Config"]["Labels"][machine.MACHINE_LABEL] = "e" * 32
    with pytest.raises(machine.ProvisionError, match=r"ambiguous|occupied|ownership"):
        machine.resume_machine(inventory, record.name)
    assert len(docker.allocations()) == 1


def test_same_machine_busy_other_machine_independent(inventory, docker):
    record = machine.create_machine(inventory, "one", TARGET)
    with machine._machine_lock(record, "long provisioning"):
        with pytest.raises(machine.MachineError, match=r"busy.*long provisioning"):
            machine.resume_machine(inventory, record.id)
        other = machine.create_machine(inventory, "two", TARGET)
    assert other.step == "ready"
    assert len(inventory.records()) == 2


def test_name_reservation_keeps_existing_record(inventory, docker):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    contents = record.path.read_bytes()
    with pytest.raises(machine.MachineError, match="already recorded"):
        machine.create_machine(inventory, "sandbox", TARGET)
    assert record.path.read_bytes() == contents
    assert len(docker.allocations()) == 1
    assert inventory.suggest_name() == "sandbox-2"


@pytest.mark.parametrize("name", ["", "Upper", "bad name", "../escape", "a" * 49])
def test_invalid_name_has_no_provider_effect(inventory, docker, name):
    with pytest.raises(machine.MachineError, match="Name must"):
        machine.create_machine(inventory, name, TARGET)
    assert docker.calls == []
    assert not (inventory.root / ".asb").exists()


def test_read_only_discovery_and_nearest_project(tmp_path, monkeypatch):
    child = tmp_path / "nested"
    child.mkdir()
    monkeypatch.chdir(child)
    assert machine.Inventory.discover().root == child
    assert machine.Inventory.discover().records() == []
    assert not (child / ".asb").exists()
    (tmp_path / ".asb" / "machines").mkdir(parents=True)
    assert machine.Inventory.discover().root == tmp_path
    assert machine.Inventory.discover(child).root == child


@pytest.mark.parametrize("contents", ["null", "[]", "broken", '{"version":99}'])
def test_unreadable_record_fails_closed(inventory, contents):
    path = inventory.record_path("a" * 32)
    path.parent.mkdir(parents=True)
    path.write_text(contents)
    with pytest.raises(machine.MachineError, match="Cannot read machine record"):
        inventory.records()


def test_record_cannot_supply_shell_fragments_to_doctor(inventory, docker):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    data = json.loads(record.path.read_text())
    data["codex_version"] = "'; touch /tmp/unwanted; '"
    record.path.write_text(json.dumps(data))
    docker.calls.clear()
    with pytest.raises(machine.MachineError, match="Cannot read machine record"):
        machine.doctor_machine(inventory, record.id)
    assert docker.calls == []


def test_doctor_reports_and_records_changed_isolation(inventory, docker):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    docker.containers[record.provider_id]["HostConfig"]["Privileged"] = True
    checks = machine.doctor_machine(inventory, record.name).checks
    assert not next(c for c in checks if c.name == "isolation").passed
    assert inventory.resolve(record.id).readiness == "failed"
    assert inventory.resolve(record.id).checked_at


@pytest.mark.parametrize("status", ["paused", "restarting", "dead", "removing"])
def test_transitional_states_are_not_implicitly_started(inventory, docker, status):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    docker.containers[record.provider_id]["State"]["Status"] = status
    docker.calls.clear()
    assert machine.observe_machine(record) == status
    with pytest.raises(machine.MachineError, match=f"state is {status}"):
        machine.machine_shell(record, start=True, terminal=False)
    assert not any(c[3:5] == ["container", "start"] for c in docker.calls)
    checks = machine.doctor_machine(inventory, record.id).checks
    assert not next(c for c in checks if c.name == "running").passed


def test_shell_requires_opt_in_start_and_inherits_stdin(inventory, docker, monkeypatch):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    docker.containers[record.provider_id]["State"] = {
        "Running": False,
        "Status": "exited",
    }
    with pytest.raises(machine.MachineError, match="--start"):
        machine.machine_shell(record, start=False, terminal=False)

    def gateway_status(args, **kwargs):
        assert args[:4] == ["docker", "--context", TARGET.context, "exec"]
        assert args[-1].endswith(" status docker")
        absent = dict(
            installed=False, version=None, passed=None, detail="Not installed"
        )
        return subprocess.CompletedProcess(args, 0, json.dumps(absent), "")

    monkeypatch.setattr(subprocess, "run", gateway_status)

    def shell(args, **kwargs):
        assert args[:3] == ["docker", "--context", TARGET.context]
        assert "--interactive" in args
        assert "--tty" not in args
        assert args[-2:] == [record.provider_id, "/bin/bash"]
        assert "stdin" not in kwargs
        assert "DOCKER_HOST" not in kwargs["env"]
        assert machine.doctor_machine(inventory, record.id).passed
        return 7

    monkeypatch.setattr(subprocess, "call", shell)
    assert machine.machine_shell(record, start=True, terminal=False) == 7


@pytest.mark.parametrize(
    ("options", "user", "home"),
    [((), "agent", "/home/agent"), (("--admin",), "root", "/root")],
)
def test_docker_cli_shell_uses_the_requested_role(
    inventory, docker, monkeypatch, options, user, home
):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    calls = []

    def docker_exec(args, *, env):
        calls.append(args)
        return 0

    monkeypatch.setattr(subprocess, "call", docker_exec)
    result = CliRunner().invoke(
        app,
        ["machine", "--project", str(inventory.root), "shell", record.name, *options],
    )

    assert result.exit_code == 0, result.output
    path_env = (
        []
        if options
        else [
            "--env",
            "PATH=/home/agent/.local/bin:/usr/local/bin:/usr/bin:/bin:"
            "/usr/local/sbin:/usr/sbin:/sbin",
        ]
    )
    assert calls == [
        [
            "docker",
            "--context",
            TARGET.context,
            "exec",
            "--interactive",
            *path_env,
            "--user",
            user,
            "--env",
            f"HOME={home}",
            "--workdir",
            home,
            record.provider_id,
            "/bin/bash",
        ]
    ]
    if options:
        assert "sandbox" in result.stderr
        assert "root" in result.stderr
    else:
        assert result.stderr == ""


@pytest.mark.parametrize(
    ("mismatch", "diagnostic"),
    [("engine", "recorded engine"), ("owner", "ownership does not match")],
)
def test_docker_cli_refuses_admin_shell_on_identity_mismatch(
    inventory, docker, monkeypatch, mismatch, diagnostic
):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    if mismatch == "engine":
        docker.engine = "another-engine"
    else:
        docker.containers[record.provider_id]["Config"]["Labels"].clear()

    def unexpected_exec(*args, **kwargs):
        pytest.fail("Docker must not open a shell on an unverified machine.")

    monkeypatch.setattr(subprocess, "call", unexpected_exec)
    result = CliRunner().invoke(
        app,
        ["machine", "--project", str(inventory.root), "shell", record.id, "--admin"],
    )

    assert result.exit_code == 1, result.output
    assert diagnostic in result.stderr


def test_docker_cli_admin_shell_never_retargets_a_removed_machine(
    inventory, docker, monkeypatch
):
    with monkeypatch.context() as ids:
        uuids = iter(UUID(digit * 32) for digit in "0ab")
        ids.setattr(machine.uuid, "uuid4", uuids.__next__)
        selected = machine.create_machine(inventory, "sandbox", TARGET)
        other = machine.create_machine(inventory, selected.id, TARGET)

    def concurrent_removal(args, *, timeout=60):
        output = docker.run(args, timeout=timeout)
        if args[3:] == ["container", "inspect", selected.provider_id]:
            selected.path.unlink()
        return output

    opened = []

    def docker_exec(args, *, env):
        opened.append(args)
        return 0

    monkeypatch.setattr(machine, "_run", concurrent_removal)
    monkeypatch.setattr(subprocess, "call", docker_exec)
    result = CliRunner().invoke(
        app,
        [
            "machine",
            "--project",
            str(inventory.root),
            "shell",
            selected.name,
            "--admin",
        ],
    )

    assert result.exit_code == 1, (result.output, opened)
    assert selected.id in result.stderr
    assert opened == []
    assert other.path.is_file()


def test_delete_preview_binds_both_ids_even_on_repeat(inventory, docker):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    runner = CliRunner()
    preview = runner.invoke(
        app,
        ["machine", "--project", str(inventory.root), "delete", "sandbox", "--plan"],
    )
    assert preview.exit_code == 0, preview.output
    command = shlex.split(preview.stdout.split("To delete, run ")[1])
    args = command[command.index("machine") :]
    assert args[-2:] == [f"{record.inventory_id}:{record.id}", "--yes"]
    deleted = runner.invoke(app, args)
    assert deleted.exit_code == 0, deleted.output
    assert record.provider_id not in docker.containers
    replacement = machine.create_machine(inventory, "sandbox", TARGET)
    again = runner.invoke(app, args)
    assert again.exit_code == 0 and "already absent" in again.stdout
    assert replacement.provider_id in docker.containers
    (inventory.root / ".asb/inventory.json").write_text(json.dumps({"id": "e" * 32}))
    refused = runner.invoke(app, args)
    assert refused.exit_code == 1 and "Inventory identity changed" in refused.stderr


def test_delete_does_not_report_absence_when_scan_fails(inventory, docker):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    directory = record.path.parent
    directory.rename(directory.with_name("saved"))
    directory.touch()
    result = CliRunner().invoke(
        app,
        [
            "machine",
            "--project",
            str(record.root),
            "delete",
            record.qualified_id,
            "--yes",
        ],
    )
    assert result.exit_code == 1
    assert "Cannot read" in result.stderr
    assert "already absent" not in result.stdout
    assert record.provider_id in docker.containers


def test_status_preserves_unusual_path_on_a_single_shell_line(tmp_path, docker):
    root = tmp_path / "demo's\t$HOME\n"
    record = machine.create_machine(machine.Inventory(root), "sandbox", TARGET)
    docker.containers[record.provider_id]["State"]["Status"] = "exited"
    result = CliRunner().invoke(
        app, ["machine", "--project", str(root), "status", record.name, "--details"]
    )
    assert result.exit_code == 0, result.output
    command = result.stdout.split("machine --project ", 1)[1].rstrip("\n")
    assert "\n" not in command and "\t" not in command
    args = subprocess.check_output(["bash", "-c", "printf '%s\\0' " + command])
    assert args.split(b"\0") == [
        bytes(root),
        b"shell",
        record.qualified_id.encode(),
        b"--start",
        b"",
    ]


def test_shell_retry_stays_bound_to_the_original_inventory_and_machine(
    tmp_path, docker, monkeypatch
):
    root = tmp_path / "demo's inventory"
    root.mkdir()
    inventory = machine.Inventory(root)
    record = machine.create_machine(inventory, "sandbox", TARGET)
    docker.containers[record.provider_id]["State"]["Status"] = "exited"
    monkeypatch.chdir(root)
    runner = CliRunner()
    result = runner.invoke(app, ["machine", "shell", "sandbox", "--admin"])
    assert result.exit_code == 1
    command = shlex.split(result.stderr.split("To start it, run: ")[1])
    args = command[command.index("machine") :]
    assert args == [
        "machine",
        "--project",
        str(root),
        "shell",
        f"{record.inventory_id}:{record.id}",
        "--start",
        "--admin",
    ]
    monkeypatch.chdir(tmp_path)
    opened = []
    monkeypatch.setattr(subprocess, "call", lambda args, **kw: opened.append(args) or 0)
    retry = runner.invoke(app, args)
    assert retry.exit_code == 0, retry.output
    assert record.provider_id in opened[0]

    record.path.unlink()
    machine.create_machine(inventory, record.name, TARGET)
    docker.calls.clear()
    missing = runner.invoke(app, args)
    assert missing.exit_code == 1
    assert not docker.calls and len(opened) == 1


def test_retry_rejects_replaced_inventory_before_provider_access(inventory, docker):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    docker.containers[record.provider_id]["State"]["Status"] = "exited"
    runner = CliRunner()
    result = runner.invoke(
        app, ["machine", "--project", str(inventory.root), "shell", record.name]
    )
    command = shlex.split(result.stderr.split("To start it, run: ")[1])
    record.inventory_id = "d" * 32
    machine._save(record)
    docker.calls.clear()
    for replace_identity in (False, True):
        if replace_identity:
            (inventory.root / ".asb/inventory.json").write_text(
                json.dumps({"id": record.inventory_id, "version": 1})
            )
        retry = runner.invoke(app, command[command.index("machine") :])
        assert retry.exit_code == 1
        assert "inventory" in retry.stderr.lower()
        assert not docker.calls


def test_docker_cli_admin_restart_hint_keeps_the_selected_id(inventory, docker):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    docker.containers[record.provider_id]["State"] = {
        "Status": "exited",
        "Running": False,
    }
    result = CliRunner().invoke(
        app,
        ["machine", "--project", str(inventory.root), "shell", record.id, "--admin"],
    )

    assert result.exit_code == 1, result.output
    assert f"shell {record.inventory_id}:{record.id} --start --admin" in result.stderr


def test_docker_cli_admin_shell_keeps_the_command_when_the_container_stops(
    inventory, docker, monkeypatch
):
    record = machine.create_machine(inventory, "sandbox", TARGET)

    def concurrent_stop(args, *, timeout=60):
        output = docker.run(args, timeout=timeout)
        if args[3:] == ["container", "inspect", record.provider_id]:
            docker.containers[record.provider_id]["State"] = {
                "Status": "exited",
                "Running": False,
            }
        return output

    def unexpected_exec(*args, **kwargs):
        pytest.fail("Docker must not open a shell without restart consent.")

    monkeypatch.setattr(machine, "_run", concurrent_stop)
    monkeypatch.setattr(subprocess, "call", unexpected_exec)
    result = CliRunner().invoke(
        app,
        ["machine", "--project", str(inventory.root), "shell", record.id, "--admin"],
    )

    assert result.exit_code == 1, result.output
    assert "Add --start to the same shell command." in result.stderr


def test_intent_exists_before_allocation_and_inventory_lock_is_brief(
    inventory,
    docker,
    monkeypatch,
):
    original = docker.run

    def run(args, **kwargs):
        if args[3:5] == ["container", "create"]:
            record = inventory.records()[0]
            assert record.step == "intent"
            assert record.provider_id is None
            with machine._lock(inventory.root / ".asb" / "inventory.lock", "inspect"):
                pass
            with pytest.raises(machine.MachineError, match="busy"):
                machine.resume_machine(inventory, record.id)
        return original(args, **kwargs)

    monkeypatch.setattr(machine, "_run", run)
    machine.create_machine(inventory, "sandbox", TARGET)


def test_context_env_selects_context_but_host_override_is_rejected(monkeypatch, docker):
    monkeypatch.setenv("DOCKER_CONTEXT", TARGET.context)
    assert machine.docker_target() == TARGET
    monkeypatch.delenv("DOCKER_CONTEXT")
    monkeypatch.setenv("DOCKER_HOST", "unix:///unrecorded.sock")
    with pytest.raises(machine.MachineError, match="Select a Docker context"):
        machine.docker_target()


def test_unwritable_lock_is_domain_error_before_provider_mutation(inventory, docker):
    (inventory.root / ".asb" / "inventory.lock").mkdir(parents=True)
    with pytest.raises(machine.MachineError, match="Machine state operation failed"):
        machine.create_machine(inventory, "sandbox", TARGET)
    assert docker.allocations() == []


def test_disk_failure_after_allocation_preserves_recoverable_identity(
    inventory,
    docker,
    monkeypatch,
):
    original = machine.os.replace

    def disk_full(source, destination):
        if json.loads(Path(source).read_text()).get("provider_id"):
            raise OSError("No space left on device")
        original(source, destination)

    monkeypatch.setattr(machine.os, "replace", disk_full)
    with pytest.raises(
        machine.ProvisionError, match="No space left on device"
    ) as failure:
        machine.create_machine(inventory, "sandbox", TARGET)
    assert failure.value.record.provider_id in docker.containers
    assert inventory.resolve("sandbox").step == "intent"
    assert not list((inventory.root / ".asb" / "machines").glob(".tmp-*"))
    monkeypatch.setattr(machine.os, "replace", original)

    resumed = machine.resume_machine(inventory, "sandbox")

    assert resumed.provider_id == failure.value.record.provider_id
    assert resumed.step == "ready"
    assert len(docker.allocations()) == 1


def test_deletion_plan_is_read_only_and_contains_exact_target(inventory, docker):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    before = record.path.read_bytes()
    docker.calls.clear()

    plan = machine.plan_deletion(inventory, record.name)

    assert plan.root == inventory.root
    assert plan.machine_id == record.id
    assert plan.inventory_id == record.inventory_id
    assert plan.target == TARGET
    assert plan.native_id == record.provider_id
    assert plan.state == "running"
    assert record.path.read_bytes() == before
    assert all(c[3] in {"info", "container"} for c in docker.calls if c[1] != "context")
    assert not deletion_effects(docker)


def deletion_effects(docker):
    return [
        c
        for c in docker.calls
        if c[3:5] in (["container", "stop"], ["container", "rm"])
    ]


@pytest.mark.parametrize("state", ["running", "exited", "created", "dead"])
def test_delete_removes_only_exact_owned_container_and_record(inventory, docker, state):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    docker.containers[record.provider_id]["State"]["Status"] = state
    plan = machine.plan_deletion(inventory, record.id)
    docker.calls.clear()

    record.report_path.parent.mkdir(exist_ok=True)
    record.report_path.write_text("{}")
    machine.delete_machine(inventory, plan)
    assert not record.report_path.exists()
    assert record.provider_id not in docker.containers
    assert not record.path.exists()
    effects = deletion_effects(docker)
    assert [c[4] for c in effects] == (["stop", "rm"] if state == "running" else ["rm"])
    assert all(c[-1] == record.provider_id for c in effects)
    assert not any("--force" in c or "--volumes" in c for c in effects)


def test_missing_stable_id_is_noop_but_unknown_name_is_not(inventory, docker):
    assert machine.plan_deletion(inventory, "a" * 32) is None
    with pytest.raises(machine.MachineError, match="Unmanaged Docker names"):
        machine.plan_deletion(inventory, "unmanaged")
    assert docker.calls == []
    assert not (inventory.root / ".asb").exists()


def test_hexadecimal_alias_cannot_be_selected_by_scripted_id_retry(inventory, docker):
    record = machine.create_machine(inventory, "a" * 32, TARGET)
    assert machine.plan_deletion(inventory, record.name).machine_id == record.id
    docker.calls.clear()

    assert machine.plan_deletion(inventory, record.name, stable_id_only=True) is None

    assert docker.calls == []
    assert record.path.exists()


@pytest.mark.parametrize("replaced_after_plan", [False, True])
def test_missing_id_never_falls_back_to_replacement(
    inventory, docker, replaced_after_plan
):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    plan = (
        machine.plan_deletion(inventory, record.name) if replaced_after_plan else None
    )
    original = docker.containers.pop(record.provider_id)
    replacement = {**original, "Id": "f" * 64}
    docker.containers[replacement["Id"]] = replacement
    if replaced_after_plan:
        docker.calls.clear()
        with pytest.raises(machine.MachineError, match="Docker container changed"):
            machine.delete_machine(inventory, plan)
        assert record.path.exists()
        assert deletion_effects(docker) == []
    plan = machine.plan_deletion(inventory, record.name)
    assert plan.state == "missing"
    assert plan.native_id == record.provider_id
    docker.calls.clear()

    machine.delete_machine(inventory, plan)

    assert docker.containers == {replacement["Id"]: replacement}
    assert not record.path.exists()
    assert deletion_effects(docker) == []


def test_delete_tolerates_external_stop_after_plan(inventory, docker):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    plan = machine.plan_deletion(inventory, record.id)
    docker.containers[record.provider_id]["State"]["Status"] = "exited"
    docker.calls.clear()

    machine.delete_machine(inventory, plan)

    assert not record.path.exists()
    assert [c[4] for c in deletion_effects(docker)] == ["rm"]


@pytest.mark.parametrize("change", ["provider", "target"])
def test_delete_refuses_changed_record_after_confirmation(inventory, docker, change):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    plan = machine.plan_deletion(inventory, record.name)
    if change == "provider":
        record.provider_id = "e" * 64
    else:
        record.endpoint = "unix:///other.sock"
    machine._save(record)
    before = record.path.read_bytes()
    docker.calls.clear()

    with pytest.raises(machine.MachineError, match="record changed"):
        machine.delete_machine(inventory, plan)

    assert record.path.read_bytes() == before
    assert docker.calls == []


def test_delete_never_resolves_confirmed_name_again(inventory, docker):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    plan = machine.plan_deletion(inventory, record.name)
    record.path.unlink()
    replacement = machine.create_machine(inventory, "sandbox", TARGET)
    before = replacement.path.read_bytes()
    docker.calls.clear()

    with pytest.raises(machine.MachineError, match="record disappeared"):
        machine.delete_machine(inventory, plan)

    assert replacement.path.read_bytes() == before
    assert len(docker.containers) == 2
    assert docker.calls == []


@pytest.mark.parametrize("label", [machine.INVENTORY_LABEL, machine.MACHINE_LABEL])
def test_delete_rechecks_both_ownership_labels(inventory, docker, label):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    plan = machine.plan_deletion(inventory, record.id)
    docker.containers[record.provider_id]["Config"]["Labels"][label] = "e" * 32
    docker.calls.clear()

    with pytest.raises(machine.MachineError, match="ownership"):
        machine.delete_machine(inventory, plan)

    assert record.path.exists()
    assert not deletion_effects(docker)


@pytest.mark.parametrize("change", ["engine", "endpoint", "inventory"])
def test_delete_refuses_changed_inventory_or_engine(inventory, docker, change):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    plan = machine.plan_deletion(inventory, record.id)
    if change == "inventory":
        (inventory.root / ".asb" / "inventory.json").write_text('{"id":"changed"}')
    else:
        setattr(docker, change, "changed")
    docker.calls.clear()

    with pytest.raises(machine.MachineError, match=r"identity|recorded engine"):
        machine.delete_machine(inventory, plan)

    assert record.path.exists()
    assert not deletion_effects(docker)


def test_delete_recovers_unique_intent_read_only_before_confirmation(inventory, docker):
    docker.lose_allocation_response = True
    with pytest.raises(machine.ProvisionError) as failure:
        machine.create_machine(inventory, "sandbox", TARGET)
    record = failure.value.record
    before = record.path.read_bytes()
    container = next(iter(docker.containers.values()))
    container["Name"] = "/renamed"

    plan = machine.plan_deletion(inventory, record.id)

    assert plan.native_id == container["Id"]
    assert record.path.read_bytes() == before
    machine.delete_machine(inventory, plan)
    assert not docker.containers
    assert not record.path.exists()


def test_delete_preserves_intent_if_recovered_container_changes(inventory, docker):
    docker.lose_allocation_response = True
    with pytest.raises(machine.ProvisionError) as failure:
        machine.create_machine(inventory, "sandbox", TARGET)
    record = failure.value.record
    before = record.path.read_bytes()
    plan = machine.plan_deletion(inventory, record.id)
    original = docker.containers.pop(plan.native_id)
    replacement_id = "f" * 64
    docker.containers[replacement_id] = {**original, "Id": replacement_id}
    docker.calls.clear()

    with pytest.raises(machine.MachineError, match="Docker container changed"):
        machine.delete_machine(inventory, plan)

    assert list(docker.containers) == [replacement_id]
    assert record.path.read_bytes() == before
    assert not deletion_effects(docker)


def test_delete_refuses_container_that_reappears_after_missing_preview(
    inventory, docker
):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    original = docker.containers.pop(record.provider_id)
    plan = machine.plan_deletion(inventory, record.id)
    assert plan.state == "missing"
    docker.containers[record.provider_id] = original
    docker.calls.clear()

    with pytest.raises(machine.MachineError, match="Docker container changed"):
        machine.delete_machine(inventory, plan)

    assert record.path.exists()
    assert record.provider_id in docker.containers
    assert not deletion_effects(docker)


@pytest.mark.parametrize("problem", ["missing", "ambiguous", "reserved"])
def test_delete_preserves_uncertain_intent(inventory, docker, problem):
    docker.lose_allocation_response = True
    with pytest.raises(machine.ProvisionError) as failure:
        machine.create_machine(inventory, "sandbox", TARGET)
    record = failure.value.record
    before = record.path.read_bytes()
    original = next(iter(docker.containers.values()))
    if problem == "missing":
        docker.containers.clear()
    elif problem == "ambiguous":
        duplicate = {**original, "Id": "f" * 64, "Name": "/duplicate"}
        docker.containers[duplicate["Id"]] = duplicate
    else:
        original["Config"]["Labels"] = {}
    docker.calls.clear()

    with pytest.raises(machine.MachineError, match=r"uncertain|ambiguous|occupied"):
        machine.plan_deletion(inventory, record.id)

    assert record.path.read_bytes() == before
    assert not deletion_effects(docker)


@pytest.mark.parametrize("interrupted_create", [False, True])
def test_delete_retry_after_docker_gone_but_record_remains(
    inventory, docker, monkeypatch, interrupted_create
):
    if interrupted_create:
        docker.lose_allocation_response = True
        with pytest.raises(machine.ProvisionError) as failure:
            machine.create_machine(inventory, "sandbox", TARGET)
        record = failure.value.record
    else:
        record = machine.create_machine(inventory, "sandbox", TARGET)
    plan = machine.plan_deletion(inventory, record.id)
    original = Path.unlink

    def unavailable(path, *args, **kwargs):
        if path == record.path:
            raise OSError("Read-only filesystem")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unavailable)
    with pytest.raises(machine.MachineError, match="Retry deletion with stable ASB ID"):
        machine.delete_machine(inventory, plan)
    assert record.path.exists()
    assert not docker.containers
    monkeypatch.setattr(Path, "unlink", original)

    retry = machine.plan_deletion(inventory, record.id)
    assert retry.state == "missing"
    assert retry.native_id == plan.native_id
    machine.delete_machine(inventory, retry)
    assert machine.plan_deletion(inventory, record.id) is None


@pytest.mark.parametrize("operation", ["stop", "rm"])
@pytest.mark.parametrize("removed", [True, False])
def test_delete_rechecks_absence_after_provider_failure(
    inventory, docker, monkeypatch, operation, removed
):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    plan = machine.plan_deletion(inventory, record.id)
    original = docker.run

    def uncertain(args, **kwargs):
        if args[3:5] == ["container", operation]:
            if removed:
                docker.containers.pop(record.provider_id)
            raise machine.MachineError("Connection lost")
        return original(args, **kwargs)

    monkeypatch.setattr(machine, "_run", uncertain)
    if removed:
        machine.delete_machine(inventory, plan)
        assert not record.path.exists()
    else:
        with pytest.raises(machine.MachineError, match="Connection lost"):
            machine.delete_machine(inventory, plan)
        assert record.path.exists()
        assert record.provider_id in docker.containers


def test_delete_preserves_record_when_engine_changes_after_remove(
    inventory, docker, monkeypatch
):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    plan = machine.plan_deletion(inventory, record.id)
    original = docker.run

    def change_engine(args, **kwargs):
        output = original(args, **kwargs)
        if args[3:5] == ["container", "rm"]:
            docker.engine = "another-engine"
        return output

    monkeypatch.setattr(machine, "_run", change_engine)
    with pytest.raises(machine.MachineError, match="recorded engine"):
        machine.delete_machine(inventory, plan)
    assert record.path.exists()
    assert not docker.containers


@pytest.mark.parametrize(
    ("during", "expected"),
    [("inspect", []), ("stop", ["stop"]), ("rm", ["stop", "rm"])],
)
def test_delete_preserves_replacement_during_docker_command(
    inventory, docker, monkeypatch, during, expected
):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    replacement = json.loads(record.path.read_text())
    replacement["provider_id"] = "e" * 64
    inspections = 0

    def replace_during_command(args, **kwargs):
        nonlocal inspections
        output = docker.run(args, **kwargs)
        if args[3:5] == ["container", "inspect"]:
            inspections += 1
        if inspections >= 2 and args[3:5] == ["container", during]:
            record.path.write_text(json.dumps(replacement))
        return output

    monkeypatch.setattr(machine, "_run", replace_during_command)
    result = CliRunner().invoke(
        app, ["machine", "--project", str(inventory.root), "delete", record.id, "--yes"]
    )
    assert result.exit_code == 1, result.output
    assert "Selection changed" in result.stderr
    assert [cmd[4] for cmd in deletion_effects(docker)] == expected
    assert json.loads(record.path.read_text()) == replacement


def test_delete_keeps_approval_for_readiness_update_during_stop(
    inventory, docker, monkeypatch
):
    record = machine.create_machine(inventory, "sandbox", TARGET)

    def update_during_stop(args, **kwargs):
        output = docker.run(args, **kwargs)
        if args[3:5] == ["container", "stop"]:
            update_readiness(record, "failed")
        return output

    monkeypatch.setattr(machine, "_run", update_during_stop)
    result = CliRunner().invoke(
        app, ["machine", "--project", str(inventory.root), "delete", record.id, "--yes"]
    )
    assert result.exit_code == 0, result.output
    assert [cmd[4] for cmd in deletion_effects(docker)] == ["stop", "rm"]
    assert not record.path.exists()
    assert not docker.containers


def test_delete_obeys_existing_machine_lock(inventory, docker):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    plan = machine.plan_deletion(inventory, record.id)
    docker.calls.clear()
    with (
        machine._machine_lock(record, "create"),
        pytest.raises(machine.MachineError, match="busy"),
    ):
        machine.delete_machine(inventory, plan)
    assert record.path.exists()
    assert not deletion_effects(docker)


def test_streamed_command_emits_output_before_completion(tmp_path):
    import sys

    signal = tmp_path / "output-seen"
    lines = []

    def observe(line):
        lines.append(line)
        signal.touch()

    script = (
        "import pathlib, sys, time\n"
        "print('downloading', file=sys.stderr, flush=True)\n"
        "while not pathlib.Path(sys.argv[1]).exists(): time.sleep(0.01)\n"
        "print('container-id')"
    )
    stdout = machine._run(
        [sys.executable, "-c", script, str(signal)], timeout=5, output=observe
    )
    assert stdout == "container-id"
    assert lines == ["downloading", "container-id"]


def test_docker_codex_login_runs_in_recorded_guest_home(inventory, docker, monkeypatch):
    from typer.testing import CliRunner

    from asb.cli import app

    record = machine.create_machine(inventory, "device-test", TARGET)
    calls = []

    def sign_in(args, **kwargs):
        calls.append(args)
        return 9

    monkeypatch.setattr(subprocess, "call", sign_in)
    result = CliRunner().invoke(
        app, ["machine", "--project", str(inventory.root), "codex-login", record.name]
    )
    assert result.exit_code == 9
    (args,) = calls
    assert args[-4:] == [record.provider_id, "codex", "login", "--device-auth"]
    assert args[args.index("--user") + 1] == record.shell_user
    assert args[args.index("--workdir") + 1] == record.shell_home


def test_interrupted_docker_setup_resumes_same_container(
    inventory, docker, monkeypatch
):
    def interrupted(args, *, timeout=60, output=None):
        if args[3:4] == ["exec"]:
            raise KeyboardInterrupt
        return docker.run(args, timeout=timeout)

    monkeypatch.setattr(machine, "_run", interrupted)
    with pytest.raises(machine.ProvisionError) as failure:
        machine.create_machine(inventory, "sandbox", TARGET)
    assert failure.value.interrupted
    record = inventory.resolve("sandbox")
    assert record.provider_id
    monkeypatch.setattr(machine, "_run", docker.run)
    resumed = machine.resume_machine(inventory, record.name)
    assert resumed.provider_id == record.provider_id
    assert resumed.step == "ready"
    assert len(docker.allocations()) == 1


def simulated_log_command(args, home):
    from simulated_guest import guest_command

    return guest_command(home, *args[args.index("python3") + 2 :])


@pytest.fixture
def docker_logs(inventory, docker, monkeypatch, docker_log_launcher):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    home = inventory.root
    launcher = docker_log_launcher
    original_call = subprocess.call

    def execute(args, *, env, stdin):
        assert args[:4] == ["docker", "--context", "recorded", "exec"]
        assert args[args.index("--user") + 1] == "agent"
        return original_call(
            simulated_log_command(args, home),
            env=dict(env, HOME=str(home)),
            stdin=stdin,
        )

    monkeypatch.setattr(subprocess, "call", execute)
    return ["openclaw", "--project", str(home), "logs", record.id], launcher


def test_gateway_logs_failed_native_shows_safe_runit(docker_logs, tmp_path, capfd):
    args, launcher = docker_logs
    launcher.write_text("#!/bin/sh\nexit 1\n")
    log = tmp_path / "services/openclaw/log/main/current"
    log.parent.mkdir(parents=True)
    log.write_text("bind failed guest-only-secret\n")
    result = CliRunner().invoke(app, args)

    assert result.exit_code == 1
    output = capfd.readouterr()
    assert "runit" in output.err
    assert "bind failed" in output.err
    assert "guest-only-secret" not in output.err + output.out + result.output


def test_gateway_logs_stopped_machine_stays_stopped(docker_logs, docker, inventory):
    args, _ = docker_logs
    container = next(iter(docker.containers.values()))
    container["State"] = {"Status": "exited", "Running": False}
    docker.calls.clear()

    result = CliRunner().invoke(app, args)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "stopped" in result.stderr
    target = f"{inventory.identity()}:{args[-1]}"
    assert shlex.join([*args[:-1], target, "--start"]) in result.stderr
    assert container["State"] == {"Status": "exited", "Running": False}
    assert not any("start" in call or "exec" in call for call in docker.calls)


def test_gateway_logs_follow_interrupt_skips_fallback(docker_logs, capfd):
    args, launcher = docker_logs
    launcher.write_text(
        '#!/bin/sh\ntest "$*" = "logs --plain --follow" || exit 1\n'
        "echo ready\nkill -INT $$\n"
    )
    result = CliRunner().invoke(app, [*args, "--follow"])

    assert result.exit_code == 130
    output = capfd.readouterr()
    assert output.out == "ready\n"
    assert output.err == ""


def test_gateway_logs_follow_disconnect_stops_idle_reader(docker_logs, monkeypatch):
    args, launcher = docker_logs
    launcher.write_text("#!/bin/sh\necho ready\nexec sleep 5\n")

    def disconnect(args, *, env, **options):
        command = simulated_log_command(args, launcher.parents[2])
        with subprocess.Popen(
            command,
            env=dict(env, HOME=str(launcher.parents[2])),
            stdout=subprocess.PIPE,
            **options,
        ) as process:
            try:
                assert process.stdout.readline() == b"ready\n"
                process.stdin.close()
                return process.wait(timeout=2)
            finally:
                process.kill()

    monkeypatch.setattr(subprocess, "call", disconnect)
    result = CliRunner().invoke(app, [*args, "--follow"])
    assert result.exit_code == 130, result.exception
