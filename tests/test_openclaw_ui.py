"""Drive the foreground Control UI against a disposable loopback gateway."""

import json
import os
import re
import select
import shlex
import signal
import socket
import sys
import termios
import threading
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest


@pytest.fixture
def gateway():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Upgrade") == "websocket":
                self.protocol_version = "HTTP/1.1"
                self.send_response(101)
                self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade")
                self.send_header("Sec-WebSocket-Accept", "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")
                self.end_headers()
                assert self.rfile.read(8) == b"\x81\x82\x01\x02\x03\x04ik"
                self.wfile.write(b"\x81\x02hi")
                if not self.rfile.read(1):
                    self.server.disconnected.set()
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(
                b'{"ready":true}' if self.path == "/readyz" else b"Control UI"
            )

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.disconnected = threading.Event()
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def browser_opener(subprocess_cloud, docker_log_launcher):
    asb, _ = subprocess_cloud
    docker_log_launcher.write_text("""#!/bin/sh
echo guest-only-secret >&2
test "$*" = "dashboard --json --browser-only" || exit 1
echo '{"ok":true,"browserUrl":"http://127.0.0.1:18789/#bootstrapToken=pair-secret&bootstrapProfile=owner&gatewayUrl=ws%3A%2F%2F127.0.0.1%3A18789"}'
""")
    browser = Path(__file__).parent / "fixtures/ui_browser.py"
    asb.environment["BROWSER"] = shlex.join(
        (sys.executable, str(browser), "%s", "--simulated")
    )


@pytest.fixture
def web_ui(status_inventory, browser_opener, gateway):
    asb, cloud, docker, _ = status_inventory
    state = cloud.parent / "docker-status.json"
    data = json.loads(state.read_text())
    data["Config"]["Cmd"] = ["runsvdir", "/home/agent/services"]
    data["State"]["Status"] = "running"
    data["gateway_port"] = gateway.server_port
    state.write_text(json.dumps(data))
    return asb, docker


@pytest.fixture
def hetzner_ui(ready_hetzner, browser_opener, gateway):
    asb, cloud, guest, machine_id = ready_hetzner
    state = json.loads(guest.read_text())
    guest.write_text(json.dumps({**state, "gateway_port": gateway.server_port}))
    return asb, cloud, guest, machine_id


def test_browser_connects_over_verified_ssh(hetzner_ui, tmp_path):
    asb, _, _, machine_id = hetzner_ui
    with asb.dashboard("ui", machine_id, group="openclaw") as tty:
        mode = termios.tcgetattr(tty.master)
        output = tty.wait_for("sandbox", "http://127.0.0.1:", "Ctrl+C")
        url = (tmp_path / "opened").read_text()
        assert url.split("#")[0] in output
        assert parse_qs(urlsplit(url).fragment)["bootstrapToken"] == ["pair-secret"]
        assert "secret" not in output and "bootstrap" not in output
        tty.process.send_signal(signal.SIGINT)
        assert tty.process.wait(timeout=4) == 130
        assert termios.tcgetattr(tty.master) == mode


@pytest.mark.parametrize(
    ("change", "diagnostic"),
    [
        ("host_key", "Host key verification failed"),
        ("address", "Owned guest networking differs"),
        ("server", "Hetzner ownership is ambiguous"),
    ],
)
def test_hetzner_change_during_handoff_blocks_browser(
    hetzner_ui, tmp_path, docker_log_launcher, change, diagnostic
):
    asb, cloud, guest, machine_id = hetzner_ui
    target = guest if change == "host_key" else cloud
    state = json.loads(target.read_text())
    if change == "host_key":
        state["host_key"] = "changed"
    elif change == "address":
        state["servers"][0]["public_net"]["ipv4"]["ip"] = "192.0.2.21"
    else:
        state["servers"][0]["id"] += 1
    changed = shlex.quote(json.dumps(state))
    with docker_log_launcher.open("a") as launcher:
        launcher.write(f"echo {changed} > {shlex.quote(str(target))}\n")
    with asb.dashboard("ui", machine_id, group="oc") as tty:
        tty.wait_for(diagnostic)
        assert tty.process.wait(timeout=4) == 1
        assert not (tmp_path / "attempted").exists()


@pytest.fixture(params=[False, True])
def occupied(request):
    if not request.param:
        yield False
        return
    try:
        listener = socket.create_server(("127.0.0.1", 18789))
    except OSError:
        # A local OpenClaw gateway may already own the port.
        yield True
    else:
        with listener:
            yield True


@pytest.fixture
def fresh_web_ui(web_ui, tmp_path):
    asb, docker = web_ui
    asb.environment.pop("CI", None)
    state = tmp_path / "docker-status.json"
    state.write_text(json.dumps({**json.loads(state.read_text()), "fresh": True}))
    (tmp_path / "npm.json").write_text(
        json.dumps(
            {"dist-tags": {"latest": "2026.11.12"}, "versions": {"2026.11.12": {}}}
        )
    )
    return asb, docker


def test_ui_installs_then_opens_the_browser_without_a_second_choice(
    fresh_web_ui, tmp_path
):
    asb, docker = fresh_web_ui
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        tty.wait_for(
            "Install OpenClaw?",
            "stopped · Docker · recorded",
            "Control UI",
            frame=True,
            timeout=4,
        )
        tty.click("Install and connect")
        tty.wait_for("Latest stable", "Target    stopped · Docker", frame=True)
        tty.send(b"\r")
        tty.wait_for("✓  Checked Codex setup")
        tty.wait_for("http://127.0.0.1:", "[Ctrl+C] stop forwarding")
        history = tty.scrollback()
        assert history.count("stopped OpenClaw gateway is ready.") == 1
        assert history.count("Release   OpenClaw 2026.11.12") == 1
        assert (tmp_path / "opened").exists()
        assert b"[Esc] Finish" not in tty.output
        assert not (tmp_path / "downloads").exists()
        assert b"OpenClaw chat" not in tty.output
        tty.process.send_signal(signal.SIGINT)
        assert tty.process.wait(timeout=4) == 130


def test_ui_cancels_before_install_in_a_text_terminal(fresh_web_ui, tmp_path):
    asb, docker = fresh_web_ui
    with asb.dashboard(
        "-p", str(docker.root), "ui", docker.name, group="oc", term="dumb"
    ) as tty:
        tty.wait_for(
            "Install OpenClaw?", "stopped · Docker · recorded", "Cancel", "Choice"
        )
        tty.send(b"\r")
        tty.wait_for("Cancelled.")
        assert tty.process.wait(timeout=4) == 0
        assert b"Latest stable" not in tty.output
    assert not (tmp_path / "attempted").exists()


def test_ui_rejects_inventory_change_during_release_choice(fresh_web_ui, tmp_path):
    asb, docker = fresh_web_ui
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        tty.wait_for("Install and connect", frame=True)
        tty.click("Install and connect")
        tty.wait_for("Latest stable", frame=True)
        (docker.root / ".asb/inventory.json").write_text(
            json.dumps({"id": "f" * 32, "version": 1})
        )
        tty.send(b"\r")
        tty.wait_for("changed")
        assert tty.process.wait(timeout=4) == 1
        assert b"Recording the requested" not in tty.output
    assert not (tmp_path / "attempted").exists()


def test_ui_does_not_open_after_install_verification_fails(fresh_web_ui, tmp_path):
    asb, docker = fresh_web_ui
    state = tmp_path / "docker-status.json"
    state.write_text(
        json.dumps({**json.loads(state.read_text()), "failed_gateway": True})
    )
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        tty.wait_for("Install and connect", frame=True)
        tty.click("Install and connect")
        tty.wait_for("Latest stable", frame=True)
        tty.send(b"\r")
        tty.wait_for("Gateway health check failed", "Retry:")
        assert tty.process.wait(timeout=4) == 1
        assert b"OpenClaw chat" not in tty.output
    assert not (tmp_path / "attempted").exists()


@pytest.mark.parametrize("from_menu", [False, True])
def test_guided_install_can_open_the_browser_instead_of_chat(
    web_ui, tmp_path, from_menu
):
    asb, docker = web_ui
    asb.environment.pop("CI", None)
    args = () if from_menu else ("install", docker.name)
    with asb.dashboard("-p", str(docker.root), *args, group="oc") as tty:
        if from_menu:
            tty.wait_for("▸ Install OpenClaw", frame=True)
            tty.send(b"\r")
        tty.wait_for("▸ Open terminal UI", "Open web UI", frame=True)
        tty.click("Open web UI")
        tty.wait_for("http://127.0.0.1:", "Ctrl+C", timeout=4)
        assert (tmp_path / "opened").exists()
        position = len(tty.output)
        tty.process.send_signal(signal.SIGINT)
        if from_menu:
            tty.wait_for(
                "▸ Install OpenClaw", frame=True, from_byte=position, timeout=3
            )
            tty.send(b"\x1b")
        assert tty.process.wait(timeout=4) == (0 if from_menu else 130)


def test_browser_connects_through_displayed_address(web_ui, tmp_path, occupied):
    asb, docker = web_ui
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        mode = termios.tcgetattr(tty.master)
        output = tty.wait_for(
            "stopped · Docker · recorded", "http://127.0.0.1:", "[o] reopen", "[Ctrl+C]"
        )
        base = re.search(r"http://127\.0\.0\.1:\d+/", output)[0]
        if occupied:
            assert urlsplit(base).port != 18789
        url = (tmp_path / "opened").read_text()
        assert url.startswith(base + "#")
        assert parse_qs(urlsplit(url).fragment) == {
            "bootstrapToken": ["pair-secret"],
            "bootstrapProfile": ["owner"],
            "gatewayUrl": [base.replace("http:", "ws:").rstrip("/")],
        }
        assert "secret" not in output and "bootstrap" not in output
        tty.process.send_signal(signal.SIGINT)
        assert tty.process.wait(timeout=4) == 130
        assert termios.tcgetattr(tty.master) == mode


def test_preserves_owner_handoff_on_older_releases(
    web_ui, docker_log_launcher, tmp_path
):
    asb, docker = web_ui
    docker_log_launcher.write_text("""#!/bin/sh
if test "$*" = "dashboard --json --browser-only"; then
    echo "error: unknown option '--browser-only'" >&2
    exit 1
fi
test "$*" = "dashboard --json" || exit 1
echo '{"ok":true,"url":"http://127.0.0.1:18789/#token=shared-secret",
"browserUrl":"http://127.0.0.1:18789/#bootstrapToken=pair-secret&bootstrapProfile=owner&gatewayUrl=ws%3A%2F%2F127.0.0.1%3A18789"}'
""")
    with asb.dashboard(
        "-p", str(docker.root), "ui", docker.qualified_id, group="openclaw"
    ) as tty:
        output = tty.wait_for("Ctrl+C", timeout=4)
        handoff = (tmp_path / "opened").read_text()
        assert "bootstrapToken=pair-secret" in handoff
        assert "shared-secret" not in handoff
        assert "secret" not in output
        tty.process.send_signal(signal.SIGINT)
        assert tty.process.wait(timeout=4) == 130


def test_unreachable_forwarding_target_never_opens_browser(web_ui, gateway, tmp_path):
    asb, docker = web_ui
    gateway.shutdown()
    gateway.server_close()
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        tty.wait_for("Could not reach the OpenClaw gateway", timeout=4)
        assert tty.process.wait(timeout=4) == 1
        assert not (tmp_path / "attempted").exists()


@contextmanager
def websocket(address):
    _, port = address
    with socket.create_connection(address, timeout=3) as client:
        client.sendall(
            b"GET / HTTP/1.1\r\n"
            + f"Host: 127.0.0.1:{port}\r\n".encode()
            + b"Upgrade: websocket\r\nConnection: Upgrade\r\n"
            b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
            b"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        with client.makefile("rb") as stream:
            assert stream.readline().startswith(b"HTTP/1.1 101")
            for line in stream:
                if line == b"\r\n":
                    break
            client.sendall(b"\x81\x82\x01\x02\x03\x04ik")
            assert stream.read(4) == b"\x81\x02hi"
            yield stream


def test_ssh_failure_closes_active_websocket(hetzner_ui, gateway):
    asb, _, guest, _ = hetzner_ui
    with asb.dashboard("ui", group="oc") as tty:
        mode = termios.tcgetattr(tty.master)
        output = tty.wait_for("Ctrl+C")
        port = int(re.search(r"http://127\.0\.0\.1:(\d+)/", output)[1])
        address = ("127.0.0.1", port)
        with websocket(address) as first, websocket(address) as second:
            # Drop the simulated SSH session carrying the second WebSocket.
            os.kill(int((guest.parent / "active-ssh").read_text()), signal.SIGTERM)
            tty.wait_for("Control UI forwarding failed")
            assert tty.process.wait(timeout=4) == 1
            assert not second.read(1)
            assert not first.read(1)
            assert gateway.disconnected.wait(timeout=2)
        assert termios.tcgetattr(tty.master) == mode
        with pytest.raises(OSError):
            socket.create_connection(address, timeout=1)


def test_shutdown_closes_active_websocket_and_allows_repeat_run(
    web_ui, gateway, tmp_path, docker_log_launcher
):
    asb, docker = web_ui
    for _ in range(2):
        gateway.disconnected.clear()
        with asb.dashboard(
            "-p", str(docker.root), "ui", docker.name, group="oc"
        ) as tty:
            output = tty.wait_for("Ctrl+C")
            port = int(re.search(r"http://127\.0\.0\.1:(\d+)/", output)[1])
            address = ("127.0.0.1", port)
            with websocket(address) as stream:
                launcher = docker_log_launcher.read_text()
                for token in ("fresh-secret", "another-secret"):
                    docker_log_launcher.write_text(
                        launcher.replace("pair-secret", token)
                    )
                    offset = len(tty.output)
                    tty.send(b"o")
                    reopened = tty.wait_for("[o] reopen", "Ctrl+C", from_byte=offset)
                    assert "secret" not in reopened and "bootstrap" not in reopened
                    url = (tmp_path / "opened").read_text()
                    assert url.startswith(f"http://127.0.0.1:{port}/#")
                    assert parse_qs(urlsplit(url).fragment)["bootstrapToken"] == [token]
                    assert not gateway.disconnected.is_set()
                docker_log_launcher.write_text(launcher)
                tty.process.send_signal(signal.SIGINT)
                assert tty.process.wait(timeout=4) == 130
                assert not stream.read(1)
                assert gateway.disconnected.wait(timeout=2)
            with pytest.raises(OSError):
                socket.create_connection(address, timeout=1)


def test_relay_failure_stops_forwarding(web_ui, gateway):
    asb, docker = web_ui
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        output = tty.wait_for("Ctrl+C")
        port = int(re.search(r"http://127\.0\.0\.1:(\d+)/", output)[1])
        address = ("127.0.0.1", port)
        gateway.shutdown()
        gateway.server_close()
        with socket.create_connection(address, timeout=3) as client:
            assert not client.recv(1)
        tty.wait_for("Control UI forwarding failed", timeout=3)
        assert tty.process.wait(timeout=4) == 1
        with pytest.raises(OSError):
            socket.create_connection(address, timeout=1)


def test_start_requires_consent_before_opening_browser(web_ui, tmp_path):
    asb, docker = web_ui
    state = tmp_path / "docker-status.json"
    data = json.loads(state.read_text())
    data.update(State={"Status": "exited"})
    state.write_text(json.dumps(data))
    args = ("-p", str(docker.root), "ui", docker.name)
    with asb.dashboard(*args, group="oc", term="dumb") as tty:
        tty.wait_for(
            "Start stopped · Docker · recorded and open the Control UI?", timeout=3
        )
        tty.send(b"n\r")
        assert tty.process.wait(timeout=3) == 0
        assert json.loads(state.read_text())["State"]["Status"] == "exited"
    assert not (tmp_path / "attempted").exists()
    with asb.dashboard(*args, "--start", group="oc") as tty:
        tty.wait_for("Ctrl+C")
        assert (tmp_path / "opened").exists()
        tty.process.send_signal(signal.SIGINT)
        assert tty.process.wait(timeout=4) == 130
        assert json.loads(state.read_text())["State"]["Status"] == "running"


@pytest.fixture
def unhealthy_web_ui(web_ui, tmp_path):
    asb, docker = web_ui
    state = tmp_path / "docker-status.json"
    state.write_text(
        json.dumps({**json.loads(state.read_text()), "failed_gateway": True})
    )
    return asb, docker, state


def test_ui_stops_when_recovery_fails(unhealthy_web_ui, tmp_path):
    asb, docker, state = unhealthy_web_ui
    state.write_text(
        json.dumps({**json.loads(state.read_text()), "restore_failure": True})
    )
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        tty.wait_for("Restore gateway", frame=True)
        tty.click("Restore gateway")
        tty.wait_for("Gateway health check failed", "Retry:")
        assert tty.process.wait(timeout=4) == 1
    assert not (tmp_path / "attempted").exists()


def test_ui_wont_restore_on_a_replacement(unhealthy_web_ui, tmp_path, replace_target):
    asb, docker, state = unhealthy_web_ui
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        tty.wait_for("Restore gateway", frame=True)
        replace_target(docker)
        tty.click("Restore gateway")
        tty.wait_for("changed")
        assert tty.process.wait(timeout=4) == 1
    assert json.loads(state.read_text())["failed_gateway"]
    assert not (tmp_path / "attempted").exists()


def test_ui_restores_installed_gateway_then_opens_browser(unhealthy_web_ui, tmp_path):
    asb, docker, state = unhealthy_web_ui
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        tty.wait_for(
            "Gateway health check failed",
            "Restore gateway",
            "2026.11.12",
            "▸ [Esc] Cancel",
            frame=True,
            timeout=4,
        )
        tty.click("Restore gateway")
        tty.wait_for("http://127.0.0.1:", "Ctrl+C")
        assert (tmp_path / "opened").exists()
        assert b"OpenClaw chat" not in tty.output
        tty.process.send_signal(signal.SIGINT)
        assert tty.process.wait(timeout=4) == 130
    assert not (tmp_path / "downloads").exists()
    assert not json.loads(state.read_text())["failed_gateway"]


def test_termination_releases_browser_handoff(web_ui, tmp_path):
    asb, docker = web_ui
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        tty.wait_for("Ctrl+C")
        assert (tmp_path / "handoff").is_symlink()
        tty.process.terminate()
        tty.process.wait(timeout=4)
        assert not (tmp_path / "handoff").resolve().exists()


def test_unattended_command_does_not_pair_a_browser(web_ui, tmp_path):
    asb, docker = web_ui
    with asb.dashboard(
        "-p", str(docker.root), "ui", docker.name, group="oc", capture_stdout=True
    ) as tty:
        tty.wait_for("requires an interactive terminal", timeout=3)
        assert tty.process.wait(timeout=3) != 0
        assert not (tmp_path / "attempted").exists()


def test_replaced_inventory_during_handoff_blocks_browser(
    web_ui, tmp_path, docker_log_launcher
):
    asb, docker = web_ui
    inventory = docker.root / ".asb/inventory.json"
    replacement = json.dumps({"id": "e" * 32, "version": 1})
    script = docker_log_launcher.read_text()
    docker_log_launcher.write_text(
        script + f"echo '{replacement}' > {shlex.quote(str(inventory))}\n"
    )
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        assert tty.process.wait(timeout=8) == 1
        tty.drain()
        assert "secret" not in tty.scrollback()
        assert not (tmp_path / "attempted").exists()


def test_never_passes_shared_credentials_to_browser(
    web_ui, tmp_path, docker_log_launcher
):
    asb, docker = web_ui
    docker_log_launcher.write_text(
        docker_log_launcher.read_text().replace(
            "#bootstrapToken", "#token=shared-secret&bootstrapToken"
        )
    )
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        output = tty.wait_for("Ctrl+C")
        assert "shared-secret" not in (tmp_path / "opened").read_text()
        assert "secret" not in output
        tty.process.send_signal(signal.SIGINT)
        assert tty.process.wait(timeout=4) == 130


def test_stopping_forwarding_returns_to_the_openclaw_menu(
    web_ui, status_inventory, tmp_path
):
    asb, docker = web_ui
    _, _, _, other = status_inventory
    other.path.write_text("invalid")
    with asb.dashboard("-p", str(docker.root), group="openclaw") as tty:
        tty.wait_for("Open web UI", frame=True, timeout=2)
        tty.click("Open web UI")
        tty.wait_for("Could not check 1", "Filter:", "stopped", frame=True)
        tty.send(b"stop\r")
        tty.wait_for("stopped", "http://127.0.0.1:", "Ctrl+C")
        assert (tmp_path / "opened").exists()
        tty.process.send_signal(signal.SIGINT)
        tty.wait_for("▸ Open web UI", "[Esc] Exit", frame=True)
        tty.send(b"\r")
        tty.wait_for("Filter: stop", "▸ stopped", frame=True)
        tty.send(b"\x1b")
        tty.wait_for("[Esc] Cancel", "▸ stopped", frame=True)
        tty.send(b"\x1b")
        tty.wait_for("▸ Open web UI", "[Esc] Exit", frame=True)
        tty.send(b"\x1b")
        assert tty.process.wait(timeout=5) == 0


def test_dashboard_web_ui_keeps_filtered_target_after_cancel_and_stop(web_ui, tmp_path):
    asb, docker = web_ui
    state = tmp_path / "docker-status.json"
    data = json.loads(state.read_text())
    data["State"]["Status"] = "exited"
    state.write_text(json.dumps(data))
    with asb.dashboard("-p", str(docker.root)) as tty:
        tty.wait_for("Pending allocation", frame=True)
        tty.send(b"stop")
        tty.wait_for("Filter: stop", "Stopped", "Open web UI", frame=True, timeout=3)
        tty.click("Open web UI")
        tty.wait_for(
            "Start stopped · Docker · recorded and open the Control UI?",
            "▸ Cancel",
            frame=True,
        )
        tty.send(b"\x1b")
        tty.wait_for("Cancelled.")
        tty.wait_for("Filter: stop", "Stopped", "Open web UI", frame=True)
        assert not (tmp_path / "attempted").exists()
        tty.click("Open web UI")
        tty.wait_for("Start and connect", frame=True)
        tty.click("Start and connect")
        tty.wait_for("stopped", "http://127.0.0.1:", "Ctrl+C")
        assert (tmp_path / "opened").exists()
        tty.process.send_signal(signal.SIGINT)
        tty.wait_for("Filter: stop", "Healthy", "▸  stopped", frame=True)
        tty.send(b"\x1b")
        tty.wait_for("[Esc] Close", "Open web UI", frame=True)
        tty.send(b"\x1b")
        assert tty.process.wait(timeout=5) == 0
        tty.drain()
        history = tty.scrollback()
        assert history.count("Cancelled.") == 1
        assert history.count("Forwarding stopped.") == 1


def test_retry_browser_after_failed_launch(web_ui, tmp_path):
    asb, docker = web_ui
    asb.environment.pop("CI", None)
    gate = tmp_path / "hold-inspect"
    gate.touch()
    fail = tmp_path / "fail-launch"
    fail.touch()
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        mode = termios.tcgetattr(tty.master)
        tty.wait_for("Checking power for stopped")
        tty.send(b"o")
        gate.unlink()
        offset = 0
        for attempt in range(2):
            output = tty.wait_for(
                "Could not open", "[o] retry", "Ctrl+C", from_byte=offset
            )
            assert "secret" not in output and "bootstrap" not in output
            assert not (tmp_path / "opened").exists()
            offset = len(tty.output)
            if attempt == 0:
                base = re.search(r"http://127\.0\.0\.1:\d+/", output)[0]
                assert not select.select([tty.master], [], [], 0.6)[0]
            else:
                fail.unlink()
            tty.send(b"o")
        output = tty.wait_for("[o] reopen", "Ctrl+C", from_byte=len(tty.output))
        assert "secret" not in output and "bootstrap" not in output
        assert (tmp_path / "opened").read_text().startswith(base + "#")
        tty.process.send_signal(signal.SIGINT)
        assert tty.process.wait(timeout=4) == 130
        assert termios.tcgetattr(tty.master) == mode
        tty.drain()
        history = tty.scrollback()
        assert "[o]" not in history and "[Ctrl+C]" not in history
        assert history.count(base) == 1


def test_control_c_interrupts_a_stalled_retry(web_ui, tmp_path):
    asb, docker = web_ui
    asb.environment.pop("CI", None)
    fail = tmp_path / "fail-launch"
    fail.touch()
    with (
        socket.create_server(("127.0.0.1", 0)) as opener,
        asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty,
    ):
        mode = termios.tcgetattr(tty.master)
        tty.wait_for("[o] retry", "Ctrl+C")
        fail.unlink()
        (tmp_path / "stall-launch").write_text(str(opener.getsockname()[1]))
        tty.send(b"o")
        opener.settimeout(5)
        with opener.accept()[0] as child:
            tty.wait_for(
                "Connecting to the Control UI", from_byte=len(tty.output), timeout=2
            )
            tty.process.send_signal(signal.SIGINT)
            assert tty.process.wait(timeout=4) == 130
            assert termios.tcgetattr(tty.master) == mode
            child.settimeout(1)
            assert not child.recv(1)


def test_control_c_interrupts_guest_pairing(web_ui, docker_log_launcher):
    asb, docker = web_ui
    with (
        socket.create_server(("127.0.0.1", 0)) as guest,
        asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty,
    ):
        mode = termios.tcgetattr(tty.master)
        tty.wait_for("[o] reopen")
        docker_log_launcher.write_text(f"""#!{sys.executable}
import socket
with socket.create_connection({guest.getsockname()!r}, timeout=10) as wait:
    wait.recv(1)
""")
        tty.send(b"o")
        guest.settimeout(4)
        with guest.accept()[0]:
            tty.process.send_signal(signal.SIGINT)
            assert tty.process.wait(timeout=3) == 130
            assert termios.tcgetattr(tty.master) == mode


def test_reopen_rechecks_tunnel_after_pairing(web_ui, tmp_path, docker_log_launcher):
    asb, docker = web_ui
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        tty.wait_for("[o] reopen")
        (tmp_path / "attempted").unlink()
        state = tmp_path / "docker-status.json"
        stopped = json.loads(state.read_text())
        stopped["State"]["Status"] = "exited"
        with docker_log_launcher.open("a") as launcher:
            launcher.write(
                f"echo {shlex.quote(json.dumps(stopped))} > {shlex.quote(str(state))}\n"
            )
        tty.send(b"o")
        assert tty.process.wait(timeout=5) == 1
        assert not (tmp_path / "attempted").exists()


def test_guest_emits_only_pairing_fields(browser_opener, docker_log_launcher, tmp_path):
    import subprocess

    from simulated_guest import guest_command

    from asb import _guest_openclaw

    docker_log_launcher.write_text(
        docker_log_launcher.read_text().replace(
            "#bootstrapToken", "?key=query-secret#token=shared-secret&bootstrapToken"
        )
    )
    result = subprocess.run(
        guest_command(
            tmp_path,
            Path(_guest_openclaw.__file__).read_text(),
            "dashboard",
            "docker",
        ),
        text=True,
        capture_output=True,
        check=True,
    )
    assert "pair-secret" in result.stdout
    for secret in ("shared-secret", "query-secret", "guest-only-secret"):
        assert secret not in result.stdout + result.stderr


def test_custom_control_ui_path_on_local_listener(
    web_ui, docker_log_launcher, tmp_path
):
    asb, docker = web_ui
    docker_log_launcher.write_text(
        docker_log_launcher.read_text().replace(
            "127.0.0.1:18789/#", "guest.invalid:18789/ops/dashboard/#"
        )
    )
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        output = tty.wait_for("Ctrl+C")
        url = urlsplit((tmp_path / "opened").read_text())
        assert url.path == "/ops/dashboard/"
        assert f"http://127.0.0.1:{url.port}/ops/dashboard/" in output
        assert parse_qs(url.fragment)["gatewayUrl"] == [
            f"ws://127.0.0.1:{url.port}/ops/dashboard"
        ]
        tty.process.send_signal(signal.SIGINT)
        assert tty.process.wait(timeout=4) == 130


def test_restore_needs_visible_machine_and_installed_release(unhealthy_web_ui):
    asb, docker, state = unhealthy_web_ui
    with asb.dashboard(
        "-p", str(docker.root), "ui", docker.name, group="oc", width=80, height=8
    ) as tty:
        tty.wait_for("Resize", "[Esc] Cancel", frame=True, timeout=3)
        tty.send(b"\t\r")
        termios.tcsetwinsize(tty.master, (18, 80))
        tty.wait_for(
            "stopped · Docker · recorded", "2026.11.12", "Restore gateway", frame=True
        )
        tty.send(b"\x1b")
        assert tty.process.wait(timeout=4) == 0
    assert json.loads(state.read_text())["failed_gateway"]


def test_release_picker_returns_to_gateway_choice(fresh_web_ui, tmp_path):
    asb, docker = fresh_web_ui
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        tty.wait_for("Install and connect", frame=True)
        tty.click("Install and connect")
        tty.wait_for("Latest stable", "[Esc] Back", frame=True)
        tty.send(b"\x1b")
        tty.wait_for("Install and connect", "▸ [Esc] Cancel", frame=True, timeout=3)
        tty.send(b"\x1b")
        assert tty.process.wait(timeout=4) == 0
    assert not (tmp_path / "attempted").exists()


def test_aborted_browser_request_leaves_other_tabs_and_reopen_working(web_ui, gateway):
    import struct

    asb, docker = web_ui
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        output = tty.wait_for("Ctrl+C")
        port = int(re.search(r"http://127\.0\.0\.1:(\d+)/", output)[1])
        address = ("127.0.0.1", port)
        with websocket(address):
            with socket.create_connection(address, timeout=3) as client:
                client.setsockopt(
                    socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
                )
                client.sendall(b"GET /partial HTTP/1.1\r\n")
            offset = len(tty.output)
            tty.send(b"o")
            tty.wait_for("[o] reopen", "[Ctrl+C]", from_byte=offset)
            assert not gateway.disconnected.is_set()
            tty.process.send_signal(signal.SIGINT)
            assert tty.process.wait(timeout=4) == 130


def test_new_relay_refuses_replaced_target(web_ui, replace_target):
    asb, docker = web_ui
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        output = tty.wait_for("Ctrl+C")
        port = int(re.search(r"http://127\.0\.0\.1:(\d+)/", output)[1])
        replace_target(docker)
        assert_relay_refused(tty, port)


def test_new_relay_refuses_changed_docker_context(web_ui, tmp_path):
    asb, docker = web_ui
    with asb.dashboard("-p", str(docker.root), "ui", docker.name, group="oc") as tty:
        output = tty.wait_for("Ctrl+C")
        port = int(re.search(r"http://127\.0\.0\.1:(\d+)/", output)[1])
        state = tmp_path / "docker-status.json"
        state.write_text(
            json.dumps({**json.loads(state.read_text()), "engine": "replacement"})
        )
        assert_relay_refused(tty, port)


def assert_relay_refused(tty, port):
    with (
        socket.create_connection(("127.0.0.1", port), timeout=3) as client,
        suppress(ConnectionResetError),
    ):
        client.sendall(b"GET / HTTP/1.0\r\n\r\n")
        assert not client.recv(1)
    assert tty.process.wait(timeout=4) == 1


def test_new_relay_refuses_changed_hetzner_address_after_idle(hetzner_ui):
    import time

    asb, cloud, _, machine_id = hetzner_ui
    with asb.dashboard("ui", machine_id, group="oc") as tty:
        output = tty.wait_for("Ctrl+C")
        port = int(re.search(r"http://127\.0\.0\.1:(\d+)/", output)[1])
        state = json.loads(cloud.read_text())
        state["servers"][0]["public_net"]["ipv4"]["ip"] = "192.0.2.21"
        cloud.write_text(json.dumps(state))
        time.sleep(1.1)
        assert_relay_refused(tty, port)
