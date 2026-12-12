import json
import subprocess

import pytest

from asb.hetzner_guest import (
    GuestIdentity,
    GuestSSH,
    GuestSSHError,
    render_guest_cloud_config,
    verify_guest_access,
)
from asb.machine import MachineError

OPERATOR_KEY = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHpj4ghnVu6aNHGpnGO2WFo7SCEM2p0kVUVV7ZuuirII"
)
MACHINE_ID = "a0" * 16
SCAN_FINGERPRINT = "SHA256:yHw/12f/yeZbRWRA82CRAFX9qvonoe38vGbXYb2Fc/s"


def test_guest_cloud_config_uses_one_key_for_two_separate_roles():
    user_data = render_guest_cloud_config(
        GuestIdentity("sandbox", OPERATOR_KEY, MACHINE_ID)
    )

    header, body = user_data.split("\n", 1)
    assert header == "#cloud-config"
    config = json.loads(body)
    assert config["hostname"] == "sandbox"
    assert config["allow_public_ssh_keys"] is False
    assert config["ssh_pwauth"] is False
    assert config["disable_root"] is True
    assert config["ssh_genkeytypes"] == ["ed25519"]
    assert "ssh_keys" not in config
    admin, agent = config["users"]
    assert admin["name"] == "admin"
    assert agent["name"] == "agent"
    for user in (admin, agent):
        assert user["primary_group"] in config["groups"]
        assert user["ssh_authorized_keys"] == [OPERATOR_KEY]
        assert user["lock_passwd"] is True
    assert "NOPASSWD" in admin["sudo"]
    assert agent["sudo"] is None
    assert not agent.get("groups")
    policy = next(file for file in config["write_files"] if "sshd" in file["path"])
    assert "AllowUsers admin agent\n" in policy["content"]
    assert "AuthenticationMethods publickey\n" in policy["content"]
    assert "PermitRootLogin no\n" in policy["content"]
    assert "AllowAgentForwarding no\n" in policy["content"]


def test_guest_cloud_config_installs_identity_before_first_boot_work():
    update_file = {"path": "/usr/local/sbin/security-updates", "content": "fixture"}
    update_command = [update_file["path"]]
    first_boot = {"write_files": [update_file], "runcmd": [update_command]}
    identity = GuestIdentity("sandbox", OPERATOR_KEY, MACHINE_ID)

    user_data = render_guest_cloud_config(identity, first_boot=first_boot)
    config = json.loads(user_data.split("\n", 1)[1])

    assert update_file in config["write_files"]
    console_command, recorded_update = config["runcmd"][-2:]
    assert recorded_update == update_command
    console_script = next(
        file["content"]
        for file in config["write_files"]
        if file["path"] in console_command
    )
    assert MACHINE_ID in console_script
    assert "/etc/ssh/ssh_host_ed25519_key.pub" in console_script
    assert "/etc/issue.d/" in console_script

    with pytest.raises(MachineError, match="identity"):
        render_guest_cloud_config(identity, first_boot={"users": ["default"]})


def test_console_pin_checks_machine_and_host_key_before_ssh(monkeypatch, tmp_path):
    calls = []

    def scan(argv, **kwargs):
        calls.append(argv[0])
        return subprocess.CompletedProcess(argv, 0, f"192.0.2.1 {OPERATOR_KEY}\n", "")

    monkeypatch.setattr(subprocess, "run", scan)
    banner = f"ASB machine {MACHINE_ID}\nASB host key {SCAN_FINGERPRINT}"
    identity_file = tmp_path / "operator"

    with pytest.raises(MachineError, match="machine ID"):
        GuestSSH.from_console("ff" * 16, "192.0.2.1", identity_file, banner)
    assert calls == []

    with pytest.raises(MachineError, match="fingerprint mismatch"):
        wrong_key = banner.replace("yHw/", "4H2/")
        GuestSSH.from_console(MACHINE_ID, "192.0.2.1", identity_file, wrong_key)
    assert calls == ["ssh-keyscan"]

    ssh = GuestSSH.from_console(MACHINE_ID, "192.0.2.1", identity_file, banner)
    assert ssh.host_public_key == OPERATOR_KEY


def test_guest_access_checks_fresh_pinned_logins_for_both_roles(monkeypatch, tmp_path):
    logins = []

    def connect(argv, **kwargs):
        logins.append(argv[argv.index("-l") + 1])
        assert "StrictHostKeyChecking=yes" in argv
        assert "ForwardAgent=no" in argv
        assert "ControlMaster=no" in argv
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", connect)
    ssh = GuestSSH(MACHINE_ID, "192.0.2.1", tmp_path / "operator", OPERATOR_KEY)
    verify_guest_access(ssh, GuestIdentity("sandbox", OPERATOR_KEY, MACHINE_ID))

    assert logins == ["admin", "agent"]


def test_host_key_change_stops_verification_at_first_login(monkeypatch, tmp_path):
    logins = []

    def changed_key(argv, **kwargs):
        logins.append(argv[argv.index("-l") + 1])
        return subprocess.CompletedProcess(
            argv, 255, "", "Host key verification failed."
        )

    monkeypatch.setattr(subprocess, "run", changed_key)
    ssh = GuestSSH(MACHINE_ID, "192.0.2.1", tmp_path / "operator", OPERATOR_KEY)
    with pytest.raises(GuestSSHError, match="Host key verification failed"):
        verify_guest_access(ssh, GuestIdentity("sandbox", OPERATOR_KEY, MACHINE_ID))

    assert logins == ["admin"]
