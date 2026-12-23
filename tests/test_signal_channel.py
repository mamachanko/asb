import json
import subprocess
import sys

import pytest
from terminal_fixtures import recovery_id
from test_signal_link import install_signal_cli


@pytest.fixture
def signal_machine(ready_hetzner):
    asb, cloud, guest, machine_id = ready_hetzner
    guest.write_text(
        json.dumps({**json.loads(guest.read_text()), "fresh_openclaw": True})
    )
    home = cloud.parent
    install_signal_cli(home)

    def link():
        with asb.dashboard("signal-link", "sandbox", height=45) as terminal:
            terminal.wait_for("Signal device linked", timeout=10)
            assert terminal.process.wait(timeout=10) == 0
            terminal.drain()
            return terminal.output.decode()

    def install(*, resume=False, fail=False):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "asb",
                "oc",
                "install",
                machine_id,
                *(["--resume"] if resume else ["--version", "2026.12.17"]),
            ],
            cwd=home,
            env=asb.environment,
            capture_output=True,
            text=True,
            timeout=20,
        )
        if fail:
            assert result.returncode == 1 and "exited with 7" in result.stderr
            return result.stderr
        assert result.returncode == 0, result.stderr
        assert "OpenClaw gateway is ready" in result.stdout
        assert len(result.stdout.splitlines()) == 1
        return result.stderr

    return home, asb, install, link


def test_gateway_recovery_connects_signal_without_another_scan(signal_machine):
    home, _, install, link = signal_machine
    link()
    label = (home / "phone-device").read_text()
    failure = home / "fail-start"
    failure.touch()
    install(fail=True)
    failure.unlink()
    output = install(resume=True)
    assert label in output and "Signal channel connected" in output
    assert "█" not in output and "\x1b" not in output


def test_slow_steps_show_progress_until_scan_and_channel_result(signal_machine):
    home, asb, install, _ = signal_machine
    asb.environment.pop("CI", None)
    install()
    (home / "slow-verification").touch()
    (home / "signal-starting").touch()
    with asb.dashboard("signal-link", "sandbox", height=45) as terminal:
        output = terminal.wait_for("Signal channel connected", timeout=10)
        before, after = output.split("Scan the QR below.")
        assert "Checking the Signal device" in before and "0:01" in before
        assert "Checking the Signal device" not in after
        assert "Connecting the Signal channel" in after
        assert terminal.process.wait(timeout=5) == 0
    code, stdout, stderr = asb("signal-link", "sandbox")
    assert code == 0 and "\x1b" not in stdout + stderr


def test_link_without_openclaw_defers_channel(signal_machine):
    home, _, _, link = signal_machine
    assert "Install OpenClaw" in link()
    assert not (home / ".openclaw").exists()


@pytest.mark.parametrize("link_first", [False, True])
def test_second_command_connects_signal_without_changing_access(
    signal_machine, link_first
):
    home, _, install, link = signal_machine
    first, second = (link, install) if link_first else (install, link)
    assert "Signal channel connected" not in first()
    config = home / ".openclaw/openclaw.json"
    access = {
        "dmPolicy": "pairing",
        "allowFrom": ["+12025550144"],
        "groupPolicy": "disabled",
    }
    rules = {
        "commands": {"ownerAllowFrom": ["signal:+12025550145"]},
        "bindings": [{"agentId": "main", "match": {"channel": "signal"}}],
        "tools": {"profile": "messaging"},
    }
    if not link_first:
        original = json.loads(config.read_text())
        config.write_text(
            json.dumps({**original, **rules, "channels": {"signal": access}})
        )
    (home / "signal-starting").touch()
    output = second()
    assert (
        "Signal channel connected" in output
        and "pairing" in output
        and "model" in output
    )
    assert "guest-local-secret" not in output and "+12025550123" not in output
    state = json.loads(config.read_text())
    assert state["channels"]["signal"] == {
        **({} if link_first else access),
        "enabled": True,
        "account": "+12025550123",
        "transport": {
            "kind": "managed-native",
            "cliPath": str(home / ".local/bin/signal-cli"),
            "httpHost": "127.0.0.1",
            "httpPort": 8080,
        },
    }
    if not link_first:
        assert {k: state[k] for k in rules} == rules
    assert (home / "signal-plugin").read_text() == "enabled"


@pytest.mark.parametrize(
    "custom",
    [
        {"transport": {"kind": "external-native", "url": "https://operator.invalid"}},
        {"account": "+12025550999"},
        {"accounts": {"personal": {"account": "+12025550999"}}},
        {"enabled": False},
    ],
)
def test_custom_channel_is_left_untouched(signal_machine, custom):
    home, _, install, link = signal_machine
    install()
    config = home / ".openclaw/openclaw.json"
    original = json.loads(config.read_text())
    config.write_text(json.dumps({**original, "channels": {"signal": custom}}))
    before = config.read_bytes()
    output = link()
    assert "Signal channel unchanged" in output and "custom" in output
    if "account" in custom:
        assert (
            "Linked devices" in output
            and "Remove " + (home / "phone-device").read_text() in output
        )
        assert "+12025550999" not in output
    assert config.read_bytes() == before
    assert not (home / "signal-plugin").exists()


@pytest.mark.parametrize("link_first", [False, True])
def test_retry_command_identifies_original_inventory_and_machine(
    signal_machine, link_first
):
    home, _, install, link = signal_machine
    first, second = (link, install) if link_first else (install, link)
    first()
    (home / "failed-signal-install").touch()
    output = second()
    assert f"-m asb machine --project {home} signal-link {recovery_id(home)}" in output


def test_retry_enables_plugin_after_partial_install_without_relinking(signal_machine):
    home, asb, install, link = signal_machine
    install()
    (home / "failed-signal-install").touch()
    output = link()
    assert "Signal channel" in output and "plugin" in output and "signal-link" in output
    assert "guest-local-secret" not in output
    label = (home / "phone-device").read_text()
    code, stdout, stderr = asb("signal-link", "sandbox")
    assert code == 0 and label in stdout and "█" not in stdout
    assert "Signal channel connected" in stderr
    assert (home / "signal-plugin").read_text() == "enabled"


def test_retry_starts_failed_managed_channel_without_relinking(signal_machine):
    home, asb, install, link = signal_machine
    install()
    failure = home / "failed-signal-start"
    failure.touch()
    assert "Signal channel not verified" in link()
    label = (home / "phone-device").read_text()
    failure.unlink()
    code, stdout, stderr = asb("signal-link", "sandbox")
    assert code == 0 and label in stdout and "█" not in stdout
    assert "Signal channel connected" in stderr
    assert (home / "signal-plugin").read_text() == "enabled"


def test_retry_verifies_managed_daemon_even_if_only_the_probe_passed(signal_machine):
    home, asb, install, link = signal_machine
    install()
    (home / "disconnected-signal").touch()
    output = link()
    assert "Signal channel not verified" in output and "signal-link" in output
    (home / "disconnected-signal").unlink()
    code, stdout, stderr = asb("signal-link", "sandbox")
    assert code == 0, stderr
    assert "Signal channel connected" in stderr
    assert (home / "phone-device").read_text() in stdout
    assert "█" not in stdout

    (home / "proc/678/cgroup").write_text("0::/other")
    code, stdout, stderr = asb("signal-link", "sandbox")
    assert code == 1 and not stdout
    assert "Signal channel connected" not in stderr


@pytest.mark.parametrize("managed", [False, True])
def test_malformed_live_device_cannot_verify_link(signal_machine, managed):
    home, asb, install, link = signal_machine
    if managed:
        install()
    link()
    label = (home / "phone-device").read_text()
    (home / "malformed-id").touch()
    code, stdout, stderr = asb("signal-link", "sandbox")
    assert code == 1 and not stdout and label in stderr
    assert "cannot verify" in stderr and "Signal channel connected" not in stderr


def test_install_skips_manual_account_without_requesting_qr(signal_machine):
    home, _, install, _ = signal_machine
    data = home / ".local/share/signal-cli/data"
    data.mkdir(parents=True)
    index = data / "accounts.json"
    profile = '{"accounts":[{"number":"+12025550999","path":"100001"}]}'
    index.write_text(profile)
    output = install()
    assert "cannot verify" in output and "Signal channel unchanged" in output
    assert "█" not in output and "+12025550999" not in output
    assert index.read_text() == profile
    assert not (home / "signal-plugin").exists()


def test_warns_about_same_bot_on_an_unreachable_machine(signal_machine):
    home, _, install, link = signal_machine
    machines = home / ".asb/machines"
    record = json.loads(next(machines.glob("*.json")).read_text())
    old_id = "d" * 32
    old = machines / f"{old_id}.json"
    old.write_text(
        json.dumps({**record, "name": "previous", "id": old_id, "provider_id": "99999"})
    )
    saved = home / ".asb/signal" / old.name
    saved.parent.mkdir()
    saved.write_text(
        json.dumps(
            {
                "inventory_id": record["inventory_id"],
                "machine_id": old_id,
                "attempt_id": "1" * 32,
                "device_name": "ASB · previous · 11111111",
                "account_id": "11111111-2222-4333-8444-555555555555",
            }
        )
    )
    before = old.read_bytes(), saved.read_bytes()
    for command in link, install:
        output = command()
        assert "previous" in output and "duplicate replies" in output
        assert (old.read_bytes(), saved.read_bytes()) == before


def test_install_cannot_attach_a_replacement_device(signal_machine):
    home, _, install, link = signal_machine
    link()
    (home / "replace-device").touch()
    output = install()
    assert "Signal channel unchanged" in output and "device changed" in output
    assert "signal" not in json.loads(
        (home / ".openclaw/openclaw.json").read_text()
    ).get("channels", {})


def test_channel_leaves_foreign_listener_alone(signal_machine):
    home, _, install, link = signal_machine
    install()
    (home / "signal-port-in-use").touch()
    config = home / ".openclaw/openclaw.json"
    before = config.read_bytes()
    output = link()
    assert "8080" in output and "Signal channel unchanged" in output
    assert config.read_bytes() == before and not (home / "signal-plugin").exists()
