"""Native OpenClaw terminal handoff through the ASB CLI."""

import json
import re
import termios

import pytest


@pytest.fixture
def docker_tui(status_inventory):
    asb, cloud, docker, _ = status_inventory
    state = cloud.parent / "docker-status.json"
    data = json.loads(state.read_text())
    data["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    data["State"]["Status"] = "running"
    state.write_text(json.dumps(data))

    def tui(*args, **kwargs):
        return asb.dashboard("-p", str(docker.root), "tui", *args, group="oc", **kwargs)

    return tui, docker, state


def test_docker_tui_opens_as_agent_in_the_calling_terminal(docker_tui):
    tui, docker, _ = docker_tui
    with tui(docker.name) as terminal:
        mode = termios.tcgetattr(terminal.master)
        terminal.wait_for("OpenClaw chat as agent")
        terminal.send(b"hello\r")
        terminal.wait_for("Guest received hello")
        assert terminal.process.wait(timeout=5) == 0
        assert termios.tcgetattr(terminal.master) == mode


def test_slow_chat_handoff_discards_input_from_the_gateway_check(
    docker_tui, status_inventory, tmp_path
):
    asb, *_ = status_inventory
    asb.environment.pop("CI", None)
    tui, docker, _ = docker_tui
    gate = tmp_path / "hold-inspect"
    gate.touch()
    with tui(docker.name) as terminal:
        mode = termios.tcgetattr(terminal.master)
        terminal.wait_for("Checking power for stopped")
        terminal.send(b"stale\r")
        gate.unlink()
        terminal.wait_for("OpenClaw chat as agent")
        terminal.send(b"fresh\r")
        terminal.wait_for("Guest received fresh")
        assert terminal.process.wait(timeout=5) == 0
        assert termios.tcgetattr(terminal.master) == mode


def test_tui_log_inspection_does_not_authorize_recovery(
    docker_tui, docker_log_launcher
):
    docker_log_launcher.write_text("#!/bin/sh\necho 'diagnostic guest-only-secret'\n")
    tui, docker, state = docker_tui
    state.write_text(
        json.dumps({**json.loads(state.read_text()), "failed_gateway": True})
    )
    with tui(docker.qualified_id) as terminal:
        choices = terminal.wait_for(
            "Gateway health check failed", "Restore gateway", frame=True
        )
        assert "View gateway logs" in choices
        assert "Change release" not in choices
        terminal.click("View gateway logs")
        terminal.wait_for("diagnostic [redacted]", "[Enter] Recovery")
        start = len(terminal.output)
        terminal.send(b"\r")
        terminal.wait_for(
            "Restore gateway", "▸ [Esc] Cancel", frame=True, from_byte=start
        )
        terminal.send(b"\r")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
        assert b"OpenClaw chat" not in terminal.output
    assert json.loads(state.read_text())["failed_gateway"]


def stop_machine(state):
    data = json.loads(state.read_text())
    data["State"]["Status"] = "exited"
    state.write_text(json.dumps(data))


def test_tui_asks_before_start_and_checks_the_started_gateway(docker_tui):
    tui, docker, state = docker_tui
    stop_machine(state)
    with tui(docker.name, term="dumb") as terminal:
        terminal.wait_for("Start stopped · Docker · recorded and open the terminal UI?")
        terminal.send(b"y\r")
        terminal.wait_for("OpenClaw chat as agent")
        terminal.send(b"/fail\r")
        terminal.wait_for("Guest received /fail")
        assert terminal.process.wait(timeout=5) == 7
        assert termios.tcgetattr(terminal.master)[3] & termios.ECHO
    assert json.loads(state.read_text())["State"]["Status"] == "running"


def test_tui_requires_a_terminal_even_with_start(docker_tui):
    tui, docker, state = docker_tui
    stop_machine(state)
    with tui(docker.name, "--start", capture_stdout=True) as terminal:
        terminal.wait_for("requires an interactive terminal")
        assert terminal.process.wait(timeout=5) != 0
        assert terminal.process.stdout.read() == b""
    assert json.loads(state.read_text())["State"]["Status"] == "exited"


def test_tui_installs_selected_release_then_enters_chat(ready_hetzner, tmp_path):
    asb, _, guest, _ = ready_hetzner
    asb.environment.pop("CI", None)
    guest.write_text(
        json.dumps({**json.loads(guest.read_text()), "fresh_openclaw": True})
    )
    (tmp_path / "npm.json").write_text(
        json.dumps(
            {"dist-tags": {"latest": "2026.11.12"}, "versions": {"2026.11.12": {}}}
        )
    )
    with asb.dashboard("tui", group="oc") as terminal:
        terminal.wait_for(
            "Install OpenClaw?",
            "sandbox · Hetzner",
            "▸ [Esc] Cancel",
            frame=True,
            timeout=4,
        )
        terminal.click("Install and connect")
        terminal.wait_for("Latest stable", "2026.11.12", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("OpenClaw chat as agent")
        assert b"[Esc] Finish" not in terminal.output
        terminal.send(b"hello\r")
        terminal.wait_for("Guest received hello")
        assert terminal.process.wait(timeout=5) == 0
    assert not (tmp_path / "downloads").exists()
    assert (tmp_path / ".openclaw/bin/openclaw").read_text() == "2026.11.12"


def test_tui_selects_the_only_eligible_hetzner_guest(ready_hetzner):
    asb, _, _, _ = ready_hetzner
    with asb.dashboard("tui", group="openclaw") as terminal:
        mode = termios.tcgetattr(terminal.master)
        terminal.wait_for("OpenClaw chat as agent")
        terminal.send(b"hi cloud\r")
        terminal.wait_for("Guest received hi cloud")
        assert terminal.process.wait(timeout=5) == 0
        assert termios.tcgetattr(terminal.master) == mode


def test_tui_does_not_start_a_replacement_after_consent(docker_tui, replace_target):
    tui, docker, state = docker_tui
    stop_machine(state)
    with tui(docker.name) as terminal:
        terminal.wait_for("Start stopped", "▸ Cancel", frame=True)
        replace_target(docker)
        terminal.click("Start and connect")
        terminal.wait_for("changed")
        assert terminal.process.wait(timeout=5) == 1
        assert b"OpenClaw chat" not in terminal.output
    assert json.loads(state.read_text())["State"]["Status"] == "exited"


def test_tui_waits_for_the_gateway_to_come_up_after_start(docker_tui):
    tui, docker, state = docker_tui
    stop_machine(state)
    data = json.loads(state.read_text())
    state.write_text(json.dumps({**data, "warming_up": True}))
    with tui(docker.name, "--start") as terminal:
        terminal.wait_for("OpenClaw chat as agent")
        terminal.send(b"hi\r")
        terminal.wait_for("Guest received hi")
        assert terminal.process.wait(timeout=5) == 0


def test_tui_requires_a_choice_after_a_failed_check(docker_tui, status_inventory):
    tui, _, _ = docker_tui
    _, _, _, hetzner = status_inventory
    hetzner.path.write_text("invalid")
    with tui() as terminal:
        terminal.wait_for("Could not check 1", "stopped", "Retry", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("OpenClaw chat as agent")
        assert (
            b"Opening OpenClaw on stopped" in terminal.output.split(b"\r\x1b[?25h")[-1]
        )
        terminal.send(b"hello\r")
        terminal.wait_for("Guest received hello")
        assert terminal.process.wait(timeout=5) == 0


def test_tui_text_picker_opens_only_the_chosen_guest(ready_hetzner, status_inventory):
    asb, cloud, _, _ = ready_hetzner
    _, _, docker, _ = status_inventory
    inventory = cloud.parent / ".asb"
    identity = json.loads((inventory / "inventory.json").read_text())["id"]
    record = json.loads(docker.path.read_text())
    (inventory / "machines" / docker.path.name).write_text(
        json.dumps({**record, "inventory_id": identity})
    )
    state = cloud.parent / "docker-status.json"
    container = json.loads(state.read_text())
    container["Config"]["Labels"]["dev.asb.inventory"] = identity
    state.write_text(json.dumps(container))

    with asb.dashboard("tui", group="oc", term="dumb") as terminal:
        choices = terminal.wait_for("sandbox", "stopped", "Machine:")
        option = re.search(r"(\d+)\. sandbox", choices)
        assert option
        terminal.send(f"{option[1]}\n".encode())
        terminal.wait_for("Opening OpenClaw on sandbox", "OpenClaw chat as agent")
        terminal.send(b"hello\r")
        terminal.wait_for("Guest received hello")
        assert terminal.process.wait(timeout=5) == 0
    assert json.loads(state.read_text())["State"]["Status"] == "exited"


def test_tui_cannot_open_an_agent_session_on_an_operator_only_machine(docker_tui):
    tui, docker, state = docker_tui
    stop_machine(state)
    data = json.loads(docker.path.read_text())
    data["baseline"] = "ubuntu24-operator-v1"
    docker.path.write_text(json.dumps(data))
    with tui(docker.name, "--start") as terminal:
        terminal.wait_for("requires an agent account")
        assert terminal.process.wait(timeout=5) == 1
    assert json.loads(state.read_text())["State"]["Status"] == "exited"


def test_tui_can_recheck_unverified_container_ownership(docker_tui):
    tui, docker, state = docker_tui
    original = state.read_text()
    container = json.loads(original)
    container["Config"]["Labels"] = {}
    state.write_text(json.dumps(container))
    with tui(docker.name, term="dumb") as terminal:
        choices = terminal.wait_for("Container ownership", timeout=3)
        terminal.wait_for("2. Recheck", timeout=2)
        assert "Install and connect" not in choices
        state.write_text(original)
        terminal.send(b"2\n")
        terminal.wait_for("OpenClaw chat as agent")
        terminal.send(b"hello\n")
        terminal.wait_for("Guest received hello")
        assert terminal.process.wait(timeout=5) == 0


def test_terminal_ui_returns_to_the_text_openclaw_menu(docker_tui, status_inventory):
    _, docker, _ = docker_tui
    asb, _, _, _ = status_inventory
    with asb.dashboard("-p", str(docker.root), group="oc", term="dumb") as terminal:
        terminal.wait_for("4. Open terminal UI", "Choice:", timeout=2)
        terminal.send(b"4\r")
        terminal.wait_for("Opening OpenClaw on stopped", "OpenClaw chat as agent")
        terminal.send(b"hello\r")
        terminal.wait_for(
            "Guest received hello",
            "4. Open terminal UI",
            "Choice:",
            from_byte=len(terminal.output),
        )
        terminal.send(b"0\r")
        assert terminal.process.wait(timeout=5) == 0


def test_tui_does_not_start_a_baseline_container(docker_tui):
    tui, docker, state = docker_tui
    stop_machine(state)
    data = json.loads(docker.path.read_text())
    docker.path.write_text(json.dumps({**data, "step": "baseline"}))
    with tui(docker.name, "--start") as terminal:
        terminal.wait_for("needs setup", timeout=2)
        assert terminal.process.wait(timeout=3) == 1
    assert json.loads(state.read_text())["State"]["Status"] == "exited"


@pytest.mark.parametrize("stopped", [False, True])
def test_busy_after_confirmation_requires_new_consent(docker_tui, stopped):
    import fcntl

    tui, docker, state = docker_tui
    if stopped:
        stop_machine(state)
        action = "Start and connect"
    else:
        state.write_text(
            json.dumps({**json.loads(state.read_text()), "failed_gateway": True})
        )
        action = "Restore gateway"
    with tui(docker.name) as terminal:
        terminal.wait_for(action, frame=True)
        with docker.path.with_suffix(".lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            terminal.click(action)
            terminal.wait_for("busy", "Recheck", frame=True, timeout=3)
        terminal.click("Recheck")
        terminal.wait_for(action, "Cancel", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=4) == 0
    data = json.loads(state.read_text())
    if stopped:
        assert data["State"]["Status"] == "exited"
    else:
        assert data["failed_gateway"]
