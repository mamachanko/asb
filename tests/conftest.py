import os

import pytest
from simulated_guest import guest_command

pytest_plugins = ["terminal_fixtures"]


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
def codex_catalog(tmp_path):
    import json

    def model(name, **changes):
        return {
            "id": name,
            "provider": "openai",
            "available": True,
            "agentRuntime": {"id": "codex"},
            "recommended": True,
            **changes,
        }

    catalog = tmp_path / "codex-catalog"
    catalog.write_text(
        json.dumps(
            {
                "models": [
                    model("unavailable", available=False),
                    model("other", provider="other"),
                    model("api", agentRuntime={"id": "openclaw"}),
                    model("blocked", manualSelectionAllowed=False),
                    model("also-available", recommended=False),
                    model("first-choice"),
                    model("second-choice"),
                ]
            }
        )
    )
    return catalog


@pytest.fixture
def openclaw_guest(tmp_path):
    """Run ASB's guest command in a temporary agent home with simulated system tools."""
    import shlex
    from subprocess import run

    from asb.command_stream import stream_command

    def guest(command, output=None):
        _, _, program, *args = shlex.split(command)
        argv = guest_command(tmp_path, program, *args)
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
