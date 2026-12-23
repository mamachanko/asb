import json
from pathlib import Path

import pytest
from terminal_fixtures import recovery_id


def test_missing_signal_cli_leaves_machine_ready(ready_hetzner):
    asb, cloud, _, machine_id = ready_hetzner
    record = cloud.parent / ".asb/machines" / f"{machine_id}.json"
    before = record.read_bytes()
    code, stdout, stderr = asb("signal-link", "sandbox")
    assert code == 1 and stdout == ""
    assert "signal-cli" in stderr and "agent" in stderr
    assert record.read_bytes() == before


def install_signal_cli(home):
    binary = home / ".local/bin/signal-cli"
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes((Path(__file__).parent / "fixtures/signal-cli").read_bytes())
    binary.chmod(0o700)


def test_old_signal_cli_is_rejected_before_phone_approval(ready_hetzner):
    asb, cloud, _, machine_id = ready_hetzner
    home = cloud.parent
    install_signal_cli(home)
    (home / "old-version").touch()
    with asb.dashboard("signal-link", machine_id) as terminal:
        output = terminal.wait_for("signal-cli", "0.14.11", timeout=4)
        assert terminal.process.wait(timeout=5) == 1
        assert "█" not in output
    with asb.dashboard("signal-link") as terminal:
        terminal.wait_for("No machine", "signal-cli", frame=True)
        terminal.send(b"A")
        terminal.wait_for("sandbox", "0.14.11", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert not (home / "phone-device").exists()
    assert not (home / ".asb/signal").exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_manual_profile_is_not_opened_by_the_client(ready_hetzner, legacy):
    asb, cloud, _, machine_id = ready_hetzner
    home = cloud.parent
    install_signal_cli(home)
    data = home / ".local/share/signal-cli/data"
    data.mkdir(parents=True)
    if legacy:
        (data / "+12025550123").write_text('{"registered":true}')
    else:
        (data / "accounts.json").write_text('{"accounts":[{"path":"100001"}]}')
    code, stdout, stderr = asb("signal-link", machine_id)
    assert code == 1 and not stdout and "existing Signal account" in stderr
    assert not (home / "opened-profile").exists()


def test_manual_signal_account_is_left_alone(ready_hetzner):
    asb, cloud, _, machine_id = ready_hetzner
    install_signal_cli(cloud.parent)
    device = cloud.parent / "phone-device"
    device.write_text("Personal")
    with asb.dashboard("signal-link", machine_id, group="m") as terminal:
        terminal.wait_for("existing Signal account", "cannot verify")
        assert terminal.process.wait(timeout=5) == 1
        assert b"+12025550123" not in terminal.output
    assert device.read_text() == "Personal"
    assert not (cloud.parent / ".asb/signal").exists()


def decode_qr(output):
    import zxingcpp

    pixels = bytearray()
    for line in output.splitlines():
        if line and set(line) <= set(" ▀▄█"):
            for black in ("▀█", "▄█"):
                row = bytes(0 if ch in black else 255 for ch in line for _ in range(4))
                pixels.extend(row * 4)
    image = memoryview(pixels).cast("B", shape=(len(pixels) // len(row), len(row)))
    return zxingcpp.read_barcode(image).text


def test_link_device_in_terminal(ready_hetzner):
    asb, cloud, _, machine_id = ready_hetzner
    install_signal_cli(cloud.parent)
    with asb.dashboard("signal-link", "sandbox", height=45) as terminal:
        output = terminal.wait_for(
            "bot phone", "send and receive", "Signal device linked"
        )
        assert terminal.process.wait(timeout=5) == 0
    assert (
        decode_qr(output) == "sgnl://linkdevice?uuid=simulated-bot&pub_key=mock-secret"
    )
    label = (cloud.parent / "phone-device").read_text()
    assert label.startswith("ASB · sandbox · ") and label in output
    receipt = json.loads(
        (cloud.parent / ".asb/signal" / f"{machine_id}.json").read_text()
    )
    assert receipt["device_name"] == label
    assert receipt["machine_id"] == machine_id
    for secret in (
        "sgnl://",
        "mock-secret",
        "simulated-guest-credential",
        "+12025550123",
    ):
        assert secret not in output and secret not in str(receipt)


def test_reuse_only_the_verified_signal_device(ready_hetzner):
    asb, cloud, _, machine_id = ready_hetzner
    install_signal_cli(cloud.parent)
    with asb.dashboard("signal-link", "sandbox") as terminal:
        terminal.wait_for("Signal device linked")
        assert terminal.process.wait(timeout=5) == 0
    device = cloud.parent / "phone-device"
    label = device.read_text()
    code, stdout, stderr = asb("signal-link", machine_id)
    assert code == 0, stderr
    assert label in stdout and "█" not in stdout

    receipt = cloud.parent / ".local/state/asb/signal.json"
    original = receipt.read_bytes()
    receipt.write_text(json.dumps({**json.loads(original), "device_id": 2.0}))
    code, stdout, stderr = asb("signal-link", machine_id)
    assert code == 1 and not stdout and label in stderr
    receipt.write_bytes(original)

    # A different guest device can still see the original in the bot's device list.
    account = cloud.parent / ".local/share/signal-cli/data/100001"
    account.write_text(json.dumps({**json.loads(account.read_text()), "deviceId": 3}))
    code, stdout, stderr = asb("signal-link", machine_id)
    assert code == 1 and stdout == "" and "cannot verify" in stderr
    assert device.read_text() == label

    # A new phone approval with the same label and ACI is still another device.
    (cloud.parent / "relinked").touch()
    code, stdout, stderr = asb("signal-link", machine_id)
    assert code == 1 and not stdout and label in stderr
    assert device.read_text() == label


@pytest.mark.parametrize("partial", [False, True])
def test_cancel_closes_pending_attempt(ready_hetzner, partial):
    import signal
    import time

    asb, cloud, _, machine_id = ready_hetzner
    home = cloud.parent
    install_signal_cli(home)
    (home / "defer-scan").touch()
    if partial:
        (home / "partial-reply").touch()
    record = home / ".asb/machines" / f"{machine_id}.json"
    before = record.read_bytes()
    with asb.dashboard("signal-link", "sandbox") as terminal:
        terminal.wait_for("Ctrl+C", "█")
        for _ in range(50):
            if (home / "phone-waiting").exists():
                break
            time.sleep(0.05)
        assert (home / "phone-waiting").exists()
        terminal.process.send_signal(signal.SIGINT)
        terminal.wait_for("Cancelled.", timeout=6)
        assert terminal.process.wait(timeout=6) == 0
    assert record.read_bytes() == before
    assert not (home / "phone-waiting").exists()
    assert not (home / "phone-device").exists()


def test_start_consent_does_not_transfer_to_replacement(
    status_inventory, replace_target
):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard(
        "--project", str(docker.root), "signal-link", docker.name
    ) as terminal:
        terminal.wait_for(
            "Start stopped and link Signal?", "▸ Cancel", frame=True, timeout=3
        )
        replace_target(docker)
        terminal.click("Start and connect")
        terminal.wait_for("changed")
        assert terminal.process.wait(timeout=5) == 1
    requests = (cloud.parent / "provider-requests").read_text()
    assert "container start" not in requests and " exec" not in requests


@pytest.mark.parametrize("problem", ["bad-link", "oversized-link"])
def test_incompatible_cli_cannot_display_untrusted_data(ready_hetzner, problem):
    asb, cloud, _, machine_id = ready_hetzner
    install_signal_cli(cloud.parent)
    (cloud.parent / problem).touch()
    with asb.dashboard("signal-link", machine_id) as terminal:
        terminal.wait_for("signal-cli", "JSON-RPC", timeout=4)
        assert terminal.process.wait(timeout=5) == 1
        assert "█" not in terminal.output.decode() and b"private" not in terminal.output
    assert not (cloud.parent / ".asb/signal").exists()


def test_expired_code_is_replaced_after_checking_for_approval(ready_hetzner):
    asb, cloud, _, machine_id = ready_hetzner
    home = cloud.parent
    install_signal_cli(home)
    (home / "expire-scan").touch()
    with asb.dashboard("signal-link", machine_id, height=45) as terminal:
        output = terminal.wait_for("Signal device linked")
        assert terminal.process.wait(timeout=5) == 0
    assert "mock-secret" not in output
    assert decode_qr(output.split("Device:")[-1]) == (
        "sgnl://linkdevice?uuid=refreshed-bot&pub_key=mock-secret"
    )
    assert (home / "phone-device").read_text() in output


def test_late_approval_after_disconnect_resumes_without_another_scan(ready_hetzner):
    import time

    asb, cloud, _, machine_id = ready_hetzner
    home = cloud.parent
    install_signal_cli(home)
    pause = home / "defer-scan"
    pause.touch()
    with asb.dashboard("signal-link", "sandbox") as terminal:
        output = terminal.wait_for("Ctrl+C", "█")
        terminal.process.kill()
        terminal.process.wait(timeout=5)
        time.sleep(0.1)
        pause.unlink()
    code, stdout, stderr = asb("signal-link", machine_id)
    assert code == 0, stderr
    name = (home / "phone-device").read_text()
    assert name in output and name in stdout and "█" not in stdout
    assert "mock-secret" not in stdout + stderr


def test_disconnect_during_initial_sync_recovers_approved_device(ready_hetzner):
    import time

    asb, cloud, _, machine_id = ready_hetzner
    home = cloud.parent
    install_signal_cli(home)
    (home / "slow-sync").touch()
    with asb.dashboard("signal-link", "sandbox") as terminal:
        output = terminal.wait_for("Ctrl+C", "█")
        profile = home / ".local/share/signal-cli/data/100001"
        for _ in range(50):
            if profile.exists():
                break
            time.sleep(0.02)
        assert profile.exists()
        terminal.process.kill()
        terminal.process.wait(timeout=5)
    for _ in range(10):
        code, stdout, stderr = asb("signal-link", machine_id)
        if "still running" not in stderr:
            break
        time.sleep(0.3)
    assert code == 0, stderr
    name = (home / "phone-device").read_text()
    assert name in output and name in stdout and "█" not in stdout


def test_disconnect_after_approval_identifies_device_and_recovers(ready_hetzner):
    asb, cloud, _, machine_id = ready_hetzner
    home = cloud.parent
    install_signal_cli(home)
    (home / "disconnect-after-approval").touch()
    with asb.dashboard("signal-link", "sandbox") as terminal:
        output = terminal.wait_for("Linked devices", "check", "again", timeout=4)
        assert terminal.process.wait(timeout=5) == 1
    name = (home / "phone-device").read_text()
    assert name in output and "mock-secret" not in output
    assert f"-m asb machine --project {home} signal-link {recovery_id(home)}" in output
    with asb.dashboard("signal-link", machine_id) as terminal:
        output = terminal.wait_for("Signal device linked", name)
        assert terminal.process.wait(timeout=5) == 0
    assert "█" not in output and "mock-secret" not in output


def test_disconnect_before_approval_prevents_overlapping_retries(ready_hetzner):
    import shutil
    import time

    asb, cloud, _, machine_id = ready_hetzner
    home = cloud.parent
    install_signal_cli(home)
    (home / "defer-scan").touch()
    with asb.dashboard("signal-link", "sandbox") as terminal:
        output = terminal.wait_for("Ctrl+C", "█")
        # A second checkout has the same guest but a separate local lock.
        other = home / "other"
        shutil.copytree(home / ".asb", other / ".asb")
        code, stdout, stderr = asb("--project", str(other), "signal-link", machine_id)
        assert code == 1 and not stdout and "still running" in stderr
        terminal.process.kill()
        terminal.process.wait(timeout=5)
    for _ in range(60):
        if not (home / "phone-waiting").exists():
            break
        time.sleep(0.05)
    assert not (home / "phone-waiting").exists()
    association = home / ".asb/signal" / f"{machine_id}.json"
    before = association.read_bytes()
    label = json.loads(before)["device_name"]
    assert label in output
    with asb.dashboard("signal-link", machine_id) as terminal:
        retry = terminal.wait_for("cannot verify", label, "Linked devices", timeout=4)
        assert terminal.process.wait(timeout=5) == 1
        assert "█" not in retry and "mock-secret" not in retry
    assert association.read_bytes() == before and not (home / "phone-device").exists()


def test_revoked_device_is_not_relinked(ready_hetzner):
    asb, cloud, _, machine_id = ready_hetzner
    home = cloud.parent
    install_signal_cli(home)
    with asb.dashboard("signal-link", "sandbox") as terminal:
        terminal.wait_for("Signal device linked")
        assert terminal.process.wait(timeout=5) == 0
    device = home / "phone-device"
    label = device.read_text()
    device.unlink()
    profile = home / ".local/share/signal-cli/data/100001"
    profile.write_text(
        json.dumps({**json.loads(profile.read_text()), "registered": False})
    )
    before = profile.read_bytes()
    with asb.dashboard("signal-link", machine_id) as terminal:
        retry = terminal.wait_for("revoked", label, "Linked devices", timeout=4)
        assert terminal.process.wait(timeout=5) == 1
        assert "█" not in retry and "mock-secret" not in retry
    assert not device.exists() and profile.read_bytes() == before


def test_mismatched_account_never_becomes_an_association(ready_hetzner):
    asb, cloud, _, machine_id = ready_hetzner
    home = cloud.parent
    install_signal_cli(home)
    (home / "mismatched-account").touch()
    with asb.dashboard("signal-link", "sandbox") as terminal:
        output = terminal.wait_for("mismatch", "Remove", "Linked devices", timeout=4)
        assert terminal.process.wait(timeout=5) == 1
    device = home / "phone-device"
    label = device.read_text()
    assert label in output and "+12025550123" not in output
    profile = home / ".local/share/signal-cli/data/100001"
    before = profile.read_bytes()
    code, stdout, stderr = asb("signal-link", machine_id)
    assert code == 1 and not stdout and label in stderr
    association = home / ".asb/signal" / f"{machine_id}.json"
    assert json.loads(association.read_text())["account_id"] is None
    assert device.read_text() == label and profile.read_bytes() == before


def test_full_device_list_requires_operator_to_free_a_slot(ready_hetzner):
    asb, cloud, _, _ = ready_hetzner
    home = cloud.parent
    install_signal_cli(home)
    full = home / "full-device-list"
    full.write_text("Personal desktop")
    with asb.dashboard("signal-link", "sandbox") as terminal:
        output = terminal.wait_for(
            "limit", "bot phone", "Linked devices", "Retry", timeout=4
        )
        assert not (home / "phone-device").exists()
        assert full.read_text() == "Personal desktop"
        full.unlink()
        terminal.send(b"y\n")
        result = terminal.wait_for("Signal device linked")
        assert terminal.process.wait(timeout=5) == 0
    assert (home / "phone-device").read_text() in result
    assert "mock-secret" not in output + result


def test_late_approval_cannot_attach_to_a_replacement(ready_hetzner, replace_target):
    from asb.machine import Inventory

    asb, cloud, _, machine_id = ready_hetzner
    home = cloud.parent
    install_signal_cli(home)
    pause = home / "defer-scan"
    pause.touch()
    with asb.dashboard("signal-link", "sandbox") as terminal:
        terminal.wait_for("Ctrl+C", "█")
        replace_target(Inventory(home).resolve(machine_id))
        pause.unlink()
        error = terminal.wait_for(
            "changed", "Linked devices", from_byte=len(terminal.output), timeout=4
        )
        assert terminal.process.wait(timeout=5) == 1
        assert (home / "phone-device").read_text() in error
    [association] = (home / ".asb/signal").glob("*.json")
    assert association.stem == machine_id
    assert json.loads(association.read_text())["account_id"] is None


def test_expiry_with_an_unverified_account_stops_before_refresh(ready_hetzner):
    asb, cloud, _, machine_id = ready_hetzner
    home = cloud.parent
    install_signal_cli(home)
    (home / "expire-scan").touch()
    pause = home / "defer-scan"
    pause.touch()
    with asb.dashboard("signal-link", "sandbox") as terminal:
        terminal.wait_for("Ctrl+C", "█")
        start = len(terminal.output)
        association = home / ".asb/signal" / f"{machine_id}.json"
        name = json.loads(association.read_text())["device_name"]
        device = home / "phone-device"
        device.write_text(name)
        pause.unlink()
        error = terminal.wait_for(
            "cannot verify", "Linked devices", name, from_byte=start, timeout=4
        )
        assert terminal.process.wait(timeout=5) == 1
        assert "█" not in error
    assert device.read_text() == name
    assert json.loads(association.read_text())["account_id"] is None
