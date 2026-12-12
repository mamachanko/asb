"""Cloud-init security updates and observation through a trusted guest session."""

import json
import shlex
import subprocess
from dataclasses import dataclass
from importlib.resources import files
from typing import Literal, Protocol

GuestUpdateState = Literal["active", "completed", "failed", "unverified"]

_STATE_DIRECTORY = "/var/lib/asb/first-boot"
_WORKER = "/usr/local/lib/asb/first-boot.py"


class AdminSSH(Protocol):
    def __call__(
        self, user: str, command: str, *, timeout: float
    ) -> subprocess.CompletedProcess[str]: ...


@dataclass(frozen=True)
class FirstBootObservation:
    state: GuestUpdateState
    detail: str
    reboot_pending: bool | None = None


def _boot_program() -> str:
    return files("asb").joinpath("_guest_first_boot.py").read_text(encoding="utf-8")


def first_boot_cloud_config() -> dict[str, object]:
    """Install and start the update worker in cloud-init's final stage."""
    return {
        "write_files": [
            {
                "path": _WORKER,
                "owner": "root:root",
                "permissions": "0600",
                "content": _boot_program(),
            }
        ],
        # Share the lock apt's systemd timers use, without changing their schedule.
        "runcmd": [
            [
                "/usr/bin/flock",
                "/var/lib/apt/daily_lock",
                "/usr/bin/python3",
                _WORKER,
                "update",
                _STATE_DIRECTORY,
            ]
        ],
    }


def observe_first_boot(run: AdminSSH) -> FirstBootObservation:
    """Read cloud-init and package results via the verified admin SSH connection."""
    result = run(
        "admin",
        shlex.join(
            [
                "sudo",
                "-n",
                "/usr/bin/python3",
                "-c",
                _boot_program(),
                "observe",
                _STATE_DIRECTORY,
            ]
        ),
        timeout=30,
    )
    if result.returncode:
        detail = result.stderr.strip() or f"exit status {result.returncode}"
        return FirstBootObservation("unverified", f"First-boot inspection: {detail}")
    try:
        observation = json.loads(result.stdout)
        state = observation["state"]
        detail = observation["detail"]
        reboot_pending = observation["reboot_pending"]
        if (
            state not in ("active", "completed", "failed", "unverified")
            or not isinstance(detail, str)
            or (reboot_pending is not None and type(reboot_pending) is not bool)
            or (state == "completed" and reboot_pending is None)
        ):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return FirstBootObservation("unverified", "Invalid guest first-boot status")
    return FirstBootObservation(state, detail, reboot_pending)
