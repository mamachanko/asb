import fcntl
import os
import pty
import shlex
import signal
import struct
import subprocess
import sys
import termios
from contextlib import contextmanager
from pathlib import Path
from textwrap import dedent

import pytest
from pty_terminal import Terminal
from terminal_fixtures import recovery_id
from typer.testing import CliRunner

from asb.cli import app


def _executable(path, script="exit 0"):
    path.write_text(f"#!/bin/sh\n{script}\n")
    path.chmod(0o700)


@pytest.fixture
def create_terminal(tmp_path):
    binaries = tmp_path / "bin"
    binaries.mkdir()
    (tmp_path / "fixture_cloud.py").write_text(
        dedent("""\
            import io
            import json
            import os
            from urllib import request
            from urllib.error import HTTPError

            def cloud(req, *, timeout):
                assert req.get_method() == "GET"
                assert req.get_header("Authorization") == "Bearer fixture-token"
                path = req.full_url.removeprefix("https://api.hetzner.cloud/v1")
                with open("cloud-reads.txt", "a") as calls:
                    calls.write(path + "\\n")
                if os.getenv("ASB_TEST_REVOKED"):
                    raise HTTPError(req.full_url, 401, "Unauthorized", None, None)
                if path == "/pricing":
                    payload = {"pricing": {"currency": "EUR", "primary_ips": []}}
                else:
                    assert path == "/server_types?per_page=50&page=1"
                    payload = {
                        "server_types": [], "meta": {"pagination": {"next_page": None}}
                    }
                return io.BytesIO(json.dumps(payload).encode())

            request.urlopen = cloud
        """)
    )

    @contextmanager
    def create(*options, **settings):
        env = os.environ | {
            "HOME": str(tmp_path),
            "NO_COLOR": "1",
            "PATH": str(binaries),
            "PYTHONPATH": str(tmp_path),
            "TERM": "xterm-256color",
            "ASB_MOUSE": "1",
        }
        for key in ("DOCKER_CONTEXT", "DOCKER_HOST", "HCLOUD_TOKEN", "HCLOUD_PROJECT"):
            env.pop(key, None)
        env.update(settings)
        command = [
            sys.executable,
            "-c",
            "import fixture_cloud; from asb.cli import app; app()",
            "machine",
            "--project",
            str(tmp_path),
            "create",
            *options,
        ]
        master, child = pty.openpty()
        fcntl.ioctl(child, termios.TIOCSWINSZ, struct.pack("HHHH", 18, 88, 0, 0))
        with subprocess.Popen(
            command, cwd=tmp_path, env=env, stdin=child, stdout=child, stderr=child
        ) as process:
            os.close(child)
            try:
                yield Terminal(process, master)
            finally:
                os.close(master)
                if process.poll() is None:
                    process.kill()

    return create, binaries


def _docker(binaries):
    _executable(
        binaries / "docker",
        """case "$1 $2" in
            "context show") echo test-context ;;
            "context inspect") echo '[{"Endpoints":{"docker":{"Host":"fake"}}}]' ;;
            "--context test-context") echo test-engine ;;
            *) exit 99 ;;
        esac""",
    )


def test_back_from_docker_review_keeps_the_name_and_runtime(tmp_path, create_terminal):
    create, binaries = create_terminal
    _docker(binaries)
    with create() as terminal:
        runtimes = terminal.wait_for("Where should this machine run?", frame=True)
        assert "\u203a" not in runtimes
        terminal.click("Docker · container")
        runtime = "\u203a  Runtime   Docker"
        name = "\u203a  Name      workbench"
        first = terminal.wait_for("Machine name", frame=True)
        assert runtime in first and "\u203a  Name" not in first
        terminal.send(b"workbench\r")
        review = terminal.wait_for("Review Docker machine", frame=True)
        assert review.index(runtime) < review.index(name) < review.index("Review")
        terminal.send(b"\x1b")
        editing = terminal.wait_for("Machine name", "workbench", frame=True)
        assert runtime in editing and name not in editing
        terminal.send(b"BAD\r")
        invalid = terminal.wait_for("Name must start", frame=True)
        assert runtime in invalid and "\u203a  Name" not in invalid
        terminal.send(b"\x1b")
        runtimes = terminal.wait_for("▸ Docker · container", frame=True)
        assert "\u203a" not in runtimes
        terminal.send(b"\r")
        terminal.wait_for("Machine name", "workbench", frame=True)
        terminal.send(b"revised\r")
        updated = terminal.wait_for("Review Docker machine", frame=True)
        assert "\u203a  Name      revised" in updated and "workbench" not in updated
        terminal.click("Cancel")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=2) == 0
        terminal.drain()
        assert terminal.scrollback().strip() == "Cancelled."
        assert terminal.output.count(b"\x1b[?25h") == 1
    assert not (tmp_path / ".asb").exists()


def test_switch_from_hetzner_to_docker_keeps_only_the_name(tmp_path, subprocess_cloud):
    asb, cloud = subprocess_cloud
    before = cloud.read_bytes()
    _docker(tmp_path)
    asb.environment.pop("DOCKER_HOST")
    with asb.dashboard(
        "create", width=80, height=18, prior_output=b"previous command\n"
    ) as terminal:
        terminal.wait_for("Where should this machine run?", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Machine name", frame=True)
        terminal.send(b"workbench\r")
        offers = terminal.wait_for("Choose an offer", "11.80 USD", frame=True)
        trail = "\u203a  Hetzner Cloud  \u203a  workbench"
        assert trail in offers
        terminal.send(b"\r")
        review = terminal.wait_for("Review machine", "11.80 USD/month", frame=True)
        assert f"{trail}  \u203a  cx33 · Falkenstein (fsn1)" in review
        terminal.send(b"\x1b")
        terminal.wait_for("Choose an offer", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Machine name", "workbench", frame=True)
        terminal.send(b"revised\r")
        terminal.wait_for("Choose an offer", "revised", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Machine name", "revised", frame=True)
        terminal.send(b"\x1b")
        runtimes = terminal.wait_for("Where should this machine run?", frame=True)
        assert "\u203a" not in runtimes
        terminal.click("Docker · container")
        terminal.wait_for("Machine name", "revised", frame=True)
        terminal.send(b"\r")
        docker = terminal.wait_for("Review Docker machine", frame=True)
        assert (
            "\u203a  Runtime   Docker" in docker
            and "\u203a  Name      revised" in docker
        )
        assert "Hetzner" not in docker and "cx33" not in docker
        terminal.click("Cancel")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
        terminal.drain()
        assert terminal.scrollback().strip().splitlines() == [
            "previous command",
            "Cancelled.",
        ]
    assert cloud.read_bytes() == before
    assert not (tmp_path / ".asb").exists()


def test_resize_preserves_docker_review_before_choices(create_terminal, tmp_path):
    create, binaries = create_terminal
    _docker(binaries)
    with create("--backend", "docker") as terminal:
        terminal.wait_for("Machine name", frame=True)
        terminal.send(b"workbench\r")
        review = terminal.wait_for("Review Docker machine", "Cancel", frame=True)
        body_height = len(review.split("asb  /  Review")[1].splitlines())

        termios.tcsetwinsize(terminal.master, (body_height + 2, 88))
        terminal.wait_for(
            "Docker  \u203a  workbench", "Inventory", "▸ Create machine", frame=True
        )
        termios.tcsetwinsize(terminal.master, (body_height + 1, 88))
        short = terminal.wait_for(
            "Inventory", "▸ Create machine", frame=True, from_byte=len(terminal.output)
        )
        assert "\u203a" not in short
        termios.tcsetwinsize(terminal.master, (8, 50))
        terminal.wait_for("Resize the terminal", "[Esc] Back", frame=True, timeout=1)
        terminal.send(b"\r")
        terminal.wait_for("Resize the terminal", from_byte=len(terminal.output))
        termios.tcsetwinsize(terminal.master, (18, 80))
        terminal.wait_for(
            "\u203a  Name      workbench", "Inventory", "Cancel", frame=True
        )
        terminal.click("\u203a  Runtime")
        terminal.wait_for(
            "Review Docker machine",
            "Cancel",
            frame=True,
            from_byte=len(terminal.output),
        )
        terminal.click("Cancel")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=2) == 0
    assert not (tmp_path / ".asb").exists()


def _setup_provider(binaries):
    docker = binaries / "docker"
    script = Path(__file__).parent / "fixtures" / "docker_setup.py"
    docker.write_text(f"#!{sys.executable}\n" + script.read_text())
    docker.chmod(0o700)


@pytest.mark.parametrize("interrupt", [False, True])
def test_docker_finish_keeps_choices_and_verified_steps_once(
    create_terminal, interrupt
):
    create, binaries = create_terminal
    _setup_provider(binaries)
    with create("--backend", "docker") as terminal:
        terminal.wait_for("Machine name", frame=True)
        terminal.send(b"example\r")
        terminal.wait_for("Review Docker machine", "Claude Code", "T3 Code", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("example is ready", "[Esc] Finish", frame=True)
        if interrupt:
            terminal.process.send_signal(signal.SIGINT)
        else:
            terminal.send(b"\x1b")
        terminal.wait_for("example is ready.")
        assert terminal.process.wait(timeout=5) == 0
        terminal.drain()
        history = terminal.scrollback()
        for item in (
            "\u203a  Runtime   Docker",
            "\u203a  Name      example",
            "✓  Creating the Ubuntu container",
            "✓  Installing and verifying Codex",
            "✓  Installing Claude Code and T3 Code",
            "✓  Checking machine readiness",
            "example is ready.",
        ):
            assert history.count(item) == 1, history
        assert "Review Docker machine" not in history and "[Esc]" not in history


def test_docker_interrupt_resume_and_open_shell(tmp_path, create_terminal):
    create, binaries = create_terminal
    _setup_provider(binaries)
    with create("--backend", "docker", SLOW_SETUP="1") as terminal:
        terminal.wait_for("Machine name", frame=True)
        terminal.send(b"example\r")
        terminal.wait_for("Review Docker machine", frame=True)
        terminal.send(b"\r")
        frame = terminal.wait_for(
            "\u203a  Name      example",
            "✓  Refreshing Ubuntu package lists",
            "Upgrading Ubuntu packages",
            "Updating packages",
            frame=True,
        )
        assert frame.index("Upgrading Ubuntu packages") < frame.index(
            "Updating packages"
        )
        terminal.wait_for("Upgrading Ubuntu packages  0:01")
        termios.tcsetwinsize(terminal.master, (28, 96))
        terminal.wait_for(
            "\u203a  Runtime   Docker",
            "Upgrading Ubuntu packages",
            "Updating packages",
            frame=True,
            from_byte=len(terminal.output),
        )
        target = recovery_id(tmp_path)
        terminal.process.send_signal(signal.SIGINT)
        terminal.wait_for("Setup paused for example", f"create --resume {target}")
        assert terminal.process.wait(timeout=5) == 1
        terminal.drain()
        history = terminal.scrollback()
        assert history.count("\u203a  Name      example") == 1
        assert history.count("✓  Refreshing Ubuntu package lists") == 1
        assert "✓  Upgrading" not in history and "Updating packages" not in history
        assert "[Ctrl+C]" not in history
        assert b"hidden-value" not in terminal.output
        assert f"create --resume {target}" in history

    with create("--resume") as terminal:
        terminal.wait_for("Resume machine setup", "example", frame=True)
        terminal.send(b"\r")
        terminal.wait_for(
            "\u203a  Resume    example", "Setting up Docker machine", frame=True
        )
        terminal.wait_for("example is ready", "[Enter] Open agent shell", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Agent shell connected")
        assert termios.tcgetattr(terminal.master)[3] & termios.ICANON
        terminal.send(b"exit\n")
        assert terminal.process.wait(timeout=5) == 0
        terminal.drain()
        history = terminal.scrollback()
        assert "\u203a  Resume    example" in history, history
        assert "✓  Creating" not in history
        assert history.count("✓  Checking machine readiness") == 1
        assert history.count("example is ready.") == 1
        assert "[Esc]" not in history
        assert recovery_id(tmp_path) == target


def test_failed_docker_step_is_redacted_and_unverified(tmp_path, create_terminal):
    create, binaries = create_terminal
    _setup_provider(binaries)
    with create("--backend", "docker", FAIL_SETUP="1") as terminal:
        terminal.wait_for("Machine name", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Review Docker machine", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Setup failed for sandbox", "Resume with:")
        assert terminal.process.wait(timeout=5) == 1
        terminal.drain()
        history = terminal.scrollback()
        assert "\u203a  Name      sandbox" in history
        assert history.count("✓  Starting the container") == 1
        assert "✓  Refreshing" not in history
        assert f"create --resume {recovery_id(tmp_path)}" in history
        assert b"hidden-value" not in terminal.output


def test_text_review_skips_a_supplied_name_on_back(tmp_path, create_terminal):
    create, binaries = create_terminal
    _docker(binaries)
    with create("--name", "supplied", TERM="dumb") as terminal:
        terminal.wait_for("Where should this machine run?")
        terminal.send(b"docker\n")
        terminal.wait_for("Machine     supplied", "b to go back")
        start = len(terminal.output)
        terminal.send(b"b\n")
        terminal.wait_for("Where should this machine run?", "[docker]", from_byte=start)
        terminal.send(b"q\n")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=2) == 0
        assert b"Name [" not in terminal.output
    assert not (tmp_path / ".asb").exists()


def test_text_name_allows_back_without_reserving_machine_names(
    tmp_path, create_terminal
):
    create, binaries = create_terminal
    _docker(binaries)
    with create(TERM="dumb") as terminal:
        terminal.wait_for("Where should this machine run?")
        terminal.send(b"docker\nback\ny\n")
        terminal.wait_for("Machine     back", "Create this machine?")
        terminal.send(b"b\n")
        terminal.wait_for("Name [back]")
        terminal.send(b":back\n")
        terminal.wait_for("[docker]")
        terminal.send(b"\n:cancel\n")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=2) == 0
        assert terminal.output.count(b"Name [back]") == 2
    assert not (tmp_path / ".asb").exists()


def test_interrupt_at_docker_review_leaves_the_entire_guide(tmp_path, create_terminal):
    create, binaries = create_terminal
    _docker(binaries)
    with create() as terminal:
        terminal.wait_for("Where should this machine run?", frame=True)
        terminal.click("Docker · container")
        terminal.wait_for("Machine name", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Review Docker machine", frame=True)
        terminal.process.send_signal(signal.SIGINT)
        terminal.wait_for("Cancelled.", timeout=2)
        assert terminal.process.wait(timeout=2) == 0
        assert terminal.output.count(b"\x1b[?25h") == 1
        assert termios.tcgetattr(terminal.master)[3] & termios.ICANON
    assert not (tmp_path / ".asb").exists()


@pytest.mark.parametrize(
    ("keys", "name"),
    [
        (b"\r", "sandbox"),
        (b"trial-name\r", "trial-name"),
        (b"\x7f\r", "sandbo"),
        (b"\x1b[D\x7fi\r", "sandbix"),
        (b"\x1b[C-2\r", "sandbox-2"),
    ],
)
def test_default_hetzner_blocks_before_name_and_back_can_choose_docker(
    tmp_path, create_terminal, keys, name
):
    create, binaries = create_terminal
    _docker(binaries)
    with create(HCLOUD_TOKEN="fixture-token") as terminal:
        terminal.wait_for("▸ Hetzner Cloud · billable VPS", "Docker", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Hetzner Cloud prerequisites", "OpenTofu", frame=True)
        assert b"Machine name" not in terminal.output
        assert b"Hetzner Cloud project" not in terminal.output
        terminal.click("Back to runtimes")
        terminal.wait_for("Where should this machine run?", frame=True)
        terminal.click("Docker · container")
        terminal.wait_for("Machine name", "sandbox", frame=True)
        terminal.send(keys)
        terminal.wait_for("Review Docker machine", name, "test-context", frame=True)
        terminal.click("Cancel")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=2) == 0
        assert terminal.output.count(b"\r\x1b[?25l") == 1
        assert terminal.output.count(b"\r\x1b[?25h") == 1
    assert not (tmp_path / "cloud-reads.txt").exists()
    assert not (tmp_path / ".asb").exists()


def test_clearing_docker_name_stays_empty_and_escape_cancels(tmp_path, create_terminal):
    create, _ = create_terminal

    with create("--backend", "docker") as terminal:
        terminal.wait_for("Machine name", "sandbox", frame=True)
        terminal.send(b"\x7f" * len("sandbox") + b"\r")
        cleared = terminal.wait_for("Machine name", "Name must start", frame=True)
        assert "sandbox" not in cleared
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=2) == 0

    assert not (tmp_path / ".asb").exists()


@pytest.mark.parametrize("tofu_available", [True, False])
@pytest.mark.parametrize("token", [None, "  "])
def test_missing_token_exits_to_shell_before_recheck_or_install(
    tmp_path, create_terminal, tofu_available, token
):
    create, binaries = create_terminal
    _executable(binaries / "brew", "echo run > brew-call.txt")
    if tofu_available:
        _executable(binaries / "tofu")
    settings = {} if token is None else {"HCLOUD_TOKEN": token}
    options = ("--name", "test", "--ssh-key", "my key.pub", "--no-public-ipv4")
    with create(*options, UV_RUN_RECURSION_DEPTH="1", **settings) as terminal:
        terminal.wait_for("Where should this machine run?", frame=True)
        terminal.send(b"\r")
        output = terminal.wait_for(
            "HCLOUD_TOKEN", "Security → API Tokens", "--no-public-ipv4"
        )
        assert terminal.process.wait(timeout=2) == 1
        assert terminal.output.index(b"\r\x1b[?25h") < terminal.output.index(
            b"HCLOUD_TOKEN"
        )
        assert "Recheck prerequisites" not in output
        assert "Install OpenTofu" not in output
        assert "Machine name" not in output
        assert shlex.split(output.split("Retry with: ")[1]) == [
            "uv",
            "run",
            "asb",
            "machine",
            "--project",
            str(tmp_path.resolve()),
            "create",
            "--backend",
            "hetzner",
            *options,
        ]
    assert not (tmp_path / "brew-call.txt").exists()
    assert not (tmp_path / "cloud-reads.txt").exists()
    assert not (tmp_path / ".asb").exists()


def test_missing_preview_token_keeps_retry_read_only(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HCLOUD_TOKEN", raising=False)
    monkeypatch.delenv("UV_RUN_RECURSION_DEPTH", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    result = CliRunner().invoke(
        app, ["machine", "create", "--backend", "hetzner", "--name", "test"]
    )
    assert result.exit_code == 1
    assert result.stdout == ""
    assert "read-only" in result.stderr
    assert "OpenTofu" not in result.stderr
    assert (
        "Retry with: asb machine create --backend hetzner --name test </dev/null"
        in result.stderr
    )
    assert not (tmp_path / ".asb").exists()


def test_revoked_token_fails_before_machine_name_and_project(tmp_path, create_terminal):
    create, binaries = create_terminal
    _executable(binaries / "tofu")
    with create(HCLOUD_TOKEN="fixture-token", ASB_TEST_REVOKED="1") as terminal:
        terminal.wait_for("Where should this machine run?", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Hetzner rejected HCLOUD_TOKEN", "Security → API Tokens")
        assert terminal.process.wait(timeout=2) == 1
        assert b"Machine name" not in terminal.output
        assert b"Confirm it at review." not in terminal.output
        assert b"fixture-token" not in terminal.output
    assert (tmp_path / "cloud-reads.txt").read_text() == "/pricing\n"
    assert not (tmp_path / ".asb").exists()


def test_homebrew_requires_explicit_choice_then_rechecks_and_reuses_catalog(
    tmp_path, create_terminal
):
    create, binaries = create_terminal
    _executable(
        binaries / "brew",
        """[ -z "$HCLOUD_TOKEN" ] || exit 99
        [ "$*" = 'install opentofu' ] || exit 99
        printf '%s\\n' "$*" > brew-call.txt
        printf '#!/bin/sh\\nexit 0\\n' > bin/tofu
        /bin/chmod +x bin/tofu""",
    )
    with create("--backend", "hetzner", HCLOUD_TOKEN="fixture-token") as terminal:
        terminal.wait_for(
            "OpenTofu is missing from PATH",
            "Install OpenTofu with Homebrew",
            frame=True,
        )
        checked = len(terminal.output)
        terminal.send(b"\r")
        terminal.wait_for("Recheck prerequisites", frame=True, from_byte=checked)
        assert not (tmp_path / "brew-call.txt").exists()
        terminal.click("Install OpenTofu with Homebrew")
        terminal.wait_for("Machine name", frame=True)
        terminal.send(b"workbench\r")
        terminal.wait_for("No available offers")
        assert b"Hetzner Cloud project" not in terminal.output
        terminal.send(b"\x1b")
        terminal.wait_for("Machine name", "workbench", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=2) == 0
        assert b"fixture-token" not in terminal.output
    assert (tmp_path / "brew-call.txt").read_text() == "install opentofu\n"
    assert (tmp_path / "cloud-reads.txt").read_text().splitlines() == [
        "/pricing",
        "/server_types?per_page=50&page=1",
    ]
    assert not (tmp_path / ".asb").exists()
