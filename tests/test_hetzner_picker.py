import os
import re
import struct
import subprocess
import sys

import pytest
from pty_terminal import Terminal

fcntl = pytest.importorskip("fcntl")
termios = pytest.importorskip("termios")

_SIMULATED_HETZNER = r"""
import io
import json
import os
from pathlib import Path
from time import monotonic, sleep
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
        with Path("ip-lookup").open("a") as reads:
            reads.write("lookup\n")
        mode = os.environ["ASB_TEST_IP_OVERLAY"]
        if mode == "pending":
            deadline = monotonic() + 8
            while not Path("ip-release").exists():
                if monotonic() >= deadline:
                    raise OSError("Simulated IP service timeout")
                sleep(0.01)
            Path("ip-finished").touch()
        if mode in {"pending", "success"}:
            return io.BytesIO(
                b'{"success": true, "city": "Berlin", "latitude": 52.52, '
                b'"longitude": 13.405}'
            )
        raise OSError("Simulated IP service timeout")
    assert url.startswith("https://api.hetzner.cloud/v1"), url
    assert req.get_method() == "GET"
    assert req.get_header("Authorization") == "Bearer simulated"
    mode_file = Path("catalog-mode")
    mode = mode_file.read_text() if mode_file.exists() else "initial"
    with Path("catalog-reads").open("a") as reads:
        reads.write("pricing\n" if "/pricing" in url else "server_types\n")
    if mode == "unreachable":
        raise OSError("Simulated temporary cloud failure")
    if "/pricing" in url:
        ipv4 = {"initial": "0.60", "repriced-again": "1.20"}.get(mode, "0.90")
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
                    for ip, amount in (("ipv4", ipv4), ("ipv6", "0.20"))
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
                server("ccx13", 2, 8, 80, {
                    "fsn1": ("9.20", mode != "ccx13-sold-out"),
                }),
                server(
                    "cax21", 8, 16, 160, {"ash": ("9.95", mode != "sold-out")},
                    architecture="arm",
                ),
                server("cpx11", 1, 1, 20, {"ash": ("11.95", True)}),
                server("cpx12", 2, 2, 40, {"ash": ("12.95", True)}),
                server("cpx14", 2, 4, 80, {"ash": ("13.95", True)}),
                server("ccx63", 48, 192, 960, {"ash": ("128.95", True)}),
            ],
            "meta": {"pagination": {"next_page": None}},
        }
        if mode == "unavailable":
            for server_type in response["server_types"]:
                for location in server_type["locations"]:
                    location["available"] = False
    return io.BytesIO(json.dumps(response).encode())


request.urlopen = simulated_urlopen
app()
"""


@pytest.fixture
def terminal(tmp_path, request):
    # These journeys end before allocation; only the prerequisite probe sees tofu.
    (tmp_path / "tofu").touch(mode=0o700)
    public_key = tmp_path / "test.pub"
    public_key.write_text(
        "ssh-ed25519 "
        "AAAAC3NzaC1lZDI1NTE5AAAAIAABAgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4f "
        "test@example\n"
    )
    master, slave = os.openpty()
    settings = getattr(request, "param", {})
    width, height = settings.get("size", (118, 25))
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", height, width, 0, 0))
    env = {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "HCLOUD_TOKEN": "simulated",
        "HCLOUD_PROJECT": "test Hetzner project",
        "TERM": "xterm-256color",
        "COLUMNS": str(width),
        "LINES": str(height),
        "NO_COLOR": "1",
        "ASB_TEST_IP_OVERLAY": settings.get("ip_overlay", "failure"),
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
        terminal = Terminal(process, master)
        yield terminal
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        os.close(master)
        assert not (tmp_path / ".asb").exists()


def test_enter_reviews_the_available_recommendation(terminal):
    picker = terminal.wait_for(
        "Monthly incl. public IPs",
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
    rows = re.findall(r"(?:cx23|cx33|ccx13) +([.\d]+ EUR)", picker)
    assert rows == ["4.80 EUR", "8.00 EUR", "9.00 EUR", "10.00 EUR"]

    start = len(terminal.output)
    terminal.send(b"\r")
    terminal.wait_for(
        "Falkenstein (fsn1)",
        "cx33",
        "Estimated total",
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
        "Change offer",
        "Falkenstein (fsn1)",
        "Estimated total",
        "8.00 EUR",
        from_byte=start,
        frame=True,
    )

    start = len(terminal.output)
    terminal.click("Change offer")
    terminal.wait_for("IP lookup unavailable", from_byte=start, frame=True)
    assert (tmp_path / "ip-lookup").read_text().splitlines() == ["lookup"]


def test_arrow_keys_skip_an_unavailable_offer(terminal):
    terminal.wait_for("Esc cancel")

    start = len(terminal.output)
    terminal.send(b"\x1b[A")
    terminal.wait_for("▸ ccx13", from_byte=start)

    start = len(terminal.output)
    terminal.send(b"\x1b[B")
    terminal.wait_for("▸ cx33", "◆ Falkenstein · fsn1", from_byte=start)

    start = len(terminal.output)
    terminal.send(b"\x1b[B")
    terminal.wait_for("▸ cx33", "◆ Helsinki · hel1", from_byte=start)

    start = len(terminal.output)
    terminal.send(b"\r")
    terminal.wait_for(
        "cx33 · Helsinki (hel1)",
        "Estimated total",
        "9.00 EUR",
        from_byte=start,
    )


def test_mouse_browses_the_full_catalog_and_carries_offer_into_review(terminal):
    preferred = terminal.wait_for("Esc cancel", "Sold out")
    assert "cax21" not in preferred

    start = len(terminal.output)
    terminal.click("cx23")
    terminal.wait_for("▸ cx33", "◆ Falkenstein · fsn1", "Esc cancel", from_byte=start)

    start = len(terminal.output)
    terminal.click("Show all offers")
    terminal.wait_for("cax21", "Show preferred offers", "Esc cancel", from_byte=start)

    start = len(terminal.output)
    terminal.click("cax21")
    terminal.wait_for("▸ cax21", "◆ Ashburn · ash", "Esc cancel", from_byte=start)

    start = len(terminal.output)
    terminal.click("Review")
    terminal.wait_for(
        "cax21 · Ashburn (ash)",
        "160 GB disk",
        "Estimated total",
        "10.75 EUR",
        from_byte=start,
    )


@pytest.mark.parametrize(
    "terminal", [{"ip_overlay": "success", "size": (118, 16)}], indirect=True
)
def test_review_and_quote_changes_preserve_picker_session(terminal, tmp_path):
    terminal.wait_for("Your location is off", frame=True)
    start = len(terminal.output)
    terminal.send(b"l")
    terminal.wait_for("Berlin · IP estimate", from_byte=start, frame=True)

    start = len(terminal.output)
    terminal.send(b"\t\t\r")
    terminal.wait_for("cax21", "Show preferred offers", from_byte=start, frame=True)

    start = len(terminal.output)
    terminal.click("Sort:")
    terminal.wait_for("Sort: CPU ↓", from_byte=start, frame=True)

    start = len(terminal.output)
    terminal.click("ccx13")
    before_review = terminal.wait_for("▸ ccx13", from_byte=start, frame=True)
    selected_row = next(
        row for row, line in enumerate(before_review.splitlines()) if "▸ ccx13" in line
    )

    start = len(terminal.output)
    terminal.send(b"\r")
    terminal.wait_for(
        "Review machine", "Change offer", "File · test.pub", from_byte=start, frame=True
    )

    start = len(terminal.output)
    terminal.click("Change offer")
    returned = terminal.wait_for(
        "▸ ccx13",
        "◆ Falkenstein · fsn1",
        "Berlin · IP estimate",
        "Show preferred offers",
        "Sort: CPU ↓",
        from_byte=start,
        frame=True,
    )
    assert "▸ ccx13" in returned.splitlines()[selected_row]

    mode = tmp_path / "catalog-mode"
    mode.write_text("repriced")
    start = len(terminal.output)
    terminal.click("Refresh")
    refreshed = terminal.wait_for(
        "▸ ccx13",
        "10.30 EUR",
        "Prices and availability refreshed",
        "Berlin · IP estimate",
        "Show preferred offers",
        "Sort: CPU ↓",
        from_byte=start,
        frame=True,
    )
    assert "▸ ccx13" in refreshed.splitlines()[selected_row]

    start = len(terminal.output)
    terminal.send(b"\r")
    terminal.wait_for(
        "Review machine",
        "ccx13 · Falkenstein (fsn1)",
        "10.30 EUR",
        "Enter or click select",
        from_byte=start,
        frame=True,
    )
    mode.write_text("repriced-again")
    start = len(terminal.output)
    terminal.click("> Create machine")
    repriced = terminal.wait_for(
        "▸ ccx13",
        "10.60 EUR",
        "Offer changed. Select and review a current offer",
        "Berlin · IP estimate",
        "Show preferred offers",
        "Sort: CPU ↓",
        from_byte=start,
        frame=True,
    )
    assert "▸ ccx13" in repriced.splitlines()[selected_row]

    start = len(terminal.output)
    terminal.send(b"\r")
    terminal.wait_for(
        "Review machine",
        "ccx13 · Falkenstein (fsn1)",
        "10.60 EUR",
        "Enter or click select",
        from_byte=start,
        frame=True,
    )
    mode.write_text("ccx13-sold-out")
    start = len(terminal.output)
    terminal.click("> Create machine")
    terminal.wait_for(
        "Previous offer unavailable",
        "▸ cx33",
        "Berlin · IP estimate",
        "Show preferred offers",
        "Sort: CPU ↓",
        from_byte=start,
        frame=True,
    )

    # A fresh review uses the same key even after its source file is removed.
    (tmp_path / "test.pub").unlink()
    start = len(terminal.output)
    terminal.send(b"\r")
    terminal.wait_for(
        "Review machine",
        "cx33 · Falkenstein (fsn1)",
        "File · test.pub",
        from_byte=start,
        frame=True,
    )

    start = len(terminal.output)
    terminal.click("Cancel")
    terminal.wait_for("Cancelled.", from_byte=start)
    assert terminal.process.wait(timeout=3) == 0
    assert (tmp_path / "ip-lookup").read_text().splitlines() == ["lookup"]


@pytest.mark.parametrize("terminal", [{"ip_overlay": "success"}], indirect=True)
def test_ip_overlay_can_be_hidden(terminal):
    picker = terminal.wait_for("Your location is off", "L locate", "Esc cancel")
    assert "Locate me by IP" not in picker

    start = len(terminal.output)
    terminal.send(b"L")
    terminal.wait_for("Berlin · IP estimate", "km apart", from_byte=start)

    start = len(terminal.output)
    terminal.send(b"l")
    terminal.wait_for("Your location is off", "L locate", from_byte=start)

    start = len(terminal.output)
    terminal.send(b"\x1b")
    terminal.wait_for("Cancelled.", from_byte=start)
    assert terminal.process.wait(timeout=3) == 0


@pytest.mark.parametrize("terminal", [{"ip_overlay": "pending"}], indirect=True)
@pytest.mark.parametrize("opt_out", [False, True])
def test_pending_location_lookup_can_finish_or_be_hidden_after_review(
    terminal, tmp_path, opt_out
):
    terminal.wait_for("Your location is off", frame=True)
    start = len(terminal.output)
    terminal.send(b"l")
    terminal.wait_for("Looking up IP", from_byte=start, frame=True)

    start = len(terminal.output)
    terminal.send(b"\r")
    terminal.wait_for("Review machine", "Change offer", from_byte=start, frame=True)
    start = len(terminal.output)
    terminal.click("Change offer")
    terminal.wait_for("Looking up IP", from_byte=start, frame=True)

    if opt_out:
        start = len(terminal.output)
        terminal.send(b"l")
        terminal.wait_for("Your location is off", from_byte=start, frame=True)
        start = len(terminal.output)
        terminal.send(b"\r")
        (tmp_path / "ip-release").touch()
        terminal.wait_for(
            "Review machine", "Enter or click select", from_byte=start, frame=True
        )
        assert (tmp_path / "ip-finished").exists()
        start = len(terminal.output)
        terminal.click("Change offer")
        terminal.wait_for("Your location is off", from_byte=start, frame=True)
    else:
        start = len(terminal.output)
        (tmp_path / "ip-release").touch()
        terminal.wait_for("Berlin · IP estimate", from_byte=start, frame=True)

    start = len(terminal.output)
    terminal.send(b"\x1b")
    terminal.wait_for("Cancelled.", from_byte=start)
    assert terminal.process.wait(timeout=3) == 0
    assert (tmp_path / "ip-lookup").read_text().splitlines() == ["lookup"]


def _meters(picker, offer):
    details = next(
        line
        for head, line in zip(
            picker.splitlines(), picker.splitlines()[1:], strict=False
        )
        if re.match(rf"^ [ ▸] {offer}\s", head)
    )
    return re.findall(r"[█▏▎▍▌▋▊▉─]+", details.split("│", 1)[0])


def test_catalog_filters_share_a_scale_that_distinguishes_small_offers(terminal):
    preferred = terminal.wait_for("Show all offers", "ccx13", frame=True)
    start = len(terminal.output)
    terminal.send(b"A")
    full = terminal.wait_for(
        "Show preferred offers", "ccx63", from_byte=start, frame=True
    )
    assert _meters(preferred, "cx33") == _meters(full, "cx33")
    small, medium, large = [_meters(full, name) for name in ("cpx11", "cpx12", "cpx14")]
    assert len(small) == len(medium) == len(large) == 3
    assert small[0] != medium[0] == large[0]
    for index in (1, 2):
        assert len({small[index], medium[index], large[index]}) == 3
        assert len(small[index]) == len(medium[index]) == len(large[index])

    start = len(terminal.output)
    terminal.send(b"a")
    preferred = terminal.wait_for("Show all offers", from_byte=start, frame=True)
    assert "ccx63" not in preferred


def test_sort_cycles_through_capacity_and_price(terminal):
    terminal.wait_for("Sort: Price ↑", frame=True)
    start = len(terminal.output)
    terminal.send(b"a")
    terminal.wait_for("Show preferred offers", from_byte=start, frame=True)

    for label, ordered in (
        ("CPU ↓", "ccx63 cax21 cx33 cx33 cx23 ccx13 cpx12 cpx14 cpx11"),
        ("RAM ↓", "ccx63 cax21 cx33 cx33 ccx13 cx23 cpx14 cpx12 cpx11"),
        ("Disk ↓", "ccx63 cax21 cx33 cx33 ccx13 cpx14 cx23 cpx12 cpx11"),
        ("Price ↑", "cx23 cx33 cx33 ccx13 cax21 cpx11 cpx12 cpx14 ccx63"),
    ):
        start = len(terminal.output)
        terminal.click("Sort:")
        picker = terminal.wait_for(f"Sort: {label}", from_byte=start, frame=True)
        offers = re.findall(r"^ [ ▸] (\w+) +\d+\.\d+ EUR", picker, re.MULTILINE)
        assert offers == ordered.split()
        assert "▸ cx33" in picker


def test_explicit_refresh_fetches_prices_and_availability(terminal, tmp_path):
    terminal.wait_for("Show all offers", frame=True)
    reads = tmp_path / "catalog-reads"
    mode = tmp_path / "catalog-mode"
    start = len(terminal.output)
    terminal.send(b"a")
    terminal.wait_for("cax21", "Show preferred offers", from_byte=start, frame=True)
    start = len(terminal.output)
    terminal.click("cax21")
    terminal.wait_for("▸ cax21", "10.75 EUR", from_byte=start, frame=True)
    mode.write_text("repriced")
    start = len(terminal.output)
    terminal.send(b"S")
    terminal.wait_for("Sort: CPU ↓", "10.75 EUR", from_byte=start, frame=True)
    assert reads.read_text().splitlines() == ["pricing", "server_types"]

    start = len(terminal.output)
    terminal.send(b"R")
    terminal.wait_for(
        "▸ cax21",
        "11.05 EUR",
        "Prices and availability refreshed.",
        "Sort: CPU ↓",
        "Show preferred offers",
        from_byte=start,
        frame=True,
    )
    assert reads.read_text().splitlines() == ["pricing", "server_types"] * 2

    mode.write_text("sold-out")
    start = len(terminal.output)
    terminal.click("Refresh")
    picker = terminal.wait_for(
        "Previous offer unavailable", "▸ cx33", "8.30 EUR", from_byte=start, frame=True
    )
    assert re.search(r"cax21\s+11\.05 EUR.+Sold out", picker)
    assert reads.read_text().splitlines() == ["pricing", "server_types"] * 3

    mode.write_text("unreachable")
    start = len(terminal.output)
    terminal.send(b"r")
    terminal.wait_for(
        "Could not reach Hetzner Cloud",
        "▸ cx33",
        "8.30 EUR",
        from_byte=start,
        frame=True,
    )
    assert reads.read_text().splitlines() == ["pricing", "server_types"] * 3 + [
        "pricing"
    ]

    mode.write_text("unavailable")
    start = len(terminal.output)
    terminal.send(b"r")
    picker = terminal.wait_for(
        "No available offers", "Sold out", from_byte=start, frame=True
    )
    assert "Review" not in picker
    assert "▸" not in picker

    mode.write_text("initial")
    start = len(terminal.output)
    terminal.send(b"r")
    terminal.wait_for("▸ cx33", "8.00 EUR", "Review", from_byte=start, frame=True)


@pytest.mark.parametrize(
    "terminal", [{"size": (80, 12)}, {"size": (43, 14)}], indirect=True
)
def test_short_picker_keeps_the_offer_and_controls_visible(terminal):
    picker = terminal.wait_for(
        "▸ cx33",
        "8.00 EUR",
        "◆ Falkenstein · fsn1",
        "Show all offers",
        "Esc",
        frame=True,
    )
    assert re.search(r"4 (?:vCPU|CPU) [█▏▎▍▌▋▊▉─]+", picker)
    assert re.search(r"80 ?G(?:B)? disk [█▏▎▍▌▋▊▉─]+", picker)
    start = len(terminal.output)
    terminal.send(b"a")
    terminal.wait_for("Show preferred offers", "Esc", from_byte=start, frame=True)
    start = len(terminal.output)
    terminal.send(b"\x1b")
    terminal.wait_for("Cancelled.", from_byte=start)
    assert terminal.process.wait(timeout=3) == 0
