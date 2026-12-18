import json

import pytest
from terminal_fixtures import update_readiness


def test_status_suggests_one_close_name_on_stderr_and_waits_for_choice(
    status_inventory,
):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard(
        "-p", str(docker.root), "st", "stoped", "-j", group="m", capture_stdout=True
    ) as terminal:
        frame = terminal.wait_for(
            "Did you mean",
            "stoped",
            "stopped · Docker · recorded",
            frame=True,
            timeout=2,
        )
        assert "Hetzner" not in frame
        assert not (cloud.parent / "provider-requests").read_text()
        terminal.send(b"\r")
        stdout, _ = terminal.process.communicate(timeout=5)
        assert terminal.process.returncode == 0
        assert json.loads(stdout)["id"] == docker.id


@pytest.mark.parametrize(
    ("group", "command", "question"),
    [
        ("m", ["sh"], "Start stopped and open a shell?"),
        ("machine", ["login"], "Start stopped and sign in to Codex?"),
        ("oc", ["install"], "Start stopped?"),
        ("openclaw", ["install", "-r"], "Start stopped?"),
        ("oc", ["logs"], "Start stopped and read gateway logs?"),
        ("oc", ["tui"], "Start stopped · Docker · recorded and open the terminal UI?"),
        ("oc", ["ui"], "Start stopped · Docker · recorded and open the Control UI?"),
    ],
)
def test_correction_discards_start_consent(status_inventory, group, command, question):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard(
        "-p", str(docker.root), *command, "stoped", "-s", group=group, term="dumb"
    ) as terminal:
        terminal.wait_for("Did you mean", "1. stopped · Docker · recorded", timeout=2)
        terminal.send(b"1\n")
        terminal.wait_for(question, timeout=3)
        terminal.send(b"n\n")
        terminal.wait_for("Cancelled.", timeout=3)
        assert terminal.process.wait(timeout=5) == 0
    assert "container start" not in (cloud.parent / "provider-requests").read_text()


@pytest.mark.parametrize("flag", ["-y", "--yes", "--plan"])
def test_correcting_delete_requires_review_or_preview(status_inventory, flag):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard("-p", str(docker.root), "rm", "stoped", flag) as terminal:
        terminal.wait_for("Did you mean", "stopped", frame=True, timeout=2)
        assert not (cloud.parent / "provider-requests").read_text()
        update_readiness(docker, "failed")
        terminal.send(b"\r")
        if flag == "--plan":
            terminal.wait_for("Preview only.", docker.id)
        else:
            terminal.wait_for("Review deletion", "▸ Cancel", frame=True)
            terminal.send(b"\r")
            terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    assert docker.path.exists()
    assert "container rm" not in (cloud.parent / "provider-requests").read_text()


@pytest.mark.parametrize(
    ("group", "args"),
    [("resume", []), ("create", ["-r"]), ("m", ["doctor"])],
)
def test_can_cancel_alias_shaped_name_correction(status_inventory, group, args):
    asb, cloud, docker, _ = status_inventory
    (cloud.parent / ".asb").symlink_to(docker.root / ".asb")
    saved = json.loads(docker.path.read_text())
    docker.path.write_text(json.dumps({**saved, "name": "login"}))
    before = docker.path.read_bytes()
    with asb.dashboard(*args, "logn", group=group, term="dumb") as terminal:
        terminal.wait_for("Did you mean", "1. login · Docker", "0. Cancel", timeout=2)
        terminal.send(b"0\n")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    assert docker.path.read_bytes() == before
    assert not (cloud.parent / "provider-requests").read_text()


def test_corrected_delete_never_transfers_to_a_reused_name(status_inventory):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard("-p", str(docker.root), "rm", "stoped", "-y") as terminal:
        terminal.wait_for("Did you mean", "stopped", frame=True)
        record = json.loads(docker.path.read_text())
        docker.path.unlink()
        replacement = "f" * 32
        path = docker.path.with_name(f"{replacement}.json")
        path.write_text(json.dumps({**record, "id": replacement}))
        terminal.send(b"\r")
        terminal.wait_for("Selection changed", frame=True, timeout=2)
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    assert path.exists()
    assert not (cloud.parent / "provider-requests").read_text()


@pytest.mark.parametrize(
    ("args", "message", "code"),
    [
        (["st", "unrelated"], "No unique recorded machine", 1),
        (["st", "b" * 32], "No unique recorded machine", 1),
        (["rm", "b" * 32, "--plan"], "ambiguous", 1),
        (["rm", "b" * 31 + "e", "-y"], "already absent", 0),
        (["st", "b" * 31 + "e"], "No unique recorded machine", 1),
        (["create", "--resume-id", "stoped"], "No unique recorded machine", 1),
        (["rm", "stopped", "-y"], "Names can be reused", 2),
    ],
)
def test_exact_selector_safeguards_bypass_suggestions(
    status_inventory, args, message, code
):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard("-p", str(docker.root), *args) as terminal:
        terminal.wait_for(message, timeout=3)
        assert terminal.process.wait(timeout=5) == code
        assert b"Did you mean" not in terminal.output
    assert not (cloud.parent / "provider-requests").read_text()


def test_script_never_offers_a_correction_or_prints_invalid_json(status_inventory):
    asb, cloud, docker, _ = status_inventory
    code, stdout, stderr = asb(
        "-p", str(docker.root), "st", "stoped", "-j", input="1\n"
    )
    assert code == 1
    assert stdout == ""
    assert "No unique recorded machine" in stderr
    assert "Did you mean" not in stderr
    assert not (cloud.parent / "provider-requests").read_text()


@pytest.mark.parametrize(
    ("group", "args", "intent"),
    [
        ("m", ["sh", "-a"], "Open admin shell"),
        ("oc", ["install", "-V", "2026.11.12"], "Install OpenClaw 2026.11.12"),
        ("oc", ["install", "-r", "-V", "beta"], "Recover OpenClaw beta"),
        ("m", ["delete", "--yes"], "Review deletion"),
    ],
)
def test_correction_identifies_the_action_before_selection(
    status_inventory, group, args, intent
):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard(
        "-p", str(docker.root), *args, "stoped", group=group
    ) as terminal:
        terminal.wait_for("Did you mean", "stopped", intent, frame=True, timeout=2)
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    assert not (cloud.parent / "provider-requests").read_text()
