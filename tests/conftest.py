import os

import pytest


def pytest_addoption(parser):
    parser.addoption(
        "--hetzner", action="store_true", help="Run billable local integration"
    )


def pytest_configure(config):
    if config.getoption("--hetzner") and (
        "CI" in os.environ
        or "GITHUB_ACTIONS" in os.environ
        or not os.environ.get("HCLOUD_TOKEN", "").strip()
        or os.environ.get("ASB_TEST_DOCKER") != "1"
    ):
        raise pytest.UsageError(
            "Live Hetzner requires local integration and HCLOUD_TOKEN"
        )


@pytest.fixture
def openclaw_guest(tmp_path):
    """Run ASB's guest command in a temporary agent home with simulated system tools."""
    import shlex
    import sys
    from pathlib import Path
    from subprocess import run

    from asb.command_stream import stream_command

    simulation = (Path(__file__).parent / "fixtures/hetzner/openclaw.py").read_text()

    def guest(command, output=None):
        _, _, program, *args = shlex.split(command)
        program = program.replace("/home/agent", str(tmp_path)).replace(
            "/proc", str(tmp_path / "proc")
        )
        argv = [sys.executable, "-c", simulation + "\n" + program, *args]
        env = {**os.environ, "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
        if output:
            return stream_command(argv, output, timeout=10, env=env)
        return run(
            argv,
            text=True,
            capture_output=True,
            timeout=10,
            env=env,
        )

    return guest


@pytest.fixture
def docker_log_launcher(tmp_path):
    import hashlib

    home = tmp_path
    config = home / ".openclaw/openclaw.json"
    config.parent.mkdir()
    config.write_text('{"gateway":{"auth":{"token":"guest-only-secret"}}}')
    launcher = home / ".local/bin/openclaw"
    launcher.parent.mkdir(parents=True)
    wrapper = home / ".openclaw/bin/openclaw"
    wrapper.parent.mkdir()
    wrapper.touch(mode=0o755)
    launcher.symlink_to(wrapper)
    (config.parent / ".asb-managed").touch()
    unit = home / "services/openclaw/run"
    unit.parent.mkdir(parents=True)
    unit.touch()
    receipt = home / ".local/share/asb/openclaw/service.sha256"
    receipt.parent.mkdir(parents=True)
    receipt.write_text(hashlib.sha256(b"").hexdigest())
    return launcher
