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
