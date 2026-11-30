import json
import subprocess
from pathlib import Path

import pytest

from asb import machine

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
    ("baseline", "login"),
    [(machine.BASELINE, "agent"), (machine.LEGACY_BASELINE, "operator")],
)
def test_setup_failure_is_running_incomplete_and_resumes_same_resource(
    inventory, docker, baseline, login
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

    checks = machine.doctor_machine(inventory, record.id)

    assert next(c for c in checks if c.name == setup_check) == machine.ReadinessCheck(
        setup_check, False, "docker failed: E: Ubuntu repository connection timed out"
    )
    assert checks[-1] == machine.ReadinessCheck(
        "Operator shell, Codex, Vim", None, "waiting for setup"
    )
    assert not any(c[3] == "exec" for c in docker.calls)
    assert not any(c[3:5] == ["container", "start"] for c in docker.calls)
    saved = inventory.resolve(record.id)
    assert saved.error == record.error
    assert saved.step == step
    assert saved.readiness == "failed"
    assert all(type(c["passed"]) is bool for c in saved.checks)
    assert not any(c["name"] == "Operator shell, Codex, Vim" for c in saved.checks)


def test_doctor_uses_root_workdir_for_markers_and_checks_live_guest(inventory, docker):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    docker.fail_exec = "test -f /var/lib/asb/packages-updated"
    docker.calls.clear()

    checks = machine.doctor_machine(inventory, record.id)

    assert next(c for c in checks if c.name == "packages").passed is False
    assert next(c for c in checks if c.name == "baseline").passed is True
    guest_calls = [c for c in docker.calls if c[3] == "exec"]
    assert len(guest_calls) == 5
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

    checks = machine.doctor_machine(inventory, record.id)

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

    checks = machine.doctor_machine(inventory, record.id)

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
        lambda record: [
            machine.ReadinessCheck("packages", False, "marker missing"),
            machine.ReadinessCheck("Operator shell, Codex, Vim", None, "waiting"),
        ],
    )

    with pytest.raises(machine.ProvisionError) as failure:
        machine.resume_machine(inventory, record.id)

    assert str(failure.value) == "packages: marker missing"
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
    checks = machine.doctor_machine(inventory, record.name)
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
    checks = machine.doctor_machine(inventory, record.id)
    assert not next(c for c in checks if c.name == "running").passed


def test_shell_requires_opt_in_start_and_inherits_stdin(inventory, docker, monkeypatch):
    record = machine.create_machine(inventory, "sandbox", TARGET)
    docker.containers[record.provider_id]["State"] = {
        "Running": False,
        "Status": "exited",
    }
    with pytest.raises(machine.MachineError, match="--start"):
        machine.machine_shell(record, start=False, terminal=False)

    def shell(args, **kwargs):
        assert args[:3] == ["docker", "--context", TARGET.context]
        assert "--interactive" in args
        assert "--tty" not in args
        assert args[-2:] == [record.provider_id, "/bin/bash"]
        assert "stdin" not in kwargs
        assert "DOCKER_HOST" not in kwargs["env"]
        assert all(c.passed for c in machine.doctor_machine(inventory, record.id))
        return 7

    monkeypatch.setattr(subprocess, "call", shell)
    assert machine.machine_shell(record, start=True, terminal=False) == 7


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
