import os
import re
import struct
import subprocess
import sys
from decimal import Decimal

import pytest
from pty_terminal import Terminal

from asb.hetzner import Offer
from asb.hetzner_picker import OfferPicker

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
        "ASB_MOUSE": "1",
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
            *([] if settings.get("prompt_name") else ["--name", "sandbox"]),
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


@pytest.mark.parametrize(
    "terminal", [{"prompt_name": True, "size": (118, 30)}], indirect=True
)
def test_back_skips_supplied_key_and_keeps_eligible_offer(terminal):
    terminal.wait_for("Machine name", frame=True)
    terminal.send(b"workbench\r")
    picker = terminal.wait_for("Monthly incl. public IPs", frame=True)
    assert (
        "\u203a  Runtime   Hetzner Cloud" in picker
        and "\u203a  Name      workbench" in picker
    )
    terminal.click("Name      workbench")
    terminal.send(b"\x1b[A")
    browsing = terminal.wait_for("▸ ccx13", frame=True)
    assert "\u203a  Offer" not in browsing
    terminal.send(b"\r")
    review = terminal.wait_for("Review machine", "10.00 EUR/month", frame=True)
    assert "\u203a  Offer     ccx13 · Falkenstein (fsn1)" in review
    terminal.send(b"\x1b")
    returned = terminal.wait_for("▸ ccx13", "[Esc] Back", frame=True)
    assert "\u203a  Name      workbench" in returned and "\u203a  Offer" not in returned
    terminal.click("[Esc] Back")
    editing = terminal.wait_for("Machine name", "workbench", frame=True)
    assert "\u203a  Name" not in editing and "\u203a  Offer" not in editing
    terminal.send(b"\r")
    terminal.wait_for("▸ ccx13", frame=True)
    terminal.click("Review")
    terminal.wait_for(
        "Review machine", "workbench", "ccx13", "Release Enter", frame=True
    )
    terminal.click("Cancel")
    terminal.wait_for("Cancelled.")
    assert terminal.process.wait(timeout=3) == 0


@pytest.mark.parametrize("terminal", [{"prompt_name": True}], indirect=True)
def test_return_to_withdrawn_offer_explains_new_selection(terminal, tmp_path):
    terminal.wait_for("Machine name", frame=True)
    terminal.send(b"workbench\r")
    terminal.wait_for("Monthly incl. public IPs", frame=True)
    terminal.send(b"a")
    terminal.wait_for("Show preferred offers", frame=True)
    terminal.click("cax21")
    terminal.wait_for("▸ cax21", frame=True)
    terminal.send(b"\x1b")
    terminal.wait_for("Machine name", "workbench", frame=True)
    (tmp_path / "catalog-mode").write_text("sold-out")
    terminal.send(b"\r")
    terminal.wait_for(
        "Previous offer unavailable",
        "▸ cx33",
        "Show preferred offers",
        frame=True,
        timeout=2,
    )
    terminal.send(b"\x1b")
    terminal.wait_for("Machine name", frame=True)
    terminal.send(b"\x1b")
    terminal.wait_for("Cancelled.")
    assert terminal.process.wait(timeout=3) == 0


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
        "[Esc] Cancel",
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
    terminal.wait_for("[Esc] Cancel")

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
    preferred = terminal.wait_for("[Esc] Cancel", "Sold out", frame=True)
    assert "cax21" not in preferred

    start = len(terminal.output)
    terminal.click("cx23")
    terminal.wait_for(
        "▸ cx33", "◆ Falkenstein · fsn1", "[Esc] Cancel", from_byte=start, frame=True
    )

    start = len(terminal.output)
    terminal.click("Show all offers")
    terminal.wait_for(
        "cax21", "Show preferred offers", "[Esc] Cancel", from_byte=start, frame=True
    )

    start = len(terminal.output)
    terminal.click("cax21")
    terminal.wait_for(
        "▸ cax21", "◆ Ashburn · ash", "[Esc] Cancel", from_byte=start, frame=True
    )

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
    "terminal",
    [{"ip_overlay": "success", "size": (118, height)} for height in (16, 30)],
    indirect=True,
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
        "Review machine",
        "Change offer",
        "Local file · test.pub",
        from_byte=start,
        frame=True,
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
        "[Enter] Select",
        from_byte=start,
        frame=True,
    )
    mode.write_text("repriced-again")
    start = len(terminal.output)
    terminal.click("▸ Create machine")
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
    assert "\u203a  Offer" not in repriced
    if os.get_terminal_size(terminal.master).lines == 30:
        assert "\u203a  Name      sandbox" in repriced

    start = len(terminal.output)
    terminal.send(b"\r")
    terminal.wait_for(
        "Review machine",
        "ccx13 · Falkenstein (fsn1)",
        "10.60 EUR",
        "[Enter] Select",
        from_byte=start,
        frame=True,
    )
    assert not (tmp_path / ".asb").exists()
    mode.write_text("ccx13-sold-out")
    start = len(terminal.output)
    terminal.click("▸ Create machine")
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
        "Local file · test.pub",
        "Cancel",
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
    picker = terminal.wait_for("Your location is off", "[L] Locate", "[Esc] Cancel")
    assert "Locate me by IP" not in picker

    start = len(terminal.output)
    terminal.send(b"L")
    terminal.wait_for("Berlin · IP estimate", "km apart", from_byte=start)

    start = len(terminal.output)
    terminal.send(b"l")
    terminal.wait_for("Your location is off", "[L] Locate", from_byte=start)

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
            "Review machine", "[Enter] Select", from_byte=start, frame=True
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


def test_visible_offers_set_the_meter_scale_and_keep_small_plans_distinct(terminal):
    preferred = terminal.wait_for("Show all offers", "ccx13", frame=True)
    start = len(terminal.output)
    terminal.send(b"A")
    full = terminal.wait_for(
        "Show preferred offers", "ccx63", from_byte=start, frame=True
    )
    assert _meters(preferred, "cx33") != _meters(full, "cx33")
    assert "log scale for visible offers" in full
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


def preview_picker():
    """Render the offer picker offline across responsive terminal sizes."""
    offers = [
        Offer(
            city,
            plan,
            arch,
            cpu,
            ram,
            disk,
            available,
            "EUR",
            Decimal(price),
            Decimal("0.60"),
            Decimal(0),
        )
        for city, plan, arch, cpu, ram, disk, available, price in (
            ("fsn1", "cx23", "x86", 2, 4, 40, False, "4.00"),
            ("hel1", "cpx02", "x86", 1, 1, 20, True, "5.94"),
            ("fsn1", "cpx02", "x86", 1, 1, 20, True, "6.31"),
            ("nbg1", "cx33", "x86", 2, 2, 40, True, "7.20"),
            ("hel1", "cax11", "arm", 4, 4, 80, True, "8.20"),
            ("fsn1", "ccx13", "x86", 2, 8, 80, True, "9.20"),
            ("ash", "cax21", "arm", 8, 16, 160, True, "9.95"),
            ("hil", "cpx32", "x86", 4, 8, 160, True, "12.95"),
            ("ash", "ccx63", "x86", 48, 192, 960, True, "128.95"),
        )
    ]
    return OfferPicker(offers, reload_catalog=lambda: offers)


@pytest.mark.parametrize("size", [(80, 12), (118, 25), (153, 44)])
def test_price_city_arch_and_availability_share_columns(size):
    picker = preview_picker()
    frame = [row.plain for row in picker.frame(*size)]
    helsinki, falkenstein = [row for row in frame if "cpx02" in row]
    sold = next(row for row in frame if "cx23" in row)
    assert "6.54 EUR/mo" in helsinki
    assert "6.91 EUR/mo" in falkenstein
    assert helsinki.index("EUR/mo") == falkenstein.index("EUR/mo")
    assert helsinki.index("Helsinki") == falkenstein.index("Falkenstein")
    assert helsinki.index("x86") == falkenstein.index("x86") == sold.index("x86")
    assert helsinki.index("★") == sold.index("Sold out")
    assert len(frame) < size[1]


@pytest.mark.parametrize("terminal", [{"size": (152, 44)}], indirect=True)
def test_tall_catalog_stays_inline_and_retains_map_and_click_targets(terminal):
    terminal.wait_for("Show all offers", "Sold out", frame=True)
    start = len(terminal.output)
    terminal.send(b"a")
    frame = terminal.wait_for(
        "ccx63",
        "Show preferred offers",
        "◆ Falkenstein · fsn1",
        from_byte=start,
        frame=True,
    )
    locations = [i for i, line in enumerate(frame.splitlines()) if "EUR/mo" in line]
    assert len(locations) == 9
    trail, catalog = frame.split("asb  /  Choose an offer")
    assert "Runtime   Hetzner Cloud" in trail and "Name      sandbox" in trail
    assert len(trail.splitlines()) <= 3
    assert 24 < len(catalog.splitlines()) < 32
    start = len(terminal.output)
    terminal.click("ccx63")
    terminal.wait_for("▸ ccx63", "◆ Ashburn · ash", from_byte=start, frame=True)
    start = len(terminal.output)
    terminal.send(b"sr")
    terminal.wait_for(
        "Sort: CPU ↓",
        "Prices and availability refreshed.",
        "▸ ccx63",
        from_byte=start,
        frame=True,
    )


def test_small_plans_differ_by_whole_cells_alongside_a_large_dedicated_plan():
    picker = preview_picker()
    picker.handle("toggle")
    frame = "\n".join(line.plain for line in picker.frame(118, 25))
    assert "ccx63" in frame
    for resource in range(3):
        lengths = [
            _meters(frame, plan)[resource].count("█")
            for plan in ("cpx02", "cx33", "cax11")
        ]
        assert 0 < lengths[0] < lengths[1] < lengths[2]


def test_focus_and_refresh_warning_survive_without_color():
    picker = preview_picker()
    picker.notice = "Previous offer unavailable. Selected the recommendation."
    assert any(picker.notice in row.plain for row in picker.frame(80, 10))
    for label in ("Review", "Show all offers", "Price", "Refresh", "Cancel"):
        picker.handle("next")
        assert any(
            "▸" in row.plain and label in row.plain for row in picker.frame(80, 17)
        )
