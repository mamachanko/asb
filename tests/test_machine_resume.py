import json

import pytest
from rich.text import Text
from typer.testing import CliRunner

from asb.cli import app


@pytest.mark.parametrize(
    "command", ["machine create --resume", "create -r -v", "resume"]
)
def test_resume_requires_a_target_outside_a_terminal(command):
    result = CliRunner().invoke(app, command.split())

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "Provide a machine name or ID outside a terminal." in result.stderr


@pytest.mark.parametrize(
    ("args", "hint"),
    [
        ("-rv", "-r -v"),
        ("-r sandbox --ssh-key key.pub", "--ssh-key"),
        ("--resume sandbox --public-ipv4", "--public-ipv4"),
        ("--no-public-ipv4 --resume-id sandbox", "--no-public-ipv4"),
        ("--public-ipv6 --resume sandbox", "--public-ipv6"),
        ("--resume sandbox --no-public-ipv6", "--no-public-ipv6"),
        ("-r -b docker", "--backend"),
        ("-n sandbox --resume", "--name"),
    ],
)
def test_resume_rejects_ambiguous_or_creation_only_flags(args, hint):
    result = CliRunner().invoke(app, ["machine", "create", *args.split()])
    assert result.exit_code == 2
    assert result.stdout == ""
    assert hint in Text.from_ansi(result.stderr).plain


def test_sole_unfinished_setup_requires_selection_without_provider_access(
    status_inventory,
):
    asb, cloud, docker, hetzner = status_inventory
    hetzner.path.unlink()
    record = json.loads(docker.path.read_text())
    docker.path.write_text(json.dumps({**record, "step": "packages"}))

    with asb.dashboard("-p", str(docker.root), "create", "-r", "-v") as terminal:
        terminal.wait_for(
            "Resume machine setup",
            "stopped",
            "Docker",
            "recorded",
            "Last verified: Ubuntu packages",
            frame=True,
        )
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    assert not (cloud.parent / "provider-requests").read_text()


def test_pending_purchase_needs_review_and_finished_setups_are_hidden(status_inventory):
    asb, cloud, docker, hetzner = status_inventory

    with asb.dashboard(
        "-p", str(docker.root), "create", "--resume", term="dumb"
    ) as terminal:
        output = terminal.wait_for(
            "No unfinished setup can continue",
            hetzner.name,
            "Review and confirm a current offer",
            "--project",
            "create",
            timeout=2,
        )
        assert docker.name not in output
        assert terminal.process.wait(timeout=5) == 0
    assert not (cloud.parent / "provider-requests").read_text()


def test_resume_explains_pending_reboot_without_offering_setup(
    ready_hetzner, status_inventory
):
    asb, cloud, guest, machine_id = ready_hetzner
    _, _, docker, _ = status_inventory
    machines = cloud.parent / ".asb" / "machines"
    path = machines / f"{machine_id}.json"
    saved = json.loads(path.read_text())
    saved["hetzner"]["reboot_pending"] = True
    path.write_text(json.dumps(saved))
    before = guest.read_bytes()
    target = f"{saved['inventory_id']}:{machine_id}"

    with asb.dashboard("create", "--resume", term="dumb") as terminal:
        terminal.wait_for("No unfinished setup", "Reboot pending", f"doctor {target}")
        assert terminal.process.wait(timeout=5) == 0

    unfinished = json.loads(docker.path.read_text())
    unfinished.update(step="packages", inventory_id=saved["inventory_id"])
    (machines / docker.path.name).write_text(json.dumps(unfinished))
    with asb.dashboard("create", "-r") as terminal:
        frame = terminal.wait_for(
            "Last verified: Ubuntu packages", "[A] All", frame=True
        )
        assert "sandbox" not in frame
        terminal.send(b"A")
        terminal.wait_for("sandbox", "Reboot pending", frame=True)
        terminal.click("sandbox")
        terminal.send(b"\r\x1b")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    assert guest.read_bytes() == before
    assert json.loads(path.read_text()) == saved


def test_resume_refreshes_when_another_terminal_finishes_setup(status_inventory):
    asb, cloud, docker, _ = status_inventory
    ready = docker.path.read_text()
    docker.path.write_text(json.dumps({**json.loads(ready), "step": "baseline"}))

    with asb.dashboard("-p", str(docker.root), "create", "-r") as terminal:
        terminal.wait_for("stopped", "Last verified: Agent environment", frame=True)
        docker.path.write_text(ready)
        terminal.send(b"\r")
        terminal.wait_for(
            "Selection changed", "No matching machines", frame=True, timeout=2
        )
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
    assert not (cloud.parent / "provider-requests").read_text()


def test_text_resume_keeps_unfinished_machines_when_another_record_breaks(
    status_inventory,
):
    asb, cloud, docker, hetzner = status_inventory
    record = json.loads(docker.path.read_text())
    docker.path.write_text(json.dumps({**record, "step": "allocated"}))
    purchase = json.loads(hetzner.path.read_text())
    purchase["hetzner"]["purchase_state"] = "applying"
    hetzner.path.write_text(json.dumps(purchase))
    (docker.path.parent / "broken.json").write_text("invalid")
    container = cloud.parent / "docker-status.json"
    state = json.loads(container.read_text())
    state["Config"]["Labels"]["dev.asb.machine"] = "e" * 32
    container.write_text(json.dumps(state))

    with asb.dashboard(
        "-p", str(docker.root), "create", "--resume", term="dumb"
    ) as terminal:
        terminal.wait_for(
            f"1. {hetzner.name} · Hetzner · Falkenstein",
            "2. stopped · Docker · recorded · Last verified: Docker container",
            "Cannot read broken.json",
            "0. Cancel",
            timeout=2,
        )
        assert not (cloud.parent / "provider-requests").read_text()
        terminal.send(b"2\n")
        terminal.wait_for(
            "Resuming setup for stopped.",
            "Container ownership",
            "Resume with:",
            f"create --resume {docker.inventory_id}:{docker.id}",
        )
        assert terminal.process.wait(timeout=5) == 1
    trace = (cloud.parent / "provider-requests").read_text()
    assert f"container inspect {docker.provider_id}" in trace
    assert "container start" not in trace
    assert "/servers?" not in trace


def test_console_evidence_requires_hetzner_before_setup_starts(status_inventory):
    asb, cloud, docker, _ = status_inventory
    saved = json.loads(docker.path.read_text())
    docker.path.write_text(json.dumps({**saved, "step": "allocated"}))

    with asb.dashboard(
        "-p", str(docker.root), "create", "-r", "--host-key-console", "key.txt"
    ) as terminal:
        terminal.wait_for(
            "No unfinished setup can continue",
            "--host-key-console applies to Hetzner",
            timeout=2,
        )
        assert terminal.process.wait(timeout=5) == 0
    assert not (cloud.parent / "provider-requests").read_text()


def test_resume_help_describes_optional_target_and_verbose_guidance():
    result = CliRunner().invoke(app, ["machine", "create", "-h"])
    assert "-r, --resume [NAME_OR_ID]" in result.stdout
    assert "-r -v" in result.stdout
    shortcut = CliRunner().invoke(app, ["resume", "--help"])
    assert "unfinished" in shortcut.stdout


def test_completed_inventory_offers_status_without_rechecking(status_inventory):
    asb, cloud, docker, hetzner = status_inventory
    hetzner.path.unlink()
    with asb.dashboard("-p", str(docker.root), "create", "--resume") as terminal:
        terminal.wait_for(
            "No unfinished setup can continue", "--project", "status", timeout=2
        )
        assert terminal.process.wait(timeout=5) == 0
    assert not (cloud.parent / "provider-requests").read_text()
