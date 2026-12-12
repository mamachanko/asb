"""Shell commands and recovery messages shared by the CLI and dashboard."""

import os
import shlex
from pathlib import Path

from asb.hetzner_guest import SSH_IDENTITY_RECOVERY
from asb.machine import Inventory, MachineRecord


def asb_command(*args: str) -> str:
    prefix = ("uv", "run", "asb") if os.getenv("UV_RUN_RECURSION_DEPTH") else ("asb",)
    return shlex.join((*prefix, *args))


def resume_command(
    inventory: Inventory,
    record: MachineRecord,
    *,
    explicit_project: bool,
    host_key_console: Path | None = None,
) -> str:
    records = inventory.records()
    if record.backend == "docker" or any(
        other.id == record.name and other.id != record.id for other in records
    ):
        option = (
            "--resume-id"
            if any(
                other.name == record.id and other.id != record.id for other in records
            )
            else "--resume"
        )
        selector = record.id
    else:
        option, selector = "--resume", record.name
    project = ("--project", str(inventory.root)) if explicit_project else ()
    evidence = (
        ("--host-key-console", str(host_key_console))
        if host_key_console is not None
        else ()
    )
    return asb_command("machine", *project, "create", option, selector, *evidence)


def setup_diagnostic(record: MachineRecord, state: str | None = None) -> str | None:
    allocation = record.hetzner
    assert allocation is not None
    if record.hetzner_setup_issue == "identity":
        return SSH_IDENTITY_RECOVERY
    if allocation.deletion is not None:
        return "Review the recorded deletion with machine delete --plan."
    if state == "missing":
        return (
            "Check the original Hetzner project and recorded server in Hetzner Console."
        )
    if record.provider_id is None and allocation.purchase_state in {
        "confirmed",
        "rejected",
    }:
        return "Review and confirm a current offer with machine create in a terminal."
    return None
