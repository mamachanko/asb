import json

import pytest
from terminal_fixtures import recovery_id
from test_signal_link import install_signal_cli


@pytest.fixture
def linked_machine(ready_hetzner):
    asb, cloud, guest, machine_id = ready_hetzner
    install_signal_cli(cloud.parent)
    with asb.dashboard("signal-link", "sandbox") as terminal:
        terminal.wait_for("Signal device linked")
        assert terminal.process.wait(timeout=5) == 0
    device = (cloud.parent / "phone-device").read_text()
    return asb, cloud, guest, machine_id, device


def test_delete_shows_saved_device_without_contacting_guest(linked_machine):
    asb, cloud, guest, machine_id, label = linked_machine
    guest.write_text(
        json.dumps({**json.loads(guest.read_text()), "mode": "scan-timeout"})
    )
    before = guest.read_bytes()
    with asb.dashboard("delete", "sandbox") as terminal:
        terminal.wait_for("Review deletion", "▸ Cancel", frame=True)
        terminal.send(b"\t")
        terminal.wait_for("▸ Delete", frame=True)
        terminal.send(b"\r")
        output = terminal.wait_for("Deleted sandbox.")
        assert terminal.process.wait(timeout=5) == 0
    assert label in output and "Signal → Settings → Linked devices" in output
    assert "Remove" in output and "bot phone" in output
    resources = json.loads(cloud.read_text())
    assert (
        resources["servers"] == resources["primary_ips"] == resources["firewalls"] == []
    )
    assert not (cloud.parent / ".asb/machines" / f"{machine_id}.json").exists()
    assert guest.read_bytes() == before
    assert (cloud.parent / "phone-device").read_text() == label


def test_cleanup_lists_only_deleted_machines_even_after_last_delete(linked_machine):
    asb, cloud, _, machine_id, label = linked_machine
    target = recovery_id(cloud.parent)
    saved = cloud.parent / ".asb/signal" / f"{machine_id}.json"
    before = saved.read_bytes()
    code, stdout, stderr = asb("delete", "sandbox", "--plan")
    assert code == 0 and "Preview only" in stdout, stderr
    with asb.dashboard("delete", "sandbox") as terminal:
        terminal.wait_for("Review deletion", "▸ Cancel", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    code, stdout, stderr = asb("signal-cleanup")
    assert code == 0 and "No pending" in stdout and label not in stdout, stderr
    assert saved.read_bytes() == before

    code, stdout, stderr = asb("delete", target, "--yes")
    assert code == 0 and "signal-cleanup" in stdout and label in stdout, stderr
    code, stdout, stderr = asb("signal-cleanup", token="")
    assert code == 0 and stdout.count(label) == 1 and target in stdout, stderr
    assert "Linked devices" in stdout
    assert json.loads(before)["account_id"] not in stdout + stderr


@pytest.mark.parametrize("term", ["xterm-256color", "dumb"])
def test_confirm_one_device_after_machine_name_reuse(linked_machine, term):
    asb, cloud, guest, old_id, first = linked_machine
    home = cloud.parent
    assert asb("delete", old_id, "--yes")[0] == 0
    (home / ".local").rename(home / "old-guest")
    (home / "phone-device").rename(home / "first-device")
    code, transcript, _ = asb(
        "create", "--backend", "hetzner", "--name", "sandbox", answers="\ny\n"
    )
    assert code == 0, transcript
    second_id = recovery_id(home)
    install_signal_cli(home)
    with asb.dashboard("signal-link", "sandbox") as terminal:
        terminal.wait_for("Signal device linked")
        assert terminal.process.wait(timeout=5) == 0
    second = (home / "phone-device").read_text()
    assert second != first
    code, stdout, stderr = asb("delete", old_id, "--yes")
    assert code == 0 and "already absent" in stdout and second not in stdout, stderr
    code, stdout, stderr = asb("signal-cleanup")
    assert code == 0 and stdout.count(first) == 1 and second not in stdout, stderr
    code, stdout, stderr = asb("delete", second_id, "--yes")
    assert code == 0 and second in stdout and first not in stdout, stderr
    before = guest.read_bytes()
    if term == "dumb":
        with asb.dashboard("signal-cleanup", term=term) as terminal:
            terminal.wait_for("0. Cancel", first, second)
            terminal.send(b"0\n")
            assert terminal.process.wait(timeout=5) == 0
    with asb.dashboard("signal-cleanup", term=term) as terminal:
        if term == "dumb":
            output = terminal.wait_for("0. Cancel", first, second)
            terminal.send(b"1\n" if f"1. {first}" in output else b"2\n")
        else:
            terminal.wait_for("Select", first, second, frame=True, timeout=3)
            terminal.click(first)
        terminal.wait_for("Linked devices", first, "[y/N]")
        terminal.send(b"y\n")
        terminal.wait_for("You confirmed", "ASB did not verify")
        assert terminal.process.wait(timeout=5) == 0
    code, stdout, stderr = asb("signal-cleanup")
    assert code == 0 and first not in stdout and stdout.count(second) == 1, stderr
    assert guest.read_bytes() == before
    assert (home / "phone-device").read_text() == second


def test_uncertain_approval_survives_interrupted_delete_and_retry(ready_hetzner):
    asb, cloud, guest, machine_id = ready_hetzner
    home = cloud.parent
    install_signal_cli(home)
    (home / "disconnect-after-approval").touch()
    with asb.dashboard("signal-link", "sandbox") as terminal:
        terminal.wait_for("Linked devices", "check")
        assert terminal.process.wait(timeout=5) == 1
    device = (home / "phone-device").read_text()
    before = guest.read_bytes()
    target = recovery_id(home)
    cloud.write_text(
        json.dumps({**json.loads(cloud.read_text()), "mode": "timeout-destroy"})
    )
    code, stdout, stderr = asb("delete", target, "--yes")
    assert code == 1 and "Record preserved" in stderr
    assert device not in stdout
    assert not json.loads(cloud.read_text())["servers"]
    cloud.write_text(json.dumps({**json.loads(cloud.read_text()), "mode": "success"}))
    code, stdout, stderr = asb("delete", target, "--yes")
    assert code == 0 and device in stdout and "Link unconfirmed" in stdout, stderr
    code, stdout, stderr = asb("delete", machine_id, "--yes")
    assert code == 0 and "already absent" in stdout and device in stdout, stderr
    code, stdout, stderr = asb("signal-cleanup")
    assert code == 0 and stdout.count(device) == 1 and "Link unconfirmed" in stdout
    assert target in stdout and guest.read_bytes() == before


def test_last_machine_hint_and_confirmation_stay_in_original_inventory(linked_machine):
    asb, cloud, _, machine_id, label = linked_machine
    assert asb("delete", machine_id, "--yes")[0] == 0
    code, stdout, stderr = asb("ls")
    assert code == 0 and "No machines" in stdout and "signal-cleanup" in stdout, stderr
    assert asb("ls", "--ids") == (0, "", "")
    identity = cloud.parent / ".asb/inventory.json"
    original = identity.read_bytes()
    with asb.dashboard("signal-cleanup", term="dumb") as terminal:
        terminal.wait_for(f"1. {label}", "0. Cancel")
        terminal.send(b"1\n")
        terminal.wait_for(label, "[y/N]")
        identity.write_text(json.dumps({"id": "b" * 32, "version": 1}))
        terminal.send(b"y\n")
        terminal.wait_for("changed")
        assert terminal.process.wait(timeout=5) == 1
    identity.write_bytes(original)
    with asb.dashboard("signal-cleanup", term="dumb") as terminal:
        terminal.wait_for(f"1. {label}", "0. Cancel")
        terminal.send(b"1\n")
        terminal.wait_for(label, "[y/N]")
        terminal.send(b"\n")
        assert terminal.process.wait(timeout=5) == 0
    assert label in asb("signal-cleanup")[1]
