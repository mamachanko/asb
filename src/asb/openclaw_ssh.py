"""One foreground, pinned SSH connection for an OpenClaw interface."""

import asyncio
import tempfile
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Literal

from asb.hetzner_guest import agent_login_command
from asb.hetzner_setup import guest_session
from asb.machine import MachineError, MachineRecord
from asb.openclaw import NeedsGatewayCheck, _guest_command, require_interface_target


async def kill_process(process: asyncio.subprocess.Process) -> None:
    if process.stdin is not None:
        process.stdin.close()
    if process.returncode is None:
        with suppress(ProcessLookupError):
            process.kill()
    await process.wait()


async def start_ssh_master(
    args: list[str],
    env: dict[str, str] | None,
    directory: str,
    hostname: str,
    interface: Literal["web", "tui"],
) -> tuple[list[str], asyncio.subprocess.Process]:
    # The verified, pinned SSH command supplies the login and every SSH option.
    # Insert the private control socket before the destination and remote command.
    control = str(Path(directory) / "mux")
    options = [*args[:3], "-S", control, "-o", "ControlPersist=no", *args[3:-1]]
    # The login script sets -e. Only a verified agent and a managed,
    # loopback-only gateway can produce the success line.
    check = (
        agent_login_command(hostname)
        + _guest_command(interface)
        + "\nexec cat >/dev/null"
    )
    command = [*options[:3], "-M", *options[3:], check]
    if interface == "tui":
        # Only the second channel should allocate a terminal.
        command[command.index("-tt")] = "-T"
    master = None
    ready = False
    try:
        master = await asyncio.create_subprocess_exec(
            *command,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        async with asyncio.timeout(15):
            ready = (
                await master.stdout.readline() == f"asb-{interface}-ready\n".encode()
                and Path(control).is_socket()
            )
    except (OSError, TimeoutError):
        pass
    finally:
        if master is not None and not ready:
            await kill_process(master)
    if not ready:
        raise NeedsGatewayCheck
    # OpenSSH normally retries without multiplexing when the socket disappears.
    # A channel must never silently open a second connection.
    return [*options[:3], "-o", "ProxyCommand=false", *options[3:]], master


def run_pinned_tui(record: MachineRecord, handoff: Callable[[], None]) -> int:
    require_interface_target(record)
    try:
        session = guest_session(record)
    except MachineError as error:
        raise NeedsGatewayCheck from error

    async def connect(args: list[str], env: dict[str, str] | None) -> int:
        with tempfile.TemporaryDirectory(prefix="asb-tui-", dir="/tmp") as directory:
            options, master = await start_ssh_master(
                args, env, directory, record.name, "tui"
            )
            try:
                handoff()
                terminal = await asyncio.create_subprocess_exec(
                    *options, args[-1], env=env
                )
                try:
                    return await terminal.wait()
                finally:
                    await kill_process(terminal)
            finally:
                await kill_process(master)

    def launch(args: list[str], env: dict[str, str] | None) -> int:
        return asyncio.run(connect(args, env))

    return session.stream_command(
        "agent", ("/home/agent/.local/bin/openclaw", "tui"), terminal=True, run=launch
    )
