"""Installed CLI driver for disposable machines."""

import json
import os
import pty
import shlex
import subprocess
import sys

from pty_terminal import Terminal


def create_cloud(executable, project, name):
    key = project / "operator"
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True
    )
    master, slave = pty.openpty()
    with subprocess.Popen(
        [
            str(executable),
            "machine",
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
            terminal.wait_for("Create machine?", timeout=90)
            terminal.send(b"y\n")
            terminal.wait_for(
                f"{name} · Host ready · Agent environment ready", timeout=2400
            )
            assert process.wait(timeout=30) == 0
        finally:
            os.close(master)
            if process.poll() is None:
                process.kill()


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
        try:
            subprocess.run(command, cwd=project, check=True, timeout=600)
            assert not path.exists()
        except BaseException:
            record = json.loads(path.read_text())
            allocation = record.get("hetzner") or {}
            deletion = allocation.get("deletion") or {}
            print(
                f"Possible leak: {record['name']} provider={record['provider_id']} "
                f"firewall={allocation.get('firewall_id')} "
                f"primary_ip_ids={allocation.get('primary_ip_ids')} "
                f"deletion.server_id={deletion.get('server_id')} "
                f"deletion.firewall_id={deletion.get('firewall_id')} "
                f"deletion.primary_ips={deletion.get('primary_ips')}. "
                f"Retry: {shlex.join(command)}",
                file=sys.stderr,
            )
            raise
