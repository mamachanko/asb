import io
import os
import sys
from types import SimpleNamespace

import pytest
from rich.console import Console
from rich.live import Live
from rich.text import Text
from typer.testing import CliRunner

from asb import machine_cli, setup_display
from asb.cli import app
from asb.machine import ProvisionError

runner = CliRunner()


@pytest.fixture
def terminal(monkeypatch):
    """Drive Rich's terminal and refresh clock deterministically inside CliRunner."""
    screen = io.StringIO()
    clock = SimpleNamespace(now=0, refresh=None)

    def console(**kwargs):
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
        return Console(
            file=screen,
            force_terminal=True,
            force_interactive=True,
            get_time=lambda: clock.now,
            width=100,
            **kwargs,
        )

    def live(**kwargs):
        display = Live(auto_refresh=False, **kwargs)
        clock.refresh = display.refresh
        return display

    def frame(at):
        clock.now = at
        screen.seek(0)
        screen.truncate()
        clock.refresh()
        return Text.from_ansi(screen.getvalue()).plain

    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr(setup_display, "Console", console)
    monkeypatch.setattr(setup_display, "Live", live)
    return clock, frame, screen


def test_create_shows_history_tail_and_command_silence(terminal, monkeypatch, tmp_path):
    clock, frame, screen = terminal
    monkeypatch.setattr(
        machine_cli, "docker_target", lambda: SimpleNamespace(context="local")
    )

    def provision(inventory, name, target, progress):
        progress.step("Installing tools")
        assert "No new output" not in frame(29)
        assert "No new output for 30s" in frame(30)
        for i in range(5):
            progress.output(f"package {i}")
        active = frame(31)
        assert "No new output" not in active
        assert "package 0" not in active
        assert all(f"package {i}" in active for i in range(1, 5))
        assert "No new output" not in frame(59)
        assert "No new output for 30s" in frame(60)
        assert "No new output for 31s" in frame(61)
        screen.seek(0)
        screen.truncate()
        progress.step("Verifying tools")
        history = Text.from_ansi(screen.getvalue()).plain
        assert "✓ Installing tools  1:01" in history
        assert "package" not in history
        assert "No new output" not in history
        assert "Verifying tools  0:00" in history
        clock.now += 2
        return SimpleNamespace(
            name=name,
            backend="docker",
            context="local",
            shell_user="agent",
            shell_home="/home/agent",
            path=tmp_path,
        )

    monkeypatch.setattr(machine_cli, "create_machine", provision)
    result = runner.invoke(
        app,
        [
            "machine",
            "--project",
            str(tmp_path),
            "create",
            "--backend",
            "docker",
            "--name",
            "sandbox",
        ],
    )
    assert result.exit_code == 0, repr(result.exception)
    assert "sandbox is ready" in result.stdout
    assert "✓ Verifying tools  0:02" in Text.from_ansi(screen.getvalue()).plain


def test_resume_preserves_failed_poll_tail_and_recovery(
    terminal, monkeypatch, tmp_path
):
    clock, frame, screen = terminal
    record = SimpleNamespace(
        name="sandbox", id="m-one", backend="docker", provider_id=None, path=tmp_path
    )

    def resume(
        inventory, selector, progress, *, host_key_console=None, stable_id_only=False
    ):
        progress.step("Waiting for SSH", polling=True)
        assert "No new output" not in frame(31)
        progress.checked("Connection refused")
        assert "Last checked" not in frame(36)
        progress.checked("Connection refused")
        repeat = frame(38)
        assert "Last checked" not in repeat
        assert repeat.count("Connection refused") == 1
        progress.checked("Connection reset")
        last = frame(70)
        assert last.index("Connection refused") < last.index("Connection reset")
        assert "Last checked" not in last
        assert "No new output" not in last
        clock.now = 75
        screen.seek(0)
        screen.truncate()
        raise ProvisionError(record, "Waiting for SSH: readiness deadline exceeded")

    monkeypatch.setattr(machine_cli, "resume_machine", resume)
    result = runner.invoke(
        app, ["machine", "--project", str(tmp_path), "create", "--resume", record.id]
    )
    assert result.exit_code == 1, repr(result.exception)
    final = Text.from_ansi(screen.getvalue()).plain
    assert "✗ Waiting for SSH  1:15" in final
    assert "Connection refused" in final and "Connection reset" in final
    assert "readiness deadline exceeded" in result.stderr
    assert f"--project {tmp_path} create --resume m-one" in result.stderr


@pytest.mark.parametrize("verbose", [True, False])
@pytest.mark.parametrize("ci", [True, False])
def test_plain_resume_output(monkeypatch, tmp_path, verbose, ci):
    if ci:
        monkeypatch.setenv("CI", "true")

        def tty_console(**kwargs):
            monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
            return Console(force_terminal=True, force_interactive=True, **kwargs)

        monkeypatch.setattr(setup_display, "Console", tty_console)
    else:
        monkeypatch.delenv("CI", raising=False)

    def resume(
        inventory, selector, progress, *, host_key_console=None, stable_id_only=False
    ):
        progress.step("Installing tools")
        for i in range(7):
            progress.output(f"line {i}")
        progress.step("Verifying tools")
        return SimpleNamespace(
            name="sandbox",
            backend="docker",
            context="local",
            shell_user="agent",
            shell_home="/home/agent",
            path=tmp_path,
        )

    monkeypatch.setattr(machine_cli, "resume_machine", resume)
    command = ["machine", "--project", str(tmp_path), "create", "--resume", "sandbox"]
    result = runner.invoke(app, command + (["--verbose"] if verbose else []))
    assert result.exit_code == 0, repr(result.exception)
    expected = ["Resuming setup for sandbox.", "Installing tools"]
    if verbose:
        expected.extend(f"line {i}" for i in range(7))
    assert result.stderr.splitlines() == [*expected, "Verifying tools"]
    assert "Installing tools" not in result.stdout


def test_full_screen_keeps_progress_during_slow_ssh_and_resize(capsys, monkeypatch):
    size = os.terminal_size((96, 40))
    now = 0
    monkeypatch.setattr(setup_display, "output_size", lambda: size)
    monkeypatch.setenv("HCLOUD_TOKEN", "guest-private-value")
    console = Console(force_terminal=True, get_time=lambda: now)
    display = setup_display._SetupScreen(console, "Setting up sandbox", False)

    display.step("Checking cloud-init", polling=True)
    display.verified("SSH identity verified")
    display.verified("SSH identity verified")
    display.step("Applying updates", polling=True)
    display.checked("Reading package index")
    display.checked("Reading package index")
    display.output("Installing vim")
    display.output("Installing vim")
    display.output("Installing rg")
    display.output("guest-private-value")
    capsys.readouterr()

    display._refresh()
    first = Text.from_ansi(capsys.readouterr().out).plain
    assert "Reading package index" in first
    assert "Installing vim" not in first
    for _ in range(3):
        display._refresh()
    frame = capsys.readouterr().out.rsplit("\x1b[H", 1)[-1]
    assert frame.count("SSH identity verified") == 1
    assert frame.count("Reading package index") == 1
    assert frame.count("Installing vim") == 1
    assert frame.index("Installing vim") < frame.index("Installing rg")
    assert "guest-private-value" not in frame
    assert "[redacted]" in frame
    assert "Last checked" not in frame

    now = 70
    display._refresh()
    tick = capsys.readouterr().out
    assert "Applying updates" in tick and "1:10" in tick
    assert "Installing vim" not in tick and "Last checked" not in tick
    assert "\x1b[J" not in tick and "\x1b[2K" not in tick

    display.verified("Ubuntu security updates verified")
    display.verified("System dependencies installed")
    display.step("Installing agent tools")
    tall = capsys.readouterr().out
    assert "SSH identity verified" in tall
    assert "System dependencies installed" in tall
    assert "Installing agent tools" in tall
    assert "Installing vim" not in tall and "Reading package index" not in tall
    size = os.terminal_size((28, 5))
    display._refresh()
    small = Text.from_ansi(capsys.readouterr().out).plain
    assert "Installing agent tools" in small
    assert len(small.splitlines()) < size.lines
    assert all(len(line) <= size.columns for line in small.splitlines())


def test_interrupt_stops_setup_animation_before_returning_to_the_terminal(
    capsys, monkeypatch
):
    monkeypatch.setattr(setup_display, "current_screen_fd", lambda: 1)
    monkeypatch.setattr(
        setup_display, "output_size", lambda: os.terminal_size((80, 20))
    )
    with pytest.raises(KeyboardInterrupt), setup_display.setup_display(True) as screen:
        screen.step("Waiting for SSH")
        raise KeyboardInterrupt
    assert not screen.thread.is_alive()
    assert "Waiting for SSH" in capsys.readouterr().out
