import json
import shlex
import signal
import sys
import termios


def test_home_shows_task_shortcuts_and_leaves_the_project_untouched(
    subprocess_cloud, tmp_path
):
    asb, _ = subprocess_cloud
    with asb.dashboard(group=None, width=80, height=18) as terminal:
        mode = termios.tcgetattr(terminal.master)
        screen = terminal.wait_for(
            "▸ Open agent shell", "[Esc] Exit", frame=True, timeout=2
        )
        for label, command in (
            ("Open agent shell", "asb sh"),
            ("Create a machine", "asb create"),
            ("Resume machine setup", "asb resume"),
            ("Manage machines", "asb m"),
            ("Install OpenClaw", "asb oc install"),
            ("Recover OpenClaw", "asb oc install -r"),
            ("View gateway logs", "asb oc logs"),
            ("Sign in to Codex", "asb m login"),
            ("Review deletion", "asb rm"),
        ):
            assert any(
                label in row and row.endswith(command)
                for row in map(str.rstrip, screen.splitlines())
            )
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
        assert termios.tcgetattr(terminal.master) == mode
    assert not (tmp_path / ".asb").exists()


def test_home_can_leave_a_billable_review_without_a_purchase(
    subprocess_cloud, tmp_path
):
    asb, cloud = subprocess_cloud
    with asb.dashboard(group=None) as terminal:
        terminal.wait_for("▸ Open agent shell", frame=True)
        terminal.send(b"\x1b[B\r")
        terminal.wait_for("▸ Hetzner Cloud", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Machine name", frame=True)
        terminal.send(b"workbench\r")
        terminal.wait_for("Monthly incl. public IPs", "Review", frame=True)
        terminal.click("Review")
        terminal.wait_for("Review machine", "▸ Create machine", "workbench", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Monthly incl. public IPs", "Review", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Machine name", "workbench", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("▸ Hetzner Cloud", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("▸ Create a machine", "[Esc] Exit", frame=True, timeout=2)
        terminal.send(b"\r")
        terminal.wait_for("▸ Hetzner Cloud", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Machine name", "workbench", frame=True, timeout=2)
        terminal.send(b"\x1b")
        terminal.wait_for("▸ Hetzner Cloud", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("▸ Create a machine", "[Esc] Exit", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert json.loads(cloud.read_text())["applies"] == 0
    assert not (tmp_path / ".asb").exists()


def test_home_returns_from_shell_dashboard_and_login(ready_hetzner):
    asb, cloud, _, _ = ready_hetzner
    nested = cloud.parent / "subdirectory"
    nested.mkdir()
    with asb.dashboard(group=None, cwd=nested) as terminal:
        terminal.wait_for("▸ Open agent shell", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("agent /home/agent sandbox")
        assert b"\r\x1b[?25h" in terminal.output
        terminal.send(b"exit 7\n")
        terminal.wait_for("Shell exited with status 7", "[Enter] Home", timeout=3)
        terminal.send(b"\r")
        terminal.wait_for("▸ Open agent shell", frame=True)
        terminal.click("Manage machines")
        terminal.wait_for("Ready for agent shell", "Open admin shell", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("▸ Manage machines", frame=True, timeout=2)
        terminal.click("Sign in to Codex")
        terminal.wait_for(
            "Sign in to Codex as agent on sandbox",
            "Follow the device sign-in instructions",
            "[Enter] Home",
            from_byte=len(terminal.output),
        )
        terminal.send(b"\r")
        terminal.wait_for("▸ Sign in to Codex", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert not (nested / ".asb").exists()


def test_home_reviews_deletion_and_forgets_destructive_focus(status_inventory):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard(group=None, cwd=docker.root) as terminal:
        terminal.wait_for("▸ Open agent shell", frame=True)
        terminal.click("Review deletion")
        terminal.wait_for("Select a machine to delete", "stopped", frame=True)
        terminal.send(b"stop\r")
        terminal.wait_for("▸ Cancel", "bind-mounted", frame=True)
        terminal.send(b"\t")
        terminal.wait_for("Press Enter or click again", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Filter: stop", "▸ stopped", frame=True, timeout=2)
        terminal.send(b"\r")
        terminal.wait_for("▸ Cancel", "bind-mounted", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Filter: stop", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("[Esc] Cancel", "▸ stopped", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("▸ Review deletion", "[Esc] Exit", frame=True)
        assert docker.path.exists()
        terminal.send(b"\r")
        terminal.wait_for("▸ stopped", "Select a machine to delete", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("▸ Cancel", "bind-mounted", frame=True)
        terminal.send(b"\t")
        terminal.wait_for("▸ Delete", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Deleted stopped.", "[Enter] Home")
        terminal.send(b"\r")
        terminal.wait_for("▸ Review deletion", "[Esc] Exit", frame=True)
        terminal.click("Manage machines")
        screen = terminal.wait_for("Pending allocation", frame=True)
        assert "stopped" not in screen
        terminal.send(b"\x1b")
        terminal.wait_for("▸ Manage machines", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert (cloud.parent / "provider-requests").read_text().count("container rm") == 1


def test_home_refreshes_unfinished_setup_after_esc(status_inventory):
    asb, cloud, docker, _ = status_inventory
    ready = docker.path.read_text()
    docker.path.write_text(json.dumps({**json.loads(ready), "step": "packages"}))
    with asb.dashboard(group=None, cwd=docker.root) as terminal:
        terminal.wait_for("▸ Open agent shell", frame=True)
        terminal.click("Resume machine setup")
        terminal.wait_for("stopped", "Last verified: Ubuntu packages", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("▸ Resume machine setup", "[Esc] Exit", frame=True, timeout=2)
        docker.path.write_text(ready)
        terminal.send(b"\r")
        terminal.wait_for("No unfinished setup can continue.", "[Enter] Home")
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert (cloud.parent / "provider-requests").read_text() == ""


def test_home_backs_out_of_start_consent_to_the_filtered_machine(status_inventory):
    asb, cloud, docker, other = status_inventory
    other.path.write_text("invalid")
    with asb.dashboard(group=None, cwd=docker.root) as terminal:
        terminal.wait_for("▸ Open agent shell", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Could not check 1", "stopped", frame=True)
        terminal.send(b"stop\r")
        terminal.wait_for("Start stopped and open a shell?", "▸ Cancel", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Filter: stop", "▸ stopped", frame=True, timeout=2)
        terminal.send(b"\x1b")
        terminal.wait_for("[Esc] Cancel", "▸ stopped", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("▸ Open agent shell", "[Esc] Exit", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert "container start" not in (cloud.parent / "provider-requests").read_text()


def test_home_scrolls_on_small_screens_and_restores_the_terminal_on_interrupt(
    subprocess_cloud,
):
    asb, cloud = subprocess_cloud
    with asb.dashboard(group=None, width=30, height=8) as terminal:
        mode = termios.tcgetattr(terminal.master)
        screen = terminal.wait_for("▸ Open agent shell", frame=True)
        assert "asb sh" not in screen
        terminal.send(b"\x1b[B" * 8)
        terminal.wait_for("▸ Review deletion", frame=True)
        terminal.process.send_signal(signal.SIGINT)
        assert terminal.process.wait(timeout=5) == 0
        assert termios.tcgetattr(terminal.master) == mode
    assert not (cloud.parent / ".asb").exists()


def test_home_reopens_dashboard_on_the_same_machine(status_inventory):
    asb, _, docker, _ = status_inventory
    with asb.dashboard(group=None, cwd=docker.root) as terminal:
        terminal.wait_for("▸ Open agent shell", frame=True)
        terminal.click("Manage machines")
        terminal.wait_for("Pending allocation", frame=True)
        terminal.send(b"\x1b[B")
        terminal.wait_for("Stopped", "Open agent shell", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("▸ Manage machines", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Stopped", "Open agent shell", frame=True, timeout=2)
        terminal.send(b"\x1b")
        terminal.wait_for("▸ Manage machines", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0


def test_home_keeps_shell_output_and_selected_shortcut_after_back_and_resize(
    subprocess_cloud,
):
    asb, _ = subprocess_cloud
    with asb.dashboard(
        group=None,
        width=max(160, len(sys.executable) + 80),
        height=40,
        mouse=False,
        prior_output=b"previous result\n$ asb\n",
    ) as terminal:
        mode = termios.tcgetattr(terminal.master)
        menu = terminal.wait_for("▸ Open agent shell", "[Esc] Exit")
        assert f"{shlex.quote(sys.executable)} -m asb create" in menu
        assert b"\x1b[?1049" not in terminal.output
        assert b"\x1b[?1000h" not in terminal.output
        terminal.send(b"\t\r")
        terminal.wait_for("▸ Hetzner Cloud", frame=True)
        start = len(terminal.output)
        termios.tcsetwinsize(terminal.master, (18, 80))
        terminal.wait_for("▸ Hetzner Cloud", from_byte=start, frame=True)
        shortcut = (
            f"previous result\n$ asb\n  ▸ {shlex.quote(sys.executable)} -m asb create\n"
        )
        assert terminal.scrollback().startswith(shortcut)
        terminal.send(b"\x1b")
        terminal.wait_for("▸ Create a machine", "[Esc] Exit", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
        terminal.drain()
        assert terminal.scrollback().rstrip() == shortcut + "Cancelled."
        assert terminal.output.endswith(b"\x1b[?25h")
        assert termios.tcgetattr(terminal.master) == mode


def test_home_shrink_preserves_reflowed_shell_history_and_only_draws_visible_rows(
    subprocess_cloud,
):
    asb, _ = subprocess_cloud
    prior = "long result " * 8 + "preserved"
    with asb.dashboard(
        group=None, height=44, width=152, prior_output=f"{prior}\n$ asb\n".encode()
    ) as terminal:
        terminal.wait_for("▸ Open agent shell", frame=True)
        termios.tcsetwinsize(terminal.master, (6, 32))
        terminal.wait_for("[Esc] Exit", frame=True, from_byte=len(terminal.output))
        assert "▸ Open agent shell" in terminal.viewport()
        termios.tcsetwinsize(terminal.master, (1, 32))
        terminal.wait_for("Resize", from_byte=len(terminal.output))
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
        terminal.drain()
        history = terminal.scrollback()
        assert history.startswith(prior + "\n$ asb\n")
        assert "Resize" not in history


def test_deletion_hints_only_advertise_available_controls(status_inventory):
    asb, _, docker, _ = status_inventory
    with asb.dashboard(group=None, cwd=docker.root, mouse=False) as terminal:
        terminal.wait_for("▸ Open agent shell", frame=True)
        terminal.send(b"\x1b[B" * 8 + b"\r")
        terminal.wait_for("Select a machine to delete", "stopped", frame=True)
        terminal.send(b"stop\r")
        terminal.wait_for("▸ Cancel", "bind-mounted", frame=True)
        terminal.send(b"\t")
        review = terminal.wait_for("Press Enter", frame=True)
        assert "click" not in review
        terminal.send(b"\x1b")
        terminal.wait_for("Filter: stop", frame=True)
        assert docker.path.exists()
