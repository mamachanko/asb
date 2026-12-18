"""Native OpenClaw terminal handoff through the ASB CLI."""

import json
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


def test_tui_requires_a_live_gateway_before_handoff(docker_tui):
    tui, docker, state = docker_tui
    state.write_text(
        json.dumps({**json.loads(state.read_text()), "failed_gateway": True})
    )
    with tui(docker.qualified_id) as terminal:
        terminal.wait_for("Gateway health check failed", timeout=3)
        assert terminal.process.wait(timeout=5) == 1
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
        terminal.wait_for("Start stopped and open the terminal UI?", timeout=3)
        terminal.send(b"y\r")
        terminal.wait_for("OpenClaw chat as agent")
        terminal.send(b"/fail\r")
        terminal.wait_for("Guest received /fail", timeout=3)
        assert terminal.process.wait(timeout=5) == 7
        assert termios.tcgetattr(terminal.master)[3] & termios.ECHO
    assert json.loads(state.read_text())["State"]["Status"] == "running"


def test_tui_requires_a_terminal_even_with_start(docker_tui):
    tui, docker, state = docker_tui
    stop_machine(state)
    with tui(docker.name, "--start", capture_stdout=True) as terminal:
        terminal.wait_for("requires an interactive terminal", timeout=3)
        assert terminal.process.wait(timeout=5) != 0
        assert terminal.process.stdout.read() == b""
    assert json.loads(state.read_text())["State"]["Status"] == "exited"
