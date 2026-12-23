"""Receive a private browser handoff without pairing or saving real credentials."""

import html
import re
import socket
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

(mode,) = sys.argv[2:]
browser = urllib.request.build_opener(urllib.request.ProxyHandler({}))
if mode == "--signal":
    url = sys.argv[1]
    assert url.startswith("http://127.0.0.1:")
    Path("opened").write_text(url)
    with browser.open(url, timeout=5) as page:
        assert page.status == 200 and page.read()
    if Path("fail-launch").exists():
        Path("before-launch-failure").touch()
        while Path("fail-launch").exists():
            time.sleep(0.02)
        sys.exit("browser-secret")
    sys.exit(0)
assert mode in {"--simulated", "--plain", "--pair"}
simulated = mode == "--simulated"
if simulated:
    Path("attempted").touch()
    if Path("fail-launch").exists():
        sys.exit("browser-secret")
    if Path("stall-launch").exists():
        port = int(Path("stall-launch").read_text())
        with socket.create_connection(("127.0.0.1", port), timeout=10) as child:
            child.recv(1)
        sys.exit(1)
uri = urlsplit(sys.argv[1])
assert uri.scheme == "file" and not uri.fragment
path = Path(urllib.request.url2pathname(uri.path))
with browser.open(sys.argv[1]) as page:
    url = html.unescape(re.search(r"""http://[^"']+""", page.read().decode())[0])
target = urlsplit(url)
fields = parse_qs(target.fragment)
assert target.hostname == "127.0.0.1"
assert not target.query
if mode == "--plain" or (simulated and not target.fragment):
    assert not target.fragment
else:
    assert fields["bootstrapToken"] and fields["bootstrapProfile"] == ["owner"]
    assert fields["gatewayUrl"] == [
        f"ws://127.0.0.1:{target.port}{target.path.rstrip('/')}"
    ]
with browser.open(url, timeout=10) as page:
    assert page.status == 200 and page.read()

if simulated:
    # Only the simulated gateway uses these markers.
    Path("handoff").unlink(missing_ok=True)
    Path("handoff").symlink_to(path)
    Path("opened").write_text(url)
