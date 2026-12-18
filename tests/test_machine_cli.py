import json
from dataclasses import replace
from pathlib import Path
from shlex import quote
from types import SimpleNamespace

import pytest
from rich.text import Text
from typer.testing import CliRunner

from asb import machine, machine_cli
from asb.cli import app
from asb.machine import MachineError

runner = CliRunner()


@pytest.mark.parametrize("json_args", [[], ["--json"]])
def test_status_domain_errors_are_stderr_only(monkeypatch, json_args):
    def unavailable(*_, **__):
        raise MachineError("Container ownership does not match the machine record.")

    monkeypatch.setattr(machine.Inventory, "resolve", unavailable)
    result = runner.invoke(app, ["machine", "status", "sandbox", *json_args])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "ownership" in result.stderr


@pytest.mark.parametrize("flags", [[], ["--json"]])
def test_status_requires_selector_outside_terminal(flags):
    result = runner.invoke(app, ["machine", "status", *flags])

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "Provide a machine name or ID outside a terminal." in result.stderr


@pytest.mark.parametrize("json_output", [False, True])
def test_status_with_empty_inventory_guides_terminal_user(
    monkeypatch, tmp_path, json_output
):
    project = tmp_path / "chosen project"
    project.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)

    def unexpected_provider_call(*args, **kwargs):
        pytest.fail("Empty inventory must not contact a provider.")

    monkeypatch.setattr(machine, "_run", unexpected_provider_call)
    result = runner.invoke(
        app,
        ["machine", "--project", str(project), "status"]
        + (["--json"] if json_output else []),
    )

    assert result.exit_code == 0, result.output
    guidance = result.stderr if json_output else result.stdout
    assert "No machines in this project." in guidance
    assert f"machine --project {quote(str(project))} create" in guidance
    assert (result.stdout if json_output else result.stderr) == ""
    assert not (project / ".asb").exists()


@pytest.mark.parametrize("args", [[], ["machine"]])
def test_missing_command_shows_next_step(args: list[str]) -> None:
    result = runner.invoke(app, args, env={"UV_RUN_RECURSION_DEPTH": "1"})

    assert result.exit_code == 2
    assert "A command is required." in result.stderr
    assert "uv run asb machine create" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize(
    "options", [[], ["--name", "sandbox"], ["--backend", "docker"]]
)
def test_missing_noninteractive_create_choices(options: list[str]) -> None:
    result = runner.invoke(app, ["machine", "create", *options])

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "machine create --backend docker --name sandbox" in result.stderr


def test_named_terminal_create_can_choose_docker_and_keeps_name(monkeypatch, tmp_path):
    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    monkeypatch.delenv("HCLOUD_TOKEN", raising=False)
    monkeypatch.setattr(
        machine_cli,
        "docker_target",
        lambda: machine.DockerTarget("local", "daemon", "unix:///docker.sock"),
    )

    result = runner.invoke(
        app,
        ["machine", "--project", str(tmp_path), "create", "--name", "sandbox"],
        input="docker\nn\n",
    )

    assert result.exit_code == 0, result.output
    assert "Where should this machine run?" in result.stdout
    assert "Machine     sandbox" in result.stdout
    assert "Name [" not in result.stdout
    assert "Docker · local" in result.stdout
    assert "Cancelled." in result.stdout
    assert not (tmp_path / ".asb").exists()


@pytest.mark.parametrize("explicit_backend", [False, True])
def test_hetzner_explains_token_before_docker_resolution(
    monkeypatch, tmp_path, explicit_backend
):
    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    monkeypatch.delenv("HCLOUD_TOKEN", raising=False)
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    monkeypatch.setenv("DOCKER_HOST", "unix:///unreachable-docker.sock")
    options = ["--backend", "hetzner"] if explicit_backend else []

    result = runner.invoke(
        app,
        [
            "machine",
            "--project",
            str(tmp_path),
            "create",
            "--name",
            "sandbox",
            *options,
        ],
        input="" if explicit_backend else "hetzner\n",
    )

    assert result.exit_code == 1, result.output
    assert ("Where should this machine run?" in result.stdout) != explicit_backend
    if not explicit_backend:
        assert "Hetzner Cloud" in result.stdout
        assert "billable VPS" in result.stdout
    assert "HCLOUD_TOKEN" in result.stderr
    assert "API Tokens" in result.stderr
    assert "DOCKER_HOST" not in result.stderr
    assert not (tmp_path / ".asb").exists()


@pytest.fixture()
def deletion(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    inventory = SimpleNamespace(root=tmp_path)
    plan = machine.DeletionPlan(
        root=tmp_path,
        machine_id="a" * 32,
        name="sandbox",
        inventory_id="c" * 32,
        target=machine.DockerTarget("recorded", "daemon-one", "unix:///recorded.sock"),
        recorded_id="b" * 64,
        native_id="b" * 64,
        state="running",
    )
    candidates = []
    inventory.records = lambda: candidates
    inventory.identity = lambda: plan.inventory_id
    inventory.recheck = lambda record: record
    resolved = []
    deleted = []
    projects = []

    def discover(project):
        projects.append(project)
        return inventory

    def preview(selected, selector, *, stable_id_only):
        assert selected is inventory
        resolved.append(selector)
        return plan

    def execute(selected, confirmed):
        assert selected is inventory
        assert confirmed is plan
        deleted.append(confirmed)

    monkeypatch.setattr(machine_cli.Inventory, "discover", discover)
    monkeypatch.setattr(machine_cli, "plan_deletion", preview)
    monkeypatch.setattr(machine_cli, "delete_machine", execute)
    monkeypatch.setattr(machine_cli, "_terminal", lambda: False)
    return SimpleNamespace(
        plan=plan,
        resolved=resolved,
        deleted=deleted,
        projects=projects,
        candidates=candidates,
    )


def test_delete_plan_displays_exact_target_and_data_loss_without_writes(deletion):
    result = runner.invoke(app, ["machine", "delete", "sandbox", "--plan"])

    assert result.exit_code == 0, result.output
    for expected in (
        str(deletion.plan.root),
        deletion.plan.machine_id,
        deletion.plan.inventory_id,
        deletion.plan.target.context,
        deletion.plan.target.endpoint,
        deletion.plan.target.daemon_id,
        deletion.plan.native_id,
        "writable layer",
        "agent home directory",
        "10 seconds",
        "Preview only",
        f"machine --project {quote(str(deletion.plan.root))}"
        f" delete {deletion.plan.inventory_id}:{deletion.plan.machine_id} --yes",
    ):
        assert expected in result.stdout
    assert deletion.resolved == ["sandbox"]
    assert deletion.deleted == []


@pytest.mark.parametrize(
    ("flags", "exit_code"), [(["--plan"], 0), ([], 1), (["--yes"], 1)]
)
def test_delete_paused_shows_exact_unpause_command(
    monkeypatch: pytest.MonkeyPatch, deletion, flags, exit_code
):
    paused = replace(deletion.plan, state="paused")
    monkeypatch.setattr(machine_cli, "plan_deletion", lambda *_, **__: paused)
    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    attempted = []

    def reject_paused(_inventory, plan):
        attempted.append(plan)
        raise machine.MachineError(
            "Container state is paused. Resolve it with Docker first. Record preserved."
        )

    monkeypatch.setattr(machine_cli, "delete_machine", reject_paused)
    result = runner.invoke(
        app, ["machine", "delete", paused.machine_id, *flags], input="y\n"
    )

    assert result.exit_code == exit_code, result.output
    message = result.stderr if exit_code else result.stdout
    assert "Unpause this container before deleting it." in message
    assert f"docker --context recorded container unpause {paused.native_id}" in message
    assert "To delete, run" not in result.stdout
    assert "[y/N]" not in result.stdout
    assert attempted == []


@pytest.mark.parametrize("answer", ["\n", "n\n", "y\n"])
def test_delete_interactive_confirmation_uses_same_plan(
    monkeypatch: pytest.MonkeyPatch, deletion, answer
):
    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    result = runner.invoke(app, ["machine", "delete", "sandbox"], input=answer)

    assert result.exit_code == 0, result.output
    assert "[y/N]" in result.stdout
    prompt = result.stdout.split("Permanently delete sandbox", 1)[1]
    assert deletion.plan.machine_id in prompt
    assert deletion.plan.native_id in prompt
    assert deletion.plan.target.context in prompt
    assert deletion.resolved == ["sandbox"]
    if answer == "y\n":
        assert deletion.deleted == [deletion.plan]
        assert "Deleted sandbox" in result.stdout
    else:
        assert deletion.deleted == []
        assert "Cancelled." in result.stdout


def test_delete_noninteractive_requires_explicit_yes_before_resolution(deletion):
    result = runner.invoke(app, ["machine", "delete", deletion.plan.machine_id])

    assert result.exit_code == 2
    assert "--plan" in result.stderr
    assert "stable ASB ID with --yes" in result.stderr
    assert not deletion.resolved
    assert not deletion.deleted


def test_delete_yes_requires_stable_id_to_prevent_name_reuse(deletion):
    result = runner.invoke(app, ["machine", "delete", "sandbox", "--yes"])

    assert result.exit_code == 2
    assert "--yes requires the stable ASB ID" in Text.from_ansi(result.stderr).plain
    assert not deletion.resolved
    assert not deletion.deleted


def test_delete_yes_by_stable_id_uses_explicit_project(deletion):
    result = runner.invoke(
        app,
        [
            "machine",
            "--project",
            str(deletion.plan.root),
            "delete",
            deletion.plan.machine_id,
            "--yes",
        ],
    )

    assert result.exit_code == 0, result.output
    assert deletion.projects == [deletion.plan.root]
    assert deletion.resolved == [deletion.plan.machine_id]
    assert deletion.deleted == [deletion.plan]


def test_delete_missing_stable_id_is_successful_retry(monkeypatch, deletion):
    monkeypatch.setattr(machine_cli, "plan_deletion", lambda *_, **__: None)

    result = runner.invoke(
        app, ["machine", "delete", deletion.plan.machine_id, "--yes"]
    )

    assert result.exit_code == 0, result.output
    assert "already absent" in result.stdout
    assert not deletion.deleted


def test_delete_disambiguates_only_with_explicit_stable_id(monkeypatch, tmp_path):
    record = machine.MachineRecord(
        id="a" * 32,
        name="sandbox",
        context="recorded",
        daemon_id="daemon-one",
        endpoint="unix:///recorded.sock",
        inventory_id="c" * 32,
        root=tmp_path,
        provider_id="b" * 64,
    )
    alias = replace(record, id="b" * 32, name=record.id, provider_id="c" * 64)
    machine._save(record)
    machine._save(alias)
    (tmp_path / ".asb" / "inventory.json").write_text(
        json.dumps({"version": 1, "id": record.inventory_id})
    )
    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    inspected = []

    def inspect(target):
        inspected.append(target.id)
        return None

    monkeypatch.setattr(machine, "_inspect", inspect)
    args = ["machine", "--project", str(tmp_path), "delete", record.id]

    for flags in ([], ["--plan"]):
        result = runner.invoke(app, [*args, *flags], input="y\n")
        assert result.exit_code == 1, result.output
        assert "ambiguous" in result.stderr
        assert result.stdout == ""
        assert inspected == []
        assert record.path.exists() and alias.path.exists()

    result = runner.invoke(app, [*args, "--yes"])
    assert result.exit_code == 0, result.output
    assert set(inspected) == {record.id}
    assert not record.path.exists() and alias.path.exists()

    inspected.clear()
    repeat = runner.invoke(app, [*args, "--yes"])
    assert repeat.exit_code == 0, repeat.output
    assert "already absent" in repeat.stdout
    assert inspected == []
    assert alias.path.exists()


@pytest.mark.parametrize(("uv_depth", "launcher"), [("", "asb"), ("1", "uv run asb")])
@pytest.mark.parametrize("stage", ["plan_deletion", "delete_machine"])
def test_delete_uncertain_allocation_shows_launcher_aware_recovery(
    monkeypatch, tmp_path, deletion, uv_depth, launcher, stage
):
    project = tmp_path / "project with spaces"

    def uncertain(*args, **kwargs):
        raise machine.UncertainAllocationError(
            machine.MachineRecord(
                id=deletion.plan.machine_id,
                inventory_id=deletion.plan.inventory_id,
                root=project,
                name=deletion.plan.name,
                context="recorded",
                daemon_id="daemon-one",
                endpoint="unix:///recorded.sock",
            )
        )

    monkeypatch.setattr(machine_cli, stage, uncertain)
    args = (
        [deletion.plan.name, "--plan"]
        if stage == "plan_deletion"
        else [deletion.plan.machine_id, "--yes"]
    )
    result = runner.invoke(
        app,
        ["machine", "delete", *args],
        env={"UV_RUN_RECURSION_DEPTH": uv_depth},
    )

    assert result.exit_code == 1, result.output
    assert f"Allocation of {deletion.plan.name} is uncertain" in result.stderr
    assert (
        f"Recover with: {launcher} machine --project {quote(str(project))} "
        f"create --resume {deletion.plan.inventory_id}:{deletion.plan.machine_id}"
        in result.stderr
    )
    assert deletion.deleted == []


def test_delete_refuses_plan_with_confirmation_flag(deletion):
    result = runner.invoke(
        app, ["machine", "delete", deletion.plan.machine_id, "--plan", "--yes"]
    )

    assert result.exit_code == 2
    assert "Use --plan by itself" in Text.from_ansi(result.stderr).plain
    assert not deletion.resolved


@pytest.mark.parametrize("flags", [[], ["--plan"], ["--yes"], ["-y"]])
def test_delete_without_selector_in_scripts(deletion, flags):
    result = runner.invoke(app, ["machine", "delete", *flags])

    assert result.exit_code == 2
    assert "name or ID" in result.stderr or "stable ASB ID" in result.stderr
    assert deletion.projects == []


@pytest.mark.parametrize("flags", [[], ["--plan"]])
def test_delete_picker_uses_selected_id(monkeypatch, deletion, flags):
    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    deletion.candidates.extend(
        [
            SimpleNamespace(
                id="b" * 32,
                name="first",
                backend="docker",
                context="other",
                inventory_id=deletion.plan.inventory_id,
            ),
            SimpleNamespace(
                id=deletion.plan.machine_id,
                qualified_id=f"{deletion.plan.inventory_id}:{deletion.plan.machine_id}",
                inventory_id=deletion.plan.inventory_id,
                name="sandbox",
                backend="docker",
                context="recorded",
            ),
        ]
    )
    result = runner.invoke(app, ["machine", "delete", *flags], input="3\n2\n\n")

    assert result.exit_code == 0, result.output
    assert "1. first" in result.stdout and "2. sandbox" in result.stdout
    assert "3. Retry" in result.stdout and "0. Cancel" in result.stdout
    assert deletion.resolved == [deletion.candidates[1].qualified_id]
    assert ("Preview only." if flags else "Cancelled.") in result.stdout
    assert deletion.deleted == []


def test_delete_picker_empty_and_single(monkeypatch, deletion):
    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    empty = runner.invoke(app, ["machine", "delete"])
    assert empty.exit_code == 0 and "No machines in this project." in empty.stdout
    assert deletion.resolved == []
    deletion.candidates.append(
        SimpleNamespace(
            qualified_id=f"{deletion.plan.inventory_id}:{deletion.plan.machine_id}"
        )
    )
    result = runner.invoke(app, ["machine", "delete"], input="y\n")
    assert result.exit_code == 0, result.output
    assert "[y/N]" in result.stdout
    assert deletion.deleted == [deletion.plan]


def test_guide_cancels_before_create(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    monkeypatch.setattr(
        machine_cli,
        "docker_target",
        lambda: SimpleNamespace(context="default", endpoint="local"),
    )

    result = runner.invoke(app, ["machine", "create"], input="docker\n\nn\n")

    assert result.exit_code == 0, result.output
    assert "agent in /home/agent · non-root shell" in result.stdout
    assert str(tmp_path / ".asb") in result.stdout
    assert "Create this machine? [Y/n]" in result.stdout
    assert "Cancelled." in result.stdout
    assert not (tmp_path / ".asb").exists()


@pytest.fixture()
def shell_inventory(monkeypatch: pytest.MonkeyPatch) -> list[machine.MachineRecord]:
    records = [
        machine.MachineRecord(
            root=Path("/opt/demo"),
            inventory_id="c" * 32,
            id=digit * 32,
            name=name,
            context="default",
            daemon_id="daemon",
            endpoint="socket",
            step="ready",
        )
        for name, digit in (("one", "a"), ("two", "b"))
    ]
    monkeypatch.setattr(
        machine_cli.Inventory, "records", lambda _, errors=None: records
    )
    monkeypatch.setattr(machine_cli.Inventory, "identity", lambda _: "c" * 32)
    monkeypatch.setattr(machine_cli, "observe_machine", lambda record: "running")
    return records


@pytest.mark.parametrize("admin", [False, True])
def test_shell_refuses_to_guess_in_a_script(
    shell_inventory: list[machine.MachineRecord], admin: bool
) -> None:
    options = ["--admin"] if admin else []
    result = runner.invoke(app, ["machine", "shell", *options])

    assert result.exit_code == 2
    assert "Choose a machine by name or ID" in result.stderr
    assert " ".join(["machine", "shell", "one", *options]) in result.stderr


def test_admin_shell_suggests_an_unambiguous_selector_and_keeps_start(
    shell_inventory: list[machine.MachineRecord],
) -> None:
    first, second = shell_inventory
    first.name = second.id

    result = runner.invoke(app, ["machine", "shell", "--start", "--admin"])

    assert result.exit_code == 2, result.output
    assert f"machine shell {first.id} --start --admin" in result.stderr

    second.name = first.id
    result = runner.invoke(app, ["machine", "shell", "--start", "--admin"])
    assert result.exit_code == 2, result.output
    assert f"machine shell {first.qualified_id} --start --admin" in result.stderr


@pytest.mark.parametrize("admin", [False, True])
def test_shell_picks_and_confirms_restart(
    monkeypatch: pytest.MonkeyPatch,
    shell_inventory: list[machine.MachineRecord],
    admin: bool,
) -> None:
    opened = []

    def open_shell(
        record: machine.MachineRecord,
        *,
        start: bool,
        terminal: bool,
        admin: bool,
        handoff,
    ) -> int:
        opened.append((record.name, start, terminal, admin))
        return 7

    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    monkeypatch.setattr(machine_cli, "observe_machine", lambda record: "exited")
    monkeypatch.setattr(machine_cli, "machine_shell", open_shell)

    args = ["machine", "shell", "--admin"] if admin else ["machine", "shell"]
    cancelled = runner.invoke(app, args, input="2\n\n")
    assert cancelled.exit_code == 0
    prompt = "an admin shell" if admin else "a shell"
    assert f"Start two and open {prompt}?" in cancelled.stdout
    assert opened == []

    confirmed = runner.invoke(app, args, input="2\ny\n")
    assert confirmed.exit_code == 7
    assert opened == [("two", True, True, admin)]


@pytest.mark.parametrize(
    ("selector", "expected"), [("sa", "sandbox"), ("m-", "m-test")]
)
def test_shell_completes_recorded_selectors(
    monkeypatch: pytest.MonkeyPatch, selector: str, expected: str
) -> None:
    records = [SimpleNamespace(id="m-test", name="sandbox")]
    roots = []

    def discover(project: Path | None):
        roots.append(project)
        return SimpleNamespace(records=lambda: records)

    monkeypatch.setattr(machine_cli.Inventory, "discover", discover)
    result = runner.invoke(
        app,
        [],
        prog_name="asb",
        env={
            "_ASB_COMPLETE": "complete_bash",
            "COMP_WORDS": f"asb machine --project /opt/project shell {selector}",
            "COMP_CWORD": "5",
        },
    )

    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == expected
    assert roots == [Path("/opt/project")]


def test_doctor_diagnoses_only_sandbox_with_incomplete_setup(
    monkeypatch: pytest.MonkeyPatch, shell_inventory: list[machine.MachineRecord]
) -> None:
    record = shell_inventory[0]
    record.step = "allocated"
    shell_inventory[:] = [record]
    checked = []

    def check(_inventory, selector, *, stable_id_only):
        checked.append(selector)
        return machine.MachineDiagnosis(
            checks=(
                machine.ReadinessCheck(
                    name="Package setup", passed=False, detail="Mirror timed out"
                ),
                machine.ReadinessCheck(
                    name="Operator shell, Codex, Vim", passed=None, detail=""
                ),
            ),
            passed=False,
            recovery=("setup",),
        )

    monkeypatch.setattr(machine_cli, "doctor_machine", check)
    result = runner.invoke(app, ["machine", "doctor"])

    assert result.exit_code == 1, result.output
    assert checked == [record.qualified_id]
    assert "FAIL  Package setup · Mirror timed out" in result.stdout
    assert "SKIP  Operator shell, Codex, Vim" in result.stdout
    assert (
        f"machine --project /opt/demo create --resume {record.inventory_id}:{record.id}"
        in result.stderr
    )


def test_doctor_with_multiple_sandboxes_requires_choice_in_scripts(
    shell_inventory: list[machine.MachineRecord],
) -> None:
    result = runner.invoke(app, ["machine", "doctor"])

    assert result.exit_code == 2, result.output
    assert "Choose a machine by name or ID" in result.stderr
    assert "machine doctor one" in result.stderr


def test_shell_explains_how_to_resume_only_incomplete_sandbox(
    shell_inventory: list[machine.MachineRecord],
) -> None:
    record = shell_inventory[0]
    record.step = "allocated"
    record.error = "Mirror timed out"
    shell_inventory[:] = [record]

    result = runner.invoke(app, ["machine", "shell"])

    assert result.exit_code == 1, result.output
    assert "one needs setup" in result.stderr
    assert "Mirror timed out" in result.stderr
    assert (
        f"machine --project /opt/demo create --resume {record.inventory_id}:{record.id}"
        in result.stderr
    )


def test_doctor_picks_from_all_recorded_sandboxes_in_terminal(status_inventory):
    asb, _, docker, hetzner = status_inventory
    code, transcript, _ = asb("--project", str(docker.root), "doctor", answers="1\n")

    assert code == 1, transcript
    assert "2. stopped" in transcript
    assert f"Readiness checks for {hetzner.name}" in transcript
    assert "Pending allocation" in transcript


@pytest.mark.parametrize("verbose", [False, True])
def test_guided_create_accepts_enter_and_reports_failure(
    tmp_path, monkeypatch, verbose
):
    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    monkeypatch.setattr(
        machine_cli,
        "docker_target",
        lambda: SimpleNamespace(context="local", endpoint="socket"),
    )
    record = machine.MachineRecord(
        name="sandbox",
        id="a" * 32,
        inventory_id="b" * 32,
        root=tmp_path,
        context="default",
        daemon_id="daemon",
        endpoint="socket",
    )

    def fail(inventory, name, target, progress):
        assert name == "sandbox"
        progress.step("Upgrading Ubuntu packages")
        progress.output("Unpacking libc6")
        raise machine_cli.ProvisionError(
            record, "Upgrading Ubuntu packages: mirror failed"
        )

    monkeypatch.setattr(machine_cli, "create_machine", fail)
    command = ["machine", "--project", str(tmp_path), "create"]
    result = runner.invoke(
        app, command + (["--verbose"] if verbose else []), input="docker\n\n\n"
    )
    assert result.exit_code == 1, result.exception
    assert "Upgrading Ubuntu packages" in result.stderr.splitlines()
    assert "Upgrading Ubuntu packages: mirror failed" in result.stderr
    assert (
        f"--project {tmp_path} create --resume {record.inventory_id}:{record.id}"
        in result.stderr
    )
    assert ("Unpacking libc6" in result.stderr) == verbose
    assert "Upgrading Ubuntu packages" not in result.stdout


@pytest.mark.parametrize(
    ("short", "canonical"),
    [
        ("-V", "--version"),
        ("doctor -j", "doctor --json"),
        ("m -p chosen ls -i", "machine --project chosen ls --ids"),
        ("ls -i", "machine ls --ids"),
        ("m st -j sh", "machine status sh --json"),
        ("st sh -d", "machine status --details sh"),
        ("sh -s rm -a", "machine shell rm --admin --start"),
        ("m sh st", "machine shell st"),
        ("m login m", "machine codex-login m"),
        ("rm -y rm", "machine delete rm --yes"),
        ("m rm oc -y", "machine delete --yes oc"),
        ("create -n sh -b invalid", "machine create --name sh --backend invalid"),
        ("resume sh -v", "machine create --resume sh --verbose"),
        ("m create -v -r st", "machine create --resume st --verbose"),
        ("oc -p chosen logs -f sh", "openclaw --project chosen logs sh --follow"),
        (
            "oc install -s -v sh -V 1.2.3",
            "openclaw install sh --start --verbose --version 1.2.3",
        ),
    ],
)
def test_shortcuts_match_canonical_commands(tmp_path, monkeypatch, short, canonical):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "chosen").mkdir()
    expected = runner.invoke(app, canonical.split())
    result = runner.invoke(app, short.split())
    assert result.exit_code == expected.exit_code, result.output
    assert result.stdout == expected.stdout
    assert result.stderr == expected.stderr


def test_group_alias_next_step_keeps_selected_project_and_launcher(tmp_path):
    project = tmp_path / "chosen inventory"
    result = runner.invoke(
        app, ["oc", "-p", str(project)], env={"UV_RUN_RECURSION_DEPTH": "1"}
    )
    assert result.exit_code == 2
    assert result.stdout == ""
    command = f"uv run asb openclaw --project {quote(str(project))} install --help"
    assert command in result.stderr
