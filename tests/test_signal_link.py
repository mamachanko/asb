import json
from pathlib import Path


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

    # A different guest device can still see the original in the bot's device list.
    account = cloud.parent / ".local/share/signal-cli/data/100001"
    account.write_text(json.dumps({**json.loads(account.read_text()), "deviceId": 3}))
    code, stdout, stderr = asb("signal-link", machine_id)
    assert code == 1 and stdout == "" and "cannot verify" in stderr
    assert device.read_text() == label


def test_cancel_closes_pending_attempt(ready_hetzner):
    import signal
    import time

    asb, cloud, _, machine_id = ready_hetzner
    home = cloud.parent
    install_signal_cli(home)
    (home / "defer-scan").touch()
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


def test_incompatible_cli_cannot_display_untrusted_data(ready_hetzner):
    asb, cloud, _, machine_id = ready_hetzner
    install_signal_cli(cloud.parent)
    (cloud.parent / "bad-link").touch()
    with asb.dashboard("signal-link", machine_id) as terminal:
        terminal.wait_for("signal-cli", "JSON-RPC", timeout=4)
        assert terminal.process.wait(timeout=5) == 1
        assert "█" not in terminal.output.decode() and b"private" not in terminal.output
    assert not (cloud.parent / ".asb/signal").exists()
