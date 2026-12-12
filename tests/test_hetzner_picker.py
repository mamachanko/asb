import os
import re
import select
import struct
import subprocess
import sys
import time

import pytest

fcntl = pytest.importorskip("fcntl")
termios = pytest.importorskip("termios")

_SIMULATED_HETZNER = r"""
import io
import json
import os
from pathlib import Path
from urllib import request

from asb.cli import app


def server(name, cores, memory, disk, prices, *, architecture="x86"):
    return {
        "name": name,
        "architecture": architecture,
        "cores": cores,
        "memory": memory,
        "disk": disk,
        "locations": [
            {"name": city, "available": available}
            for city, (_, available) in prices.items()
        ],
        "prices": [
            {"location": city, "price_monthly": {"gross": amount}}
            for city, (amount, _) in prices.items()
        ],
    }


def simulated_urlopen(req, *, timeout):
    url = req.full_url if isinstance(req, request.Request) else req
    if url.startswith("https://ipwho.is/"):
        Path("ip-lookup").touch()
        if os.environ["ASB_TEST_IP_OVERLAY"] == "success":
            return io.BytesIO(
                b'{"success": true, "city": "Berlin", "latitude": 52.52, '
                b'"longitude": 13.405}'
            )
        raise OSError("Simulated IP service timeout")
    assert url.startswith("https://api.hetzner.cloud/v1"), url
    assert req.get_method() == "GET"
    assert req.get_header("Authorization") == "Bearer simulated"
    if "/pricing" in url:
        response = {
            "pricing": {
                "currency": "EUR",
                "primary_ips": [
                    {
                        "type": ip,
                        "prices": [
                            {"location": city, "price_monthly": {"gross": amount}}
                            for city in ("fsn1", "nbg1", "hel1", "ash")
                        ],
                    }
                    for ip, amount in (("ipv4", "0.60"), ("ipv6", "0.20"))
                ],
            }
        }
    else:
        assert "/server_types?" in url, url
        response = {
            "server_types": [
                server("cx23", 2, 4, 40, {"nbg1": ("4.00", False)}),
                server("cx33", 4, 8, 80, {
                    "fsn1": ("7.20", True), "hel1": ("8.20", True),
                }),
                server("ccx13", 2, 8, 80, {"fsn1": ("9.20", True)}),
                server(
                    "cax21", 8, 16, 160, {"ash": ("9.95", True)}, architecture="arm",
                ),
            ],
            "meta": {"pagination": {"next_page": None}},
        }
    return io.BytesIO(json.dumps(response).encode())


request.urlopen = simulated_urlopen
app()
"""
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


class Terminal:
    def __init__(self, process, master):
        self.process = process
        self.master = master
        self.output = bytearray()

    def send(self, keys):
        os.write(self.master, keys)

    def click(self, label):
        frame = self.output.rsplit(b"\x1b[H", 1)[-1].decode()
        for row, line in enumerate(_ANSI.sub("", frame).splitlines(), start=1):
            if label in line:
                column = line.index(label) + 1
                self.send(f"\x1b[<0;{column};{row}M".encode())
                return
        pytest.fail(f"{label!r} is missing from:\n{frame}")

    def wait_for(self, *expected, from_byte=0):
        deadline = time.monotonic() + 8
        while True:
            output = _ANSI.sub("", self.output[from_byte:].decode(errors="replace"))
            if all(fragment in output for fragment in expected):
                return output
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.master], [], [], remaining)[0]:
                break
            try:
                chunk = os.read(self.master, 65536)
            except OSError:
                break
            if not chunk:
                break
            self.output.extend(chunk)
        pytest.fail(f"Expected {expected!r} in terminal output:\n{output}")


@pytest.fixture
def terminal(tmp_path, request):
    public_key = tmp_path / "test.pub"
    public_key.write_text(
        "ssh-ed25519 "
        "AAAAC3NzaC1lZDI1NTE5AAAAIAABAgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4f "
        "test@example\n"
    )
    master, slave = os.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 25, 118, 0, 0))
    env = {
        **os.environ,
        "HCLOUD_TOKEN": "simulated",
        "HCLOUD_PROJECT": "test Hetzner project",
        "TERM": "xterm-256color",
        "COLUMNS": "118",
        "LINES": "25",
        "NO_COLOR": "1",
        "ASB_TEST_IP_OVERLAY": getattr(request, "param", "failure"),
        "DOCKER_HOST": "unix:///unreachable-docker.sock",
    }
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            _SIMULATED_HETZNER,
            "machine",
            "--project",
            str(tmp_path),
            "create",
            "--backend",
            "hetzner",
            "--name",
            "sandbox",
            "--ssh-key",
            str(public_key),
        ],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        cwd=tmp_path,
        env=env,
    )
    os.close(slave)
    try:
        yield Terminal(process, master)
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        os.close(master)
        assert not (tmp_path / ".asb").exists()


def test_enter_reviews_the_available_recommendation(terminal):
    picker = terminal.wait_for(
        "MACHINE CAPACITY",
        "Recommended",
        "Falkenstein",
        "cx33",
        "4 vCPU",
        "8 GB RAM",
        "80 GB disk",
        "8.00 EUR",
        "Sold out",
        "Esc cancel",
    )
    bars = {
        int(cores): (len(filled), len(filled + remainder))
        for cores, filled, remainder in re.findall(r"(\d+) vCPU (━+)(─*)", picker)
    }
    assert bars[4][0] == 2 * bars[2][0]
    assert bars[4][1] == bars[2][1]

    start = len(terminal.output)
    terminal.send(b"\r")
    terminal.wait_for(
        "Falkenstein (fsn1)",
        "cx33",
        "Estimated monthly total",
        "8.00 EUR",
        from_byte=start,
    )


def test_lookup_failure_keeps_the_offer_selectable(terminal, tmp_path):
    terminal.wait_for("Your location is off")
    assert not (tmp_path / "ip-lookup").exists()

    start = len(terminal.output)
    terminal.send(b"l")
    terminal.wait_for("IP lookup unavailable", from_byte=start)

    start = len(terminal.output)
    terminal.send(b"\r")
    terminal.wait_for(
        "Falkenstein (fsn1)",
        "Estimated monthly total",
        "8.00 EUR",
        from_byte=start,
    )


def test_arrow_keys_skip_an_unavailable_offer(terminal):
    terminal.wait_for("Esc cancel")

    start = len(terminal.output)
    terminal.send(b"\x1b[A")
    terminal.wait_for("◆ Helsinki · hel1", from_byte=start)

    start = len(terminal.output)
    terminal.send(b"\x1b[A")
    terminal.wait_for("▸ ccx13", from_byte=start)

    start = len(terminal.output)
    terminal.send(b"\r")
    terminal.wait_for(
        "Falkenstein (fsn1) · ccx13",
        "Estimated monthly total",
        "10.00 EUR",
        from_byte=start,
    )


def test_mouse_browses_the_full_catalog_and_carries_offer_into_review(terminal):
    preferred = terminal.wait_for("Esc cancel", "Sold out")
    assert "cax21" not in preferred

    start = len(terminal.output)
    terminal.click("cx23")
    terminal.wait_for("▸ cx33", "◆ Falkenstein · fsn1", "Esc cancel", from_byte=start)

    start = len(terminal.output)
    terminal.click("All offers")
    terminal.wait_for("cax21", "Preferred", "Esc cancel", from_byte=start)

    start = len(terminal.output)
    terminal.click("cax21")
    terminal.wait_for("▸ cax21", "◆ Ashburn · ash", "Esc cancel", from_byte=start)

    start = len(terminal.output)
    terminal.click("Review")
    terminal.wait_for(
        "Ashburn (ash) · cax21",
        "arm",
        "160 GB disk",
        "Estimated monthly total",
        "10.75 EUR",
        from_byte=start,
    )


def test_back_keeps_the_highlight_and_cancel_closes_the_picker(terminal):
    terminal.wait_for("Esc cancel")
    start = len(terminal.output)
    terminal.send(b"\t\t\r")
    terminal.wait_for("cax21", "Preferred", "Esc cancel", from_byte=start)

    start = len(terminal.output)
    terminal.click("cax21")
    terminal.wait_for("▸ cax21", "Esc cancel", from_byte=start)

    start = len(terminal.output)
    terminal.send(b"\r")
    terminal.wait_for(
        "Purchase this VPS?", "b to choose another offer", from_byte=start
    )

    start = len(terminal.output)
    terminal.send(b"b\r")
    terminal.wait_for("▸ cax21", "◆ Ashburn · ash", "Esc cancel", from_byte=start)

    start = len(terminal.output)
    terminal.click("Cancel")
    terminal.wait_for("Cancelled.", from_byte=start)
    assert terminal.process.wait(timeout=3) == 0


@pytest.mark.parametrize("terminal", ["success"], indirect=True)
def test_ip_overlay_can_be_hidden(terminal):
    terminal.wait_for("Your location is off", "Esc cancel")

    start = len(terminal.output)
    terminal.click("Locate me by IP")
    terminal.wait_for(
        "Berlin · IP estimate", "km apart", "Hide my location", from_byte=start
    )

    start = len(terminal.output)
    terminal.click("Hide my location")
    terminal.wait_for("Your location is off", "Locate me by IP", from_byte=start)

    start = len(terminal.output)
    terminal.send(b"\x1b")
    terminal.wait_for("Cancelled.", from_byte=start)
    assert terminal.process.wait(timeout=3) == 0
