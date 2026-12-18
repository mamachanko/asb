"""Forward the Control UI to a private, foreground loopback listener."""

import asyncio
import errno
import html
import http.client
import json
import os
import signal
import socket
import sys
import tempfile
from collections.abc import Callable
from contextlib import suppress
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from asb._guest_openclaw import _PORT
from asb.hetzner_visit import verify_hetzner_login
from asb.machine import Inventory, MachineError, MachineRecord, run_machine_command
from asb.openclaw import _guest_command, openclaw_session

_HOST = "127.0.0.1"


def _check_ready(port: int) -> None:
    connection = http.client.HTTPConnection(_HOST, port, timeout=5)
    try:
        connection.request("GET", "/readyz")
        with connection.getresponse() as response:
            if response.status == 200 and json.load(response)["ready"] is True:
                return
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        pass
    finally:
        connection.close()
    raise MachineError("Could not reach the OpenClaw gateway through the tunnel.")


def _handoff(record: MachineRecord, port: int) -> str:
    session = openclaw_session(
        Inventory(record.root).recheck(record, require_unchanged=True)
    )
    if session is None:
        raise MachineError("The selected machine is unavailable.")
    command = _guest_command("dashboard", docker=record.backend == "docker")
    result = session.run("agent", command, timeout=40)
    try:
        fields = parse_qs(urlsplit(result.stdout.strip()).fragment)
        if result.returncode or len(fields["bootstrapToken"]) != 1:
            raise ValueError
        handoff = {
            "bootstrapToken": fields["bootstrapToken"][0],
            "gatewayUrl": f"ws://{_HOST}:{port}",
        }
        if fields.get("bootstrapProfile") == ["owner"]:
            handoff["bootstrapProfile"] = "owner"
    except (KeyError, ValueError):
        raise MachineError("OpenClaw could not issue a browser pairing link.") from None

    # Pairing can take up to 40 seconds. Recheck the live allocation
    # and host key before passing the one-time link to the browser.
    if record.backend == "hetzner":
        verify_hetzner_login(record, admin=False)
    return urlencode(handoff)


async def _open_browser(url: str, directory: str) -> bool:
    # Only the private file name may appear in process listings.
    path = Path(directory) / "open.html"
    path.touch(mode=0o600)
    path.write_text(
        f'<meta http-equiv="refresh" content="0;url={html.escape(url)}">',
        encoding="utf-8",
    )
    opener = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-c",
        "import sys, webbrowser; sys.exit(not webbrowser.get().open(sys.argv[1]))",
        path.as_uri(),
        start_new_session=True,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(15):
            return await opener.wait() == 0
    except TimeoutError:
        return False
    finally:
        if opener.returncode is None:
            # webbrowser can itself be waiting on a launcher subprocess.
            with suppress(ProcessLookupError):
                os.killpg(opener.pid, signal.SIGKILL)
            await opener.wait()


def _listener() -> socket.socket:
    try:
        return socket.create_server((_HOST, _PORT))
    except OSError as error:
        if error.errno != errno.EADDRINUSE:
            raise
        return socket.create_server((_HOST, 0))


async def _forward(
    record: MachineRecord,
    args: list[str],
    env: dict[str, str] | None,
    connected: Callable[[str, bool], None],
    fd: int,
) -> int:
    wake = asyncio.Event()
    failed = False

    def stop() -> None:
        nonlocal failed
        failed = True
        wake.set()

    def keypress() -> None:
        try:
            key = os.read(fd, 1)
        except OSError:
            stop()
            return
        if key == b"o":
            wake.set()
        elif not key:
            stop()

    async def relay(client: socket.socket) -> None:
        # Exec owns both halves of this stream. No terminal or HTTP parsing
        # gets between the browser and the gateway.
        with client:
            try:
                process = await asyncio.create_subprocess_exec(
                    *args,
                    env=env,
                    stdin=client,
                    stdout=client,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                try:
                    if await process.wait():
                        stop()
                finally:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()
            except OSError:
                stop()

    async def accept(listener: socket.socket) -> None:
        loop = asyncio.get_running_loop()
        streams = set()
        try:
            while True:
                client, _ = await loop.sock_accept(listener)
                client.setblocking(True)
                task = asyncio.create_task(relay(client))
                streams.add(task)
                task.add_done_callback(streams.discard)
        except OSError:
            stop()

    with _listener() as listener:
        listener.setblocking(False)
        port = listener.getsockname()[1]
        base = f"http://{_HOST}:{port}/"
        accepting = asyncio.create_task(accept(listener))
        loop = asyncio.get_running_loop()
        loop.add_reader(fd, keypress)
        try:
            with tempfile.TemporaryDirectory(prefix="asb-ui-") as directory:
                while not failed:
                    wake.clear()
                    await asyncio.to_thread(_check_ready, port)
                    # asyncio defers SIGINT until the next await. Interrupt the
                    # synchronous guest command immediately.
                    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
                    try:
                        fragment = _handoff(record, port)
                    finally:
                        signal.signal(signal.SIGINT, previous)
                    await asyncio.to_thread(_check_ready, port)
                    if failed:
                        break
                    Inventory(record.root).recheck(record, require_unchanged=True)
                    opened = await _open_browser(base + "#" + fragment, directory)
                    connected(base, opened)
                    await wake.wait()
                raise MachineError("Control UI forwarding failed.")
        finally:
            loop.remove_reader(fd)
            accepting.cancel()


def open_ui(
    record: MachineRecord, connected: Callable[[str, bool], None], fd: int
) -> int:
    def terminate(signum, frame):
        raise SystemExit(128 + signum)

    def serve(args: list[str], env: dict[str, str] | None) -> int:
        previous = {
            sig: signal.signal(sig, terminate)
            for sig in (signal.SIGTERM, signal.SIGHUP)
        }
        try:
            return asyncio.run(_forward(record, args, env, connected, fd))
        except KeyboardInterrupt:
            return 130
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)

    program = files("asb").joinpath("_guest_ui.py").read_text(encoding="utf-8")
    return run_machine_command(
        record,
        ("python3", "-c", program, str(_PORT)),
        start=False,
        terminal=False,
        run=serve,
    )
