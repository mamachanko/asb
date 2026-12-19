"""Read the starter model's own service output through the public CLI."""

import json
import signal

import pytest


@pytest.fixture
def model_logs(status_inventory):
    asb, cloud, docker, _ = status_inventory
    asb.environment.pop("CI", None)
    state = cloud.parent / "docker-status.json"
    data = json.loads(state.read_text())
    data["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    state.write_text(json.dumps(data))

    def logs(*options, **kwargs):
        return asb.dashboard(
            "-p",
            str(docker.root),
            "local-model",
            "logs",
            *options,
            group="oc",
            **kwargs,
        )

    return logs


def test_script_requires_consent_before_looking_for_service(
    model_logs, status_inventory
):
    _, cloud, docker, _ = status_inventory
    state = cloud.parent / "docker-status.json"
    with model_logs("--follow", docker.name, capture_stdout=True) as terminal:
        terminal.wait_for(f"local-model logs {docker.qualified_id} --start --follow")
        assert terminal.process.communicate(timeout=5)[0] == b""
        assert terminal.process.returncode == 1
    assert json.loads(state.read_text())["State"]["Status"] == "exited"
    with model_logs("-s", docker.name, capture_stdout=True) as terminal:
        terminal.wait_for("No ASB local model service")
        assert terminal.process.communicate(timeout=5)[0] == b""
        assert terminal.process.returncode == 1
    assert json.loads(state.read_text())["State"]["Status"] == "running"


@pytest.fixture
def failed_service(model_logs, status_inventory, docker_log_launcher):
    asb, cloud, docker, _ = status_inventory
    home = cloud.parent
    state = home / "docker-status.json"
    data = json.loads(state.read_text())
    data.update(simulate_agent=True)
    state.write_text(json.dumps(data))
    (home / ".local/share/asb/openclaw/install.lock").touch()
    (home / "proc/self").mkdir(parents=True)
    (home / "proc/self/cgroup").write_text("0::/")
    (home / "proc/meminfo").write_text("MemTotal: 8388608 kB\nSwapTotal: 0 kB")
    (home / "load-failure").touch()
    with asb.dashboard(
        "-p",
        str(docker.root),
        "local-model",
        "install",
        docker.name,
        "--start",
        group="oc",
        capture_stdout=True,
    ) as terminal:
        terminal.wait_for("Starter model service failed")
        assert terminal.process.wait(timeout=5) == 1
    current = home / "services/asb-local-model/log/main/current"
    current.write_text("obsolete\n" + "loading\n" * 99 + "failed guest-only-secret\n")
    return current


def test_logs_after_failed_load(model_logs, failed_service):
    with model_logs("stopped", capture_stdout=True) as terminal:
        stdout, _ = terminal.process.communicate(timeout=5)
        assert terminal.process.returncode == 0
        assert stdout == b"loading\n" * 99 + b"failed [redacted]\n"

    with failed_service.open("a") as log:
        log.write("partial guest-only-")
    with model_logs("-f") as terminal:
        terminal.wait_for("failed [redacted]")
        with failed_service.open("a") as log:
            log.write("secret\n")
        terminal.wait_for("partial [redacted]", timeout=3)
        failed_service.rename(failed_service.with_name("rotated"))
        failed_service.write_text("retrying guest-only-secret\n")
        terminal.wait_for("retrying [redacted]", timeout=3)
        assert b"guest-only-secret" not in terminal.output
        assert b"\0" not in terminal.output
        terminal.process.send_signal(signal.SIGINT)
        assert terminal.process.wait(timeout=3) == 130

    failed_service.unlink()
    failed_service.symlink_to(failed_service.with_name("rotated"))
    with model_logs("stopped", capture_stdout=True) as terminal:
        terminal.wait_for("ownership")
        assert terminal.process.communicate(timeout=5)[0] == b""
        assert terminal.process.returncode == 1


def test_recheck_before_starting_for_logs(model_logs, status_inventory, replace_target):
    _, cloud, docker, _ = status_inventory
    with model_logs(docker.name, term="dumb") as terminal:
        terminal.wait_for("read local model logs?", "[y/N]")
        replace_target(docker)
        terminal.send(b"y\n")
        assert terminal.process.wait(timeout=5) == 1
    state = cloud.parent / "docker-status.json"
    assert json.loads(state.read_text())["State"]["Status"] == "exited"


def test_hetzner_logs_use_only_the_owned_user_service(ready_hetzner, tmp_path):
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
    with asb.dashboard(
        "local-model",
        "install",
        "sandbox",
        group="oc",
        capture_stdout=True,
        capture_stderr=True,
    ) as terminal:
        _, stderr = terminal.process.communicate(timeout=20)
        assert terminal.process.returncode == 0, stderr

    unit = tmp_path / ".config/systemd/user/asb-local-model.service"
    if not unit.exists():
        root = tmp_path / ".local/share/asb/openclaw/local-model"
        unit.write_text(
            "[Unit]\nDescription=ASB local model\n\n[Service]\n"
            f"ExecStart={root}/llama-b13435/llama-server -m "
            f"{root}/LFM2.5-1.2B-Instruct-Q4_K_M.gguf --alias lfm1200 "
            "--host 127.0.0.1 --port 8081 -c 32768 -np 1 -t 2 "
            "--poll 0 --jinja --no-ui\n"
            "Restart=on-failure\nRestartSec=5\n\n[Install]\nWantedBy=default.target\n"
        )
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
