import os
import subprocess
from pathlib import Path

import pytest


def verify(
    tmp_path: Path, *args: str, docker: str = "exit 1", env=None
) -> subprocess.CompletedProcess[str]:
    uv = """
if [ "$3" = pytest ] || [ "$1" = build ]; then
    echo "Docker=$ASB_TEST_DOCKER Token=${HCLOUD_TOKEN-unset}"
    echo "$@"
    exit 99
fi
"""
    for name, body in {"docker": docker, "uv": uv}.items():
        executable = tmp_path / name
        executable.write_text(f"#!/bin/sh\n{body}\n")
        executable.chmod(0o755)
    return subprocess.run(
        [Path(__file__).resolve().parents[1] / "scripts/verify", *args],
        env={
            "PATH": f"{tmp_path}:{os.defpath}",
            "HCLOUD_TOKEN": "fixture-token",
            **(env or {}),
            "ASB_TEST_DOCKER": "1" if args == ("unit",) else "0",
        },
        text=True,
        capture_output=True,
    )


@pytest.mark.parametrize("args", [(), ("integration",)])
def test_missing_docker_fails_before_build(tmp_path: Path, args: tuple[str, ...]):
    result = verify(tmp_path, *args)
    assert result.returncode == 1
    assert "Linux Docker daemon" in result.stderr


def test_unrecognized_options_do_not_start_verification(tmp_path: Path):
    result = verify(tmp_path, "integration", "--unsupported")
    assert result.returncode == 2
    assert "Usage:" in result.stderr


def test_unit_disables_live_providers(tmp_path: Path):
    result = verify(tmp_path, "unit")
    assert result.returncode == 99
    assert "Docker= Token=unset" in result.stdout


@pytest.mark.parametrize("args", [(), ("integration",)])
def test_linux_daemon_enables_only_docker(tmp_path: Path, args: tuple[str, ...]):
    result = verify(tmp_path, *args, docker="echo linux")
    assert result.returncode == 99
    assert "Docker=1 Token=unset" in result.stdout


@pytest.mark.parametrize(
    "env, reason",
    [
        ({"CI": "true"}, "CI"),
        ({"GITHUB_ACTIONS": "true"}, "CI"),
        ({"HCLOUD_TOKEN": ""}, "HCLOUD_TOKEN"),
        ({"HCLOUD_TOKEN": "   "}, "HCLOUD_TOKEN"),
        ({}, ""),
    ],
)
def test_local_hetzner_requires_flag_and_credentials(tmp_path, env, reason):
    result = verify(tmp_path, "integration", "--hetzner", docker="echo linux", env=env)
    if reason:
        assert result.returncode == 2
        assert reason in result.stderr
    else:
        assert result.returncode == 99
        assert "Docker=1 Token=fixture-token" in result.stdout
        assert "--hetzner" in result.stdout


def test_smoke_builds_only_the_wheel_without_live_providers(tmp_path):
    result = verify(tmp_path, "smoke")
    assert result.returncode == 99
    assert "Docker= Token=unset" in result.stdout
    assert "build --no-sources" in result.stdout
    assert "--wheel" in result.stdout
