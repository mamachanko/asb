"""Exercise the local model over verified SSH on a simulated Hetzner guest."""

import json

import pytest


@pytest.fixture
def model_guest(ready_hetzner, tmp_path):
    asb, _, guest, _ = ready_hetzner
    guest.write_text(
        json.dumps({**json.loads(guest.read_text()), "fresh_openclaw": True})
    )
    with asb.dashboard(
        "install", "sandbox", "--version", "2026.11.12", group="openclaw"
    ) as terminal:
        terminal.wait_for("gateway is ready", timeout=15)
        assert terminal.process.wait(timeout=5) == 0
    (tmp_path / "proc/self").mkdir()
    (tmp_path / "proc/self/cgroup").write_text("0::/")
    (tmp_path / "proc/meminfo").write_text("MemTotal: 8388608 kB\nSwapTotal: 0 kB")

    def install(expected=0):
        with asb.dashboard(
            "local-model",
            "install",
            "sandbox",
            group="oc",
            capture_stdout=True,
            capture_stderr=True,
        ) as terminal:
            stdout, stderr = terminal.process.communicate(timeout=20)
            assert terminal.process.returncode == expected, stderr
            if expected:
                assert not stdout
                return stderr
            assert b"gateway verified the starter model asb-local/lfm1200" in stdout
            return stdout

    return install, tmp_path / ".config/systemd/user/asb-local-model.service"


def test_hetzner_logs_use_only_the_owned_user_service(
    model_guest, ready_hetzner, tmp_path
):
    asb, *_ = ready_hetzner
    install, unit = model_guest
    install()
    assert (tmp_path / "model-enabled").exists()
    assert (tmp_path / "routed-agent").read_text() == "main"
    journal = tmp_path / "journalctl"
    journal.write_text("""#!/bin/sh
case "$*" in
  *asb-local-model.service*) echo 'llama.cpp failed' ;;
  *) echo 'private gateway entry' ;;
esac
case "$*" in
  *--follow*) echo 'retrying' ;;
esac
""")
    journal.chmod(0o700)
    for options, expected in (
        ([], b"llama.cpp failed\n"),
        (["--follow"], b"llama.cpp failed\nretrying\n"),
    ):
        with asb.dashboard(
            "local-model",
            "logs",
            "sandbox",
            *options,
            group="oc",
            capture_stdout=True,
            capture_stderr=True,
        ) as terminal:
            stdout, stderr = terminal.process.communicate(timeout=10)
            assert terminal.process.returncode == 0, stderr
            assert stdout == expected
            assert not stderr

    unit.write_text("foreign service")
    with asb.dashboard(
        "local-model",
        "logs",
        "sandbox",
        group="oc",
        capture_stdout=True,
        capture_stderr=True,
    ) as terminal:
        stdout, stderr = terminal.process.communicate(timeout=10)
        assert terminal.process.returncode == 1
        assert b"ownership" in stderr
        assert stdout == b""


def test_foreign_boot_link_prevents_download_and_start(model_guest, tmp_path):
    install, unit = model_guest
    link = unit.parent / "default.target.wants" / unit.name
    link.parent.mkdir()
    link.symlink_to("/opt/other.service")
    assert b"ownership" in install(expected=1)
    assert str(link.readlink()) == "/opt/other.service"
    assert not unit.exists()
    assert not (tmp_path / "downloads").exists()


def test_retry_rechecks_supervision_before_activation(model_guest, tmp_path):
    install, unit = model_guest
    config = tmp_path / ".openclaw/openclaw.json"
    original = json.loads(config.read_text())
    failure = tmp_path / "model-enable-failed"
    failure.touch()
    assert b"not enabled at boot" in install(expected=1)
    assert not (tmp_path / "model-running").exists()
    assert json.loads(config.read_text()) == original
    downloads = (tmp_path / "downloads").read_text()
    failure.unlink()

    override = unit.with_name(unit.name + ".d")
    override.mkdir()
    (override / "other.conf").write_text("[Service]\nExecStart=/bin/false\n")
    assert b"ownership" in install(expected=1)
    assert not (tmp_path / "model-running").exists()
    (override / "other.conf").unlink()

    foreign = tmp_path / "foreign-listener"
    foreign.touch()
    assert b"ownership" in install(expected=1)
    assert not (tmp_path / "model-request").exists()
    assert json.loads(config.read_text()) == original
    foreign.unlink()

    response = tmp_path / "infer"
    response.write_text('{"provider": "wrong"}')
    assert b"Gateway inference verification failed" in install(expected=1)
    assert json.loads(config.read_text()) == original
    response.unlink()
    install()
    assert (tmp_path / "downloads").read_text() == downloads


def test_changed_ssh_host_key_blocks_setup(model_guest, ready_hetzner, tmp_path):
    _, _, guest, _ = ready_hetzner
    install, unit = model_guest
    guest.write_text(
        json.dumps({**json.loads(guest.read_text()), "host_key": "changed"})
    )
    install(expected=1)
    assert "host-key-rejected" in json.loads(guest.read_text())["commands"]
    assert not (tmp_path / "downloads").exists()
    assert not unit.exists()
