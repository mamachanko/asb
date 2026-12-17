"""OpenClaw installation and logs through real CLI processes and terminals."""

import json
import os
import select
import signal
import termios
from time import monotonic

import pytest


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
            "✓  Checking OpenClaw ownership",
            "Waiting for gateway health",
            "Ctrl+C",
            frame=True,
        )
        position = len(terminal.output)
        termios.tcsetwinsize(terminal.master, (18, 80))
        terminal.wait_for(
            "✓  Checking OpenClaw ownership", "Ctrl+C", from_byte=position, frame=True
        )
        terminal.wait_for("0:01")
        terminal.process.send_signal(signal.SIGINT)
        terminal.wait_for(
            "Last verified: Checking the OpenClaw runtime",
            "Remote work may continue.",
            "--version 2026.11.12",
        )
        assert b"private-credential" not in terminal.output
        gate.unlink()
        assert terminal.process.wait(timeout=5) == 130
        assert b"gateway is ready" not in terminal.output
        assert b"\x1b[?25h" in terminal.output
        assert b"\x1b[?1049l" in terminal.output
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
            "▸ Open agent shell",
            frame=True,
        )
        position = len(terminal.output)
        termios.tcsetwinsize(terminal.master, (44, 152))
        terminal.wait_for("▸ Open agent shell", frame=True, from_byte=position)
        terminal.send(b"\r")
        terminal.wait_for("agent /home/agent sandbox")
        assert terminal.output.index(b"\x1b[?1049l") < terminal.output.index(
            b"agent /home/"
        )
        assert termios.tcgetattr(terminal.master)[3] & termios.ECHO
        terminal.send(b"exit 7\n")
        assert terminal.process.wait(timeout=5) == 7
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
    [record] = (tmp_path / ".asb/machines").glob("*.json")
    target = f"{json.loads(record.read_text())['inventory_id']}:{record.stem}"
    retry = f"install {target} --version 2026.11.12"
    with asb.dashboard(
        "install", "--version", "2026.11.12", group="openclaw"
    ) as terminal:
        terminal.wait_for("installer exited with 8", "[Esc] Finish", frame=True)
        position = len(terminal.output)
        terminal.click("[Esc] Finish")
        terminal.wait_for(retry, from_byte=position)
        assert terminal.process.wait(timeout=5) == 1
        scrollback = terminal.output.rsplit(b"\x1b[?1049l", 1)[-1]
        assert b"installer exited with 8" in scrollback
        assert scrollback.count(retry.encode()) == 1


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


def test_short_ready_menu_waits_for_visible_target_before_handoff(docker_install):
    with docker_install(width=80, height=8) as terminal:
        terminal.wait_for("Resize", "[Esc] Finish", frame=True)
        position = len(terminal.output)
        terminal.send(b"\r")
        terminal.wait_for("Resize", from_byte=position, frame=True)
        termios.tcsetwinsize(terminal.master, (18, 80))
        terminal.wait_for("stopped · Docker", "▸ Open agent shell", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0


def test_guided_docker_result_waits_for_fresh_input_and_finishes(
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
            "▸ Open agent shell",
            "View logs",
            "[Esc] Finish",
            frame=True,
        )
        assert frame.count("Finish") == 1
        assert "stopped is ready" not in frame
        position = len(terminal.output)
        termios.tcsetwinsize(terminal.master, (44, 152))
        terminal.wait_for("▸ Open agent shell", frame=True, from_byte=position)
        terminal.send(b"\x1b")
        terminal.wait_for("stopped OpenClaw gateway is ready.")
        assert terminal.process.wait(timeout=5) == 0
        assert terminal.output.count(b"\x1b[?1049h") == 1
        assert termios.tcgetattr(terminal.master)[3] & termios.ECHO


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
        terminal.wait_for("▸ Open agent shell", "View logs", frame=True)
        terminal.click("View logs")
        terminal.wait_for("recent entry [redacted]", timeout=5)
        assert terminal.process.wait(timeout=5) == 0
        assert b"guest-only-secret" not in terminal.output
        assert terminal.output.index(b"\x1b[?1049l") < terminal.output.index(
            b"recent entry"
        )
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
        assert terminal.output.count(b"\x1b[?1049h") == 1
        assert b"\x1b[?1049l" in terminal.output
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
        terminal.wait_for("1. stopped", "2. zulu", "Machine")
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
        terminal.wait_for("▸ Open agent shell", frame=True)
        terminal.send(b"\x1b[B\x1b[B")
        terminal.wait_for("▸ [Esc] Finish", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("stopped OpenClaw gateway is ready.")
        assert terminal.process.wait(timeout=5) == 0
        assert terminal.output.count(b"\x1b[?1049h") == 1
