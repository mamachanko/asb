import json

import pytest
from test_signal_link import install_signal_cli


@pytest.mark.parametrize("group", ["machine", "m"])
def test_signal_link_selects_sole_machine_only_in_a_terminal(ready_hetzner, group):
    asb, cloud, _, machine_id = ready_hetzner
    install_signal_cli(cloud.parent)
    code, stdout, stderr = asb("signal-link")
    assert code == 2 and stdout == "" and "name or ID" in stderr
    assert not (cloud.parent / "phone-device").exists()

    with asb.dashboard("signal-link", group=group) as terminal:
        terminal.wait_for("Signal device linked", "ASB · sandbox")
        assert terminal.process.wait(timeout=5) == 0
    assert (cloud.parent / ".asb/signal" / f"{machine_id}.json").exists()


def test_signal_picker_checks_guest_tool_before_selection(ready_hetzner):
    asb, cloud, _, _ = ready_hetzner
    with asb.dashboard("signal-link") as terminal:
        terminal.wait_for("No machine", "signal-cli", frame=True, timeout=5)
        terminal.send(b"A")
        terminal.wait_for("sandbox", "signal-cli", frame=True)
        assert not (cloud.parent / ".asb/signal").exists()
        install_signal_cli(cloud.parent)
        terminal.send(b"R")
        terminal.wait_for("sandbox", "Running", frame=True, timeout=5)
        assert not (cloud.parent / "phone-device").exists()
        terminal.send(b"\r")
        terminal.wait_for("Signal device linked", timeout=5)
        assert terminal.process.wait(timeout=5) == 0


@pytest.fixture
def signal_machines(ready_hetzner, status_inventory):
    asb, cloud, _, machine_id = ready_hetzner
    _, _, docker, _ = status_inventory
    home = cloud.parent
    install_signal_cli(home)
    inventory_id = json.loads((home / ".asb/inventory.json").read_text())["id"]
    other = home / ".asb/machines" / docker.path.name
    other.write_text(
        json.dumps(
            {**json.loads(docker.path.read_text()), "inventory_id": inventory_id}
        )
    )
    state = home / "docker-status.json"
    container = json.loads(state.read_text())
    container["Config"]["Labels"]["dev.asb.inventory"] = inventory_id
    state.write_text(json.dumps(container))
    return asb, home, machine_id, other


def test_back_from_start_prompt_never_links_a_different_machine(signal_machines):
    asb, home, machine_id, stopped = signal_machines
    with asb.dashboard("signal-link") as terminal:
        terminal.wait_for("Link Signal", "stopped", "sandbox", frame=True)
        terminal.click("stopped")
        terminal.wait_for("Start stopped and link Signal?", frame=True)
        stopped.unlink()
        start = len(terminal.output)
        terminal.send(b"\x1b")
        terminal.wait_for("Filter:", "sandbox", frame=True, from_byte=start)
        assert not (home / ".asb/signal").exists()
        terminal.click("sandbox")
        terminal.wait_for("Signal device linked")
        assert terminal.process.wait(timeout=5) == 0
    assert (home / "phone-device").read_text().startswith("ASB · sandbox · ")
    assert [p.stem for p in (home / ".asb/signal").glob("*.json")] == [machine_id]
    assert "container start" not in (home / "provider-requests").read_text()


def test_dashboard_links_filtered_machine_and_refreshes(signal_machines):
    asb, home, machine_id, _ = signal_machines
    with asb.dashboard() as terminal:
        terminal.wait_for("2 machines", "Ready for agent shell", frame=True)
        terminal.send(b"sand")
        terminal.wait_for("Filter: sand", "Link Signal", frame=True)
        terminal.click("Link Signal")
        terminal.wait_for("Signal device linked", "[Enter] Dashboard")
        start = len(terminal.output)
        terminal.send(b"\r")
        terminal.wait_for(
            "Filter: sand",
            "Ready for agent shell",
            "Link Signal",
            frame=True,
            from_byte=start,
        )
        terminal.send(b"\x1b")
        terminal.wait_for("2 machines", "[Esc] Close", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert (home / "phone-device").read_text().startswith("ASB · sandbox · ")
    assert [p.stem for p in (home / ".asb/signal").glob("*.json")] == [machine_id]
    assert "container start" not in (home / "provider-requests").read_text()


def test_ready_screen_links_the_new_machine_then_offers_shell_or_finish(
    subprocess_cloud,
):
    asb, cloud = subprocess_cloud
    cloud.write_text(json.dumps({**json.loads(cloud.read_text()), "mode": "success"}))
    home = cloud.parent
    install_signal_cli(home)
    with asb.dashboard(
        "create", "--backend", "hetzner", "--name", "sandbox"
    ) as terminal:
        terminal.wait_for("Monthly incl. public IPs", "Review", frame=True)
        terminal.click("Review")
        terminal.wait_for(
            "Review machine", "▸ Create machine", "[Enter] Select", frame=True
        )
        terminal.send(b"\r")
        terminal.wait_for(
            "sandbox is ready",
            "Open agent shell",
            "Link Signal",
            "[Esc] Finish",
            frame=True,
            timeout=8,
        )
        assert not (home / "phone-device").exists()
        terminal.click("Link Signal")
        terminal.wait_for("Signal device linked", "ASB · sandbox · ")
        terminal.wait_for("Open agent shell", "[Esc] Finish", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    code, stdout, stderr = asb("status", "sandbox", "--json")
    assert code == 0, stderr
    machine_id = json.loads(stdout)["id"]
    assert (home / ".asb/signal" / f"{machine_id}.json").exists()


def test_failed_signal_probe_requires_a_choice_before_start(signal_machines):
    asb, home, _, _ = signal_machines
    tool = home / ".local/bin/signal-cli"
    tool.write_text("#!/bin/sh\necho 'private guest detail' >&2\nexit 1\n")
    with asb.dashboard("signal-link", "--start") as terminal:
        terminal.wait_for("Could not check 1", "stopped", "Retry", frame=True)
        terminal.send(b"A")
        terminal.wait_for("sandbox", "signal-cli", frame=True)
        assert b"private guest detail" not in terminal.output
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert "container start" not in (home / "provider-requests").read_text()
    assert not (home / ".asb/signal").exists()


def test_ready_screen_activates_focused_action_in_both_directions(ready_hetzner):
    asb, cloud, _, machine_id = ready_hetzner
    install_signal_cli(cloud.parent)
    with asb.dashboard("create", "--resume", machine_id) as terminal:
        terminal.wait_for("[Enter] Open agent shell", "Click", frame=True)
        terminal.send(b"\t\r")
        terminal.wait_for("Signal device linked")
        terminal.wait_for("[Enter] Open agent shell", frame=True)
        terminal.send(b"\x1b[Z\r")
        assert terminal.process.wait(timeout=5) == 0
        assert b"agent /home/agent" not in terminal.output


def test_cancel_signal_after_resume_keeps_setup_and_shell(ready_hetzner):
    import signal

    asb, cloud, _, machine_id = ready_hetzner
    home = cloud.parent
    install_signal_cli(home)
    (home / "defer-scan").touch()
    with asb.dashboard(
        "create", "--resume", machine_id, width=52, height=12
    ) as terminal:
        terminal.wait_for("[L] Link Signal", "[Esc] Finish", frame=True)
        record = home / ".asb/machines" / f"{machine_id}.json"
        before = record.read_bytes()
        terminal.send(b"l")
        terminal.wait_for("Ctrl+C", "█")
        terminal.process.send_signal(signal.SIGINT)
        terminal.wait_for("Cancelled.")
        terminal.wait_for("[Enter] Open agent shell", "[Esc] Finish", frame=True)
        assert not (home / "phone-device").exists()
        assert record.read_bytes() == before
        terminal.send(b"\r")
        terminal.wait_for("agent /home/agent sandbox")
        terminal.send(b"exit\n")
        assert terminal.process.wait(timeout=5) == 0


def test_dashboard_refuses_replaced_machine_after_refresh(
    status_inventory, replace_target
):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard("-p", str(docker.root)) as terminal:
        terminal.wait_for("Pending allocation", frame=True)
        terminal.send(b"stop")
        terminal.wait_for("Filter: stop", "Link Signal", frame=True)
        terminal.send(b"R")
        terminal.wait_for("Checks refreshed.", "Link Signal", frame=True)
        replace_target(docker)
        terminal.click("Link Signal")
        terminal.wait_for("changed", "[Enter] Dashboard")
        assert b"Start stopped" not in terminal.output
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert "container start" not in (cloud.parent / "provider-requests").read_text()
