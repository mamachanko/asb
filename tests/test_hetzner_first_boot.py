import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import Mock, call

import pytest

from asb import hetzner_setup
from asb.hetzner_first_boot import (
    FirstBootObservation,
    first_boot_cloud_config,
    observe_first_boot,
)


def test_observation_reports_completed_updates_with_pending_reboot():
    def run(user, command, *, timeout):
        assert user == "admin"
        return CompletedProcess(
            command,
            0,
            json.dumps(
                {
                    "state": "completed",
                    "detail": "Initial security updates completed",
                    "reboot_pending": True,
                }
            ),
            "",
        )

    result = observe_first_boot(run)

    assert result.state == "completed"
    assert result.reboot_pending is True


def stub_command(directory, name, body):
    script = directory / name
    script.write_text("#!/bin/sh\n" + body + "\n")
    script.chmod(0o755)


def guest_ssh(tmp_path):
    """Run the actual guest probe with a disposable copy of the guest's state."""

    def run(user, command, *, timeout):
        assert user == "admin"
        sudo, mode, python, *args, state_path = shlex.split(command)
        assert [sudo, mode, python] == ["sudo", "-n", "/usr/bin/python3"]
        return subprocess.run(
            [sys.executable, *args, str(tmp_path / Path(state_path).name)],
            env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
            timeout=timeout,
            capture_output=True,
            text=True,
            check=False,
        )

    return run


def test_observation_surfaces_cloud_init_failure_without_a_package_record(tmp_path):
    stub_command(
        tmp_path,
        "cloud-init",
        """echo '{"status":"error","errors":["network configuration failed"]}'"""
        "\n"
        "exit 1",
    )

    result = observe_first_boot(guest_ssh(tmp_path))

    assert result.state == "failed"
    assert "network configuration failed" in result.detail
    assert result.reboot_pending is None


def cloud_init_worker(tmp_path):
    cloud_config = first_boot_cloud_config()
    boot_file = cloud_config["write_files"][0]
    *_, worker, mode, state_path = cloud_config["runcmd"][0]
    assert worker == boot_file["path"]
    script = tmp_path / Path(worker).name
    script.write_text(boot_file["content"])
    assert mode == "update"
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc/swaps").write_text("Filename Type Size Used Priority\n")
    (tmp_path / "etc/sysctl.d").mkdir(parents=True)
    (tmp_path / "etc/fstab").write_text("# /old none swap sw 0 0")
    for name in ("fallocate", "mkswap", "swapon", "sysctl"):
        stub_command(tmp_path, name, 'echo "$0 $*" >> "$0.log"')
    return [
        sys.executable,
        "-c",
        "import runpy, sys; from pathlib import Path; "
        "update = runpy.run_path(sys.argv[1])['update']; "
        "sys.exit(update(Path(sys.argv[2]), Path(sys.argv[1]).parent))",
        str(script),
        str(tmp_path / Path(state_path).name),
    ]


def test_cloud_init_starts_one_transaction_and_ssh_only_observes_it(tmp_path):
    stub_command(tmp_path, "apt-get", "exit 0")
    stub_command(tmp_path, "dpkg", "exit 0")
    stub_command(tmp_path, "cloud-init", """echo '{"status":"done"}'""")
    transactions = tmp_path / "transactions"
    stub_command(
        tmp_path,
        "unattended-upgrade",
        f"echo started >> {shlex.quote(str(transactions))}",
    )
    command = cloud_init_worker(tmp_path)
    for _ in range(2):
        subprocess.run(
            command,
            env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
            check=True,
        )
        result = observe_first_boot(guest_ssh(tmp_path))
        assert result.state == "completed"

    assert transactions.read_text() == "started\n"
    swap = tmp_path / "asb.swap"
    assert swap.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "fallocate.log").read_text().endswith(f"-l 2G {swap}\n")
    assert (tmp_path / "swapon.log").read_text().splitlines() == [
        f"{tmp_path}/swapon {swap}"
    ]
    assert (
        (tmp_path / "etc/fstab").read_text().endswith("\n/asb.swap none swap sw 0 0\n")
    )
    policy = tmp_path / "etc/sysctl.d/99-asb-swap.conf"
    assert policy.read_text() == "vm.swappiness=10\n"
    assert (tmp_path / "sysctl.log").read_text().endswith(f"-p {policy}\n")


@pytest.mark.parametrize("existing", ["active", "configured"])
def test_first_boot_preserves_existing_swap(tmp_path, existing):
    from asb._guest_first_boot import configure_swap

    cloud_init_worker(tmp_path)
    if existing == "active":
        (tmp_path / "proc/swaps").write_text(
            "Filename Type Size Used Priority\n/dev/zram0 partition 100 0 1\n"
        )
    else:
        (tmp_path / "etc/fstab").write_text("UUID=abc none swap defaults 0 0\n")
    before = (tmp_path / "etc/fstab").read_text()
    assert configure_swap(tmp_path) is None
    assert (tmp_path / "etc/fstab").read_text() == before
    assert not (tmp_path / "asb.swap").exists()
    assert not (tmp_path / "etc/sysctl.d/99-asb-swap.conf").exists()


def test_first_boot_does_not_format_an_existing_file(tmp_path):
    boot = cloud_init_worker(tmp_path)
    swap = tmp_path / "asb.swap"
    swap.write_text("existing data")
    result = subprocess.run(
        boot, env={**os.environ, "PATH": str(tmp_path)}, capture_output=True, text=True
    )
    assert result.returncode == 1
    assert swap.read_text() == "existing data"
    assert not (tmp_path / "mkswap.log").exists()


def test_failed_swapon_stops_setup_before_persisting_swap(tmp_path):
    boot = cloud_init_worker(tmp_path)
    stub_command(tmp_path, "swapon", "echo 'swap unavailable' >&2; exit 1")
    result = subprocess.run(
        boot, env={**os.environ, "PATH": str(tmp_path)}, capture_output=True, text=True
    )
    assert result.returncode == 1
    assert "swapon exited 1: swap unavailable" in result.stdout
    assert "/asb.swap" not in (tmp_path / "etc/fstab").read_text()
    assert not (tmp_path / "sysctl.log").exists()


def test_observation_shows_recent_package_output_during_first_boot(tmp_path):
    release = tmp_path / "finish-update"
    location = "https://example.invalid/private-secret"
    observed = "Downloading Ubuntu package index 2."
    stub_command(
        tmp_path,
        "apt-get",
        f'printf "Get:1 {location} noble-security InRelease\\n"\n'
        f'printf "Get:2 {location} noble-security Packages\\n"\n'
        f"while [ ! -f {shlex.quote(str(release))} ]; do sleep 0.1; done",
    )
    stub_command(tmp_path, "unattended-upgrade", "exit 0")
    stub_command(tmp_path, "dpkg", "exit 0")
    stub_command(tmp_path, "cloud-init", """echo '{"status":"running"}'""")
    with subprocess.Popen(
        cloud_init_worker(tmp_path),
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
    ) as worker:
        deadline = time.monotonic() + 2
        try:
            while time.monotonic() < deadline:
                result = observe_first_boot(guest_ssh(tmp_path))
                if result.recent_output and observed in result.recent_output:
                    break
            assert result.state == "active"
            assert result.updating
            assert observed in result.recent_output
            assert "private-secret" not in repr(result)
            assert worker.poll() is None
        finally:
            release.touch()
        assert worker.wait(timeout=5) == 0


def test_ssh_observes_cloud_init_running_before_package_updates_start(tmp_path):
    stub_command(tmp_path, "cloud-init", """echo '{"status":"running"}'""")

    result = observe_first_boot(guest_ssh(tmp_path))

    assert result.state == "active"
    assert not result.updating
    assert result.reboot_pending is None


@pytest.mark.parametrize(
    ("response", "expected_detail"),
    [
        ("dpkg audit found an unpacked package", "unpacked package"),
        ("", "apt-get --simulate check exited 100"),
    ],
)
def test_completed_initial_update_requires_a_fresh_package_audit(
    tmp_path, response, expected_detail
):
    stub_command(tmp_path, "cloud-init", """echo '{"status":"done"}'""")
    stub_command(tmp_path, "dpkg", f"echo {shlex.quote(response)}")
    stub_command(tmp_path, "apt-get", "exit 100")
    state = tmp_path / "first-boot"
    state.mkdir()
    (state / "result.json").write_text(
        '{"state":"completed","detail":"Updates completed","reboot_pending":true}'
    )

    result = observe_first_boot(guest_ssh(tmp_path))

    assert result.state == "failed"
    assert expected_detail in result.detail


def test_failed_index_refresh_is_persisted_and_does_not_start_the_upgrade(tmp_path):
    stub_command(tmp_path, "apt-get", "echo archive unavailable >&2; exit 100")
    stub_command(tmp_path, "cloud-init", """echo '{"status":"done"}'""")
    stub_command(tmp_path, "unattended-upgrade", f"touch {tmp_path}/upgrade-started")

    boot = subprocess.run(
        cloud_init_worker(tmp_path),
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        check=False,
    )
    result = observe_first_boot(guest_ssh(tmp_path))

    assert boot.returncode == 1
    assert result.state == "failed"
    assert "archive unavailable" in result.detail
    assert not (tmp_path / "upgrade-started").exists()


def test_package_failure_keeps_dpkg_error_ahead_of_later_output(tmp_path):
    stub_command(tmp_path, "apt-get", "exit 0")
    stub_command(tmp_path, "cloud-init", """echo '{"status":"done"}'""")
    stub_command(
        tmp_path,
        "unattended-upgrade",
        'printf "dpkg: error: No space left on device\\n" >&2\n'
        'printf "Follow-up logging\\n%.0s" 1 2 3 4 5 >&2\n'
        "exit 1",
    )

    boot = subprocess.run(
        cloud_init_worker(tmp_path),
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        check=False,
    )
    result = observe_first_boot(guest_ssh(tmp_path))

    assert boot.returncode == 1
    assert result.state == "failed"
    assert "No space left on device" in result.detail


@pytest.mark.parametrize(
    ("phase", "code", "package", "expected"),
    [
        ("running", 0, None, "active"),
        ("running", 2, "active", "active"),
        ("done", 2, "completed", "completed"),
        ("done", 2, None, "unverified"),
        ("done", 2, "failed", "failed"),
        ("done", 1, "completed", "failed"),
        ("error", 2, "completed", "failed"),
    ],
)
def test_deprecations_do_not_override_first_boot_evidence(
    tmp_path, phase, code, package, expected
):
    boot = {
        "status": phase,
        "errors": [],
        "recoverable_errors": {
            "DEPRECATED": [
                "Config key 'lists' is deprecated in 22.3 and scheduled to be "
                "removed in 27.3. Use 'users' instead.",
                "The chpasswd multiline string is deprecated in 22.2 and scheduled "
                "to be removed in 27.2. Use string type instead.",
            ]
        },
    }
    stub_command(
        tmp_path, "cloud-init", f"echo {shlex.quote(json.dumps(boot))}\nexit {code}"
    )
    stub_command(tmp_path, "dpkg", "exit 0")
    stub_command(tmp_path, "apt-get", "exit 0")
    if package:
        state = tmp_path / "first-boot"
        state.mkdir()
        (state / "result.json").write_text(
            json.dumps({"state": package, "detail": f"Updates {package}"})
        )

    result = observe_first_boot(guest_ssh(tmp_path))

    assert result.state == expected
    if package == "failed":
        assert "Updates failed" in result.detail


@pytest.mark.parametrize(
    "extra",
    [
        {"errors": ["network failed"]},
        {"recoverable_errors": {"DEPRECATED": ["old"], "WARNING": ["module failed"]}},
        {"recoverable_errors": {}},
    ],
)
def test_recoverable_exit_requires_only_deprecations(tmp_path, extra):
    boot = {"status": "running", "recoverable_errors": {"DEPRECATED": ["old"]}, **extra}
    stub_command(
        tmp_path, "cloud-init", f"echo {shlex.quote(json.dumps(boot))}\nexit 2"
    )
    assert observe_first_boot(guest_ssh(tmp_path)).state == "failed"


def test_setup_reports_nested_updates_once_across_overlapping_polls(monkeypatch):
    progress = Mock()
    record = Mock()
    ssh = Mock()
    monkeypatch.setattr(hetzner_setup, "_save", Mock())
    monkeypatch.setattr(hetzner_setup.time, "sleep", Mock())

    def poll(*indexes, done=False):
        data = {
            "state": "completed" if done else "active",
            "detail": "Cloud-init" if not indexes else "Update progress",
            "updating": bool(indexes) and not done,
            "reboot_pending": True if done else None,
            "recent_output": [
                f"Get:{i} https://example.invalid/private-secret noble Packages"
                for i in indexes
            ],
        }
        return CompletedProcess([], 0, json.dumps(data), "")

    ssh.run.side_effect = [
        poll(),
        poll(1, 2, 2, 3, 4, 5),
        poll(1, 2, 2, 3, 4, 5),
        poll(4, 5, 6),
        poll(6, 7, done=True),
    ]
    boot = hetzner_setup._wait_for_updates(record, ssh, progress)
    assert boot.reboot_pending
    progress.checked.assert_called_with("Update progress")
    assert progress.output.call_args_list == [
        call(f"Downloading Ubuntu package index {i}.") for i in range(1, 8)
    ]
    assert progress.step.call_args_list == [
        call("Checking cloud-init", polling=True),
        call("Applying Ubuntu security updates", polling=True),
    ]
    assert progress.verified.call_args_list == [
        call("SSH identity verified"),
        call("Ubuntu security updates verified"),
        call("Cloud-init finished"),
    ]


@pytest.mark.parametrize("state", ["failed", "unverified"])
def test_failed_update_observation_keeps_failed_step_active(monkeypatch, state):
    progress = Mock()
    monkeypatch.setattr(hetzner_setup, "_save", Mock())
    monkeypatch.setattr(hetzner_setup.time, "sleep", Mock())
    monkeypatch.setattr(
        hetzner_setup,
        "observe_first_boot",
        Mock(
            side_effect=[
                FirstBootObservation("active", "Installing packages", updating=True),
                FirstBootObservation(state, "Package audit failed"),
            ]
        ),
    )
    with pytest.raises(hetzner_setup.MachineError, match="Package audit failed"):
        hetzner_setup._wait_for_updates(Mock(), Mock(), progress)
    progress.step.assert_called_once_with(
        "Applying Ubuntu security updates", polling=True
    )
    progress.verified.assert_called_once_with("SSH identity verified")


@pytest.mark.parametrize("initial", [True, False])
def test_post_reboot_audit_has_its_own_step(monkeypatch, initial):
    progress = Mock()
    monkeypatch.setattr(hetzner_setup, "_wait_for_restart", Mock())

    def observe(run):
        progress.step.assert_called_with(
            "Checking Ubuntu updates after reboot", polling=True
        )
        return FirstBootObservation("completed", "Updates verified", False)

    monkeypatch.setattr(hetzner_setup, "observe_first_boot", observe)
    assert hetzner_setup._settle_updates(Mock(), Mock(), progress, initial=initial)
    progress.step.assert_called_with(
        "Checking Ubuntu updates after reboot", polling=True
    )
    progress.verified.assert_called_with("Reboot verified")
