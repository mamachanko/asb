import json
import signal
import termios

import pytest


def test_status_filters_and_keeps_selection_when_clearing_search(status_inventory):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard(
        "--project", str(docker.root), "status", "--json", capture_stdout=True
    ) as terminal:
        terminal.wait_for("Inspect a machine", "Filter", frame=True)
        terminal.send(b"stoppd\x7fed")
        filtered = terminal.wait_for("Filter: stopped", "Docker", frame=True)
        assert "Hetzner" not in filtered
        terminal.send(b"\x1b")
        terminal.wait_for(
            "Hetzner", "Docker", frame=True, from_byte=len(terminal.output)
        )
        assert not (cloud.parent / "provider-requests").read_text()
        terminal.send(b"\r")
        stdout, _ = terminal.process.communicate(timeout=5)
        assert json.loads(stdout)["id"] == docker.id


def test_tall_picker_keeps_the_selected_machine_visible_on_resize(status_inventory):
    asb, _, docker, other = status_inventory
    saved = json.loads(other.path.read_text())
    for i in range(20):
        machine = {**saved, "id": f"{i:032x}", "name": f"cloud-{i:02}"}
        other.path.with_name(f"{machine['id']}.json").write_text(json.dumps(machine))
    with asb.dashboard(
        "-p", str(docker.root), "status", "--json", height=60, capture_stdout=True
    ) as terminal:
        frame = terminal.wait_for("Inspect a machine", "Filter:", frame=True)
        assert "cloud-11" in frame
        assert len(frame.splitlines()) < 30
        terminal.send(b"\x1b[A")
        terminal.wait_for("▸ stopped", frame=True)
        start = len(terminal.output)
        termios.tcsetwinsize(terminal.master, (18, 80))
        terminal.wait_for("▸ stopped", "[Enter] Select", from_byte=start, frame=True)
        terminal.send(b"\r")
        stdout, _ = terminal.process.communicate(timeout=5)
        assert terminal.process.returncode == 0
        assert json.loads(stdout)["id"] == docker.id


def test_doctor_retries_and_picks_after_resizing(status_inventory):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard(
        "--project", str(docker.root), "doctor", width=80, height=18
    ) as terminal:
        terminal.wait_for("Check a machine", "Incomplete", "Docker", frame=True)
        terminal.send(b"rec")
        terminal.wait_for("Filter: rec", frame=True)
        saved = json.loads(docker.path.read_text())
        docker.path.write_text(json.dumps({**saved, "name": "new-name"}))
        terminal.send(b"\t\r")
        terminal.wait_for("Filter: rec", "new-name", frame=True)
        termios.tcsetwinsize(terminal.master, (12, 48))
        terminal.wait_for(
            "new-name", "Docker", frame=True, from_byte=len(terminal.output)
        )
        terminal.click("new-name")
        terminal.wait_for("Readiness checks for new-name", "FAIL")
        assert terminal.process.wait(timeout=5) == 1
    assert "/servers?" not in (cloud.parent / "provider-requests").read_text()


def test_status_text_cancellation_keeps_json_empty(status_inventory):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard(
        "--project",
        str(docker.root),
        "status",
        "--json",
        term="dumb",
        capture_stdout=True,
    ) as terminal:
        terminal.wait_for("2. stopped", "0. Cancel")
        terminal.send(b"0\n")
        terminal.wait_for("Cancelled.")
        stdout, _ = terminal.process.communicate(timeout=5)
        assert terminal.process.returncode == 0
        assert stdout == b""
    assert not (cloud.parent / "provider-requests").read_text()


def test_status_one_readable_record_requires_choice_and_offers_retry(status_inventory):
    asb, cloud, docker, hetzner = status_inventory
    hetzner.path.write_text("invalid")
    with asb.dashboard(
        "--project", str(docker.root), "status", "--json", capture_stdout=True
    ) as terminal:
        terminal.wait_for("Retry", "stopped", "[A] All", frame=True)
        assert not (cloud.parent / "provider-requests").read_text()
        terminal.send(b"A")
        terminal.wait_for("Cannot read", hetzner.id, frame=True)
        terminal.send(b"R")
        terminal.wait_for(
            "Cannot read", "Retry", frame=True, from_byte=len(terminal.output)
        )
        terminal.send(b"\r")
        stdout, _ = terminal.process.communicate(timeout=5)
        assert json.loads(stdout)["id"] == docker.id


def test_status_refresh_never_transfers_selection_to_reused_name(status_inventory):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard(
        "--project", str(docker.root), "status", "--json", capture_stdout=True
    ) as terminal:
        terminal.wait_for("Inspect a machine", frame=True)
        terminal.send(b"stopped")
        terminal.wait_for("Filter: stopped", frame=True)
        saved = json.loads(docker.path.read_text())
        docker.path.unlink()
        replacement = "f" * 32
        docker.path.with_name(f"{replacement}.json").write_text(
            json.dumps({**saved, "id": replacement})
        )
        terminal.send(b"R\r")
        terminal.wait_for("Selection changed", "Filter: stopped", frame=True)
        terminal.process.send_signal(signal.SIGINT)
        terminal.wait_for("Cancelled.", timeout=2)
        stdout, _ = terminal.process.communicate(timeout=5)
        assert stdout == b""
    assert not (cloud.parent / "provider-requests").read_text()


@pytest.mark.parametrize("change", ["inventory", "provider", "removed"])
def test_doctor_rechecks_identity_before_recording_diagnosis(status_inventory, change):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard("--project", str(docker.root), "doctor") as terminal:
        terminal.wait_for("stopped", frame=True)
        record = json.loads(docker.path.read_text())
        if change == "inventory":
            (docker.root / ".asb" / "inventory.json").write_text(
                json.dumps({"id": "d" * 32})
            )
        elif change == "provider":
            docker.path.write_text(json.dumps({**record, "provider_id": "e" * 64}))
        else:
            docker.path.unlink()
        terminal.click("stopped")
        terminal.wait_for("changed", timeout=2)
        assert not (cloud.parent / "provider-requests").read_text()
        if change != "inventory":
            terminal.send(b"\x1b")
            terminal.wait_for("Cancelled.")


@pytest.mark.parametrize(
    ("command", "result"),
    [("doctor", "Readiness checks for stopped"), ("status", "Machine status")],
)
def test_valid_choice_stays_usable_after_another_record_breaks(
    status_inventory, command, result
):
    asb, cloud, docker, hetzner = status_inventory
    with asb.dashboard("--project", str(docker.root), command) as terminal:
        terminal.wait_for("stopped", frame=True)
        hetzner.path.write_text("invalid")
        terminal.click("stopped")
        terminal.wait_for(result, timeout=3)
        assert terminal.process.wait(timeout=5) == (1 if command == "doctor" else 0)
    assert "/servers?" not in (cloud.parent / "provider-requests").read_text()


def test_refresh_does_not_follow_filter_when_machine_names_swap(status_inventory):
    asb, cloud, docker, hetzner = status_inventory
    with asb.dashboard("--project", str(docker.root), "status") as terminal:
        terminal.wait_for("stopped", frame=True)
        terminal.send(b"stopped")
        terminal.wait_for("Filter: stopped", frame=True)
        for record, new_name in ((hetzner, docker.name), (docker, "renamed")):
            saved = json.loads(record.path.read_text())
            record.path.write_text(json.dumps({**saved, "name": new_name}))
        terminal.send(b"R\r")
        terminal.wait_for("Selection changed", frame=True, timeout=2)
        terminal.process.send_signal(signal.SIGINT)
        terminal.wait_for("Cancelled.")
    assert not (cloud.parent / "provider-requests").read_text()
