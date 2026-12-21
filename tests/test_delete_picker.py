import json

import pytest
from terminal_fixtures import update_readiness


@pytest.mark.parametrize("route", ["review", "correction", "picker"])
def test_delete_refuses_to_stop_a_container_started_during_review(
    status_inventory, route
):
    asb, cloud, docker, _ = status_inventory
    provider = cloud.parent / "docker-status.json"
    args = {"review": [docker.name], "correction": ["stoped", "-y"], "picker": ["-y"]}
    with asb.dashboard("-p", str(docker.root), "delete", *args[route]) as terminal:
        if route == "correction":
            terminal.wait_for("Did you mean", "stopped", frame=True)
            terminal.send(b"\r")
        if route != "picker":
            terminal.wait_for("Review deletion", "▸ Cancel", frame=True)
            terminal.send(b"\t")
            terminal.wait_for("▸ Delete", frame=True)
        else:
            terminal.wait_for("Delete permanently", "stopped", frame=True)
            terminal.send(b"\x1b[B")
            terminal.wait_for("▸ stopped", frame=True)
        info = json.loads(provider.read_text())
        info["State"]["Status"] = "running"
        provider.write_text(json.dumps(info))
        terminal.send(b"\r")
        if route == "picker":
            frame = terminal.wait_for("Selection changed", "running", frame=True)
            assert "▸ stopped" not in frame
            start = len(terminal.output)
            terminal.send(b"\r")
            terminal.wait_for("Move then Enter", frame=True, from_byte=start)
            terminal.send(b"\x1b")
            terminal.wait_for("Cancelled.")
            assert terminal.process.wait(timeout=5) == 0
        else:
            terminal.wait_for("Error:", "confirm deletion again")
            assert terminal.process.wait(timeout=5) == 1
    requests = (cloud.parent / "provider-requests").read_text()
    assert "container stop" not in requests
    assert "container rm" not in requests
    assert docker.path.exists()


def test_delete_does_not_recreate_inventory_moved_during_review(status_inventory):
    asb, cloud, docker, _ = status_inventory
    directory = docker.root / ".asb"
    with asb.dashboard("-p", str(docker.root), "delete", docker.name) as terminal:
        terminal.wait_for("Review deletion", "▸ Cancel", frame=True)
        moved = directory.rename(docker.root / "moved")
        terminal.send(b"\t")
        terminal.wait_for("▸ Delete", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Error:")
        assert terminal.process.wait(timeout=5) == 1
    assert not directory.exists()
    assert (moved / "machines" / docker.path.name).exists()
    assert "container rm" not in (cloud.parent / "provider-requests").read_text()


def test_delete_rechecks_inventory_after_docker_inspection(status_inventory):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard(
        "-p", str(docker.root), "delete", docker.name, term="dumb"
    ) as terminal:
        terminal.wait_for("Permanently delete stopped")
        (cloud.parent / "replace-inventory-after-inspect").touch()
        terminal.send(b"y\n")
        terminal.wait_for("Inventory identity changed.")
        assert terminal.process.wait(timeout=5) == 1
    assert docker.path.exists()
    assert "container rm" not in (cloud.parent / "provider-requests").read_text()


def test_scripted_delete_rechecks_power_before_stopping(status_inventory):
    asb, cloud, docker, _ = status_inventory
    (cloud.parent / "start-after-inspect").touch()
    code, stdout, stderr = asb("-p", str(docker.root), "delete", docker.id, "--yes")
    assert code == 1, stdout + stderr
    assert "confirm deletion again" in stderr
    requests = (cloud.parent / "provider-requests").read_text()
    assert "container stop" not in requests and "container rm" not in requests
    assert docker.path.exists()


@pytest.mark.parametrize("change", ["external stop", "readiness"])
def test_delete_picker_accepts_reduced_or_unchanged_impact(status_inventory, change):
    asb, cloud, docker, _ = status_inventory
    provider = cloud.parent / "docker-status.json"
    stopped = provider.read_text()
    if change == "external stop":
        info = json.loads(stopped)
        info["State"]["Status"] = "running"
        provider.write_text(json.dumps(info))
    with asb.dashboard("-p", str(docker.root), "delete", "-y") as terminal:
        terminal.wait_for("Delete permanently", "stopped", frame=True)
        terminal.send(b"stopped\x1b[B")
        terminal.wait_for("▸ stopped", frame=True)
        if change == "external stop":
            provider.write_text(stopped)
        else:
            update_readiness(docker, "failed")
        terminal.send(b"\r")
        terminal.wait_for("Deleted stopped", timeout=3)
        assert terminal.process.wait(timeout=5) == 0
    assert "container stop" not in (cloud.parent / "provider-requests").read_text()
    assert json.loads(provider.read_text()) is None
    assert not docker.path.exists()


def test_delete_yes_requires_navigation_even_for_one_machine(ready_hetzner):
    asb, cloud, _, machine_id = ready_hetzner
    record = cloud.parent / ".asb" / "machines" / f"{machine_id}.json"
    with asb.dashboard("-y", group="rm") as terminal:
        frame = terminal.wait_for("Delete permanently", "sandbox", frame=True)
        assert "▸ sandbox" not in frame
        terminal.send(b"\x1b[<65;4;1M")
        after_wheel = terminal.wait_for(
            "sandbox", frame=True, from_byte=len(terminal.output)
        )
        assert "▸ sandbox" not in after_wheel
        terminal.send(b"\r")
        terminal.wait_for("sandbox", frame=True, from_byte=len(terminal.output))
        assert record.exists()
        terminal.send(b"\x1b[B")
        terminal.wait_for("▸ sandbox", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Deleted sandbox")
        assert terminal.process.wait(timeout=5) == 0
        assert b"Review deletion" not in terminal.output
    state = json.loads(cloud.read_text())
    assert state["servers"] == state["firewalls"] == state["primary_ips"] == []
    assert not record.exists()


def test_delete_yes_requires_two_clicks_on_the_same_machine(status_inventory):
    asb, cloud, docker, other = status_inventory
    before = other.path.read_bytes()
    with asb.dashboard("-p", str(docker.root), "rm", "--yes", group="m") as terminal:
        terminal.wait_for("Delete permanently", "stopped", frame=True)
        terminal.click("stopped")
        terminal.wait_for("▸ stopped", "click again", frame=True, timeout=2)
        assert docker.path.exists()
        terminal.click("stopped")
        terminal.wait_for("Deleted stopped")
        assert terminal.process.wait(timeout=5) == 0
    assert other.path.read_bytes() == before
    assert not docker.path.exists()
    assert json.loads((cloud.parent / "docker-status.json").read_text()) is None


def test_delete_yes_drops_buffered_input_and_invalidated_focus(status_inventory):
    import fcntl
    import struct
    import termios

    asb, cloud, docker, _ = status_inventory
    with asb.dashboard("-p", str(docker.root), "delete", "-y") as terminal:
        terminal.wait_for("Delete permanently", frame=True)
        terminal.send(b"stopped\x1b[B\r")
        terminal.wait_for("▸ stopped", frame=True)
        terminal.send(b"\x7f")
        filtered = terminal.wait_for(
            "Filter: stoppe", frame=True, from_byte=len(terminal.output), timeout=2
        )
        assert "▸ stopped" not in filtered
        terminal.send(b"\x1b[B")
        terminal.wait_for("▸ stopped", frame=True)
        fcntl.ioctl(
            terminal.master, termios.TIOCSWINSZ, struct.pack("HHHH", 12, 48, 0, 0)
        )
        resized = terminal.wait_for(
            "Delete permanently", frame=True, from_byte=len(terminal.output)
        )
        assert "▸ stopped" not in resized
        terminal.send(b"\r\x1b[B")
        terminal.wait_for("▸ stopped", frame=True)
        terminal.send(b"R\r")
        refreshed = terminal.wait_for(
            "Delete permanently", frame=True, from_byte=len(terminal.output)
        )
        assert "▸ stopped" not in refreshed
        terminal.send(b"\x1b")
        terminal.wait_for("Filter: ", frame=True, from_byte=len(terminal.output))
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
    assert docker.path.exists()
    assert "container rm" not in (cloud.parent / "provider-requests").read_text()


def test_delete_yes_needs_an_explicit_text_choice(status_inventory):
    asb, cloud, docker, other = status_inventory
    other.path.unlink()
    with asb.dashboard(
        "-p", str(docker.root), "delete", "--yes", term="dumb"
    ) as terminal:
        terminal.send(b"1\n")
        terminal.wait_for(
            "Delete permanently", "1. stopped", "0. Cancel", "Machine:", timeout=2
        )
        terminal.send(b"\n")
        terminal.wait_for("Machine:", from_byte=len(terminal.output))
        assert docker.path.exists()
        terminal.send(b"1\n")
        terminal.wait_for("Deleted stopped")
        assert terminal.process.wait(timeout=5) == 0
    assert not docker.path.exists()
    assert json.loads((cloud.parent / "docker-status.json").read_text()) is None


def test_delete_yes_stops_if_container_disappears_after_selection(status_inventory):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard("-p", str(docker.root), "delete", "-y") as terminal:
        terminal.wait_for("Delete permanently", "stopped", frame=True)
        terminal.send(b"\x1b[B")
        terminal.wait_for("▸ stopped", frame=True)
        (cloud.parent / "docker-status.json").write_text("null")
        terminal.send(b"\r")
        frame = terminal.wait_for("Selection changed", "missing", frame=True)
        assert "▸ stopped" not in frame
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    assert docker.path.exists()
    assert "container rm" not in (cloud.parent / "provider-requests").read_text()


def test_delete_yes_never_transfers_clicks_to_a_reused_name(status_inventory):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard("-p", str(docker.root), "delete", "-y") as terminal:
        terminal.wait_for("Delete permanently", "stopped", frame=True)
        terminal.click("stopped")
        terminal.wait_for("▸ stopped", "click again", frame=True)
        saved = json.loads(docker.path.read_text())
        docker.path.unlink()
        new_id = "f" * 32
        new_path = docker.path.with_name(f"{new_id}.json")
        new_path.write_text(json.dumps({**saved, "id": new_id}))
        terminal.click("stopped")
        terminal.wait_for("Selection changed", frame=True)
        terminal.send(b"\r")
        terminal.wait_for(
            "Selection changed", frame=True, from_byte=len(terminal.output)
        )
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
    assert new_path.exists()
    assert "container rm" not in (cloud.parent / "provider-requests").read_text()


def test_delete_and_preview_share_search_without_skipping_review(status_inventory):
    asb, cloud, docker, _ = status_inventory
    for flags in ([], ["--plan"]):
        with asb.dashboard("-p", str(docker.root), "delete", *flags) as terminal:
            terminal.wait_for("Select a machine", "Filter:", frame=True, timeout=2)
            terminal.send(b"stopped")
            terminal.wait_for("Filter: stopped", "▸ stopped", frame=True)
            terminal.send(b"\r")
            if flags:
                terminal.wait_for("Preview only.", docker.id)
            else:
                terminal.wait_for("Review deletion", "▸ Cancel", frame=True)
                terminal.send(b"\r")
                terminal.wait_for("Cancelled.")
            assert terminal.process.wait(timeout=5) == 0
    assert docker.path.exists()
    assert "container rm" not in (cloud.parent / "provider-requests").read_text()


def test_delete_yes_rechecks_machine_name_and_inventory_identity(status_inventory):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard("-p", str(docker.root), "delete", "-y") as terminal:
        terminal.wait_for("Delete permanently", "stopped", frame=True)
        terminal.send(b"\x1b[B")
        terminal.wait_for("▸ stopped", frame=True)
        saved = json.loads(docker.path.read_text())
        docker.path.write_text(json.dumps({**saved, "name": "new-name"}))
        terminal.send(b"\r")
        terminal.wait_for("Selection changed", "new-name", frame=True, timeout=2)
        terminal.send(b"\x1b[B")
        terminal.wait_for("▸ new-name", frame=True)
        (docker.root / ".asb" / "inventory.json").write_text(
            json.dumps({"id": "e" * 32})
        )
        terminal.send(b"\r")
        terminal.wait_for("Inventory identity changed.")
        assert terminal.process.wait(timeout=5) == 1
    assert docker.path.exists()
    assert "container rm" not in (cloud.parent / "provider-requests").read_text()


def test_delete_yes_can_remove_verified_machine_beside_unreadable_record(
    status_inventory,
):
    asb, cloud, docker, other = status_inventory
    other.path.write_text("invalid")
    with asb.dashboard("-p", str(docker.root), "delete", "-y") as terminal:
        terminal.wait_for("Could not check 1", "Delete permanently", frame=True)
        terminal.send(b"\x1b[B")
        terminal.wait_for("▸ stopped", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Deleted stopped")
        assert terminal.process.wait(timeout=5) == 0
    assert not docker.path.exists()
    assert other.path.read_text() == "invalid"
    assert json.loads((cloud.parent / "docker-status.json").read_text()) is None


def test_delete_yes_one_click_then_enter_and_interrupt_preserves_target(
    status_inventory,
):
    import signal

    asb, cloud, docker, _ = status_inventory
    with asb.dashboard("-p", str(docker.root), "delete", "-y") as terminal:
        terminal.wait_for("Delete permanently", "stopped", frame=True)
        terminal.click("stopped")
        terminal.wait_for("▸ stopped", "click again", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Move then Enter", frame=True, from_byte=len(terminal.output))
        terminal.process.send_signal(signal.SIGINT)
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    assert docker.path.exists()
    assert "container rm" not in (cloud.parent / "provider-requests").read_text()


def test_delete_yes_blocks_ambiguous_names_until_resize(status_inventory):
    import termios

    asb, cloud, docker, other = status_inventory
    prefix = "agent-for-distributed-development-build-"
    for record, suffix in ((docker, "dev"), (other, "prod")):
        data = json.loads(record.path.read_text())
        record.path.write_text(json.dumps({**data, "name": prefix + suffix}))
    with asb.dashboard(
        "-p", str(docker.root), "rm", "-y", width=32, height=16
    ) as terminal:
        terminal.wait_for("Resize terminal", frame=True, timeout=2)
        for _ in range(2):
            start = len(terminal.output)
            terminal.click("Resize terminal")
            terminal.wait_for("Resize terminal", frame=True, from_byte=start)
        terminal.send(b"\x1b[B\r")
        terminal.wait_for("Resize terminal", frame=True, from_byte=len(terminal.output))
        termios.tcsetwinsize(terminal.master, (16, 130))
        terminal.wait_for(prefix + "dev", frame=True)
        terminal.send(b"A")
        frame = terminal.wait_for(prefix + "dev", prefix + "prod", frame=True)
        assert "▸ " + prefix not in frame
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
    assert docker.path.exists() and other.path.exists()
    assert "container rm" not in (cloud.parent / "provider-requests").read_text()


def test_delete_review_ignores_enter_buffered_with_tab(status_inventory):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard(
        "-p",
        str(docker.root),
        "delete",
        docker.name,
        width=80,
        height=18,
        mouse=False,
        prior_output=b"previous result\n$ asb rm stopped\n",
    ) as terminal:
        terminal.wait_for("▸ Cancel", "Container files", "Attached volumes", frame=True)
        terminal.send(b"\t\r")
        terminal.wait_for("▸ Delete", "Press Enter to confirm", frame=True)
        assert b"\x1b[?2004h" in terminal.output
        start = len(terminal.output)
        terminal.send(b"\x1b[200~\r\x1b[201~")
        terminal.wait_for("▸ Delete", frame=True, from_byte=start)
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
        terminal.drain()
        assert b"\x1b[?2004l" in terminal.output
        assert (
            terminal.scrollback().strip()
            == "previous result\n$ asb rm stopped\nCancelled."
        )
    assert docker.path.exists()
    assert "container rm" not in (cloud.parent / "provider-requests").read_text()


def test_short_delete_review_keeps_effects_and_hit_targets_together(status_inventory):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard(
        "-p",
        str(docker.root),
        "delete",
        docker.name,
        width=80,
        height=12,
        prior_output=b"previous result\n$ asb rm stopped\n",
    ) as terminal:
        terminal.wait_for("▸ Cancel", "Container files", "Attached volumes", frame=True)
        terminal.click("Delete")
        terminal.wait_for("▸ Delete", "click again", frame=True)
        start = len(terminal.output)
        terminal.click("Container files")
        terminal.wait_for(
            "Container files", "Attached volumes", frame=True, from_byte=start
        )
        assert docker.path.exists()
        terminal.click("Cancel")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    assert docker.path.exists()
    assert "container rm" not in (cloud.parent / "provider-requests").read_text()


def test_text_delete_ignores_approval_sent_before_review(status_inventory):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard(
        "-p", str(docker.root), "delete", docker.name, term="dumb"
    ) as terminal:
        terminal.send(b"y\n")
        terminal.wait_for("Permanently delete stopped", "[y/N]")
        terminal.send(b"n\n")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    assert docker.path.exists()
    assert "container rm" not in (cloud.parent / "provider-requests").read_text()
