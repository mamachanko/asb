"""Exercise the offline launcher from outside its checkout."""

import os
import pty
import subprocess
import termios
from contextlib import contextmanager
from pathlib import Path

from pty_terminal import Terminal

LAUNCH = Path(__file__).resolve().parents[1] / "scripts" / "demo"
DOWN = b"\x1b[B"
ESC = b"\x1b"


@contextmanager
def demo(root, *args):
    master, child = pty.openpty()
    termios.tcsetwinsize(child, (28, 102))
    env = dict(
        os.environ,
        TERM="xterm-256color",
        TMPDIR=str(root),
        HOME=str(root),
        PATH=str(root),
        PYTHONPATH=str(root),
        SSH_AUTH_SOCK=str(root / "never-use-this"),
        DOCKER_HOST="never-use-this",
        HCLOUD_TOKEN="never-use-this",
        NO_COLOR="1",
    )
    for name in ("docker", "tofu", "ssh", "ssh-add", "ssh-keygen", "curl"):
        provider = root / name
        provider.write_text(f"#!/bin/sh\necho called > '{root}/provider-call'\n")
        provider.chmod(0o700)
    with subprocess.Popen(
        [LAUNCH, *args], env=env, cwd=root, stdin=child, stdout=child, stderr=child
    ) as process:
        os.close(child)
        tty = Terminal(process, master)
        try:
            tty.wait_for("Offline simulation")
            assert list(root.glob("asb-demo-*"))
            yield tty
            assert process.wait(timeout=4) == 0
            assert b"never-use-this" not in tty.output
            assert not list(root.glob("asb-demo-*"))
            assert not (root / "provider-call").exists()
        finally:
            os.close(master)
            if process.poll() is None:
                process.kill()


def test_demo_cancels_without_reserving_the_name_then_revises_docker(tmp_path):
    with demo(tmp_path) as tty:
        tty.wait_for("demo  /  Home", frame=True)
        tty.send(DOWN + b"\r")
        tty.wait_for("Where should this machine run?", frame=True)
        tty.send(DOWN + b"\r")
        tty.wait_for("Machine name", frame=True)
        tty.send(b"studio\r")
        tty.wait_for("Review Docker machine", "studio", frame=True)
        tty.send(DOWN + b"\r")
        tty.wait_for("Cancelled.")
        tty.wait_for("▸ Create a machine", frame=True)
        tty.send(b"\r")
        tty.wait_for("Where should this machine run?", frame=True)
        tty.send(DOWN + b"\r")
        tty.wait_for("Machine name", frame=True)
        tty.send(b"draft\r")
        tty.wait_for("Review Docker machine", "draft", frame=True)
        tty.send(ESC)
        tty.wait_for("Machine name", "draft", frame=True)
        tty.send(b"studio\r")
        review = tty.wait_for("Review Docker machine", "studio", frame=True)
        assert "draft" not in review
        tty.send(b"\r")
        tty.wait_for("studio is ready", "[Esc] Finish", frame=True)
        tty.send(ESC)
        tty.wait_for("Container and agent environment verified.", "[Enter] Home")
        tty.send(ESC)


def test_demo_creates_an_isolated_machine_and_uses_a_simulated_shell(tmp_path):
    inventory = tmp_path / ".asb" / "machines"
    inventory.mkdir(parents=True)
    (inventory / "existing.json").write_text("leave intact")
    with demo(tmp_path) as tty:
        tty.wait_for("demo  /  Home", frame=True)
        tty.send(DOWN + b"\r")
        tty.wait_for("Where should this machine run?", frame=True)
        tty.send(b"\r")
        tty.wait_for("Machine name", frame=True)
        tty.send(b"paper-plane\r")
        tty.wait_for("Choose an offer", frame=True)
        tty.send(b"l")
        tty.wait_for("Demo Berlin", frame=True)
        tty.send(b"\r")
        tty.wait_for(
            "No charges",
            "SHA256:simulated",
            "Create machine",
            "[Enter] Select",
            frame=True,
        )
        tty.send(b"\r")
        tty.wait_for("Creation plan checked", "SSH identity verified", "paper-plane")
        tty.wait_for("paper-plane is ready", "[Esc] Finish", frame=True)
        tty.send(b"\r")
        tty.wait_for("Simulated shell", "agent@paper-plane")
        start = len(tty.output)
        tty.send(b"hostname\npwd\nwhoami\n")
        tty.wait_for(
            "paper-plane\r\n",
            "/home/agent\r\n",
            "agent\r\n",
            from_byte=start,
        )
        tty.send(b"whoami; /usr/bin/touch surprise\nexit\n")
        tty.wait_for("Demo only.", "[Enter] Home")
        assert not list(tmp_path.rglob("surprise"))
        tty.send(b"\r")
        tty.wait_for("▸ Create a machine", frame=True)
        tty.send(DOWN * 2 + b"\r")
        tty.wait_for("paper-plane", "Check again", frame=True)
        tty.send(ESC)
        tty.wait_for("▸ Manage machines", frame=True)
        tty.send(ESC)
    assert (inventory / "existing.json").read_text() == "leave intact"
