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
from urllib.parse import urlencode

from asb._guest_openclaw import _PORT, browser_pairing, dashboard_path
from asb.hetzner_setup import guest_session
from asb.hetzner_visit import verify_hetzner_login
from asb.machine import (
    MachineError,
    MachineRecord,
    _atomic_json,
    _verify_target,
    run_machine_command,
)
from asb.openclaw import (
    NeedsGatewayCheck,
    _guest_command,
    check_docker_interface,
    openclaw_session,
    require_interface_target,
)
from asb.openclaw_ssh import kill_process, start_ssh_master

_HOST = "127.0.0.1"


def _dashboard_file(record: MachineRecord) -> Path:
    state = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not state.is_absolute():
        state = Path.home() / ".local" / "state"
    return state / "asb" / "openclaw" / f"{record.inventory_id}-{record.id}.json"


def saved_dashboard_path(record: MachineRecord) -> str | None:
    # A successful launch is a hint. Only the browser knows whether it paired.
    try:
        data = json.loads(_dashboard_file(record).read_text(encoding="utf-8"))
        return dashboard_path(data["path"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _check_ready(
    port: int, *, initial: bool = False, trying_direct: bool = False
) -> None:
    connection = http.client.HTTPConnection(_HOST, port, timeout=5)
    try:
        connection.request("GET", "/readyz")
        with connection.getresponse() as response:
            if response.status == 200:
                try:
                    if json.load(response)["ready"] is True:
                        return
                except (ValueError, KeyError, TypeError):
                    pass
            if initial:
                raise NeedsGatewayCheck
    except (OSError, http.client.HTTPException) as error:
        # Give a denied direct channel its exec fallback before full diagnostics.
        if initial and not trying_direct:
            raise NeedsGatewayCheck from error
    finally:
        connection.close()
    raise MachineError("Could not reach the OpenClaw gateway through the tunnel.")


def _handoff(record: MachineRecord, port: int) -> tuple[str, str]:
    session = openclaw_session(require_interface_target(record))
    if session is None:
        raise MachineError("The selected machine is unavailable.")
    command = _guest_command("dashboard", docker=record.backend == "docker")
    require_interface_target(record)
    result = session.run("agent", command, timeout=40)
    try:
        if result.returncode:
            raise ValueError
        path, handoff = browser_pairing(result.stdout.strip())
        handoff["gatewayUrl"] = f"ws://{_HOST}:{port}{path.rstrip('/')}"
    except (KeyError, ValueError):
        raise MachineError("OpenClaw could not issue a browser pairing link.") from None

    # Pairing can take up to 40 seconds. Recheck the selection before
    # contacting the guest again or releasing a one-time link.
    require_interface_target(record)
    if record.backend == "hetzner":
        verify_hetzner_login(record, admin=False)
    return path, urlencode(handoff)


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
        str(Path(__file__).with_name("_browser.py")),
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
    connecting: Callable[[], None],
    connected: Callable[[str, bool], None],
    fd: int,
    mark: Callable[[str], None],
    pair: bool,
    path: str,
    quick: bool,
) -> int:
    wake = asyncio.Event()
    failed = False
    relay_args = args
    trying_direct = False

    def stop() -> None:
        nonlocal failed
        failed = True
        wake.set()

    request_link = pair
    retry_pair = False

    def keypress() -> None:
        nonlocal request_link
        try:
            key = os.read(fd, 1)
        except OSError:
            stop()
            return
        if key in (b"o", b"r"):
            request_link = key == b"o" or retry_pair
            wake.set()
        elif not key:
            stop()

    loop = asyncio.get_running_loop()
    checking = None
    listener_check = asyncio.Lock()
    first_channel = True

    async def check_access() -> None:
        nonlocal checking, first_channel
        # A Docker context can move between execs. Only share in-flight checks.
        if record.backend == "docker":
            if checking is None or checking.done():
                checking = asyncio.create_task(
                    asyncio.to_thread(_verify_target, record.target)
                )
            await checking
        elif master is not None:
            # The master verified the first channel at login. Recheck the
            # managed listener before each further direct-tcpip channel.
            async with listener_check, asyncio.timeout(5):
                if first_channel:
                    first_channel = False
                else:
                    master.stdin.write(b"check\n")
                    await master.stdin.drain()
                    if await master.stdout.readline() != b"asb-web-ready\n":
                        raise MachineError("The managed gateway listener changed.")
        require_interface_target(record)

    async def relay(client: socket.socket) -> None:
        # Exec owns both halves of this stream. No terminal or HTTP parsing
        # gets between the browser and the gateway.
        with client:
            try:
                await check_access()
                process = await asyncio.create_subprocess_exec(
                    *relay_args,
                    env=env,
                    stdin=client,
                    stdout=client,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                try:
                    if await process.wait() and not trying_direct:
                        stop()
                finally:
                    await kill_process(process)
            except (MachineError, OSError):
                stop()

    streams = set()

    async def accept(listener: socket.socket) -> None:
        try:
            while True:
                client, _ = await loop.sock_accept(listener)
                client.setblocking(True)
                task = asyncio.create_task(relay(client))
                streams.add(task)
                task.add_done_callback(streams.discard)
        except OSError:
            stop()

    async def stop_streams() -> None:
        for stream in streams:
            stream.cancel()
        await asyncio.gather(*streams, return_exceptions=True)

    async def watch_master(master: asyncio.subprocess.Process) -> None:
        await master.wait()
        stop()

    with (
        _listener() as listener,
        # OpenSSH's Unix-domain control socket needs a short path on macOS.
        tempfile.TemporaryDirectory(
            prefix="asb-ui-", dir="/tmp" if record.backend == "hetzner" else None
        ) as directory,
    ):
        listener.setblocking(False)
        port = listener.getsockname()[1]
        origin = f"http://{_HOST}:{port}"
        base = origin + path
        master = accepting = monitoring = None
        try:
            if quick and record.backend == "hetzner":
                mux, master = await start_ssh_master(
                    args, env, directory, record.name, "web"
                )
                relay_args = mux.channel("-T", "-W", f"{_HOST}:{_PORT}")
                trying_direct = True
                mark("SSH login and gateway listener")
            require_interface_target(record)
            accepting = asyncio.create_task(accept(listener))
            loop.add_reader(fd, keypress)
            initial = quick
            while not failed:
                require_interface_target(record)
                issue_link = request_link
                try:
                    await asyncio.to_thread(
                        _check_ready, port, initial=initial, trying_direct=trying_direct
                    )
                except MachineError:
                    if not trying_direct or failed:
                        raise
                    # Some SSH servers reject direct-tcpip channels. Before
                    # opening any browser, fall back to the guest exec relay.
                    relay_args = mux.stream()
                    await stop_streams()
                    trying_direct = False
                    mark("Switching to SSH exec relay")
                    await asyncio.to_thread(_check_ready, port, initial=initial)
                if initial and master is not None:
                    trying_direct = False
                    monitoring = asyncio.create_task(watch_master(master))
                initial = False
                mark("Tunnel readiness")
                if failed:
                    break
                if issue_link:
                    # asyncio defers SIGINT until the next await. Interrupt the
                    # synchronous guest command immediately.
                    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
                    try:
                        path, fragment = _handoff(record, port)
                        base = origin + path
                    finally:
                        signal.signal(signal.SIGINT, previous)
                    mark("Browser pairing link and access checks")
                    await asyncio.to_thread(_check_ready, port)
                    mark("Tunnel recheck")
                    url = base + "#" + fragment
                else:
                    url = base
                if failed:
                    break
                require_interface_target(record)
                opened = await _open_browser(url, directory)
                if failed:
                    break
                # Discard reopen requests from the connection attempt.
                wake.clear()
                retry_pair = issue_link and not opened
                if issue_link and opened:
                    with suppress(MachineError):
                        _atomic_json(_dashboard_file(record), {"path": path})
                mark("Browser launch")
                connected(base, opened)
                await wake.wait()
                if not failed:
                    connecting()
            raise MachineError("Control UI forwarding failed.")
        finally:
            loop.remove_reader(fd)
            if accepting is not None:
                accepting.cancel()
                await asyncio.gather(accepting, return_exceptions=True)
            await stop_streams()
            if monitoring is not None:
                monitoring.cancel()
                await asyncio.gather(monitoring, return_exceptions=True)
            if master is not None:
                await kill_process(master)


def open_ui(
    record: MachineRecord,
    connecting: Callable[[], None],
    connected: Callable[[str, bool], None],
    fd: int,
    mark: Callable[[str], None],
    pair: bool,
    path: str,
    quick: bool,
) -> int:
    def terminate(signum, frame):
        raise SystemExit(128 + signum)

    def serve(args: list[str], env: dict[str, str] | None) -> int:
        previous = {
            sig: signal.signal(sig, terminate)
            for sig in (signal.SIGTERM, signal.SIGHUP)
        }
        try:
            return asyncio.run(
                _forward(
                    record,
                    args,
                    env,
                    connecting,
                    connected,
                    fd,
                    mark,
                    pair,
                    path,
                    quick,
                )
            )
        except KeyboardInterrupt:
            return 130
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)

    program = files("asb").joinpath("_guest_openclaw.py").read_text(encoding="utf-8")
    connecting()
    argv = ("python3", "-c", program, "relay", record.backend, str(_PORT))
    if quick:
        require_interface_target(record)
        if record.backend == "hetzner":
            try:
                session = guest_session(record)
            except MachineError as error:
                raise NeedsGatewayCheck from error
            require_interface_target(record)
            mark("Local SSH identity")
            return session.stream_command("agent", argv, terminal=False, run=serve)
        check_docker_interface(record, "web")
        mark("Container and gateway listener")
    return run_machine_command(
        record,
        argv,
        start=False,
        terminal=False,
        run=serve,
    )
