"""OpenClaw installation and logs through real CLI processes and terminals."""

import json
import os
import re
import select
import signal
import sys
import termios
from time import monotonic

import pytest
from simulated_guest import model_memory
from terminal_fixtures import recovery_id


@pytest.fixture
def terminal_logs(status_inventory, docker_log_launcher):
    asb, cloud, docker, _ = status_inventory
    asb.environment.pop("CI", None)
    root = cloud.parent
    state = root / "docker-status.json"
    data = json.loads(state.read_text())
    data.update(State={"Status": "running"}, delay=0.4)
    state.write_text(json.dumps(data))

    def logs(*options, ci=False, **kwargs):
        if ci:
            asb.environment["CI"] = "true"
        return asb.dashboard(
            "--project",
            str(docker.root),
            "logs",
            docker.name,
            *options,
            group="openclaw",
            **kwargs,
        )

    return logs, docker_log_launcher


def test_log_handoff_discards_input_before_returning_to_the_shell(terminal_logs):
    logs, launcher = terminal_logs
    launcher.write_text("#!/bin/sh\necho 'first line'\n")
    shell = (
        "/bin/sh",
        "-c",
        '"$@"; read line; echo "received $line"',
        "sh",
        sys.executable,
        "-m",
        "asb",
    )
    with logs(entry_point=shell) as terminal:
        terminal.wait_for("Fetching gateway logs")
        terminal.send(b"stale\n")
        terminal.wait_for("first line")
        terminal.send(b"fresh\n")
        terminal.wait_for("received fresh")
        assert terminal.process.wait(timeout=5) == 0


def test_slow_log_snapshot_clears_the_wait_before_the_first_line(terminal_logs):
    logs, launcher = terminal_logs
    launcher.write_text("#!/bin/sh\necho 'first guest-only-secret'\n")
    with logs(width=80, height=18) as terminal:
        terminal.wait_for("first [redacted]")
        assert terminal.process.wait(timeout=5) == 0
        before, _ = terminal.output.split(b"first [redacted]")
        assert b"Fetching gateway logs" in before
        assert b"\x1b[2K" in before.rsplit(b"Fetching gateway logs", 1)[-1]
        assert b"guest-only-secret" not in terminal.output


def test_quiet_follow_clears_the_wait_and_streams_until_interrupt(
    terminal_logs, tmp_path
):
    logs, launcher = terminal_logs
    launcher.write_text(
        """#!/bin/sh
test "$*" = "logs --plain --follow" || exit 1
for i in $(seq 100); do
    if test -f "$HOME/continue"; then
        echo 'first guest-only-secret'
        exec sleep 5
    fi
    sleep 0.05
done
"""
    )
    with logs("--follow", width=152, height=44) as terminal:
        mode = termios.tcgetattr(terminal.master)
        terminal.wait_for("Fetching gateway logs")
        deadline = monotonic() + 2
        while b"\x1b[?25h" not in terminal.output and monotonic() < deadline:
            if select.select([terminal.master], [], [], 0.2)[0]:
                terminal.output.extend(os.read(terminal.master, 65536))
        assert b"\x1b[?25h" in terminal.output
        assert not select.select([terminal.master], [], [], 0.35)[0]
        (tmp_path / "continue").touch()
        terminal.wait_for("first [redacted]", timeout=2)
        assert terminal.process.poll() is None
        assert b"\0" not in terminal.output
        assert not select.select([terminal.master], [], [], 0.35)[0]
        terminal.process.send_signal(signal.SIGINT)
        assert terminal.process.wait(timeout=3) == 130
        assert termios.tcgetattr(terminal.master) == mode


def test_slow_log_failure_clears_the_wait_before_fallback(terminal_logs, tmp_path):
    logs, launcher = terminal_logs
    launcher.write_text("#!/bin/sh\nexit 1\n")
    startup = tmp_path / "services/openclaw/log/main/current"
    startup.parent.mkdir(parents=True)
    startup.write_text("bind failed guest-only-secret\n")
    with logs() as terminal:
        terminal.wait_for("bind failed [redacted]")
        assert terminal.process.wait(timeout=5) == 1
        before, fallback = terminal.output.split(b"Gateway logs unavailable.", 1)
        assert b"Fetching gateway logs" in before
        assert b"\x1b[2K" in before.rsplit(b"Fetching gateway logs", 1)[-1]
        assert b"\x1b" not in fallback
        assert b"guest-only-secret" not in terminal.output


@pytest.mark.parametrize("redirect", [True, False])
def test_slow_follow_skips_animation_in_pipes_and_ci(terminal_logs, redirect):
    logs, launcher = terminal_logs
    launcher.write_text("#!/bin/sh\necho 'first guest-only-secret'\n")
    with logs("--follow", capture_stdout=redirect, ci=not redirect) as terminal:
        if redirect:
            stdout, _ = terminal.process.communicate(timeout=5)
            assert stdout == b"first [redacted]\n"
            assert not select.select([terminal.master], [], [], 0)[0]
        else:
            terminal.wait_for("first [redacted]")
            assert terminal.process.wait(timeout=5) == 0
            assert terminal.output == b"first [redacted]\r\n"
        assert terminal.process.returncode == 0


@pytest.fixture
def docker_install(status_inventory):
    asb, cloud, docker, _ = status_inventory
    asb.environment.pop("CI", None)
    state = cloud.parent / "docker-status.json"
    data = json.loads(state.read_text())
    data["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    data["State"]["Status"] = "running"
    state.write_text(json.dumps(data))

    def install(*options, **kwargs):
        return asb.dashboard(
            "--project",
            str(docker.root),
            "install",
            docker.name,
            *options,
            group="openclaw",
            **kwargs,
        )

    return install


def test_explicit_docker_install_is_inline_and_exits_after_verification(
    tmp_path, docker_install
):
    gate = tmp_path / "hold-install"
    gate.touch()
    with docker_install("--version", "2026.11.12", width=80, height=18) as terminal:
        terminal.wait_for(
            "✓ Checking OpenClaw ownership",
            "✓ Checking the OpenClaw runtime",
            "Starting the OpenClaw gateway",
            "Waiting for gateway health",
            "0:01",
        )
        assert terminal.process.poll() is None
        assert b"private-credential" not in terminal.output
        gate.unlink()
        terminal.wait_for("✓ Verifying the OpenClaw gateway", "gateway is ready.")
        assert terminal.process.wait(timeout=5) == 0
        assert b"\x1b[?1049h" not in terminal.output
        assert b"\x1b[?25h" in terminal.output


def test_guided_docker_install_preserves_verified_steps_on_resize_and_interrupt(
    tmp_path, docker_install
):
    gate = tmp_path / "hold-install"
    gate.touch()
    with docker_install(width=152, height=44) as terminal:
        terminal.wait_for(
            "\u203a  Target    stopped · Docker · recorded",
            "\u203a  Release   OpenClaw 2026.11.12",
            "✓  Checking OpenClaw ownership",
            "Waiting for gateway health",
            "Ctrl+C",
            frame=True,
        )
        position = len(terminal.output)
        termios.tcsetwinsize(terminal.master, (18, 80))
        terminal.wait_for(
            "Target    stopped · Docker · recorded",
            "Release   OpenClaw 2026.11.12",
            "✓  Checking OpenClaw ownership",
            "Ctrl+C",
            from_byte=position,
            frame=True,
        )
        terminal.wait_for("0:01")
        assert not re.search(rb"\x1b\[\d+;\d+H", terminal.output)
        terminal.process.send_signal(signal.SIGINT)
        terminal.wait_for(
            "Last verified: Checking the OpenClaw runtime",
            "Remote work may continue.",
            "--version 2026.11.12",
        )
        assert b"private-credential" not in terminal.output
        gate.unlink()
        assert terminal.process.wait(timeout=5) == 130
        terminal.drain()
        history = terminal.scrollback()
        assert history.count("Target    stopped · Docker · recorded") == 1
        assert history.count("Release   OpenClaw 2026.11.12") == 1
        assert history.count("✓  Checking the OpenClaw runtime") == 1
        assert history.count("Retry:") == 1
        assert "Waiting for gateway health" not in history
        assert "Ctrl+C" not in history
        assert b"gateway is ready" not in terminal.output
        assert b"\x1b[?25h" in terminal.output
        assert b"\r\x1b[?25h" in terminal.output
        assert termios.tcgetattr(terminal.master)[3] & termios.ECHO


def test_guided_verbose_install_clears_activity_and_hands_off_to_the_agent(
    ready_hetzner, tmp_path
):
    asb, _, guest, _ = ready_hetzner
    asb.environment.pop("CI", None)
    guest.write_text(
        json.dumps({**json.loads(guest.read_text()), "fresh_openclaw": True})
    )
    runtime = tmp_path / "hold-runtime"
    service = tmp_path / "hold-start"
    runtime.touch()
    service.touch()
    with asb.dashboard(
        "install",
        "--version",
        "2026.11.12",
        "--verbose",
        group="openclaw",
        width=80,
        height=18,
    ) as terminal:
        frame = terminal.wait_for("Checking OpenClaw ownership", frame=True)
        assert "Release   OpenClaw 2026.11.12" in frame
        terminal.wait_for(
            "Verified install-cli.sh checksum",
            "Installing runtime with npm",
            frame=True,
        )
        assert terminal.process.poll() is None
        runtime.unlink()
        frame = terminal.wait_for(
            "✓  Installing the OpenClaw runtime",
            "Starting the OpenClaw gateway",
            "Installing the systemd user service",
            frame=True,
        )
        assert "Installing runtime with npm" not in frame
        service.unlink()
        terminal.wait_for("✓  Verifying the OpenClaw gateway")
        terminal.wait_for(
            "sandbox · Hetzner",
            "OpenClaw gateway is ready",
            "OpenClaw 2026.11.12",
            "agent · loopback port 18789 · enabled at boot",
            "▸ Open terminal UI",
            frame=True,
        )
        position = len(terminal.output)
        termios.tcsetwinsize(terminal.master, (44, 152))
        terminal.wait_for("▸ Open terminal UI", frame=True, from_byte=position)
        terminal.click("Open agent shell")
        terminal.wait_for("agent /home/agent sandbox")
        assert terminal.output.index(b"\r\x1b[?25h") < terminal.output.index(
            b"agent /home/"
        )
        assert termios.tcgetattr(terminal.master)[3] & termios.ECHO
        terminal.send(b"exit 7\n")
        assert terminal.process.wait(timeout=5) == 7
        terminal.drain()
        history = terminal.scrollback()
        assert history.count("✓  Checked Codex setup") == 1
        assert history.count("sandbox OpenClaw gateway is ready.") == 1
        assert "Installing runtime with npm" not in history
        assert "Open terminal UI" not in history
        assert b"private-credential" not in terminal.output
    assert asb("shell", "sandbox", input="exit\n")[0] == 0


def test_finish_after_initial_install_failure_leaves_exact_retry_in_scrollback(
    ready_hetzner, tmp_path
):
    asb, _, guest, _ = ready_hetzner
    asb.environment.pop("CI", None)
    state = json.loads(guest.read_text())
    state.update(fresh_openclaw=True)
    guest.write_text(json.dumps(state))
    (tmp_path / "fail-installer").touch()
    retry = f"install {recovery_id(tmp_path)} --version 2026.11.12"
    with asb.dashboard(
        "install", "--version", "2026.11.12", group="openclaw"
    ) as terminal:
        terminal.wait_for("installer exited with 8", "[Esc] Finish", frame=True)
        terminal.click("Choose another release")
        frame = terminal.wait_for("Enter an exact version", "[Esc] Back", frame=True)
        assert "\u203a  Release" not in frame
        terminal.send(b"\x1b")
        terminal.wait_for("installer exited with 8", "[Esc] Finish", frame=True)
        position = len(terminal.output)
        terminal.click("[Esc] Finish")
        terminal.wait_for(retry, from_byte=position)
        assert terminal.process.wait(timeout=5) == 1
        terminal.drain()
        scrollback = terminal.scrollback()
        assert scrollback.count("Target    sandbox · Hetzner") == 1
        assert scrollback.count("Release   OpenClaw 2026.11.12") == 1
        assert scrollback.count("✓  Checking OpenClaw ownership") == 1
        assert "✓  Installing the OpenClaw runtime" not in scrollback
        assert scrollback.count("installer exited with 8") == 1
        assert scrollback.count(retry) == 1
        assert "Choose another release" not in scrollback


def test_slow_boot_setup_failure_preserves_verified_access_and_redacts_credentials(
    ready_hetzner, tmp_path
):
    asb, _, guest, _ = ready_hetzner
    asb.environment.pop("CI", None)
    state = json.loads(guest.read_text())
    state.update(fail_linger=True, fresh_openclaw=True)
    guest.write_text(json.dumps(state))
    gate = tmp_path / "hold-linger"
    gate.touch()
    with asb.dashboard(
        "install", "sandbox", "--version", "2026.11.12", group="openclaw"
    ) as terminal:
        terminal.wait_for("✓ Checking OpenClaw ownership", "at boot", "0:01")
        code, stdout, stderr = asb("status", "sandbox", "--json")
        assert code == 0, stderr
        detail = json.loads(stdout)["openclaw"]["detail"]
        assert "still running" in detail and "requested 2026.11.12" in detail
        gate.unlink()
        terminal.wait_for("✗ Enabling the agent user manager", "Retry:")
        assert terminal.process.wait(timeout=5) == 1
        assert b"private-credential" not in terminal.output
        assert b"gateway is ready" not in terminal.output
        assert b"\x1b[?25h" in terminal.output

    code, stdout, stderr = asb("status", "sandbox", "--json")
    assert code == 0, stderr
    assert "interrupted" in json.loads(stdout)["openclaw"]["detail"]


def test_text_install_has_plain_progress_and_no_screen(docker_install):
    with docker_install(term="dumb") as terminal:
        terminal.wait_for(
            "Completed: Verifying the OpenClaw gateway", "gateway is ready."
        )
        assert terminal.process.wait(timeout=5) == 0
        assert b"\x1b" not in terminal.output


def test_redirected_install_result_is_separate_from_plain_progress(docker_install):
    with docker_install("--version", "2026.11.12", capture_stdout=True) as terminal:
        terminal.wait_for("Completed: Verifying the OpenClaw gateway")
        stdout, _ = terminal.process.communicate(timeout=5)
        assert terminal.process.returncode == 0
        assert len(stdout.splitlines()) == 1
        assert b"gateway is ready" in stdout
        assert b"gateway is ready" not in terminal.output
        assert b"\x1b" not in terminal.output + stdout


def test_interrupt_on_ready_keeps_the_gateway_result(docker_install):
    with docker_install() as terminal:
        terminal.wait_for("OpenClaw gateway is ready", "[Esc] Finish", frame=True)
        terminal.process.send_signal(signal.SIGINT)
        assert terminal.process.wait(timeout=5) == 0
        terminal.drain()
        assert terminal.scrollback().count("stopped OpenClaw gateway is ready.") == 1


def test_short_ready_menu_waits_for_visible_target_before_handoff(docker_install):
    with docker_install(width=80, height=8) as terminal:
        terminal.wait_for("Resize", "[Esc] Finish", frame=True)
        position = len(terminal.output)
        terminal.send(b"\r")
        terminal.wait_for("Resize", from_byte=position, frame=True)
        termios.tcsetwinsize(terminal.master, (18, 80))
        terminal.wait_for("stopped · Docker", "▸ Open terminal UI", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0


def test_guided_docker_result_waits_for_fresh_enter_to_open_chat(
    tmp_path, docker_install
):
    gate = tmp_path / "hold-install"
    gate.touch()
    with docker_install(width=80, height=18) as terminal:
        terminal.wait_for("Waiting for gateway health", frame=True)
        terminal.send(b"\r")
        gate.unlink()
        terminal.wait_for("✓  Verifying the OpenClaw gateway")
        frame = terminal.wait_for(
            "OpenClaw gateway is ready",
            "stopped · Docker",
            "OpenClaw 2026.11.12",
            "agent · loopback port 18789 · enabled at boot",
            "▸ Open terminal UI",
            "Open web UI",
            "Open agent shell",
            "View logs",
            "Set up a local model",
            "[Esc] Finish",
            frame=True,
        )
        assert frame.count("Finish") == 1
        assert "stopped is ready" not in frame
        position = len(terminal.output)
        termios.tcsetwinsize(terminal.master, (44, 152))
        terminal.wait_for("▸ Open terminal UI", frame=True, from_byte=position)
        terminal.send(b"\r")
        terminal.wait_for("OpenClaw chat as agent")
        terminal.send(b"hello\r")
        terminal.wait_for("Guest received hello")
        assert terminal.process.wait(timeout=5) == 0
        assert terminal.output.count(b"\r\x1b[?25l") == 1
        assert termios.tcgetattr(terminal.master)[3] & termios.ECHO
    assert not (tmp_path / "downloads").exists()


def test_cancel_local_model_after_gateway_install(docker_install, tmp_path):
    with docker_install(width=80, height=18) as tty:
        tty.wait_for("OpenClaw gateway is ready", "Set up a local model", frame=True)
        tty.click("Set up a local model")
        tty.wait_for("stopped · Docker", "731 MB", "▸ [Esc] Cancel", frame=True)
        tty.send(b"\r")
        tty.wait_for("Cancelled.")
        assert tty.process.wait(timeout=5) == 0
    assert not (tmp_path / "downloads").exists()


def test_local_model_rechecks_target_after_gateway_install(
    docker_install, status_inventory, replace_target, tmp_path
):
    _, _, docker, _ = status_inventory
    with docker_install() as tty:
        tty.wait_for("OpenClaw gateway is ready", "Set up a local model", frame=True)
        tty.click("Set up a local model")
        tty.wait_for("stopped · Docker", "Set up model", frame=True)
        replace_target(docker)
        tty.click("Set up model")
        tty.wait_for("changed")
        assert tty.process.wait(timeout=5) == 1
    assert not (tmp_path / "downloads").exists()


def test_guided_failure_never_offers_gateway_actions(tmp_path, docker_install):
    state = tmp_path / "docker-status.json"
    state.write_text(
        json.dumps({**json.loads(state.read_text()), "failed_gateway": True})
    )
    with docker_install(width=80, height=18) as terminal:
        terminal.wait_for("Gateway health check failed", "Inspect logs:", "Retry:")
        assert terminal.process.wait(timeout=5) == 1
        assert b"Open agent shell" not in terminal.output
        assert b"gateway is ready" not in terminal.output
        assert termios.tcgetattr(terminal.master)[3] & termios.ECHO


def test_guided_docker_logs_return_after_the_snapshot(
    docker_install, docker_log_launcher
):
    docker_log_launcher.write_text(
        '#!/bin/sh\ncase "$*" in *--follow*) exit 42;; esac\n'
        "echo 'recent entry guest-only-secret'\n"
    )
    with docker_install(width=152, height=44) as terminal:
        terminal.wait_for("▸ Open terminal UI", "View logs", frame=True)
        terminal.click("View logs")
        terminal.wait_for("recent entry [redacted]", timeout=5)
        assert terminal.process.wait(timeout=5) == 0
        assert b"guest-only-secret" not in terminal.output
        terminal.drain()
        history = terminal.scrollback()
        assert history.count("stopped OpenClaw gateway is ready.") == 1
        assert history.count("recent entry [redacted]") == 1
        assert "Fetching gateway logs" not in history
        assert "View logs" not in history
        assert termios.tcgetattr(terminal.master)[3] & termios.ECHO
    with docker_install("--version", "2026.11.12") as retry:
        retry.wait_for("gateway is ready.")
        assert retry.process.wait(timeout=5) == 0


def test_approve_start_before_discovery_and_cancel_without_install(
    tmp_path, docker_install
):
    state = tmp_path / "docker-status.json"
    data = json.loads(state.read_text())
    data.update(State={"Status": "exited"}, fresh=True)
    state.write_text(json.dumps(data))
    (tmp_path / "npm.json").write_text(
        json.dumps(
            {"dist-tags": {"latest": "2026.11.12"}, "versions": {"2026.11.12": {}}}
        )
    )
    with docker_install(width=80, height=7) as terminal:
        terminal.wait_for("Resize", "[Esc] Cancel", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    with docker_install(width=80, height=18) as terminal:
        terminal.wait_for("▸ Cancel", "inspect", "leaves it running", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    assert json.loads(state.read_text())["State"]["Status"] == "exited"
    assert " exec" not in (tmp_path / "provider-requests").read_text()
    with docker_install(width=80, height=18) as terminal:
        terminal.wait_for("▸ Cancel", frame=True)
        terminal.send(b"\x1b[B\r")
        terminal.wait_for("✓  Starting", "✓  Checking OpenClaw ownership")
        terminal.wait_for("Fetching OpenClaw releases")
        terminal.wait_for("▸ 2026.11.12 · Latest stable", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
        assert b"Recording the requested" not in terminal.output
        assert terminal.output.count(b"\r\x1b[?25l") == 1
        assert b"\r\x1b[?25h" in terminal.output
        assert termios.tcgetattr(terminal.master)[3] & termios.ECHO
    assert json.loads(state.read_text())["State"]["Status"] == "running"


def test_ci_terminal_selects_machine_for_explicit_version_in_plain_text(
    status_inventory, docker_install
):
    asb, _, docker, _ = status_inventory
    asb.environment["CI"] = "true"
    copy = json.loads(docker.path.read_text())
    copy.update(name="zulu", id="e" * 32)
    docker.path.with_name(copy["id"] + ".json").write_text(json.dumps(copy))
    with asb.dashboard(
        "--project",
        str(docker.root),
        "install",
        "--version",
        "2026.11.12",
        group="openclaw",
    ) as terminal:
        terminal.wait_for(
            "1. stopped", "Unavailable: zulu", "Retry", "Machine", timeout=3
        )
        terminal.send(b"1\n")
        terminal.wait_for("gateway is ready.")
        assert terminal.process.wait(timeout=5) == 0
        assert b"\x1b" not in terminal.output


def test_offline_picker_accepts_a_pasted_release_after_resize(
    tmp_path, status_inventory, docker_install
):
    asb, _, docker, _ = status_inventory
    state = tmp_path / "docker-status.json"
    state.write_text(json.dumps({**json.loads(state.read_text()), "fresh": True}))
    with asb.dashboard(
        "--project", str(docker.root), "install", group="openclaw", width=152, height=44
    ) as terminal:
        terminal.wait_for("Could not fetch", "▸ Retry", frame=True)
        position = len(terminal.output)
        termios.tcsetwinsize(terminal.master, (18, 80))
        terminal.wait_for("Enter an exact version", frame=True, from_byte=position)
        terminal.click("Enter an exact version")
        terminal.wait_for("Exact OpenClaw version", frame=True)
        (tmp_path / "npm.json").write_text(
            json.dumps(
                {"dist-tags": {"latest": "2026.11.12"}, "versions": {"2026.11.12": {}}}
            )
        )
        terminal.send(b"\x1b")
        terminal.wait_for("▸ Retry", frame=True)
        terminal.click("Enter an exact version")
        terminal.wait_for("Exact OpenClaw version", frame=True)
        terminal.send(b"x\r")
        terminal.wait_for("Enter an exact release", frame=True)
        terminal.send(b"\x7f\x1b[200~2026.11.12\n\x1b[201~")
        terminal.wait_for("Exact OpenClaw version", "2026.11.12", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Recording the requested OpenClaw release 2026.11.12")
        terminal.wait_for("✓  Verifying the OpenClaw gateway")
        assert b"\x1b[?2004l" in terminal.output
        assert b"Choose a machine" not in terminal.output
        terminal.wait_for("▸ Open terminal UI", frame=True)
        terminal.send(b"\x1b[B" * 5)
        terminal.wait_for("▸ [Esc] Finish", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("stopped OpenClaw gateway is ready.")
        assert terminal.process.wait(timeout=5) == 0
        assert terminal.output.count(b"\r\x1b[?25l") == 1
    assert not (tmp_path / "downloads").exists()


def test_stopped_logs_require_consent_and_follow_without_polluting_stdout(
    terminal_logs, tmp_path
):
    logs, launcher = terminal_logs
    launcher.write_text(
        '#!/bin/sh\ntest "$*" = "logs --plain --follow" || exit 1\necho started\n'
    )
    state = tmp_path / "docker-status.json"
    data = json.loads(state.read_text())
    data["State"]["Status"] = "exited"
    data["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    state.write_text(json.dumps(data))
    with logs("--follow", capture_stdout=True) as terminal:
        terminal.wait_for("is stopped", "logs", "--follow", "--start")
        stdout, _ = terminal.process.communicate(timeout=5)
        assert terminal.process.returncode == 1
        assert stdout == b""
    assert json.loads(state.read_text())["State"]["Status"] == "exited"
    with logs("-s", "-f", capture_stdout=True) as terminal:
        stdout, _ = terminal.process.communicate(timeout=8)
        assert terminal.process.returncode == 0, terminal.output
        assert stdout == b"started\n"
    assert json.loads(state.read_text())["State"]["Status"] == "running"


def test_logs_offer_start_only_for_selected_guest(
    status_inventory, docker_log_launcher
):
    asb, cloud, docker, _ = status_inventory
    asb.environment.pop("CI", None)
    state = cloud.parent / "docker-status.json"
    data = json.loads(state.read_text())
    data["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    state.write_text(json.dumps(data))
    docker_log_launcher.write_text("#!/bin/sh\necho 'recent entry'\n")
    args = ["--project", str(docker.root), "logs"]
    with asb.dashboard(*args, group="openclaw") as terminal:
        terminal.wait_for("stopped", "▸ Cancel", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    assert json.loads(state.read_text())["State"]["Status"] == "exited"
    with asb.dashboard(*args, group="openclaw", term="dumb") as terminal:
        terminal.wait_for("stopped", "[y/N]")
        terminal.send(b"y\n")
        terminal.wait_for("recent entry")
        assert terminal.process.wait(timeout=5) == 0
        assert b"\x1b" not in terminal.output
    assert json.loads(state.read_text())["State"]["Status"] == "running"


def test_guided_install_returns_to_filtered_machines_after_partial_scan(
    status_inventory, docker_install
):
    asb, cloud, docker, hetzner = status_inventory
    hetzner.path.write_text("invalid")
    state = cloud.parent / "docker-status.json"
    data = json.loads(state.read_text())
    data.update(State={"Status": "exited"}, fresh=True)
    state.write_text(json.dumps(data))
    with asb.dashboard(
        "--project", str(docker.root), "install", "--start", group="openclaw"
    ) as terminal:
        terminal.wait_for("stopped", "Retry", frame=True, timeout=3)
        terminal.send(b"A")
        terminal.wait_for("Cannot read", frame=True)
        terminal.send(b"stop")
        terminal.wait_for("Filter: stop", "▸ stopped", frame=True)
        terminal.send(b"\r")
        terminal.wait_for(
            "Enter an exact version",
            "[Esc] Back",
            "leaves it running",
            frame=True,
            timeout=3,
        )
        position = len(terminal.output)
        terminal.send(b"\x1b")
        terminal.wait_for("Filter: stop", "▸ stopped", frame=True, from_byte=position)
        terminal.send(b"\x1b")
        terminal.wait_for("Cannot read", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
        assert b"Recording the requested" not in terminal.output
    assert json.loads(state.read_text())["State"]["Status"] == "running"


def test_release_cannot_follow_a_changed_machine(status_inventory, docker_install):
    asb, cloud, docker, _ = status_inventory
    state = cloud.parent / "docker-status.json"
    state.write_text(json.dumps({**json.loads(state.read_text()), "fresh": True}))
    (cloud.parent / "npm.json").write_text(
        json.dumps(
            {"dist-tags": {"latest": "2026.11.12"}, "versions": {"2026.11.12": {}}}
        )
    )
    with asb.dashboard(
        "--project", str(docker.root), "install", group="openclaw"
    ) as terminal:
        terminal.wait_for("Latest stable", frame=True)
        record = json.loads(docker.path.read_text())
        record["name"] = "replacement"
        docker.path.write_text(json.dumps(record))
        terminal.send(b"\r")
        terminal.wait_for("Selection changed", "replacement", frame=True, timeout=4)
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
        assert b"Recording the requested" not in terminal.output


@pytest.fixture
def interrupted_install(ready_hetzner, tmp_path):
    asb, _, guest, _ = ready_hetzner
    asb.environment.pop("CI", None)
    guest.write_text(
        json.dumps({**json.loads(guest.read_text()), "fresh_openclaw": True})
    )
    runtime = tmp_path / ".openclaw"
    runtime.mkdir()
    (runtime / ".asb-managed").write_text("requested 2026.11.3-beta.1")
    return asb, runtime


def test_recovery_waits_for_enter_then_retries_the_displayed_release(
    interrupted_install,
):
    asb, runtime = interrupted_install
    with asb.dashboard("install", "--resume", group="openclaw") as terminal:
        terminal.wait_for(
            "▸ sandbox", "Resume installation", "2026.11.3-beta.1", frame=True
        )
        assert not (runtime / "bin").exists()
        terminal.send(b"\r")
        frame = terminal.wait_for(
            "OpenClaw gateway is ready", "2026.11.3-beta.1", frame=True
        )
        assert "Set up a local model" not in frame
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
        assert b"Choose another release" not in terminal.output
    assert (runtime / "bin/openclaw").read_text() == "2026.11.3-beta.1"


@pytest.fixture
def two_guests(interrupted_install, status_inventory, tmp_path):
    asb, runtime = interrupted_install
    _, _, docker, _ = status_inventory
    machine = json.loads(docker.path.read_text())
    identity = json.loads((tmp_path / ".asb/inventory.json").read_text())["id"]
    machine.update(name="alpha", inventory_id=identity, id="0" * 32)
    path = tmp_path / ".asb/machines" / (machine["id"] + ".json")
    path.write_text(json.dumps(machine))
    state = tmp_path / "docker-status.json"
    data = json.loads(state.read_text())
    data["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    data["Config"]["Labels"].update(
        {"dev.asb.inventory": identity, "dev.asb.machine": machine["id"]}
    )
    data.update(State={"Status": "running"}, failed_gateway=True)
    state.write_text(json.dumps(data))
    return asb, runtime, state


def test_long_recovery_rows_do_not_block_other_targets_or_filtering(two_guests):
    asb, runtime, _ = two_guests
    with asb.dashboard("install", "-r", group="oc", width=63, height=16) as terminal:
        terminal.wait_for("Resize terminal", frame=True)
        terminal.send(b"alpha")
        frame = terminal.wait_for(
            "Filter: alpha", "Restore gateway", frame=True, timeout=2
        )
        assert "Resize terminal" not in frame
        terminal.send(b"\x1b")
        terminal.wait_for("Resize terminal", "▸ alpha", frame=True)
        terminal.click("Restore gateway")
        terminal.wait_for("OpenClaw gateway is ready", "alpha", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert not (runtime / "bin").exists()


def test_recovery_keeps_selection_as_delayed_checks_arrive(two_guests, tmp_path):
    asb, runtime, _ = two_guests
    gate = tmp_path / "hold-inspect"
    gate.touch()
    with asb.dashboard("install", "-r", group="oc") as terminal:
        terminal.wait_for(
            "Pending", "▸ sandbox", "Resume installation", frame=True, timeout=4
        )
        gate.unlink()
        terminal.wait_for(
            "alpha", "Restore gateway", "2026.11.12", "▸ sandbox", frame=True
        )
        terminal.send(b"\r")
        terminal.wait_for(
            "OpenClaw gateway is ready", "sandbox", "2026.11.3-beta.1", frame=True
        )
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert (runtime / "bin/openclaw").read_text() == "2026.11.3-beta.1"


@pytest.mark.parametrize("change", ["release", "removed", "completed"])
def test_recovery_refreshes_if_another_terminal_changed_the_selection(
    interrupted_install, tmp_path, change
):
    asb, runtime = interrupted_install
    marker = runtime / ".asb-managed"
    with asb.dashboard("install", "-r", group="openclaw") as terminal:
        terminal.wait_for("Resume installation", "2026.11.3-beta.1", frame=True)
        if change == "release":
            marker.write_text("requested 2026.12.1")
            expected = "2026.12.1"
        elif change == "removed":
            marker.unlink()
            runtime.rmdir()
            expected = "Not installed"
        else:
            with asb.dashboard(
                "install", "sandbox", "-r", group="oc", term="dumb"
            ) as other:
                other.wait_for("gateway is ready.")
                assert other.process.wait(timeout=5) == 0
            (tmp_path / "linger").unlink()
            expected = "Healthy"
        terminal.send(b"\r")
        terminal.wait_for("Selection changed", frame=True, timeout=4)
        terminal.send(b"A")
        terminal.wait_for(expected, frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert not (tmp_path / "linger").exists()


def test_recovery_starts_only_after_consent_then_waits_for_another_choice(
    status_inventory, docker_install, tmp_path
):
    asb, _, docker, _ = status_inventory
    state = tmp_path / "docker-status.json"
    data = json.loads(state.read_text())
    data.update(State={"Status": "exited"}, failed_gateway=True)
    state.write_text(json.dumps(data))
    with asb.dashboard("-p", str(docker.root), "install", "-r", group="oc") as terminal:
        terminal.wait_for("Stopped", "Start and inspect", frame=True, timeout=3)
        terminal.send(b"\r\x1b[B\r")
        terminal.wait_for("leaves it running", "▸ Cancel", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Start and inspect", frame=True)
        assert json.loads(state.read_text())["State"]["Status"] == "exited"
        assert " exec" not in (tmp_path / "provider-requests").read_text()
        terminal.send(b"\r")
        terminal.wait_for("leaves it running", "▸ Cancel", frame=True)
        terminal.send(b"\x1b[B\r")
        terminal.wait_for("Restore gateway", "2026.11.12", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert json.loads(state.read_text())["State"]["Status"] == "running"
    assert b"Checking the OpenClaw runtime" not in terminal.output


@pytest.mark.parametrize("legacy", [False, True])
def test_recovery_explicitly_chooses_a_release_before_runtime_verification(
    interrupted_install, tmp_path, legacy
):
    asb, runtime = interrupted_install
    if legacy:
        (runtime / ".asb-managed").write_text("")
    (tmp_path / "npm.json").write_text(
        json.dumps(
            {"dist-tags": {"latest": "2026.11.12"}, "versions": {"2026.11.12": {}}}
        )
    )
    with asb.dashboard(
        "install", "-r", group="oc", term="dumb" if legacy else "xterm"
    ) as terminal:
        if legacy:
            terminal.wait_for("1. sandbox", "Choose release", "0. Cancel", timeout=3)
            terminal.send(b"1\n")
            terminal.wait_for("2026.11.12", "Latest stable")
            terminal.send(b"1\n")
            terminal.wait_for("gateway is ready.")
            assert b"\x1b" not in terminal.output
        else:
            terminal.wait_for(
                "Resume installation", "Change release", frame=True, timeout=3
            )
            terminal.send(b"\t\r")
            frame = terminal.wait_for("2026.11.12", "Latest stable", frame=True)
            assert "Target    sandbox · Hetzner" in frame
            assert "\u203a  Release" not in frame
            terminal.send(b"\r")
            terminal.wait_for("OpenClaw gateway is ready", "2026.11.12", frame=True)
            terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
        if not legacy:
            terminal.drain()
            history = terminal.scrollback()
            assert "2026.11.3-beta.1" not in history
            assert history.count("Release   OpenClaw 2026.11.12") == 1
            assert history.count("sandbox OpenClaw gateway is ready.") == 1
    assert (runtime / "bin/openclaw").read_text() == "2026.11.12"


def test_recovery_distinguishes_failed_checks_from_an_empty_result_and_retries(
    two_guests,
):
    asb, runtime, state = two_guests
    data = state.read_text()
    state.write_text("null")
    with asb.dashboard("install", "-r", group="oc") as terminal:
        terminal.wait_for(
            "Could not check 1", "Resume installation", "Retry", frame=True, timeout=3
        )
        terminal.send(b"A")
        terminal.wait_for("alpha", "Unknown", frame=True)
        terminal.send(b"Aalpha")
        terminal.wait_for("Filter: alpha", "Retry", frame=True)
        state.write_text(data)
        terminal.send(b"R")
        terminal.wait_for("Filter: alpha", "Restore gateway", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Resume installation", "▸ alpha", frame=True)
        terminal.send(b"\r")
        terminal.wait_for(
            "OpenClaw gateway is ready", "alpha", "2026.11.12", frame=True
        )
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert not (runtime / "bin").exists()


def test_recovery_excludes_busy_install_and_shows_empty_alternatives(
    interrupted_install,
):
    import fcntl

    asb, runtime = interrupted_install
    directory = runtime.parent / ".local/share/asb/openclaw"
    directory.mkdir(parents=True)
    with (directory / "install.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with asb.dashboard("install", "-r", group="oc") as terminal:
            terminal.wait_for(
                "No recoverable work", "machine status", frame=True, timeout=3
            )
            terminal.send(b"A")
            frame = terminal.wait_for("Busy", "sandbox", frame=True)
            assert "Resume installation" not in frame
            terminal.send(b"\x1b")
            assert terminal.process.wait(timeout=5) == 0


def test_recovery_cancel_does_not_wait_for_pending_guest(two_guests, tmp_path):
    asb, runtime, _ = two_guests
    gate = tmp_path / "hold-inspect"
    gate.touch()
    with asb.dashboard("install", "-r", group="oc") as terminal:
        terminal.wait_for("Pending", "Resume installation", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=2) == 0
        assert termios.tcgetattr(terminal.master)[3] & termios.ECHO
    gate.unlink()
    assert not (runtime / "bin").exists()


def test_recovery_refresh_does_not_redirect_a_disappearing_action(two_guests):
    asb, runtime, _ = two_guests
    with asb.dashboard("install", "-r", group="oc") as terminal:
        terminal.wait_for("Resume installation", "Restore gateway", frame=True)
        terminal.send(b"sandbox")
        terminal.wait_for("Filter: sandbox", "▸ sandbox", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Restore gateway", "▸ sandbox", frame=True)
        (runtime / ".asb-managed").unlink()
        runtime.rmdir()
        position = len(terminal.output)
        terminal.send(b"R")
        frame = terminal.wait_for(
            "Selection changed",
            "Restore gateway",
            frame=True,
            from_byte=position,
            timeout=4,
        )
        assert "▸ alpha" not in frame
        position = len(terminal.output)
        terminal.send(b"\r")
        terminal.wait_for("Selection changed", frame=True, from_byte=position)
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0


@pytest.mark.parametrize("constrained", [False, True])
def test_recovery_rechecks_installed_version_despite_unreadable_peer(
    two_guests, constrained
):
    asb, runtime, state = two_guests
    (runtime.parent / ".asb/machines/broken.json").write_text("not JSON")
    options = ["-V", "2026.11.12"] if constrained else []
    with asb.dashboard("install", "-r", *options, group="oc") as terminal:
        terminal.wait_for(
            "Could not check 1", "Restore gateway", "2026.11.12", frame=True, timeout=4
        )
        data = json.loads(state.read_text())
        data["installed_version"] = "2026.12.2"
        state.write_text(json.dumps(data))
        terminal.click("Restore gateway")
        terminal.wait_for("Selection changed", frame=True)
        if constrained:
            terminal.send(b"A")
            frame = terminal.wait_for(
                "Installed 2026.12.2",
                "Cannot use 2026.11.12",
                frame=True,
                timeout=4,
            )
            assert "Restore gateway" not in frame
        else:
            terminal.wait_for("Restore gateway · 2026.12.2", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert json.loads(state.read_text())["failed_gateway"]


@pytest.mark.parametrize("resume", [False, True])
def test_direct_install_rechecks_legacy_request_after_prompt(
    interrupted_install, resume
):
    asb, runtime = interrupted_install
    marker = runtime / ".asb-managed"
    marker.write_text("")
    (runtime.parent / "npm.json").write_text(
        json.dumps(
            {"dist-tags": {"latest": "2026.11.12"}, "versions": {"2026.11.12": {}}}
        )
    )
    options = ["-r"] if resume else []
    with asb.dashboard("install", *options, "sandbox", group="oc") as terminal:
        terminal.wait_for("Latest stable", frame=True)
        if resume:
            marker.write_text("requested 2026.12.2")
        else:
            marker.unlink()
            runtime.rmdir()
        terminal.send(b"\r")
        terminal.wait_for("changed", timeout=4)
        assert terminal.process.wait(timeout=5) == 1
        assert b"Recording the requested" not in terminal.output
        assert b"Retry:" not in terminal.output
    if resume:
        assert marker.read_text() == "requested 2026.12.2"
    else:
        assert not runtime.exists()
    assert not (runtime / "bin").exists()


def test_recovery_refreshes_if_an_install_starts_after_discovery(
    interrupted_install, tmp_path
):
    asb, _ = interrupted_install
    gate = tmp_path / "hold-runtime"
    gate.touch()
    with asb.dashboard("install", "-r", group="oc") as terminal:
        terminal.wait_for("Resume installation", frame=True)
        with asb.dashboard("install", "sandbox", "-r", group="oc") as other:
            other.wait_for("Installing runtime with npm", frame=True)
            terminal.send(b"\r")
            terminal.wait_for("Selection changed", frame=True, timeout=3)
            terminal.send(b"A")
            terminal.wait_for("Busy", frame=True)
            terminal.send(b"\x1b")
            assert terminal.process.wait(timeout=5) == 0
            gate.unlink()
            other.wait_for("OpenClaw gateway is ready", frame=True)
            other.send(b"\x1b")
            assert other.process.wait(timeout=5) == 0


def test_recovery_excludes_conflicting_restore_but_allows_correction(two_guests):
    asb, runtime, state = two_guests
    with asb.dashboard("install", "-r", "-V", "2026.12.2", group="oc") as terminal:
        terminal.wait_for("Resume installation", frame=True)
        terminal.send(b"A")
        frame = terminal.wait_for(
            "Installed 2026.11.12",
            "Cannot use 2026.12.2",
            "2026.11.3-beta.1 → 2026.12.2",
            frame=True,
            timeout=4,
        )
        assert "Restore gateway" not in frame
        start = len(terminal.output)
        terminal.click("Cannot use")
        terminal.wait_for("Cannot use", frame=True, from_byte=start)
        terminal.click("Resume installation")
        terminal.wait_for("OpenClaw gateway is ready", "2026.12.2", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert json.loads(state.read_text())["failed_gateway"]
    assert (runtime / "bin/openclaw").read_text() == "2026.12.2"


def test_install_preserves_explicit_tag_after_selection_changes(two_guests, tmp_path):
    asb, _, state = two_guests
    gate = tmp_path / "hold-npm"
    gate.touch()
    (tmp_path / "npm.json").write_text(
        json.dumps(
            {"dist-tags": {"latest": "2026.11.12"}, "versions": {"2026.11.12": {}}}
        )
    )
    with asb.dashboard("install", "-V", "latest", group="oc") as terminal:
        terminal.wait_for("alpha", "sandbox", frame=True)
        terminal.click("alpha")
        terminal.wait_for("Resolving OpenClaw latest")
        data = json.loads(state.read_text())
        data["installed_version"] = "2026.12.2"
        state.write_text(json.dumps(data))
        gate.unlink()
        terminal.wait_for("Selection changed", "alpha", frame=True)
        terminal.click("alpha")
        terminal.wait_for("2026.12.2 is installed", "Cannot change to 2026.11.12")
        assert terminal.process.wait(timeout=5) == 1
    assert json.loads(state.read_text())["failed_gateway"]


def test_recovery_checks_one_tag_across_healthy_and_unhealthy_guests(
    two_guests, tmp_path
):
    asb, _, state = two_guests
    data = json.loads(state.read_text())
    data.update(failed_gateway=False, installed_version="2026.12.2-beta.1234")
    state.write_text(json.dumps(data))
    guest = tmp_path / "guest.json"
    data = json.loads(guest.read_text())
    data.update(fresh_openclaw=False, gateway="failed")
    guest.write_text(json.dumps(data))
    (tmp_path / "npm.json").write_text(
        json.dumps(
            {"dist-tags": {"latest": "2026.11.12"}, "versions": {"2026.11.12": {}}}
        )
    )
    gate = tmp_path / "hold-npm"
    gate.touch()
    with asb.dashboard(
        "install", "-r", "-V", "latest", group="oc", width=80, height=18
    ) as terminal:
        terminal.wait_for("Resolving OpenClaw latest", "0:01", frame=True, timeout=5)
        gate.unlink()
        terminal.wait_for("Restore gateway", frame=True)
        terminal.send(b"A")
        terminal.wait_for("alpha", "Installed", frame=True)
        terminal.click("alpha")
        terminal.wait_for(
            "▸ alpha",
            "Installed 2026.12.2-beta.1234",
            "Cannot use 2026.11.12",
            "Restore gateway",
            frame=True,
        )
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert len((tmp_path / "npm-requests").read_text().splitlines()) == 1


def test_recovery_picker_uses_the_release_shown_after_tag_refresh(two_guests, tmp_path):
    asb, runtime, state = two_guests
    catalogue = tmp_path / "npm.json"

    def publish(version):
        catalogue.write_text(
            json.dumps({"dist-tags": {"latest": version}, "versions": {version: {}}})
        )

    publish("2026.12.2")
    with asb.dashboard("install", "-r", "-V", "latest", group="oc") as terminal:
        terminal.wait_for("Resume installation · 2026.11.3-beta.1", frame=True)
        terminal.send(b"A")
        frame = terminal.wait_for("Cannot use 2026.12.2", frame=True, timeout=4)
        assert "Restore gateway" not in frame
        publish("2026.11.12")
        terminal.send(b"R")
        terminal.wait_for("Restore gateway · 2026.11.12", frame=True, timeout=4)
        catalogue.unlink()
        terminal.click("Restore gateway")
        terminal.wait_for("OpenClaw gateway is ready", "2026.11.12", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert not json.loads(state.read_text())["failed_gateway"]
    assert not (runtime / "bin").exists()


def test_recovery_displays_supplied_correction_before_applying_it(interrupted_install):
    asb, runtime = interrupted_install
    with asb.dashboard(
        "install", "-r", "-V", "2026.11.12", group="oc", width=64, height=16
    ) as terminal:
        terminal.wait_for("Resize terminal", frame=True, timeout=3)
        terminal.send(b"\r")
        terminal.wait_for("Resize terminal", frame=True, from_byte=len(terminal.output))
        assert not (runtime / "bin").exists()
        termios.tcsetwinsize(terminal.master, (16, 118))
        terminal.wait_for(
            "Resume installation",
            "2026.11.3-beta.1",
            "2026.11.12",
            frame=True,
            timeout=3,
        )
        terminal.send(b"\r")
        terminal.wait_for("OpenClaw gateway is ready", "2026.11.12", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert (runtime / "bin/openclaw").read_text() == "2026.11.12"


def test_openclaw_menu_shows_shortcuts_and_leaves_no_inventory(
    subprocess_cloud, tmp_path
):
    asb, _ = subprocess_cloud
    with asb.dashboard(group="openclaw", width=80, height=18) as terminal:
        mode = termios.tcgetattr(terminal.master)
        terminal.wait_for(
            "▸ Install OpenClaw",
            "Recover OpenClaw",
            "View gateway logs",
            "asb oc install",
            "asb oc install -r",
            "asb oc logs",
            "Open terminal UI",
            "asb oc tui",
            "Open web UI",
            "asb oc ui",
            "Set up a local model",
            "asb oc local-model install",
            "[Esc] Exit",
            frame=True,
            timeout=2,
        )
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
        assert termios.tcgetattr(terminal.master) == mode
    assert not (tmp_path / ".asb").exists()


def test_openclaw_menu_reviews_local_model_before_start_or_download(
    status_inventory, tmp_path
):
    asb, _, docker, _ = status_inventory
    with asb.dashboard("-p", str(docker.root), group="oc", width=80, height=18) as tty:
        tty.wait_for("Set up a local model", frame=True, timeout=2)
        tty.click("Set up a local model")
        tty.wait_for(
            "stopped · Docker",
            "same machine",
            "no provider login",
            "731 MB plus",
            "4 GB RAM",
            "2 GiB swap",
            "experimental",
            "over ten minutes",
            "▸ [Esc] Cancel",
            frame=True,
        )
        tty.send(b"\r")
        tty.wait_for("▸ Set up a local model", "[Esc] Exit", frame=True)
        tty.send(b"\x1b")
        assert tty.process.wait(timeout=5) == 0
    trace = (tmp_path / "provider-requests").read_text()
    assert "container start" not in trace and " exec" not in trace


@pytest.fixture
def starter_guest(ready_hetzner, tmp_path):
    asb, _, guest, _ = ready_hetzner
    asb.environment.pop("CI", None)
    guest.write_text(
        json.dumps({**json.loads(guest.read_text()), "fresh_openclaw": True})
    )
    model_memory(tmp_path)
    return asb


def test_local_model_removal_requires_deliberate_choice(starter_guest, tmp_path):
    with starter_guest.dashboard("local-model", "remove", group="oc") as tty:
        tty.wait_for("Move then Enter", "sandbox", frame=True, timeout=3)
        tty.send(b"\r\x1b")
        tty.wait_for("Cancelled.", timeout=3)
        assert tty.process.wait(timeout=5) == 0
        assert b"removed" not in tty.output and b"no managed" not in tty.output


@pytest.mark.parametrize("operation", ["install", "remove"])
def test_model_power_wait_clears_before_consent(status_inventory, operation):
    asb, cloud, docker, _ = status_inventory
    asb.environment.pop("CI", None)
    state = cloud.parent / "docker-status.json"
    state.write_text(json.dumps({**json.loads(state.read_text()), "delay": 0.5}))
    with asb.dashboard(
        "-p", str(docker.root), "local-model", operation, docker.name, group="oc"
    ) as tty:
        tty.wait_for("Start stopped?", "[y/N]")
        assert b"Checking machine power" in tty.output
        assert b"\x1b[2K" in tty.output.rsplit(b"Checking machine power", 1)[-1]
        tty.send(b"n\n")
        assert tty.process.wait(timeout=5) == 0


def test_local_model_reports_verified_service_on_interrupt(starter_guest, tmp_path):
    with starter_guest.dashboard(
        "install", "sandbox", "-V", "2026.11.12", group="oc"
    ) as tty:
        tty.wait_for("gateway is ready.")
        assert tty.process.wait(timeout=5) == 0
    hold = tmp_path / "hold-inference"
    hold.touch()
    with starter_guest.dashboard(
        "local-model", "install", "sandbox", group="oc"
    ) as tty:
        tty.wait_for("Gateway routing verification")
        tty.process.send_signal(signal.SIGINT)
        tty.wait_for(
            "Last verified: Verified starter model service",
            "Guest work may continue.",
            "local-model install",
        )
        hold.unlink()
        assert tty.process.wait(timeout=5) == 130
        tty.wait_for("✓ Verified starter model files")


def test_guided_install_offers_local_model_on_the_same_machine(starter_guest, tmp_path):
    with starter_guest.dashboard(
        "-p",
        str(tmp_path),
        "install",
        "-V",
        "2026.11.12",
        group="oc",
        cwd=tmp_path.parent,
    ) as tty:
        tty.wait_for("OpenClaw gateway is ready", "▸ Open terminal UI", frame=True)
        tty.click("Set up a local model")
        tty.wait_for("sandbox · Hetzner", "731 MB", "▸ [Esc] Cancel", frame=True)
        assert not (tmp_path / "downloads").exists()
        tty.click("Set up model")
        tty.wait_for("Downloading the starter model")
        assert tty.process.wait(timeout=5) == 0
    assert next(tmp_path.rglob("*.gguf")).read_bytes() == b"weights"


def test_openclaw_text_menu_installs_local_model_in_chosen_project(
    starter_guest, tmp_path
):
    asb = starter_guest
    with asb.dashboard("install", "sandbox", "-V", "2026.11.12", group="oc") as tty:
        tty.wait_for("gateway is ready.")
        assert tty.process.wait(timeout=5) == 0
    with asb.dashboard(
        "-p", str(tmp_path), group="oc", term="dumb", cwd=tmp_path.parent
    ) as tty:
        tty.wait_for("6. Set up a local model", "local-model install", "Choice")
        tty.send(b"6\n")
        tty.wait_for("sandbox · Hetzner", "731 MB", "2. Set up model")
        assert not (tmp_path / "downloads").exists()
        tty.send(b"2\n")
        tty.wait_for("Downloading the starter model", "1. OpenClaw")
        tty.send(b"0\n")
        assert tty.process.wait(timeout=5) == 0
        assert b"\x1b" not in tty.output
    assert next(tmp_path.rglob("*.gguf")).read_bytes() == b"weights"


def test_openclaw_menu_rechecks_local_model_target_after_consent(status_inventory):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard("-p", str(docker.root), group="oc") as tty:
        tty.wait_for("Set up a local model", frame=True)
        tty.click("Set up a local model")
        tty.wait_for("stopped · Docker", "Set up model", frame=True)
        record = json.loads(docker.path.read_text())
        record["provider_id"] = "e" * 64
        docker.path.write_text(json.dumps(record))
        tty.click("Set up model")
        tty.wait_for("Selection changed", "Choose a machine again", frame=True)
        tty.send(b"\x1b")
        tty.wait_for("▸ Set up a local model", "[Esc] Exit", frame=True)
        tty.send(b"\x1b")
        assert tty.process.wait(timeout=5) == 0
    trace = (cloud.parent / "provider-requests").read_text()
    assert "container start" not in trace and " exec" not in trace


def test_openclaw_menu_returns_through_filtered_install_choices(
    status_inventory, docker_install
):
    asb, cloud, docker, hetzner = status_inventory
    hetzner.path.write_text("invalid")
    state = cloud.parent / "docker-status.json"
    state.write_text(json.dumps({**json.loads(state.read_text()), "fresh": True}))
    with asb.dashboard("-p", str(docker.root), group="oc") as terminal:
        terminal.wait_for("▸ Install OpenClaw", "View gateway logs", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Filter:", "stopped", frame=True, timeout=3)
        terminal.send(b"stop\r")
        terminal.wait_for(
            "Target    stopped · Docker",
            "Enter an exact version",
            "[Esc] Back",
            frame=True,
        )
        terminal.send(b"\x1b")
        frame = terminal.wait_for("Filter: stop", "▸ stopped", frame=True)
        assert "\u203a  Target" not in frame
        terminal.send(b"\x1b")
        terminal.wait_for("[Esc] Cancel", "▸ stopped", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("▸ Install OpenClaw", "View gateway logs", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
        assert b"Recording the requested" not in terminal.output
        terminal.drain()
        assert "\u203a  Target" not in terminal.scrollback()


def test_openclaw_menu_recovers_saved_version_then_refreshes(interrupted_install):
    asb, runtime = interrupted_install
    with asb.dashboard(group="oc") as terminal:
        terminal.wait_for("▸ Install OpenClaw", "Recover OpenClaw", frame=True)
        terminal.click("Recover OpenClaw")
        terminal.wait_for("Resume installation", "2026.11.3-beta.1", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("OpenClaw gateway is ready", "2026.11.3-beta.1", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for(
            "sandbox OpenClaw gateway is ready.", "[Enter] OpenClaw", timeout=3
        )
        terminal.send(b"\r\r")
        terminal.wait_for("▸ Recover OpenClaw", "[Esc] Exit", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("No recoverable work", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("▸ Recover OpenClaw", "[Esc] Exit", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
        terminal.drain()
        history = terminal.scrollback()
        assert history.count("Release   OpenClaw 2026.11.3-beta.1") == 1
        assert history.count("sandbox OpenClaw gateway is ready.") == 1
        assert "No recoverable work" not in history
    assert (runtime / "bin/openclaw").read_text() == "2026.11.3-beta.1"


def test_openclaw_text_menu_reads_logs_in_chosen_inventory(
    status_inventory, docker_install, docker_log_launcher
):
    asb, _, docker, _ = status_inventory
    docker_log_launcher.write_text("#!/bin/sh\necho 'recent entry guest-only-secret'\n")
    with asb.dashboard(
        "-p", str(docker.root), group="openclaw", term="dumb"
    ) as terminal:
        terminal.wait_for(
            "1. Install OpenClaw",
            "2. Recover OpenClaw",
            "3. View gateway logs",
            "4. Open terminal UI",
            "5. Open web UI",
            "0. Exit",
            timeout=2,
        )
        terminal.send(b"3\n")
        terminal.wait_for("recent entry [redacted]", "1. OpenClaw")
        terminal.send(b"0\n")
        assert terminal.process.wait(timeout=5) == 0
        assert b"guest-only-secret" not in terminal.output
        assert b"\x1b" not in terminal.output


def test_openclaw_menu_leaves_stopped_guest_untouched_on_escape(status_inventory):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard("-p", str(docker.root), group="oc") as terminal:
        terminal.wait_for("View gateway logs", frame=True)
        terminal.click("View gateway logs")
        terminal.wait_for("▸ Cancel", "Start and read logs", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("▸ View gateway logs", frame=True, timeout=2)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    state = json.loads((cloud.parent / "docker-status.json").read_text())
    assert state["State"]["Status"] == "exited"


@pytest.mark.parametrize(
    "task",
    [
        "Install OpenClaw",
        "Recover OpenClaw",
        "View gateway logs",
        "Open terminal UI",
        "Open web UI",
        "Set up a local model",
    ],
)
def test_openclaw_menu_keeps_selection_when_backing_out(two_guests, task):
    asb, _, _ = two_guests
    with asb.dashboard(group="oc") as terminal:
        terminal.wait_for("View gateway logs", frame=True)
        terminal.click(task)
        terminal.wait_for("alpha", "sandbox", "Filter:", frame=True)
        terminal.send(b"sand")
        terminal.wait_for("▸ sandbox", "Filter: sand", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("▸ sandbox", "alpha", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for(f"▸ {task}", "View gateway logs", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("▸ sandbox", "alpha", frame=True, timeout=3)
        terminal.send(b"\x1b")
        terminal.wait_for("View gateway logs", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0


def test_openclaw_menu_keeps_empty_project_error_in_scrollback(
    subprocess_cloud, tmp_path
):
    asb, _ = subprocess_cloud
    with asb.dashboard(group="oc", width=32, height=9) as terminal:
        frame = terminal.wait_for("▸ Install OpenClaw", "View gateway logs", frame=True)
        assert "asb oc" not in frame
        terminal.send(b"\r")
        terminal.wait_for("No machine in this project", "[Enter] OpenClaw")
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert not (tmp_path / ".asb").exists()


def test_openclaw_requires_command_with_redirected_output(subprocess_cloud):
    asb, _ = subprocess_cloud
    with asb.dashboard(group="oc", capture_stdout=True) as terminal:
        terminal.wait_for("A command is required.", "openclaw install --help")
        stdout, _ = terminal.process.communicate(timeout=5)
        assert terminal.process.returncode == 2
        assert stdout == b""
        assert b"\x1b[?1049h" not in terminal.output


def test_openclaw_menu_waits_until_task_names_fit(subprocess_cloud):
    asb, _ = subprocess_cloud
    with asb.dashboard(group="oc", width=16, height=5) as terminal:
        terminal.wait_for("Resize", frame=True, timeout=2)
        position = len(terminal.output)
        terminal.send(b"\r")
        terminal.wait_for("Resize", from_byte=position, frame=True)
        termios.tcsetwinsize(terminal.master, (18, 80))
        terminal.wait_for("View gateway logs", "asb oc logs", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0


def test_dashboard_installs_on_the_filtered_guest_and_refreshes_health(
    ready_hetzner, tmp_path
):
    asb, _, guest, _ = ready_hetzner
    guest.write_text(
        json.dumps({**json.loads(guest.read_text()), "fresh_openclaw": True})
    )
    (tmp_path / "npm.json").write_text(
        json.dumps(
            {"dist-tags": {"latest": "2026.11.12"}, "versions": {"2026.11.12": {}}}
        )
    )
    with asb.dashboard() as terminal:
        terminal.wait_for("Not installed", "Install OpenClaw", frame=True)
        terminal.send(b"sand")
        terminal.wait_for("Filter: sand", "Install OpenClaw", frame=True)
        terminal.click("Install OpenClaw")
        terminal.wait_for("Latest stable", "[Esc] Back", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.", "Filter: sand", "Install OpenClaw", frame=True)
        terminal.click("Install OpenClaw")
        terminal.wait_for("Latest stable", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("OpenClaw gateway is ready.", "[Enter] Dashboard")
        terminal.send(b"\r")
        frame = terminal.wait_for(
            "Filter: sand", "Healthy", "2026.11.12", "View gateway logs", frame=True
        )
        assert "Install OpenClaw" not in frame
        terminal.send(b"\x1b")
        terminal.wait_for("[Esc] Close", "View gateway logs", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert (tmp_path / ".openclaw/bin/openclaw").read_text() == "2026.11.12"


def test_dashboard_restores_without_scanning_other_guests(two_guests, tmp_path):
    asb, _, state = two_guests
    guest = tmp_path / "guest.json"
    initial = guest.read_text()
    with asb.dashboard() as terminal:
        terminal.wait_for(
            "Unhealthy", "2026.11.12", "Restore gateway", frame=True, timeout=3
        )
        terminal.click("Restore gateway")
        terminal.wait_for("OpenClaw gateway is ready.", "[Enter] Dashboard")
        terminal.send(b"\r")
        frame = terminal.wait_for("Healthy", "View gateway logs", frame=True)
        assert "Restore gateway" not in frame
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert not json.loads(state.read_text())["failed_gateway"]
    assert guest.read_text() == initial


def test_dashboard_asks_before_start_then_inspects_and_reads_logs(
    status_inventory, docker_install, docker_log_launcher, tmp_path
):
    asb, _, docker, _ = status_inventory
    state = tmp_path / "docker-status.json"
    data = json.loads(state.read_text())
    data["State"]["Status"] = "exited"
    state.write_text(json.dumps(data))
    docker_log_launcher.write_text("#!/bin/sh\necho 'restored guest-only-secret'\n")
    with asb.dashboard("-p", str(docker.root)) as terminal:
        terminal.wait_for("Pending allocation", frame=True)
        terminal.send(b"stop")
        terminal.wait_for(
            "Stopped", "Start and inspect", "View gateway logs", frame=True
        )
        terminal.click("View gateway logs")
        terminal.wait_for("▸ Cancel", "Start and read logs", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Cancelled.", "Filter: stop", "Start and inspect", frame=True)
        assert json.loads(state.read_text())["State"]["Status"] == "exited"
        terminal.click("Start and inspect")
        terminal.wait_for("leaves it running", "▸ Cancel", frame=True)
        terminal.click("Start machine")
        terminal.wait_for("Healthy", "Filter: stop", "View gateway logs", frame=True)
        terminal.click("View gateway logs")
        terminal.wait_for("restored [redacted]", "[Enter] Dashboard")
        start = len(terminal.output)
        terminal.send(b"\r")
        terminal.wait_for("Filter: stop", "Healthy", frame=True, from_byte=start)
        terminal.send(b"\x1b")
        terminal.wait_for("[Esc] Close", "View gateway logs", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
        terminal.drain()
        assert terminal.scrollback().count("restored [redacted]") == 1
        assert b"guest-only-secret" not in terminal.output
    assert (tmp_path / "provider-requests").read_text().count("container start") == 1


def test_dashboard_rechecks_requested_release_before_resuming(interrupted_install):
    asb, runtime = interrupted_install
    marker = runtime / ".asb-managed"
    with asb.dashboard() as terminal:
        terminal.wait_for(
            "Interrupted",
            "2026.11.3-beta.1",
            "Resume installation",
            "Change release",
            frame=True,
            timeout=3,
        )
        terminal.click("Change release")
        terminal.wait_for("Enter an exact version", "[Esc] Back", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.", "Resume installation", frame=True)
        marker.write_text("requested 2026.12.1")
        terminal.click("Resume installation")
        terminal.wait_for("OpenClaw recovery changed", "[Enter] Dashboard")
        assert not (runtime / "bin").exists()
        terminal.send(b"\r")
        terminal.wait_for("Interrupted", "2026.12.1", "Resume installation", frame=True)
        start = len(terminal.output)
        terminal.click("Resume installation")
        terminal.wait_for(
            "OpenClaw gateway is ready.",
            "2026.12.1",
            "[Enter] Dashboard",
            from_byte=start,
        )
        terminal.send(b"\r")
        terminal.wait_for("Healthy", "2026.12.1", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert (runtime / "bin/openclaw").read_text() == "2026.12.1"


def test_dashboard_does_not_offer_install_when_gateway_check_fails(ready_hetzner):
    asb, _, guest, _ = ready_hetzner
    guest.write_text(
        json.dumps({**json.loads(guest.read_text()), "gateway": "inaccessible"})
    )
    with asb.dashboard(width=80, height=18) as terminal:
        frame = terminal.wait_for(
            "OpenClaw gateway",
            "Unknown",
            "Could not run",
            "Check again",
            frame=True,
            timeout=3,
        )
        assert "Install OpenClaw" not in frame
        assert "Restore gateway" not in frame
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0


def test_dashboard_blocks_recovery_during_an_active_install(
    interrupted_install, tmp_path
):
    import fcntl

    asb, _ = interrupted_install
    directory = tmp_path / ".local/share/asb/openclaw"
    directory.mkdir(parents=True)
    with (directory / "install.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with asb.dashboard() as terminal:
            frame = terminal.wait_for("Busy", "Check again", frame=True, timeout=3)
            assert "Resume installation" not in frame
            assert "Install OpenClaw" not in frame
            terminal.send(b"\x1b")
            assert terminal.process.wait(timeout=5) == 0


@pytest.mark.parametrize("task", ["Restore gateway", "Open terminal UI", "Open web UI"])
def test_dashboard_refuses_gateway_actions_on_a_replacement_machine(
    status_inventory, docker_install, tmp_path, task
):
    asb, _, docker, other = status_inventory
    other.path.unlink()
    state = tmp_path / "docker-status.json"
    data = json.loads(state.read_text())
    data["failed_gateway"] = True
    state.write_text(json.dumps(data))
    with asb.dashboard("-p", str(docker.root)) as terminal:
        terminal.wait_for("Unhealthy", "Restore gateway", frame=True)
        record = json.loads(docker.path.read_text())
        record["provider_id"] = data["Id"] = "e" * 64
        docker.path.write_text(json.dumps(record))
        state.write_text(json.dumps(data))
        terminal.click(task)
        terminal.wait_for("Selection changed", "[Enter] Dashboard")
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert json.loads(state.read_text())["failed_gateway"]


@pytest.mark.parametrize("legacy", [False, True])
def test_text_dashboard_chooses_a_release_only_before_verification(
    interrupted_install, tmp_path, legacy
):
    asb, runtime = interrupted_install
    if legacy:
        (runtime / ".asb-managed").write_text("")
    (tmp_path / "npm.json").write_text(
        json.dumps(
            {"dist-tags": {"latest": "2026.11.12"}, "versions": {"2026.11.12": {}}}
        )
    )
    with asb.dashboard(term="dumb") as terminal:
        terminal.wait_for("1. sandbox", "Machine:")
        terminal.send(b"1\n")
        actions = terminal.wait_for("Interrupted", "Resume installation", "Action:")
        label = "Resume installation" if legacy else "Change release"
        choice = re.search(rf"(\d+)\. {label}", actions)[1]
        terminal.send(f"{choice}\n".encode())
        terminal.wait_for("2026.11.12", "Latest stable")
        terminal.send(b"1\n")
        terminal.wait_for("gateway is ready.", "1. Dashboard")
        start = len(terminal.output)
        terminal.send(b"1\n")
        actions = terminal.wait_for(
            "Healthy", "View gateway logs", "Action:", from_byte=start
        )
        assert "Change release" not in actions
        terminal.send(b"0\n0\n")
        assert terminal.process.wait(timeout=5) == 0
        assert b"\x1b" not in terminal.output
    assert (runtime / "bin/openclaw").read_text() == "2026.11.12"


def test_recovery_in_empty_project_points_to_creation(subprocess_cloud, tmp_path):
    asb, _ = subprocess_cloud
    with asb.dashboard("install", "-r", group="oc") as terminal:
        report = terminal.wait_for("No machines", "machine create", timeout=2)
        assert "inventory.json" not in report
        assert terminal.process.wait(timeout=5) == 1
    assert not (tmp_path / ".asb").exists()


def test_baseline_docker_allows_shell_but_no_openclaw_install(status_inventory):
    asb, cloud, docker, other = status_inventory
    asb.environment.pop("CI", None)
    other.path.unlink()
    record = json.loads(docker.path.read_text())
    docker.path.write_text(json.dumps({**record, "step": "baseline"}))
    project = ("-p", str(docker.root))
    with asb.dashboard(*project) as terminal:
        frame = terminal.wait_for("Resume setup", "Open agent shell", frame=True)
        assert "Start and inspect" not in frame
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=3) == 0
    with asb.dashboard(*project, "install", docker.name, "-s", group="oc") as terminal:
        terminal.wait_for("needs setup", "create --resume", docker.qualified_id)
        assert terminal.process.wait(timeout=3) == 1
    for flags in ([], ["-r"]):
        with asb.dashboard(*project, "install", *flags, group="oc") as terminal:
            terminal.wait_for("[A] All", frame=True)
            terminal.send(b"A")
            terminal.wait_for("stopped", "Needs setup", frame=True)
            terminal.send(b"\x1b")
            assert terminal.process.wait(timeout=3) == 0
    trace = (cloud.parent / "provider-requests").read_text()
    assert "container start" not in trace and " exec" not in trace


def test_dashboard_and_picker_hide_restore_while_local_install_runs(
    status_inventory, docker_install, tmp_path
):
    asb, cloud, docker, other = status_inventory
    other.path.unlink()
    path = cloud.parent / "docker-status.json"
    path.write_text(
        json.dumps({**json.loads(path.read_text()), "failed_gateway": True})
    )
    gate = tmp_path / "hold-install"
    gate.touch()
    with docker_install("-V", "2026.11.12") as installer:
        installer.wait_for("Waiting for gateway health")
        project = ("-p", str(docker.root))
        with asb.dashboard(*project) as dashboard:
            frame = dashboard.wait_for(
                "Check readiness", "OpenClaw gateway", frame=True
            )
            assert "Busy" in frame and "Restore gateway" not in frame
            dashboard.send(b"\x1b")
            assert dashboard.process.wait(timeout=3) == 0
        with asb.dashboard(*project, "install", "-r", group="oc") as picker:
            picker.wait_for("No recoverable work", frame=True)
            picker.send(b"A")
            frame = picker.wait_for("Busy", frame=True)
            assert "Restore gateway" not in frame
            picker.send(b"\x1b")
            assert picker.process.wait(timeout=3) == 0
        path.write_text(
            json.dumps({**json.loads(path.read_text()), "failed_gateway": False})
        )
        gate.unlink()
        installer.wait_for("gateway is ready.")
        assert installer.process.wait(timeout=3) == 0


def test_tui_resumes_interrupted_install_at_saved_release(interrupted_install):
    asb, runtime = interrupted_install
    with asb.dashboard("tui", "sandbox", group="oc") as tty:
        tty.wait_for(
            "Resume installation", "2026.11.3-beta.1", "▸ [Esc] Cancel", frame=True
        )
        tty.click("Resume installation")
        tty.wait_for("OpenClaw chat as agent")
        tty.send(b"hello\r")
        tty.wait_for("Guest received hello")
        assert tty.process.wait(timeout=5) == 0
    assert (runtime / "bin/openclaw").read_text() == "2026.11.3-beta.1"


@pytest.mark.parametrize("legacy", [False, True])
def test_tui_can_choose_a_release_before_runtime_verification(
    interrupted_install, tmp_path, legacy
):
    asb, runtime = interrupted_install
    if legacy:
        (runtime / ".asb-managed").write_text("")
    (tmp_path / "npm.json").write_text(
        json.dumps(
            {"dist-tags": {"latest": "2026.11.12"}, "versions": {"2026.11.12": {}}}
        )
    )
    with asb.dashboard("tui", group="oc", term="dumb") as tty:
        choices = tty.wait_for("Resume installation", "Choice")
        if legacy:
            assert "None" not in choices
            tty.send(b"2\n")
        else:
            assert "3. Change release" in choices
            tty.send(b"3\n")
        tty.wait_for("Latest stable")
        tty.send(b"1\n")
        tty.wait_for("OpenClaw chat as agent")
        tty.send(b"hello\n")
        tty.wait_for("Guest received hello")
        assert tty.process.wait(timeout=5) == 0
    assert (runtime / "bin/openclaw").read_text() == "2026.11.12"


def test_tui_rechecks_busy_and_unverifiable_guests_before_recovery(interrupted_install):
    import fcntl

    asb, runtime = interrupted_install
    marker = runtime / ".asb-managed"
    directory = runtime.parent / ".local/share/asb/openclaw"
    directory.mkdir(parents=True)
    with (directory / "install.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with asb.dashboard("tui", "sandbox", group="oc") as tty:
            busy = tty.wait_for(
                "Installation running", "Recheck", frame=True, timeout=4
            )
            assert (
                "Resume installation" not in busy and "Install and connect" not in busy
            )
            marker.write_text("requested invalid")
            fcntl.flock(lock, fcntl.LOCK_UN)
            tty.click("Recheck")
            unknown = tty.wait_for("Cannot verify the requested", "Recheck", frame=True)
            assert (
                "Resume installation" not in unknown
                and "Install and connect" not in unknown
            )
            marker.write_text("requested 2026.11.3-beta.1")
            tty.click("Recheck")
            tty.wait_for("Resume installation", "2026.11.3-beta.1", frame=True)
            tty.send(b"\x1b")
            tty.wait_for("Cancelled.")
            assert tty.process.wait(timeout=5) == 0
            assert b"OpenClaw chat" not in tty.output
    assert not (runtime / "bin").exists()


def test_dashboard_opens_chat_on_filtered_machine_and_refreshes(two_guests, tmp_path):
    asb, _, state = two_guests
    other = tmp_path / "guest.json"
    initial = other.read_text()
    data = json.loads(state.read_text())
    state.write_text(json.dumps({**data, "failed_gateway": False}))
    with asb.dashboard() as terminal:
        terminal.wait_for("Healthy", "Open terminal UI", frame=True, timeout=3)
        terminal.send(b"alp")
        terminal.wait_for("Filter: alp", "▸  alpha", frame=True)
        terminal.click("Open terminal UI")
        terminal.wait_for("Opening OpenClaw on alpha", "OpenClaw chat as agent")
        state.write_text(json.dumps(data))
        terminal.send(b"hello\r")
        terminal.wait_for("Guest received hello")
        terminal.wait_for("Filter: alp", "▸  alpha", "Unhealthy", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("[Esc] Close", "Restore gateway", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
        terminal.drain()
        assert terminal.scrollback().count("Chat closed.") == 1
    assert other.read_text() == initial
