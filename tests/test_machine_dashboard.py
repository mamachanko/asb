import json
import re


def test_dashboard_checks_the_filtered_machine_and_holds_results(status_inventory):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard("-p", str(docker.root), width=80, height=18) as terminal:
        terminal.wait_for("2 machines", "Pending allocation", frame=True)
        terminal.send(b"stop")
        terminal.wait_for("Filter: stop", "Stopped", "Status", frame=True, timeout=3)
        terminal.click("Status")
        terminal.wait_for("Last readiness check", "[Enter] Dashboard", "[Esc] Exit")
        start = len(terminal.output)
        terminal.send(b"\r")
        terminal.wait_for(
            "Filter: stop", "Stopped", "Check readiness", frame=True, from_byte=start
        )
        start = len(terminal.output)
        terminal.click("Check readiness")
        terminal.wait_for(
            "Readiness checks for stopped", "FAIL", "[Enter] Dashboard", from_byte=start
        )
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert "container start" not in (cloud.parent / "provider-requests").read_text()


def test_dashboard_admin_shell_and_codex_on_same_guest(ready_hetzner):
    asb, _, _, _ = ready_hetzner
    with asb.dashboard() as terminal:
        terminal.wait_for(
            "Open agent shell",
            "Open admin shell",
            "Sign in to Codex",
            frame=True,
            timeout=3,
        )
        terminal.send(b"\t\r")
        terminal.wait_for("admin /home/admin sandbox")
        assert b"\x1b[?1049l" in terminal.output
        terminal.send(b"exit 7\n")
        terminal.wait_for(
            "Disconnected from admin shell", "status 7", "Open agent shell", frame=True
        )
        terminal.click("Sign in to Codex")
        terminal.wait_for(
            "Sign in to Codex as agent on sandbox",
            "Follow the device sign-in instructions",
            "[Enter] Dashboard",
        )
        terminal.send(b"\r")
        terminal.wait_for(
            "Ready for agent shell",
            "Open admin shell",
            frame=True,
            from_byte=len(terminal.output),
        )
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0


def test_dashboard_reviews_every_delete_and_clears_an_obsolete_filter(status_inventory):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard("-p", str(docker.root), width=80, height=18) as terminal:
        terminal.wait_for("Pending allocation", frame=True)
        terminal.send(b"stopped")
        terminal.wait_for(
            "Filter: stopped", "Review deletion", "Stopped", frame=True, timeout=3
        )
        terminal.click("Review deletion")
        terminal.wait_for("▸ Cancel", "bind-mounted", frame=True)
        terminal.send(b"\r")
        terminal.wait_for(
            "Cancelled.", "Filter: stopped", "▸ Open agent shell", frame=True
        )
        assert docker.path.exists()
        terminal.click("Review deletion")
        terminal.wait_for("▸ Cancel", "bind-mounted", frame=True)
        terminal.send(b"\t\r")
        terminal.wait_for("Deleted stopped.", "Pending allocation", frame=True)
        assert not docker.path.exists()
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert (cloud.parent / "provider-requests").read_text().count("container rm") == 1


def test_text_dashboard_repeats_start_review_then_deletes_last_machine(
    status_inventory,
):
    asb, cloud, docker, other = status_inventory
    other.path.unlink()
    with asb.dashboard("-p", str(docker.root), term="dumb") as terminal:
        terminal.wait_for("1. stopped", "0. Cancel", "Machine:", timeout=3)
        terminal.send(b"1\n")
        terminal.wait_for(
            "1. Open agent shell", "2. Open admin shell", "0. Back", "Action:"
        )
        terminal.send(b"1\n")
        terminal.wait_for("Start stopped and open a shell?")
        terminal.send(b"n\n")
        terminal.wait_for("Cancelled.", "Action:", from_byte=len(terminal.output))
        terminal.send(b"3\n")
        terminal.wait_for("Start stopped and sign in to Codex?")
        terminal.send(b"n\n")
        options = terminal.wait_for(
            "Review deletion", "Action:", from_byte=len(terminal.output)
        )
        review = re.search(r"(\d+)\. Review deletion", options)[1]
        terminal.send(f"{review}\n".encode())
        terminal.wait_for("Permanently delete stopped", "[y/N]")
        terminal.send(b"y\n")
        terminal.wait_for("Deleted stopped", "No machines in this project.")
        assert terminal.process.wait(timeout=5) == 0
        assert b"\x1b[" not in terminal.output
    assert "container start" not in (cloud.parent / "provider-requests").read_text()
    assert not docker.path.exists()


def test_dashboard_revokes_resume_consent_after_setup_finishes(status_inventory):
    asb, cloud, docker, other = status_inventory
    other.path.unlink()
    ready = docker.path.read_text()
    docker.path.write_text(json.dumps({**json.loads(ready), "step": "packages"}))
    with asb.dashboard("-p", str(docker.root), width=48, height=14) as terminal:
        frame = terminal.wait_for("Stopped", "Resume setup", frame=True, timeout=3)
        assert "Open agent shell" not in frame
        terminal.click("Resume setup")
        terminal.wait_for("Start stopped", "▸ Cancel", frame=True)
        docker.path.write_text(ready)
        terminal.click("Start and resume")
        terminal.wait_for("Selection changed", "[Enter] Dashboard")
        terminal.send(b"\r")
        frame = terminal.wait_for(
            "Stopped", "Open agent shell", frame=True, from_byte=len(terminal.output)
        )
        assert "Resume setup" not in frame
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert "container start" not in (cloud.parent / "provider-requests").read_text()
    assert docker.path.read_text() == ready


def test_dashboard_delete_ignores_new_readiness_results(status_inventory):
    asb, cloud, docker, _ = status_inventory
    with asb.dashboard("-p", str(docker.root)) as terminal:
        terminal.wait_for("Pending allocation", frame=True)
        terminal.send(b"stopped")
        terminal.wait_for("Filter: stopped", "Stopped", "Review deletion", frame=True)
        saved = json.loads(docker.path.read_text())
        saved.update(readiness="failed", checked_at="2026-01-01T10:00:00+00:00")
        docker.path.write_text(json.dumps(saved))
        terminal.click("Review deletion")
        terminal.wait_for("▸ Cancel", "bind-mounted", frame=True, timeout=3)
        saved.update(readiness="ready", checked_at="2026-01-01T10:01:00+00:00")
        docker.path.write_text(json.dumps(saved))
        terminal.send(b"\t\r")
        terminal.wait_for("Deleted stopped.", "Pending allocation", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert not docker.path.exists()
    assert (cloud.parent / "provider-requests").read_text().count("container rm") == 1


def test_dashboard_refuses_a_replacement_and_refreshes_removed_targets(
    status_inventory,
):
    asb, cloud, docker, other = status_inventory
    with asb.dashboard("-p", str(docker.root)) as terminal:
        terminal.wait_for("Pending allocation", frame=True)
        terminal.send(b"stopped")
        terminal.wait_for("Filter: stopped", "Stopped", "Review deletion", frame=True)
        saved = json.loads(docker.path.read_text())
        replacement_id = "e" * 64
        docker.path.write_text(json.dumps({**saved, "provider_id": replacement_id}))
        state = cloud.parent / "docker-status.json"
        state.write_text(
            json.dumps({**json.loads(state.read_text()), "Id": replacement_id})
        )
        terminal.click("Review deletion")
        terminal.wait_for("Selection changed", "[Enter] Dashboard")
        assert b"bind-mounted" not in terminal.output
        terminal.send(b"\r")
        terminal.wait_for(
            "Filter: stopped", "Stopped", frame=True, from_byte=len(terminal.output)
        )
        docker.path.unlink()
        terminal.send(b"R")
        terminal.wait_for(
            other.name, "Pending allocation", "1 machine", frame=True, timeout=3
        )
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert "container rm" not in (cloud.parent / "provider-requests").read_text()


def test_dashboard_supports_compact_keyboard_navigation(status_inventory):
    asb, _, docker, other = status_inventory
    other.path.unlink()
    with asb.dashboard("-p", str(docker.root), width=40, height=12) as terminal:
        terminal.wait_for("Stopped", "▸ Open agent shell", frame=True, timeout=3)
        terminal.send(b"\t")
        terminal.wait_for("▸ Open admin shell", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
