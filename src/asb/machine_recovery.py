"""Shell commands and recovery messages shared by the CLI and dashboard."""

import os
import shlex
import shutil
import sys
from itertools import groupby
from pathlib import Path
from typing import TYPE_CHECKING

from asb.hetzner_guest import SSH_IDENTITY_RECOVERY
from asb.machine import DeletionPlan, MachineRecord, QualifiedMachineID

if TYPE_CHECKING:
    from asb.hetzner_delete import HetznerDeletionPlan


def _quote(argument: str) -> str:
    # Keep control characters out of terminal output, even inside quoted paths.
    if argument.isprintable():
        return shlex.quote(argument)
    parts = []
    for printable, chars in groupby(argument, str.isprintable):
        part = "".join(chars)
        if printable:
            parts.append(shlex.quote(part))
        else:
            escapes = "".join(f"\\{byte:03o}" for byte in os.fsencode(part))
            parts.append(f"$'{escapes}'")
    return "".join(parts)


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
    if os.path.dirname(prefix[0]) and not os.path.isabs(prefix[0]):
        prefix = (str(Path(prefix[0]).absolute()), *prefix[1:])
    return " ".join(_quote(arg) for arg in (*prefix, *args))


def recovery_command(
    record: "MachineRecord | DeletionPlan | HetznerDeletionPlan",
    action: str,
    *options: str,
) -> str:
    """Keep the original inventory and machine even when names are reused."""
    target = (
        str(QualifiedMachineID(record.inventory_id, record.machine_id))
        if not isinstance(record, MachineRecord)
        else record.qualified_id
    )
    group = "openclaw" if action in ("install", "logs", "ui") else "machine"
    command = ("create", "--resume") if action == "resume" else (action,)
    return asb_command(group, "--project", str(record.root), *command, target, *options)


def resume_command(record: MachineRecord, host_key_console: Path | None = None) -> str:
    evidence = (
        ("--host-key-console", str(host_key_console.expanduser().absolute()))
        if host_key_console is not None
        else ()
    )
    return recovery_command(record, "resume", *evidence)


def setup_diagnostic(record: MachineRecord, state: str | None = None) -> str | None:
    allocation = record.hetzner
    assert allocation is not None
    if record.hetzner_setup_issue == "identity":
        return SSH_IDENTITY_RECOVERY
    if allocation.deletion is not None:
        command = recovery_command(record, "delete", "--plan")
        return f"Review the recorded deletion with: {command}"
    if state == "missing":
        return (
            "Check the original Hetzner project and recorded server in Hetzner Console."
        )
    if record.setup_complete and record.reboot_pending:
        command = recovery_command(record, "doctor")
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


def local_model_command(record: MachineRecord, action: str, *options: str) -> str:
    return asb_command(
        "openclaw",
        "--project",
        str(record.root),
        "local-model",
        action,
        record.qualified_id,
        *options,
    )
