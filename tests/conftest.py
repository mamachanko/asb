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
