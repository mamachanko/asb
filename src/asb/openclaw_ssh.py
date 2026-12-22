"""One foreground, pinned SSH connection for an OpenClaw interface."""

import asyncio
import tempfile
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Literal

from asb.hetzner_guest import SSHMultiplexer, agent_login_command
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


async def _check_tui(
    mux: SSHMultiplexer,
    master: asyncio.subprocess.Process,
    env: dict[str, str] | None,
    command: str,
) -> bool:
    # MaxSessions=1 permits sequential probe and terminal channels. The master
    # itself only holds the connection, so never consumes a session slot.
    while not mux.control.is_socket():
        if master.returncode is not None:
            return False
        await asyncio.sleep(0.01)
    probe = await asyncio.create_subprocess_exec(
        *mux.channel("-T"),
        command,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        stdout, _ = await probe.communicate()
        return probe.returncode == 0 and stdout == b"asb-tui-ready\n"
    finally:
        await kill_process(probe)


async def start_ssh_master(
    args: list[str],
    env: dict[str, str] | None,
    directory: str,
    hostname: str,
    interface: Literal["web", "tui"],
) -> tuple[SSHMultiplexer, asyncio.subprocess.Process]:
    mux = SSHMultiplexer(args, Path(directory) / "mux")
    action = "web-watch" if interface == "web" else "tui"
    check = agent_login_command(hostname) + _guest_command(action)
    command = mux.master(check if interface == "web" else None)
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
            if interface == "tui":
                ready = await _check_tui(mux, master, env, check)
            else:
                ready = (
                    await master.stdout.readline() == b"asb-web-ready\n"
                    and mux.control.is_socket()
                )
    except (OSError, TimeoutError):
        pass
    finally:
        if master is not None and not ready:
            await kill_process(master)
    if not ready:
        raise NeedsGatewayCheck
    return mux, master


def run_pinned_tui(record: MachineRecord, handoff: Callable[[], None]) -> int:
    require_interface_target(record)
    try:
        session = guest_session(record)
    except MachineError as error:
        raise NeedsGatewayCheck from error

    async def connect(args: list[str], env: dict[str, str] | None) -> int:
        with tempfile.TemporaryDirectory(prefix="asb-tui-", dir="/tmp") as directory:
            mux, master = await start_ssh_master(
                args, env, directory, record.name, "tui"
            )
            try:
                handoff()
                terminal = await asyncio.create_subprocess_exec(*mux.stream(), env=env)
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
