import json
import os
import platform
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

import pytest

ENTRY_POINTS = [
    (str(Path(sys.executable).with_name("asb.exe" if os.name == "nt" else "asb")),),
    (sys.executable, "-m", "asb"),
]


def run_cli(
    args: tuple[str, ...],
    *,
    entry_point: tuple[str, ...] = ENTRY_POINTS[0],
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    for name in (
        "FORCE_COLOR",
        "NO_COLOR",
        "CLICOLOR",
        "CLICOLOR_FORCE",
        "GITHUB_ACTIONS",
        "PY_COLORS",
        "TTY_COMPATIBLE",
        "TTY_INTERACTIVE",
    ):
        env.pop(name, None)
    env.update({"TERM": "xterm-256color", "COLUMNS": "100"})
    env.update(extra_env or {})
    return subprocess.run(
        [*entry_point, *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=10,
    )


@pytest.mark.parametrize("entry_point", ENTRY_POINTS, ids=["console", "module"])
@pytest.mark.parametrize("args", [("--help",), ("-h",)])
def test_help(entry_point: tuple[str, ...], args: tuple[str, ...]) -> None:
    result = run_cli(args, entry_point=entry_point)

    assert result.returncode == 0, result.stderr
    assert "machines for agents" in result.stdout
    assert result.stdout.index("Commands") < result.stdout.index("Global options")
    assert "asb machine create" in result.stdout
    assert "<bool>" not in result.stdout
    assert "machine" in result.stdout
    assert "openclaw" not in result.stdout
    assert "--version" in result.stdout
    assert "--install-completion" in result.stdout
    assert "--show-completion" in result.stdout
    assert result.stderr == ""
    assert "\x1b" not in result.stdout


def test_missing_root_command_shows_machine_help_on_stderr() -> None:
    result = run_cli(())

    assert result.returncode == 2
    assert result.stdout == ""
    assert "Usage:" in result.stderr
    assert "machine" in result.stderr
    assert "machine create" in result.stderr
    assert "openclaw" not in result.stderr


@pytest.mark.parametrize("entry_point", ENTRY_POINTS, ids=["console", "module"])
def test_version(entry_point: tuple[str, ...]) -> None:
    result = run_cli(("--version",), entry_point=entry_point)

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"asb {version('asb')}\n"
    assert result.stderr == ""


@pytest.mark.parametrize("entry_point", ENTRY_POINTS, ids=["console", "module"])
def test_doctor_json(entry_point: tuple[str, ...]) -> None:
    result = run_cli(("doctor", "--json"), entry_point=entry_point)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "asb": version("asb"),
        "python": platform.python_version(),
        "os": platform.system(),
        "arch": platform.machine(),
    }
    assert result.stderr == ""
    assert "\x1b" not in result.stdout


def test_doctor_is_readable_in_a_pipe() -> None:
    result = run_cli(("doctor",))

    assert result.returncode == 0, result.stderr
    assert "asb diagnostics" in result.stdout
    assert version("asb") in result.stdout
    assert platform.python_version() in result.stdout
    assert platform.system() in result.stdout
    assert platform.machine() in result.stdout
    assert result.stderr == ""
    assert "\x1b" not in result.stdout


def test_forced_color() -> None:
    result = run_cli(("doctor",), extra_env={"FORCE_COLOR": "1"})

    assert result.returncode == 0, result.stderr
    assert "\x1b[" in result.stdout


def test_no_color_takes_precedence_over_forced_color() -> None:
    result = run_cli(("doctor",), extra_env={"FORCE_COLOR": "1", "NO_COLOR": "1"})

    assert result.returncode == 0, result.stderr
    assert "asb diagnostics" in result.stdout
    assert "\x1b" not in result.stdout


def test_json_stays_machine_readable_when_color_is_forced() -> None:
    result = run_cli(("doctor", "--json"), extra_env={"FORCE_COLOR": "1"})

    assert result.returncode == 0, result.stderr
    assert set(json.loads(result.stdout)) == {"asb", "python", "os", "arch"}
    assert "\x1b" not in result.stdout
    assert result.stderr == ""


@pytest.mark.parametrize(
    "args",
    [
        ("unknown",),
        ("--unknown",),
        ("doctor", "--unknown"),
        ("doctor", "extra"),
        ("doctor", "--json", "true"),
    ],
)
def test_invalid_input(args: tuple[str, ...]) -> None:
    result = run_cli(args)

    assert result.returncode == 2
    assert result.stdout == ""
    assert "Error" in result.stderr
    assert "\x1b" not in result.stderr


def test_doctor_help() -> None:
    result = run_cli(("doctor", "--help"))

    assert result.returncode == 0, result.stderr
    assert "--json" in result.stdout
    assert "read-only" in result.stdout
    assert result.stderr == ""


def test_completion_script() -> None:
    result = run_cli((), extra_env={"_ASB_COMPLETE": "source_zsh"})

    assert result.returncode == 0, result.stderr
    assert "#compdef asb" in result.stdout
    assert "_ASB_COMPLETE=complete_zsh asb" in result.stdout
    assert result.stderr == ""


def test_root_completion_omits_openclaw() -> None:
    result = run_cli(
        (),
        extra_env={
            "_ASB_COMPLETE": "complete_bash",
            "COMP_WORDS": "asb ",
            "COMP_CWORD": "1",
        },
    )

    assert result.returncode == 0, result.stderr
    assert "machine" in result.stdout.splitlines()
    assert "openclaw" not in result.stdout.splitlines()
    assert result.stderr == ""


def test_shell_completion_suggests_machine_doctor() -> None:
    result = run_cli(
        (),
        extra_env={
            "_ASB_COMPLETE": "complete_bash",
            "COMP_WORDS": "asb machine doc",
            "COMP_CWORD": "2",
        },
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "doctor"
    assert result.stderr == ""


@pytest.mark.parametrize("entry_point", ENTRY_POINTS, ids=["console", "module"])
@pytest.mark.parametrize("width", [40, 120])
def test_interactive_root_help_is_a_successful_landing_page(
    tmp_path, entry_point, width
):
    pty = pytest.importorskip("pty")
    termios = pytest.importorskip("termios")
    master, child = pty.openpty()
    try:
        termios.tcsetwinsize(child, (26, width))
        result = subprocess.run(
            entry_point,
            cwd=tmp_path,
            stdin=child,
            stdout=child,
            stderr=subprocess.PIPE,
            env=os.environ
            | {"TERM": "xterm-256color", "COLUMNS": str(width), "NO_COLOR": "1"},
            timeout=5,
        )
        assert result.returncode == 0, result.stderr
        assert not result.stderr
        output = os.read(master, 4096).decode()
        assert "A command is required" not in output
        assert "asb machine create" in output
        assert output.index("Commands") < output.index("Global options")
        assert max(map(len, output.splitlines())) <= width
        assert not (tmp_path / ".asb").exists()
    finally:
        os.close(child)
        os.close(master)
