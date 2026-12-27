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
        CODEX_HOME=str(root / "never-use-this"),
        OPENAI_API_KEY="never-use-this",
        NO_COLOR="1",
    )
    for name in (
        "docker",
        "tofu",
        "ssh",
        "ssh-add",
        "ssh-keygen",
        "curl",
        "codex",
        "npm",
        "open",
        "openclaw",
    ):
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
        tty.send(b"studio\r\r")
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
        tty.wait_for("paper-plane", "Refresh", frame=True)
        tty.send(ESC)
        tty.wait_for("▸ Manage machines", frame=True)
        tty.send(ESC)
    assert (inventory / "existing.json").read_text() == "leave intact"


def test_demo_resumes_unfinished_setup(tmp_path):
    with demo(tmp_path) as tty:
        tty.wait_for("demo  /  Home", frame=True)
        tty.send(DOWN * 2 + b"\r")
        tty.wait_for("Last verified", "unfinished", frame=True)
        tty.send(b"\r")
        tty.wait_for("unfinished is ready", "[Esc] Finish", frame=True)
        tty.send(ESC)
        tty.wait_for("[Enter] Home")
        tty.send(b"\r")
        tty.wait_for("▸ Resume machine setup", frame=True)
        tty.send(DOWN + b"\r")
        tty.wait_for("Refresh", "unfinished", frame=True)
        tty.send(b"unfinished")
        tty.wait_for("Filter: unfinished", "Install OpenClaw", frame=True)
        tty.send(ESC)
        tty.wait_for("4 machines", "unfinished", "Completed", frame=True)
        tty.send(ESC)
        tty.wait_for("▸ Manage machines", frame=True)
        tty.send(ESC)


def test_dashboard_offers_shell_after_resuming_and_retains_both_results(tmp_path):
    with demo(tmp_path, "m") as tty:
        tty.wait_for("4 machines", frame=True)
        tty.send(b"unfinished")
        tty.wait_for("Filter: unfinished", "▸ Resume setup", frame=True)
        tty.send(b"\r")
        tty.wait_for("unfinished is ready", "[Esc] Finish", frame=True, timeout=3)
        tty.send(b"\r")
        tty.wait_for("agent@unfinished")
        tty.send(b"exit\n")
        tty.wait_for("Filter: unfinished", "▸ Open agent shell", frame=True)
        tty.send(ESC)
        tty.wait_for("4 machines", frame=True)
        tty.send(ESC)
        assert tty.process.wait(timeout=4) == 0
        tty.drain()
        history = tty.scrollback()
        assert history.count("unfinished is ready.") == 1
        assert history.count("Disconnected from agent shell.") == 1


def test_demo_runs_and_reviews_doctor_offline(tmp_path):
    with demo(tmp_path, "m") as tty:
        tty.wait_for("4 machines", "Run doctor", frame=True)
        tty.send(b"lab")
        tty.wait_for("Filter: lab", "Run doctor", frame=True)
        tty.send(b"\t" * 8)
        tty.wait_for("▸ Run doctor", frame=True)
        tty.send(b"\r")
        tty.wait_for("Demo package update available", "[Enter] Dashboard")
        tty.send(b"\r")
        tty.wait_for("Review findings", "Needs attention", frame=True)
        tty.send(b"\t" * 9)
        tty.wait_for("▸ Review findings", frame=True)
        tty.send(b"\r")
        tty.wait_for("Review by topic", "Saved", frame=True)
        tty.send(ESC)
        tty.wait_for("Reviewed saved diagnosis", frame=True)
        tty.send(ESC)
        tty.wait_for("4 machines", frame=True)
        tty.send(ESC)


def test_demo_installs_openclaw(tmp_path):
    with demo(tmp_path) as tty:
        tty.wait_for("demo  /  Home", frame=True)
        tty.send(DOWN * 4 + b"\r")
        tty.wait_for("Install OpenClaw", "workbench", frame=True)
        tty.send(b"workbench\r")
        tty.wait_for("Latest stable", frame=True)
        tty.send(b"\r")
        tty.wait_for("Starting the OpenClaw gateway", frame=True)
        tty.wait_for(
            "OpenClaw gateway is ready",
            "Codex sign-in is disabled in this demo.",
            frame=True,
        )
        tty.send(DOWN * 4 + b"\r")
        tty.wait_for("downloads and sign-in are disabled", "[Enter] Home")
        tty.send(ESC)


def test_demo_recovers_the_installed_release_and_reads_logs(tmp_path):
    with demo(tmp_path) as tty:
        tty.wait_for("demo  /  Home", frame=True)
        tty.send(DOWN * 5 + b"\r")
        tty.wait_for("lab", "Restore gateway · 2026.11.12", frame=True)
        tty.send(b"lab\r")
        tty.wait_for("OpenClaw gateway is ready", "2026.11.12", frame=True)
        tty.send(ESC)
        tty.wait_for("[Enter] Home")
        tty.send(b"\r")
        tty.wait_for("▸ Recover OpenClaw", frame=True)
        tty.send(DOWN + b"\r")
        tty.wait_for("OpenClaw logs", "lab", frame=True)
        start = len(tty.output)
        tty.send(b"lab\r")
        tty.wait_for(
            "Demo logs · lab", "Health check passed", "[Enter] Home", from_byte=start
        )
        tty.send(ESC)


def test_demo_starts_only_after_consent_and_reports_the_new_state(tmp_path):
    with demo(tmp_path, "m") as tty:
        tty.wait_for("4 machines", "sleepy", frame=True)
        tty.send(b"sleepy")
        tty.wait_for("Filter: sleepy", "Stopped", "Start and inspect", frame=True)
        tty.send(b"\r")
        tty.wait_for("Start sleepy and open a shell?", "▸ Cancel", frame=True)
        tty.send(b"\r")
        tty.wait_for("Stopped", "▸ Open agent shell", frame=True)
        assert tty.scrollback().count("Cancelled.") == 1
        tty.send(b"\r")
        tty.wait_for("Start sleepy and open a shell?", "▸ Cancel", frame=True)
        tty.send(b"\x1b[A\r")
        tty.wait_for("Simulated shell", "agent@sleepy")
        tty.send(b"exit\n")
        tty.wait_for("Disconnected")
        tty.wait_for("Running", "Install OpenClaw", frame=True)
        tty.send(b"\t" * 7 + b"\r")
        tty.wait_for("Machine status", "Last readiness check", "[Enter] Dashboard")
        tty.send(b"\r")
        tty.wait_for("Filter: sleepy", "Running", "▸ Open agent shell", frame=True)
        start = len(tty.output)
        tty.send(b"\t" * 8 + b"\r")
        tty.wait_for(
            "Readiness checks for sleepy",
            "PASS",
            "sleepy is ready.",
            "[Enter] Dashboard",
            from_byte=start,
        )
        tty.send(ESC)


def test_demo_deletion_resets_on_restart(tmp_path):
    inventory = tmp_path / ".asb" / "machines"
    inventory.mkdir(parents=True)
    (inventory / "existing.json").write_text("leave intact")
    with demo(tmp_path) as tty:
        tty.wait_for("demo  /  Home", frame=True)
        tty.send(DOWN * 8 + b"\r")
        tty.wait_for("Select a machine to delete", frame=True)
        tty.send(b"lab\r")
        tty.wait_for("Review deletion", "▸ Cancel", frame=True)
        tty.send(b"\t")
        tty.wait_for("▸ Delete", frame=True)
        tty.send(b"\r")
        tty.wait_for("Deleted lab.", "[Enter] Home")
        tty.send(b"\r")
        tty.wait_for("▸ Review deletion", frame=True)
        tty.send(b"\r")
        tty.wait_for("Filter: lab", "No matching machines.", frame=True)
        tty.send(ESC)
        choices = tty.wait_for("Select a machine to delete", "workbench", frame=True)
        assert "lab" not in choices
        tty.send(b"workbench\r")
        tty.wait_for("Review deletion", "▸ Cancel", "bind-mounted", frame=True)
        tty.send(b"\r")
        tty.wait_for("▸ Review deletion", frame=True)
        tty.send(ESC)
    with demo(tmp_path, "m") as tty:
        tty.wait_for("lab", "Restore gateway", frame=True)
        tty.send(ESC)
    assert (inventory / "existing.json").read_text() == "leave intact"


def test_demo_blocks_sign_in_and_external_apps(tmp_path):
    with demo(tmp_path, "m") as tty:
        for index, label in enumerate(
            ("Sign in to Codex", "Link Signal", "Open terminal UI", "Open web UI"),
            start=2,
        ):
            tty.wait_for("▸ Open agent shell", label, frame=True)
            tty.send(b"\t" * index)
            tty.wait_for(f"▸ {label}", frame=True)
            start = len(tty.output)
            tty.send(b"\r")
            tty.wait_for(
                "External apps, downloads and sign-in are disabled",
                "[Enter] Dashboard",
                from_byte=start,
            )
            tty.send(b"\r")
        tty.wait_for("▸ Open agent shell", frame=True)
        tty.send(ESC)
