import subprocess
from unittest.mock import Mock, call

from asb.hetzner_furnishing import furnish_agent, observe_agent
from asb.hetzner_guest import GuestSSHError
from asb.machine import HETZNER_BASELINE


def test_agent_install_failure_has_an_independent_result_and_can_resume():
    calls = []

    def run(user, command, *, timeout, output=None):
        calls.append((user, command))
        if "apt-get" in command:
            assert user == "admin"
            assert "git-delta" in command
            assert "kitty-terminfo" in command
            return subprocess.CompletedProcess(command, 0, "", "")
        assert user == "agent"
        if "install_tool" in command:
            assert "codex-package-aarch64-unknown-linux-musl" in command
            for arch in ("x64", "arm64"):
                assert f"/2.1.352/linux-{arch}/claude" in command
                assert f"/t3-0.1.18-linux-{arch}.tar.gz" in command
            if sum("install_tool" in command for _, command in calls) == 1:
                return subprocess.CompletedProcess(
                    command, 1, "", "Codex checksum mismatch"
                )
            if output is not None:
                output("Installing claude 2.1.352.")
                output("t3 0.1.18 installed.")
            return subprocess.CompletedProcess(command, 0, "", "")
        ready = sum("install_tool" in command for _, command in calls) >= 2
        return subprocess.CompletedProcess(command, int(not ready), "", "Codex missing")

    progress = Mock()
    incomplete = furnish_agent(run, progress, baseline=HETZNER_BASELINE)
    progress.verified.assert_called_once_with("System dependencies installed")
    assert incomplete.name == "Agent environment"
    assert incomplete.passed is False
    assert "Codex checksum mismatch" in incomplete.detail

    progress.reset_mock()
    verified = furnish_agent(run, progress, baseline=HETZNER_BASELINE)
    assert progress.verified.call_args_list == [
        call("System dependencies installed"),
        call("Agent tools and configuration installed"),
    ]
    assert verified.name == "Agent environment"
    assert verified.passed is True
    assert progress.output.call_args_list == [
        call("Installing claude 2.1.352."),
        call("t3 0.1.18 installed."),
    ]
    assert calls[-1][0] == "agent"
    assert "--login" in calls[-1][1]
    assert observe_agent(run, baseline=HETZNER_BASELINE).passed is True
    assert sum("install_tool" in command for _, command in calls) == 2


def test_unreachable_agent_login_remains_unknown_and_does_not_install():
    def run(user, command, *, timeout):
        assert user == "agent"
        assert "--login" in command
        raise GuestSSHError("Guest SSH timed out.")

    check = furnish_agent(run, baseline=HETZNER_BASELINE)
    assert check.name == "Agent environment"
    assert check.passed is None
    assert check.detail == "Guest SSH timed out."
