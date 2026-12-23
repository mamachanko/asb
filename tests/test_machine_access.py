import json
import termios

import pytest


@pytest.mark.parametrize("login_first", [True, False])
def test_second_command_connects_codex_to_openclaw(
    ready_hetzner, codex_catalog, login_first
):
    asb, _, guest, machine_id = ready_hetzner
    guest.write_text(
        json.dumps({**json.loads(guest.read_text()), "fresh_openclaw": True})
    )
    config = guest.parent / ".openclaw/openclaw.json"

    def login():
        code, stdout, stderr = asb("codex-login", machine_id)
        assert code == 0, stderr
        assert stdout.strip() == "Follow the device sign-in instructions"
        assert ("OpenClaw uses openai/first-choice" in stderr) is not login_first

    def install():
        with asb.dashboard(
            "install", machine_id, "--version", "2026.12.15", group="oc", term="dumb"
        ) as terminal:
            terminal.wait_for("OpenClaw gateway is ready", timeout=15)
            assert terminal.process.wait(timeout=5) == 0
            assert (
                b"OpenClaw uses openai/first-choice" in terminal.output
            ) is login_first

    first, second = (login, install) if login_first else (install, login)
    first()
    assert not (guest.parent / "codex-plugin").exists()
    second()
    state = json.loads(config.read_text())
    assert state["agents"]["defaults"]["model"]["primary"] == "openai/first-choice"
    assert "auth" not in state
    assert not (guest.parent / "routed-agent").exists()


def test_codex_login_identifies_sole_target_before_device_flow(ready_hetzner):
    asb, _, guest, _ = ready_hetzner
    state = json.loads(guest.read_text())
    guest.write_text(json.dumps({**state, "login_exit": 7}))

    code, stdout, stderr = asb("codex-login")
    assert code == 2 and stdout == ""
    assert "name or ID" in stderr

    asb.environment["ASB_TEST_RAW_EXIT"] = "1"
    with asb.dashboard("login") as terminal:
        mode = termios.tcgetattr(terminal.master)
        terminal.wait_for("Follow the device sign-in instructions", timeout=4)
        before, _ = terminal.output.split(b"Follow the device")
        assert b"Sign in to Codex as agent on sandbox" in before
        assert b"Hetzner" in before
        assert terminal.process.wait(timeout=5) == 7
        assert termios.tcgetattr(terminal.master) == mode


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("shell",), "agent /home/agent sandbox"),
        (("sh", "-a"), "admin /home/admin sandbox"),
        (("codex-login",), "Follow the device sign-in instructions"),
    ],
)
def test_access_keeps_verified_target_when_other_checks_fail(
    ready_hetzner, status_inventory, args, expected
):
    asb, cloud, _, machine_id = ready_hetzner
    _, _, docker, _ = status_inventory
    records = cloud.parent / ".asb" / "machines"
    sandbox = json.loads((records / f"{machine_id}.json").read_text())
    other = json.loads(docker.path.read_text())
    other["inventory_id"] = sandbox["inventory_id"]
    (records / docker.path.name).write_text(json.dumps(other))

    with asb.dashboard(*args) as terminal:
        terminal.wait_for("Could not check 1", "sandbox", "Retry", frame=True)
        terminal.send(b"A")
        terminal.wait_for("stopped", "Docker", frame=True)
        terminal.send(b"sandbox")
        terminal.wait_for("Filter: sandbox", frame=True)
        terminal.send(b"\r")
        terminal.wait_for(expected)
        assert b"\r\x1b[?25h" in terminal.output.split(expected.encode())[0]
        if args[0] != "codex-login":
            terminal.send(b"exit 7\n")
            assert terminal.process.wait(timeout=5) == 7
        else:
            assert terminal.process.wait(timeout=5) == 0
    assert "container start" not in (cloud.parent / "provider-requests").read_text()


def test_stopped_login_needs_consent_and_can_retry_with_start(status_inventory):
    asb, cloud, docker, _ = status_inventory
    command = ("--project", str(docker.root), "codex-login")
    with asb.dashboard(*command) as terminal:
        terminal.wait_for("Start stopped and sign in to Codex?", "▸ Cancel", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0

    code, stdout, stderr = asb(*command, docker.name)
    assert code == 1 and stdout == ""
    assert (
        f"--project '{docker.root}' codex-login {docker.qualified_id} --start" in stderr
    )
    assert "container start" not in (cloud.parent / "provider-requests").read_text()
    code, stdout, stderr = asb(*command, docker.name, "-s")
    assert code == 7, stderr
    assert stdout == "Device flow\n"
    assert "Sign in to Codex as agent on stopped" in stderr
    assert json.loads((cloud.parent / "docker-status.json").read_text())["State"] == {
        "Status": "running"
    }


@pytest.mark.parametrize("change", ["unfinished", "replacement"])
def test_login_rechecks_guest_before_applying_start_consent(status_inventory, change):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard("--project", str(docker.root), "login") as terminal:
        terminal.wait_for("Start stopped", "▸ Cancel", frame=True)
        saved = json.loads(docker.path.read_text())
        if change == "unfinished":
            saved["step"] = "baseline"
        else:
            saved["provider_id"] = "e" * 64
            state = cloud.parent / "docker-status.json"
            replacement = json.loads(state.read_text())
            replacement["Id"] = saved["provider_id"]
            state.write_text(json.dumps(replacement))
        docker.path.write_text(json.dumps(saved))
        terminal.click("Start and connect")
        terminal.wait_for("changed", timeout=3)
        assert terminal.process.wait(timeout=5) == 1
    requests = (cloud.parent / "provider-requests").read_text()
    assert "container start" not in requests and " exec" not in requests


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("shell", "--admin", "-s"), "admin /home/admin sandbox"),
        (("codex-login", "--start"), "Follow the device sign-in instructions"),
    ],
)
def test_stopped_hetzner_guest_requires_start_and_uses_verified_login(
    ready_hetzner, args, expected
):
    asb, cloud, guest, machine_id = ready_hetzner
    state = json.loads(cloud.read_text())
    state["servers"][0]["status"] = "off"
    cloud.write_text(json.dumps(state))
    before = guest.read_bytes()

    with asb.dashboard(*args[:-1]) as terminal:
        terminal.wait_for("Start sandbox", "▸ Cancel", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    assert json.loads(cloud.read_text()) == state
    assert guest.read_bytes() == before

    code, stdout, stderr = asb(*args, machine_id, input="exit\n")
    assert code == 0, stderr
    assert expected in stdout
    assert json.loads(cloud.read_text())["servers"][0]["status"] == "running"


def test_shell_consent_does_not_transfer_to_another_ssh_identity(ready_hetzner):
    asb, cloud, guest, machine_id = ready_hetzner
    state = json.loads(cloud.read_text())
    state["servers"][0]["status"] = "off"
    cloud.write_text(json.dumps(state))
    before = guest.read_bytes()
    with asb.dashboard("shell", machine_id) as terminal:
        terminal.wait_for("Start sandbox", "▸ Cancel", frame=True)
        path = cloud.parent / ".asb" / "machines" / f"{machine_id}.json"
        saved = json.loads(path.read_text())
        saved["hetzner"]["host_public_key"] = " ".join(
            (cloud.parent / ".ssh" / "id_ed25519.pub").read_text().split()[:2]
        )
        path.write_text(json.dumps(saved))
        terminal.click("Start and connect")
        terminal.wait_for("changed", timeout=3)
        assert terminal.process.wait(timeout=5) == 1
    assert json.loads(cloud.read_text()) == state
    assert guest.read_bytes() == before


def test_login_retries_unreachable_ssh_in_a_text_terminal(ready_hetzner):
    asb, _, guest, _ = ready_hetzner
    state = json.loads(guest.read_text())
    guest.write_text(json.dumps({**state, "mode": "timeout"}))
    with asb.dashboard("codex-login", term="dumb") as terminal:
        terminal.wait_for("Operation timed out", "1. Retry", "0. Cancel", timeout=3)
        guest.write_text(json.dumps(state))
        terminal.send(b"1\n")
        terminal.wait_for("1. sandbox", "2. Retry")
        assert b"device sign-in" not in terminal.output
        terminal.send(b"1\n")
        terminal.wait_for("Follow the device sign-in instructions")
        assert terminal.process.wait(timeout=5) == 0


def test_login_refreshes_if_setup_is_no_longer_complete(status_inventory):
    asb, cloud, docker, hetzner = status_inventory
    hetzner.path.write_text("invalid")
    with asb.dashboard("--project", str(docker.root), "login") as terminal:
        terminal.wait_for("Retry", "stopped", frame=True)
        saved = json.loads(docker.path.read_text())
        docker.path.write_text(json.dumps({**saved, "step": "baseline"}))
        terminal.click("stopped")
        terminal.wait_for("Selection changed", frame=True, timeout=3)
        terminal.send(b"A")
        terminal.wait_for("Needs setup", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert "container start" not in (cloud.parent / "provider-requests").read_text()


def test_scripted_shell_never_selects_powered_off_hetzner(
    ready_hetzner, status_inventory
):
    asb, cloud, _, _ = ready_hetzner
    state = json.loads(cloud.read_text())
    state["servers"][0]["status"] = "off"
    cloud.write_text(json.dumps(state))

    code, stdout, stderr = asb("shell", "--start", input="exit\n")
    assert code == 1 and not stdout and "No machine is ready" in stderr
    assert json.loads(cloud.read_text()) == state

    _, _, docker, _ = status_inventory
    inventory = cloud.parent / ".asb"
    identity = json.loads((inventory / "inventory.json").read_text())["id"]
    record = json.loads(docker.path.read_text())
    (inventory / "machines" / docker.path.name).write_text(
        json.dumps({**record, "inventory_id": identity})
    )
    path = cloud.parent / "docker-status.json"
    container = json.loads(path.read_text())
    container["Config"]["Labels"]["dev.asb.inventory"] = identity
    container["State"]["Status"] = "running"
    path.write_text(json.dumps(container))

    code, _, stderr = asb("shell", input="exit\n")
    assert code == 0, stderr
    assert (
        "docker --context recorded exec"
        in (cloud.parent / "provider-requests").read_text()
    )
    assert json.loads(cloud.read_text()) == state


def test_login_clears_slow_start_feedback_before_device_flow(status_inventory):
    asb, cloud, docker, _ = status_inventory
    asb.environment.pop("CI", None)
    path = cloud.parent / "docker-status.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "delay": 0.4}))
    with asb.dashboard("-p", str(docker.root), "login", docker.name, "-s") as terminal:
        terminal.wait_for("Device flow")
        before, _ = terminal.output.split(b"Device flow")
        assert b"Connecting to stopped" in before
        assert b"\x1b[2K" in before.rsplit(b"Connecting to stopped", 1)[-1]
        assert terminal.process.wait(timeout=5) == 7


def test_text_shell_discards_typeahead_and_restores_input_after_exit(ready_hetzner):
    asb, _, _, machine_id = ready_hetzner
    asb.environment["ASB_TEST_RAW_EXIT"] = "1"
    with asb.dashboard("shell", machine_id, term="dumb") as terminal:
        mode = termios.tcgetattr(terminal.master)
        terminal.send(b"exit 9\n")
        terminal.wait_for("agent /home/agent sandbox")
        terminal.send(b"exit 7\n")
        assert terminal.process.wait(timeout=5) == 7
        assert termios.tcgetattr(terminal.master) == mode


@pytest.mark.parametrize("command", ["sh", "login", "signal-link", "rm"])
def test_direct_escape_returns_to_filtered_target(status_inventory, command):
    asb, cloud, docker, other = status_inventory
    if command != "rm":
        other.path.write_text("invalid")
    with asb.dashboard("-p", str(docker.root), command) as terminal:
        terminal.wait_for("Filter:", "stopped", frame=True)
        terminal.send(b"stop\r")
        prompt = "bind-mounted" if command == "rm" else "Start stopped"
        terminal.wait_for(prompt, "▸ Cancel", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Filter: stop", "▸ stopped", frame=True, timeout=2)
        terminal.send(b"\x1b")
        terminal.wait_for("[Esc] Cancel", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    trace = (cloud.parent / "provider-requests").read_text()
    assert "container start" not in trace and "container rm" not in trace
