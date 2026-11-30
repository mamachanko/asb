from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from asb import machine_cli
from asb.cli import app

runner = CliRunner()


@pytest.mark.parametrize("args", [[], ["machine"]])
def test_missing_command_shows_next_step(args: list[str]) -> None:
    result = runner.invoke(app, args, env={"UV_RUN_RECURSION_DEPTH": "1"})

    assert result.exit_code == 2
    assert "A command is required." in result.stderr
    assert "uv run asb machine create" in result.stderr
    assert result.stdout == ""


def test_missing_noninteractive_create_choices() -> None:
    result = runner.invoke(app, ["machine", "create"])

    assert result.exit_code == 2
    assert "machine create --backend docker --name sandbox" in result.stderr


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

    result = runner.invoke(app, ["machine", "create"], input="\n\n")

    assert result.exit_code == 0, result.output
    assert "agent in /home/agent · non-root shell" in result.stdout
    assert str(tmp_path / ".asb") in result.stdout
    assert "Cancelled." in result.stdout
    assert not (tmp_path / ".asb").exists()


@pytest.fixture()
def shell_inventory(monkeypatch: pytest.MonkeyPatch) -> list[SimpleNamespace]:
    records = [
        SimpleNamespace(id="m-one", name="one", context="default", provisioned=True),
        SimpleNamespace(id="m-two", name="two", context="default", provisioned=True),
    ]
    monkeypatch.setattr(
        machine_cli.Inventory,
        "discover",
        lambda _: SimpleNamespace(records=lambda: records),
    )
    monkeypatch.setattr(machine_cli, "observe_machine", lambda record: "running")
    return records


def test_shell_refuses_to_guess_in_a_script(
    shell_inventory: list[SimpleNamespace],
) -> None:
    result = runner.invoke(app, ["machine", "shell"])

    assert result.exit_code == 2
    assert "Choose a sandbox by name or ID" in result.stderr
    assert "machine shell one" in result.stderr


def test_shell_picks_and_confirms_restart(
    monkeypatch: pytest.MonkeyPatch, shell_inventory: list[SimpleNamespace]
) -> None:
    opened = []

    def open_shell(record: SimpleNamespace, *, start: bool, terminal: bool) -> int:
        opened.append((record.name, start, terminal))
        return 7

    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    monkeypatch.setattr(machine_cli, "observe_machine", lambda record: "exited")
    monkeypatch.setattr(machine_cli, "machine_shell", open_shell)

    cancelled = runner.invoke(app, ["machine", "shell"], input="2\n\n")
    assert cancelled.exit_code == 0
    assert "Start two and open a shell?" in cancelled.stdout
    assert opened == []

    confirmed = runner.invoke(app, ["machine", "shell"], input="2\ny\n")
    assert confirmed.exit_code == 7
    assert opened == [("two", True, True)]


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
    monkeypatch: pytest.MonkeyPatch, shell_inventory: list[SimpleNamespace]
) -> None:
    record = shell_inventory[0]
    record.provisioned = False
    shell_inventory[:] = [record]
    checked = []

    def check(_inventory, selector):
        checked.append(selector)
        return [
            SimpleNamespace(
                name="Package setup", passed=False, detail="Mirror timed out"
            ),
            SimpleNamespace(name="Operator shell, Codex, Vim", passed=None, detail=""),
        ]

    monkeypatch.setattr(machine_cli, "doctor_machine", check)
    result = runner.invoke(app, ["machine", "doctor"])

    assert result.exit_code == 1, result.output
    assert checked == [record.id]
    assert "FAIL  Package setup · Mirror timed out" in result.stdout
    assert "SKIP  Operator shell, Codex, Vim" in result.stdout
    assert "machine create --resume m-one" in result.stderr


def test_doctor_with_multiple_sandboxes_requires_choice_in_scripts(
    shell_inventory: list[SimpleNamespace],
) -> None:
    result = runner.invoke(app, ["machine", "doctor"])

    assert result.exit_code == 2, result.output
    assert "Choose a sandbox by name or ID" in result.stderr
    assert "machine doctor one" in result.stderr


def test_shell_explains_how_to_resume_only_incomplete_sandbox(
    shell_inventory: list[SimpleNamespace],
) -> None:
    record = shell_inventory[0]
    record.provisioned = False
    record.setup_detail = "Mirror timed out"
    shell_inventory[:] = [record]

    result = runner.invoke(app, ["machine", "shell"])

    assert result.exit_code == 1, result.output
    assert "one needs setup" in result.stderr
    assert "Mirror timed out" in result.stderr
    assert "machine create --resume m-one" in result.stderr


def test_doctor_picks_from_all_recorded_sandboxes_in_terminal(
    monkeypatch: pytest.MonkeyPatch, shell_inventory: list[SimpleNamespace]
) -> None:
    shell_inventory[1].provisioned = False
    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)

    def check(_inventory, selector):
        assert selector == "m-two"
        return [
            SimpleNamespace(
                name="Package setup", passed=False, detail="Mirror timed out"
            )
        ]

    monkeypatch.setattr(machine_cli, "doctor_machine", check)
    result = runner.invoke(app, ["machine", "doctor"], input="2\n")

    assert result.exit_code == 1, result.output
    assert "Readiness checks for two" in result.stdout
