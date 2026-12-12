import fcntl
import os
import pty
import struct
import subprocess
import sys
import termios
from contextlib import contextmanager
from textwrap import dedent

import pytest
from pty_terminal import Terminal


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
    _executable(
        binaries / "docker",
        """case "$1 $2" in
            "context show") echo test-context ;;
            "context inspect") echo '[{"Endpoints":{"docker":{"Host":"fake"}}}]' ;;
            "--context test-context") echo test-engine ;;
            *) exit 99 ;;
        esac""",
    )
    with create() as terminal:
        terminal.wait_for("▸ Hetzner Cloud · billable VPS", "Docker", frame=True)
        terminal.send(b"\r")
        terminal.wait_for(
            "Hetzner Cloud prerequisites", "HCLOUD_TOKEN", "OpenTofu", frame=True
        )
        assert b"Machine name" not in terminal.output
        assert b"Hetzner Cloud project" not in terminal.output
        terminal.click("Back to runtimes")
        terminal.wait_for("Where should this machine run?", frame=True)
        terminal.click("Docker · container")
        terminal.wait_for("Machine name", "sandbox", frame=True)
        terminal.send(keys)
        terminal.wait_for("Create this sandbox?", name, "test-context", frame=True)
        terminal.click("Cancel")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=2) == 0
        assert terminal.output.count(b"\x1b[?1049h") == 1
        assert terminal.output.count(b"\x1b[?1049l") == 1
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
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=2) == 0
        assert b"fixture-token" not in terminal.output
    assert (tmp_path / "brew-call.txt").read_text() == "install opentofu\n"
    assert (tmp_path / "cloud-reads.txt").read_text().splitlines() == [
        "/pricing",
        "/server_types?per_page=50&page=1",
    ]
    assert not (tmp_path / ".asb").exists()
