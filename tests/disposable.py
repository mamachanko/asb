"""Installed CLI driver for disposable machines."""

import json
import os
import pty
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from pty_terminal import Terminal


def create_cloud(executable, project, name, *, cpx02=False):
    key = project / "operator"
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True
    )
    master, slave = pty.openpty()
    with subprocess.Popen(
        [
            str(executable),
            "machine",
            "--project",
            str(project),
            "create",
            "--backend",
            "hetzner",
            "--name",
            name,
            "--ssh-key",
            str(key.with_suffix(".pub")),
        ],
        cwd=project,
        env={**os.environ, "TERM": "dumb", "NO_COLOR": "1", "COLUMNS": "160"},
        stdin=slave,
        stdout=slave,
        stderr=slave,
    ) as process:
        os.close(slave)
        terminal = Terminal(process, master)
        try:
            terminal.wait_for("Review this offer?", timeout=90)
            terminal.send(b"y\n")
            review = terminal.wait_for("Create machine?", timeout=90)
            if cpx02:
                if not re.search(
                    r"Available offer[^\n]*· cpx02\s", review
                ) or not re.search(r"Capacity[^\n]*· 1 vCPU · 1 GB RAM", review):
                    raise RuntimeError("Expected 1 GB CPX02 before purchase: " + review)
                print("Confirmed 1 GB CPX02", flush=True)
            terminal.send(b"y\n")
            terminal.wait_for(
                f"{name} · Host ready · Agent environment ready", timeout=2400
            )
            assert process.wait(timeout=30) == 0
        finally:
            os.close(master)
            if process.poll() is None:
                process.kill()


def cloud_project():
    root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    directory = root.resolve() / "asb/integration"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    project = Path(tempfile.mkdtemp(dir=directory, prefix="hetzner-"))
    print(f"Hetzner test project: {project}", file=sys.stderr, flush=True)
    return project


def delete_disposable(executable, project):
    for path in (project / ".asb/machines").glob("*.json"):
        command = [
            str(executable),
            "machine",
            "--project",
            str(project),
            "delete",
            path.stem,
            "--yes",
        ]
        record = json.loads(path.read_text())
        allocation = record.get("hetzner") or {}
        delete = shlex.join(["uv", "run", "--locked", "asb", *command[1:]])
        retry = delete
        try:
            if (
                allocation.get("purchase_state") == "applying"
                and not allocation.get("deletion")
                and not record["provider_id"]
            ):
                script = (
                    Path(__file__).with_name("recover_test_allocation.py").resolve()
                )
                args = [str(script), str(project), path.stem]
                recover = shlex.join(["uv", "run", "--locked", "python", *args])
                retry = f"{recover} && {delete}"
                subprocess.run(
                    [str(executable.with_name("python")), *args],
                    cwd=project,
                    check=True,
                    timeout=600,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                retry = delete
            subprocess.run(
                command,
                cwd=project,
                check=True,
                timeout=900,
                stderr=subprocess.PIPE,
                text=True,
            )
            assert not path.exists()
        except BaseException as error:
            if path.exists():
                record = json.loads(path.read_text())
            allocation = record.get("hetzner") or {}
            deletion = allocation.get("deletion") or {}
            message = (
                f"Possible leak: {record['name']} provider={record['provider_id']} "
                f"firewall={allocation.get('firewall_id')} "
                f"primary_ip_ids={allocation.get('primary_ip_ids')} "
                f"deletion.server_id={deletion.get('server_id')} "
                f"deletion.firewall_id={deletion.get('firewall_id')} "
                f"deletion.primary_ips={deletion.get('primary_ips')}. "
                f"Retry: {retry}"
            )
            if isinstance(error, subprocess.CalledProcessError):
                message = f"{error.stderr.strip()}\n{message}"
            error.add_note(message)
            print(message, file=sys.stderr)
            raise
