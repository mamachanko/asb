"""One private, short-lived, loopback view of a Signal link attempt."""

import html
import os
import secrets
import signal
import subprocess
import sys
import threading
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import qrcode
from qrcode.image.svg import SvgPathImage

CANCELLED = (
    "Cancelled. If you scanned, check Linked devices on the bot phone "
    "before trying again."
)

_PAGE = """<!doctype html>
<html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Link Signal · ASB</title>
<style>
body {{margin: 5vh auto; padding: 0 1rem; max-width: 36rem;
       font: 1.1rem/1.5 system-ui,sans-serif; text-align:center; color:#152236}}
h1 {{font-size:1.75rem; margin-bottom:0}}
svg {{display:block; width:min(100%,55vh); height:auto; margin:auto;
      background:white; shape-rendering:crispEdges}}
</style>
<h1>Link Signal to {name}</h1>
<p>Device <strong>{device}</strong></p>
<main aria-live="polite">{content}</main>
<script nonce="{nonce}">
const view = document.querySelector("main");
const updates = new EventSource("updates");
updates.onmessage = event => view.innerHTML = event.data;
updates.addEventListener("end", event => {{
  updates.close();
  view.textContent = event.data;
}});
updates.onerror = () => {{
  updates.close();
  view.textContent = "Session ended. Check the terminal for the result.";
}};
</script>
</html>"""


def _scan(uri: str) -> str:
    qr = qrcode.make(uri, image_factory=SvgPathImage).to_string().decode()
    return (
        "<p>Use the dedicated bot phone. This machine can send and receive "
        "messages as the bot.</p>"
        "<p>Open Signal → Settings → Linked devices → Link a new device. "
        "Scan and approve.</p>" + qr
    )


def _launch(url: str) -> bool:
    with subprocess.Popen(
        [sys.executable, "-I", str(Path(__file__).with_name("_browser.py")), url],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    ) as opener:
        try:
            return opener.wait(timeout=5) == 0
        except subprocess.TimeoutExpired:
            return False
        finally:
            if opener.poll() is None:
                with suppress(ProcessLookupError):
                    os.killpg(opener.pid, signal.SIGKILL)


@contextmanager
def signal_page(name: str, device: str, uri: str, requested: threading.Event):
    nonce = secrets.token_urlsafe(24)
    path = "/" + secrets.token_urlsafe(24) + "/"
    content = _scan(uri)
    visited = threading.Event()
    updated = threading.Condition()
    delivered = threading.Event()
    outcome = None

    def refresh(new_uri: str):
        nonlocal content
        with updated:
            content = _scan(new_uri)
            updated.notify_all()

    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.headers.get("Host") != host or self.path not in (
                path,
                path + "updates",
            ):
                self.send_error(404)
                return
            requested.set()
            self.send_response(200)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            if self.path != path:
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.updates()
                return
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; "
                f"script-src 'nonce-{nonce}'; "
                "connect-src 'self'; frame-ancestors 'none'",
            )
            self.end_headers()
            body = _PAGE.format(
                nonce=nonce,
                name=html.escape(name),
                device=html.escape(device),
                content=outcome or content,
            )
            self.wfile.write(body.encode())
            visited.set()

        def updates(self):
            with suppress(OSError):
                previous = None
                while True:
                    with updated:
                        while not outcome and content == previous:
                            updated.wait()
                        if outcome:
                            break
                        previous = content
                    self.wfile.write(f"data: {previous}\n\n".encode())
                self.wfile.write(f"event: end\ndata: {outcome}\n\n".encode())
                delivered.set()

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        host = f"127.0.0.1:{server.server_port}"
        thread = threading.Thread(
            target=server.serve_forever, args=(0.05,), daemon=True
        )
        thread.start()
        try:
            opened = _launch(f"http://{host}{path}") and visited.wait(3)
            yield refresh if opened else None
        except KeyboardInterrupt:
            result = CANCELLED
            raise
        except BaseException:
            result = "Link unconfirmed. Check the terminal before trying again."
            raise
        else:
            result = (
                "Signal device linked. Continue in the terminal."
                if opened
                else "Scan the QR in the terminal to continue."
            )
        finally:
            with updated:
                outcome = result
                updated.notify_all()
            try:
                if visited.is_set():
                    delivered.wait(1)
            finally:
                server.shutdown()
                thread.join()
