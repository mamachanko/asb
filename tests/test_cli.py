import errno
import json
import os
import platform
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path
from shlex import join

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
    cwd: Path | None = None,
    stdin: int = subprocess.DEVNULL,
    stdout: int = subprocess.PIPE,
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
        cwd=cwd,
        stdin=stdin,
        stdout=stdout,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        check=False,
        timeout=10,
    )


def read_terminal(master: int) -> str:
    output = bytearray()
    while True:
        try:
            chunk = os.read(master, 8192)
        except OSError as error:
            if error.errno != errno.EIO:
                raise
            break
        if not chunk:
            break
        output.extend(chunk)
    return output.decode().replace("\r\n", "\n")


def run_terminal_cli(
    args: tuple[str, ...],
    entry_point: tuple[str, ...],
    width: int,
    cwd: Path,
    *,
    redirected: str | None = None,
    color: bool = False,
) -> subprocess.CompletedProcess[str]:
    termios = pytest.importorskip("termios")
    master, slave = os.openpty()
    with os.fdopen(master, "rb") as output, ThreadPoolExecutor(1) as pool:
        with os.fdopen(slave, "rb") as terminal:
            terminal_fd = terminal.fileno()
            termios.tcsetwinsize(terminal_fd, (26, width))
            transcript = pool.submit(read_terminal, output.fileno())
            result = run_cli(
                args,
                entry_point=entry_point,
                extra_env={
                    "COLUMNS": str(width),
                    **({} if color else {"NO_COLOR": "1"}),
                },
                cwd=cwd,
                stdin=subprocess.DEVNULL if redirected == "stdin" else terminal_fd,
                stdout=subprocess.PIPE if redirected == "stdout" else terminal_fd,
            )
        terminal_output = transcript.result(timeout=10)
        if redirected != "stdout":
            result.stdout = terminal_output
        return result


@pytest.mark.parametrize("entry_point", ENTRY_POINTS, ids=["console", "module"])
@pytest.mark.parametrize("args", [("--help",), ("-h",)])
def test_help(entry_point: tuple[str, ...], args: tuple[str, ...]) -> None:
    result = run_cli(
        args,
        entry_point=entry_point,
        extra_env={"UV_RUN_RECURSION_DEPTH": "", "PATH": "", "COLUMNS": "40"},
    )

    assert result.returncode == 0, result.stderr
    text = " ".join(result.stdout.split())
    assert "machines for agents" in text
    assert "choose a task" in text
    assert "Usage: asb [OPTIONS] COMMAND [ARGS]..." in text
    assert result.stdout.index("Commands") < result.stdout.index("Global options")
    assert join((*entry_point, "machine", "create")) in result.stdout.splitlines()
    assert "<bool>" not in result.stdout
    assert "machine" in result.stdout
    assert "openclaw" in result.stdout
    assert "--version" in result.stdout
    assert "--install-completion" in result.stdout
    assert "--show-completion" in result.stdout
    assert result.stderr == ""
    assert "\x1b" not in result.stdout


def test_help_preserves_module_interpreter_options() -> None:
    launcher = (ENTRY_POINTS[1][0], "-P", "-m", "asb")
    result = run_cli(("--help",), entry_point=launcher, extra_env={"COLUMNS": "40"})

    assert result.returncode == 0, result.stderr
    assert join((*launcher, "machine", "create")) in result.stdout.splitlines()


@pytest.mark.skipif(os.name == "nt", reason="requires an executable symlink")
@pytest.mark.parametrize("module", [False, True])
def test_relative_launcher_survives_a_directory_change(tmp_path: Path, module: bool):
    venv = tmp_path / "venv"
    venv.symlink_to(Path(sys.executable).parent.parent, target_is_directory=True)
    launcher = venv / "bin" / ("python" if module else "asb")
    options = ("-P", "-m", "asb") if module else ()
    result = run_cli(
        ("--help",),
        entry_point=(str(launcher.relative_to(tmp_path)), *options),
        extra_env={"UV_RUN_RECURSION_DEPTH": "", "PATH": ""},
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    command = join((str(launcher), *options, "machine", "create"))
    assert command in result.stdout


@pytest.mark.skipif(os.name == "nt", reason="requires an executable symlink")
@pytest.mark.parametrize("width", [40, 240])
def test_help_uses_the_console_script_symlink(tmp_path: Path, width: int) -> None:
    launcher = tmp_path / "agent :rocket:"
    launcher.symlink_to(ENTRY_POINTS[0][0])
    result = run_cli(
        ("--help",),
        entry_point=(str(launcher),),
        extra_env={"UV_RUN_RECURSION_DEPTH": "", "PATH": "", "COLUMNS": str(width)},
    )

    assert result.returncode == 0, result.stderr
    command = join((str(launcher), "machine", "create"))
    assert any(line.lstrip().startswith(command) for line in result.stdout.splitlines())


@pytest.mark.parametrize("entry_point", ENTRY_POINTS, ids=["console", "module"])
@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (("machine",), "Commands"),
        (("machine", "create"), "--backend <docker|hetzner>"),
        (("machine", "ls"), "--ids"),
        (("machine", "delete"), "--plan"),
        (("machine", "status"), "--json"),
        (("machine", "shell"), "--start"),
        (("machine", "codex-login"), "Arguments"),
        (("machine", "doctor"), "Machine name or ID."),
        (("openclaw",), "Commands"),
        (("openclaw", "install"), "Recorded machine name or ID."),
        (("openclaw", "ui"), "Use machine status for a live check"),
        (("openclaw", "tui"), "Use machine status for a live check"),
        (("doctor",), "--json"),
    ],
)
def test_command_help_uses_root_layout(
    entry_point: tuple[str, ...], command: tuple[str, ...], expected: str
) -> None:
    result = run_cli(
        (*command, "-h"), entry_point=entry_point, extra_env={"NO_COLOR": "1"}
    )

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert f"Usage: asb {' '.join(command)} [OPTIONS]" in result.stdout
    assert expected in result.stdout
    assert "-h, --help" in result.stdout
    assert "<bool>" not in result.stdout
    assert "sandbox" not in result.stdout
    assert "\x1b" not in result.stdout and "╭" not in result.stdout


@pytest.mark.parametrize(
    ("command", "example", "guidance"),
    [
        (("rm",), "asb rm -y", "stable ASB ID"),
        (("oc", "install"), "asb oc install -r", "unfinished installation"),
    ],
)
def test_shortcut_help_explains_omitted_target(command, example, guidance):
    result = run_cli((*command, "-h"), extra_env={"COLUMNS": "60"})

    assert result.returncode == 0, result.stderr
    help_text = " ".join(result.stdout.split())
    assert example in help_text
    assert guidance in help_text
    assert result.stderr == ""


@pytest.mark.parametrize("command", [(), ("machine",), ("machine", "create")])
def test_help_accents_usage_in_yellow(command: tuple[str, ...], tmp_path: Path) -> None:
    result = run_terminal_cli(
        (*command, "-h"), ENTRY_POINTS[0], 100, tmp_path, color=True
    )

    assert result.returncode == 0, result.stderr
    assert "\x1b[1;33mUsage:\x1b[0m" in result.stdout


def test_missing_root_command_shows_machine_help_on_stderr() -> None:
    result = run_cli(())

    assert result.returncode == 2
    assert result.stdout == ""
    assert "Usage:" in result.stderr
    assert "machine" in result.stderr
    assert "machine create" in " ".join(result.stderr.split())
    assert "openclaw" in result.stderr


@pytest.mark.parametrize("entry_point", ENTRY_POINTS, ids=["console", "module"])
@pytest.mark.parametrize("redirected", ["stdin", "stdout"])
def test_root_help_with_either_stream_redirected(
    tmp_path: Path, entry_point: tuple[str, ...], redirected: str
) -> None:
    result = run_terminal_cli((), entry_point, 80, tmp_path, redirected=redirected)
    assert result.returncode == 2
    assert result.stdout == ""
    assert "A command is required." in result.stderr
    assert "Usage:" in result.stderr

    for option in ("-h", "--help"):
        result = run_terminal_cli(
            (option,), entry_point, 80, tmp_path, redirected=redirected
        )
        assert result.returncode == 0, result.stderr
        assert "Usage:" in result.stdout
        assert result.stderr == ""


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


def test_root_completion_includes_openclaw() -> None:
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
    assert "openclaw" in result.stdout.splitlines()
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
@pytest.mark.parametrize("width", [20, 40, 120])
def test_explicit_root_help_fits_in_a_terminal(
    tmp_path: Path, entry_point: tuple[str, ...], width: int
) -> None:
    result = run_terminal_cli(("--help",), entry_point, width, tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    output = result.stdout
    assert "A command is required" not in output
    assert "asb machine create" in " ".join(output.split())
    assert "--install-completion" in output
    assert "--show-completion" in output
    assert "<bool>" not in output
    assert output.index("Commands") < output.index("Global options")
    assert all(
        len(line) <= width
        or line.endswith(
            ("asb machine", "asb machine create", "asb openclaw", "asb resume")
        )
        for line in output.splitlines()
    )
    assert not (tmp_path / ".asb").exists()

    help_result = run_terminal_cli(("-h",), entry_point, width, tmp_path)
    assert help_result.returncode == 0, help_result.stderr
    assert help_result.stdout == output
    assert help_result.stderr == ""


@pytest.mark.parametrize(
    ("group", "aliases"),
    [
        ((), {"m", "oc", "ls", "st", "sh", "rm", "create", "resume"}),
        (("m",), {"sh", "st", "rm", "login"}),
    ],
)
def test_aliases_are_discoverable_in_help_and_completion(group, aliases):
    help_result = run_cli((*group, "-h"))
    assert help_result.returncode == 0, help_result.stderr
    assert aliases <= set(help_result.stdout.split())

    result = run_cli(
        (),
        extra_env={
            "_ASB_COMPLETE": "complete_bash",
            "COMP_WORDS": join(("asb", *group)) + " ",
            "COMP_CWORD": str(len(group) + 1),
        },
    )
    assert result.returncode == 0, result.stderr
    assert aliases <= set(result.stdout.splitlines())


def test_offline_completion_uses_selected_inventory(tmp_path, status_inventory):
    asb, _, docker, hetzner = status_inventory
    nested = docker.root / "subdirectory"
    nested.mkdir()
    for words in (
        ("m", "-p", str(docker.root), "login"),
        ("m", "-p", str(docker.root), "st", "-j"),
        ("machine", "--project", str(docker.root), "create", "--resume-id"),
        ("oc", "-p", str(docker.root), "install", "-V", "latest"),
        ("openclaw", "--project", str(docker.root), "logs", "--follow"),
        ("sh",),
        ("resume",),
        ("create", "-r"),
    ):
        result = run_cli(
            (),
            cwd=nested if words[0] in ("sh", "resume", "create") else tmp_path,
            extra_env={
                **asb.environment,
                "_ASB_COMPLETE": "complete_bash",
                "COMP_WORDS": join(("asb", *words)) + " ",
                "COMP_CWORD": str(len(words) + 1),
            },
        )
        assert result.returncode == 0, result.stderr
        assert result.stderr == ""
        expected = [docker.id, hetzner.id]
        if "--resume-id" not in words:
            expected.append(docker.name)
        assert sorted(result.stdout.splitlines()) == sorted(expected), words
        assert (tmp_path / "provider-requests").read_text() == ""


def test_machine_named_like_an_alias_in_explicit_and_discovered_inventory(
    tmp_path, status_inventory
):
    asb, _, docker, _ = status_inventory
    record = json.loads(docker.path.read_text())
    docker.path.write_text(json.dumps({**record, "name": "rm"}))
    nested = docker.root / "subdirectory"
    nested.mkdir()
    for cwd, args in (
        (tmp_path, ("m", "-p", str(docker.root), "st", "-j", "rm")),
        (nested, ("st", "rm", "-j")),
    ):
        result = run_cli(args, cwd=cwd, extra_env=asb.environment)
        assert result.returncode == 0, result.stderr
        assert result.stderr == ""
        status = json.loads(result.stdout)
        assert status["name"] == "rm" and status["id"] == docker.id

    deletion = run_cli(("rm", "-y", "rm"), cwd=nested, extra_env=asb.environment)
    assert deletion.returncode == 2
    assert deletion.stdout == ""
    assert "stable ASB ID" in deletion.stderr
    listed = run_cli(("ls", "-i"), cwd=nested, extra_env=asb.environment)
    assert listed.returncode == 0, listed.stderr
    assert f"rm\t{docker.id}" in listed.stdout.splitlines()
