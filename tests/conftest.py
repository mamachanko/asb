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

    simulation = (Path(__file__).parent / "fixtures/hetzner/openclaw.py").read_text()

    def guest(command):
        _, _, program, *args = shlex.split(command)
        program = program.replace("/home/agent", str(tmp_path)).replace(
            "/proc", str(tmp_path / "proc")
        )
        return run(
            [sys.executable, "-c", simulation + "\n" + program, *args],
            text=True,
            capture_output=True,
            timeout=10,
            env={**os.environ, "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        )

    return guest
