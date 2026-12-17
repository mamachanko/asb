"""Shell commands and recovery messages shared by the CLI and dashboard."""

import os
import shlex
import shutil
import sys
from pathlib import Path

from asb.hetzner_guest import SSH_IDENTITY_RECOVERY
from asb.machine import Inventory, MachineRecord


def asb_command(*args: str) -> str:
    main_spec = getattr(sys.modules["__main__"], "__spec__", None)
    if getattr(main_spec, "name", None) == "asb.__main__":
        # sys.argv starts with the module file and omits the interpreter options.
        prefix = tuple(sys.orig_argv[: len(sys.orig_argv) - len(sys.argv) + 1])
    elif os.getenv("UV_RUN_RECURSION_DEPTH"):
        prefix = ("uv", "run", "asb")
    elif Path(sys.argv[0]).stem == "asb" or Path(sys.argv[0]).resolve().stem == "asb":
        executable = sys.argv[0]
        installed = shutil.which("asb")
        if installed and Path(installed).resolve() == Path(executable).resolve():
            executable = "asb"
        prefix = (executable,)
    else:
        prefix = ("asb",)
    return shlex.join((*prefix, *args))


def recovery_command(
    record: MachineRecord,
    selector: str | None,
    group: str,
    project: tuple[str, ...],
    action: str,
    *,
    version: str | None = None,
    start: bool = False,
) -> str:
    if selector is None:
        # Never carry a release choice or startup consent into another selection.
        command = asb_command(group, *project, action)
        guidance = (
            f"Run {command} in a terminal and select {record.name} "
            f"(machine ID {record.id})."
        )
        if version:
            guidance += f" Retry release {version}."
        return guidance
    release = ("--version", version) if version else ()
    power = ("--start",) if start else ()
    return asb_command(group, *project, action, selector, *release, *power)


def _available_selectors(
    inventory: Inventory, record: MachineRecord
) -> tuple[str | None, str | None]:
    others = [other for other in inventory.records() if other.id != record.id]
    name = None if any(other.id == record.name for other in others) else record.name
    machine_id = None if any(other.name == record.id for other in others) else record.id
    return name, machine_id


def shell_selector(
    inventory: Inventory, record: MachineRecord, *, stable_id_only: bool = False
) -> str | None:
    name, machine_id = _available_selectors(inventory, record)
    return machine_id if stable_id_only else name or machine_id


def shell_command(
    inventory: Inventory, record: MachineRecord, *, explicit_project: bool
) -> str:
    selector = shell_selector(inventory, record)
    project = ("--project", str(inventory.root)) if explicit_project else ()
    target = (selector,) if selector is not None else ()
    return asb_command("machine", *project, "shell", *target)


def resume_command(
    inventory: Inventory,
    record: MachineRecord,
    *,
    explicit_project: bool,
    host_key_console: Path | None = None,
) -> str:
    name, machine_id = _available_selectors(inventory, record)
    selector = machine_id if record.backend == "docker" else name or machine_id
    option = "--resume" if selector is not None else "--resume-id"
    project = ("--project", str(inventory.root)) if explicit_project else ()
    evidence = (
        ("--host-key-console", str(host_key_console))
        if host_key_console is not None
        else ()
    )
    return asb_command(
        "machine", *project, "create", option, selector or record.id, *evidence
    )


def setup_diagnostic(
    record: MachineRecord,
    state: str | None = None,
    *,
    explicit_project: bool = False,
    doctor_command: str | None = None,
) -> str | None:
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
    if record.step == "ready" and record.reboot_pending:
        project = ("--project", str(record.root)) if explicit_project else ()
        command = doctor_command or asb_command(
            "machine", *project, "doctor", record.name
        )
        return (
            "If still required, restart in Hetzner Console when safe. "
            f"Recheck with: {command}"
        )
    if record.provider_id is None and allocation.purchase_state in {
        "confirmed",
        "rejected",
    }:
        return "Review and confirm a current offer with machine create in a terminal."
    return None
