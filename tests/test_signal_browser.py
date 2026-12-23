import re
import shlex
import signal
import sys
import urllib.request
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit

import pytest
import zxingcpp
from test_signal_link import decode_qr, install_signal_cli


@pytest.fixture
def browser(ready_hetzner):
    asb, cloud, _, _ = ready_hetzner
    install_signal_cli(cloud.parent)
    (cloud.parent / "defer-scan").touch()
    opener = Path(__file__).parent / "fixtures/ui_browser.py"
    asb.environment["BROWSER"] = shlex.join(
        (sys.executable, str(opener), "%s", "--signal")
    )
    return asb, cloud.parent


def decode_svg(page):
    # Rasterize the SVG's square modules for an independent QR reader.
    side = int(re.search(r'viewBox="0 0 (\d+) ', page)[1]) * 4
    pixels = bytearray([255]) * side**2
    for x, y in re.findall(r"M(\d+),(\d+)H", page):
        start = (int(y) * side + int(x)) * 4
        for row in range(start, start + side * 4, side):
            pixels[row : row + 4] = bytes(4)
    return zxingcpp.read_barcode(memoryview(pixels).cast("B", shape=(side, side))).text


def get_page(url):
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with client.open(url, timeout=4) as response:
        assert "no-store" in response.headers["Cache-Control"]
        return response.read().decode()


def test_browser_presents_private_qr_for_target(browser):
    asb, home = browser
    with asb.dashboard("signal-link", "sandbox") as terminal:
        output = terminal.wait_for("browser", "Ctrl+C")
        assert "█" not in output and "Signal device linked" not in output
        url = (home / "opened").read_text()
        assert urlsplit(url).hostname == "127.0.0.1"
        assert not urlsplit(url).query and not urlsplit(url).fragment
        page = get_page(url)
        assert "sandbox" in page and "ASB · sandbox · " in page
        assert "bot phone" in page and "send and receive" in page
        assert "Linked devices" in page and "Link a new device" in page
        assert (
            decode_svg(page)
            == "sgnl://linkdevice?uuid=simulated-bot&pub_key=mock-secret"
        )
        receipt = next((home / ".asb/signal").glob("*.json")).read_text()
        for secret in ("sgnl://", "mock-secret", "simulated-bot"):
            assert secret not in page + output + url + receipt
        terminal.process.send_signal(signal.SIGINT)
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0


def test_cancel_replaces_browser_qr_and_closes_listener(browser):
    asb, home = browser
    with asb.dashboard("signal-link", "sandbox") as terminal:
        terminal.wait_for("browser", "Ctrl+C")
        url = (home / "opened").read_text()
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with client.open(url + "updates", timeout=8) as updates:
            assert updates.headers["Content-Type"] == "text/event-stream"
            assert "<svg" in updates.readline().decode()
            terminal.process.send_signal(signal.SIGINT)
            result = updates.read().decode()
            assert "Cancelled" in result and "Linked devices" in result
            assert "<svg" not in result
        terminal.wait_for("Cancelled.", "Linked devices")
        assert terminal.process.wait(timeout=5) == 0
    with pytest.raises(URLError):
        get_page(url)
    assert not (home / "phone-device").exists()


def test_expiry_refreshes_open_page_before_approval(browser):
    asb, home = browser
    (home / "expire-scan").touch()
    (home / "defer-refresh").touch()
    with asb.dashboard("signal-link", "sandbox") as terminal:
        terminal.wait_for("browser", "Ctrl+C")
        url = (home / "opened").read_text()
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with client.open(url + "updates", timeout=5) as updates:
            assert "simulated-bot" in decode_svg(updates.readline().decode())
            updates.readline()
            (home / "defer-scan").unlink()
            assert (
                decode_svg(updates.readline().decode())
                == "sgnl://linkdevice?uuid=refreshed-bot&pub_key=mock-secret"
            )
            (home / "defer-refresh").unlink()
            result = updates.read().decode()
            assert "Signal device linked" in result and "<svg" not in result
        output = terminal.wait_for("Signal device linked")
        assert "█" not in output and "mock-secret" not in output
        assert terminal.process.wait(timeout=5) == 0
    assert (home / "opened").read_text() == url
    assert (home / "phone-device").read_text() in output
    with pytest.raises(URLError):
        get_page(url)


def test_signal_link_help_explains_browser_and_fallback(subprocess_cloud):
    asb, _ = subprocess_cloud
    code, output, _ = asb("signal-link", "--help")
    assert code == 0
    assert "browser" in output and "terminal" in output


@pytest.mark.parametrize("width", [32, 96])
def test_failed_browser_launch_reuses_pending_scan(browser, width):
    import time

    asb, home = browser
    fail = home / "fail-launch"
    fail.touch()
    with asb.dashboard("signal-link", "sandbox", width=width, height=45) as terminal:
        for _ in range(120):
            if (home / "before-launch-failure").exists():
                break
            time.sleep(0.05)
        url = (home / "opened").read_text()
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with client.open(url + "updates", timeout=5) as updates:
            initial = decode_svg(updates.readline().decode())
            fail.unlink()
            result = updates.read().decode()
            assert "linked" not in result and "terminal" in result
        if width == 32:
            terminal.wait_for("Could not open", "Resize", "Esc")
            terminal.send(b"\x1b")
        else:
            output = terminal.wait_for("Could not open", "Ctrl+C", "█")
            assert "browser-secret" not in output and decode_qr(output) == initial
            terminal.process.send_signal(signal.SIGINT)
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    # The browser already received the QR, even if the terminal never fit it.
    with asb.dashboard("signal-link", "sandbox") as terminal:
        output = terminal.wait_for("cannot verify", "Linked devices")
        assert "█" not in output and terminal.process.wait(timeout=5) == 1


@pytest.mark.parametrize("expire", [False, True])
def test_narrow_terminal_waits_for_current_code_after_browser_failure(browser, expire):
    import termios

    asb, home = browser
    asb.environment["BROWSER"] = "/usr/bin/false %s"
    pause = home / "defer-scan"
    with asb.dashboard("signal-link", "sandbox", width=32, height=45) as terminal:
        terminal.wait_for("Could not open", "Resize", "Esc", timeout=4)
        if expire:
            (home / "expire-scan").touch()
            (home / "defer-refresh").touch()
            start = len(terminal.output)
            pause.unlink()
            pause = home / "defer-refresh"
            terminal.wait_for("Resize", "Esc", from_byte=start, timeout=4)
        termios.tcsetwinsize(terminal.master, (45, 96))
        output = terminal.wait_for("Ctrl+C", "█")
        expected = "refreshed-bot" if expire else "simulated-bot"
        assert (
            decode_qr(output)
            == f"sgnl://linkdevice?uuid={expected}&pub_key=mock-secret"
        )
        pause.unlink()
        terminal.wait_for("Signal device linked")
        assert terminal.process.wait(timeout=5) == 0
    assert (home / "phone-device").read_text() in output


def test_narrow_terminal_allows_cancellation_while_waiting_for_resize(browser):
    asb, home = browser
    asb.environment["BROWSER"] = "/usr/bin/false %s"
    with asb.dashboard("signal-link", "sandbox", width=32) as terminal:
        terminal.wait_for("Resize", "Esc")
        terminal.send(b"\x1b")
        terminal.wait_for("Cancelled.")
        assert terminal.process.wait(timeout=5) == 0
    assert not (home / "phone-device").exists()
    (home / "defer-scan").unlink()
    with asb.dashboard("signal-link", "sandbox", height=45) as terminal:
        output = terminal.wait_for("█", "Signal device linked", timeout=5)
        assert terminal.process.wait(timeout=5) == 0
    assert (home / "phone-device").read_text() in output


def test_unverified_guest_and_scripted_link_do_not_open_a_browser(browser):
    asb, home = browser
    code, stdout, stderr = asb("signal-link", "sandbox")
    assert code == 1 and not stdout and "interactive terminal" in stderr
    (home / "phone-device").write_text("Personal")
    with asb.dashboard("signal-link", "sandbox") as terminal:
        terminal.wait_for("cannot verify")
        assert terminal.process.wait(timeout=5) == 1
    assert not (home / "opened").exists()
