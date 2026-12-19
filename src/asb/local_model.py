"""Prepare the starter model on the verified gateway machine."""

import json
import re
import shlex
from dataclasses import dataclass
from importlib.resources import files

from asb._starter_model import PRIMARY
from asb.machine import Inventory, MachineError, MachineRecord
from asb.openclaw import (
    InstallProgress,
    OpenClawStatus,
    _stage_result,
    openclaw_session,
)


def guest_program() -> str:
    """Bundle the gateway checks for the standalone guest process."""
    program = "import sys, types\n"
    for name in ("_guest_openclaw", "_starter_model"):
        source = files("asb").joinpath(f"{name}.py").read_text(encoding="utf-8")
        program += (
            f"module = types.ModuleType({name!r})\n"
            "sys.modules[module.__name__] = module\n"
            f"exec({source!r}, vars(module))\n"
        )
    return program + files("asb").joinpath("_guest_local_model.py").read_text(
        encoding="utf-8"
    )


DOWNLOADS = {
    "asb:download:libgomp1.deb": "Downloading the OpenMP library",
    "asb:download:llama-b13435.tar.gz": "Downloading llama.cpp b13435",
    "asb:download:LFM2.5-1.2B-Instruct-Q4_K_M.gguf": "Downloading the starter model",
}


def install_model(record: MachineRecord, progress: InstallProgress) -> bool:
    stage = "Checking the default agent and local model files"
    progress.step(stage)
    session = openclaw_session(record)
    if session is None:
        raise MachineError("The recorded guest must be running for local model setup.")
    program = guest_program()
    command = shlex.join(("/usr/bin/python3", "-c", program, record.backend))
    Inventory(record.root).recheck(record, require_unchanged=True)

    verified = "Verified gateway health"
    current = stage

    def advance(completed: str, next_step: str) -> None:
        nonlocal verified, current
        verified = completed
        current = next_step
        progress.complete(completed)
        progress.step(next_step)

    def event(line: str) -> None:
        nonlocal current
        if match := re.fullmatch(r"asb:memory:(\d{1,20}):(\d{1,20})", line):
            advance(
                "Verified default agent configuration", "Preparing llama.cpp runtime"
            )
            ram, swap = map(int, match.groups())
            progress.output(
                f"{ram // 2**20} MiB RAM · {swap // 2**20} MiB swap", immediate=True
            )
            if ram < 4_000_000_000:
                progress.output(
                    "Warning: 4 GB RAM recommended. Use 2 GiB swap on small machines.",
                    immediate=True,
                )
        elif line == "asb:model-runtime-ready":
            advance("Verified llama.cpp runtime", "Preparing starter model weights")
        elif line == "asb:model-service":
            advance(
                "Verified starter model files",
                "Starting and verifying the starter model service",
            )
        elif line == "asb:model-service-ready":
            advance(
                "Verified starter model service",
                "Checking the default agent and gateway",
            )
        elif line == "asb:model-activation":
            current = "Gateway routing verification"
            progress.output(current, immediate=True)
        elif line in DOWNLOADS:
            current = DOWNLOADS[line]
            progress.output(current, immediate=True)

    try:
        result = session.run("agent", command, timeout=1800, output=event)
    except MachineError as error:
        raise MachineError(
            f"{verified}. {current} interrupted. Guest work may continue. {error}"
        ) from error
    _stage_result(f"{verified}. {current}", result)
    selected = "asb:model-inactive" not in result.stdout.splitlines()
    progress.complete(
        "Verified gateway routing" if selected else "Checked model selection"
    )
    return selected


def remove_model(record: MachineRecord) -> bool:
    session = openclaw_session(record)
    if session is None:
        raise MachineError(
            "The recorded guest must be running for local model removal."
        )
    command = shlex.join(
        ("/usr/bin/python3", "-c", guest_program(), record.backend, "remove")
    )
    Inventory(record.root).recheck(record, require_unchanged=True)
    result = session.run("agent", command, timeout=360)
    output = _stage_result("Removing the starter model", result).splitlines()
    if "asb:model-removed" in output:
        return True
    if "asb:model-absent" in output:
        return False
    raise MachineError("Could not verify removal of the starter model.")


SKIPPED = "Skipped because the gateway installation is unverified."


@dataclass(frozen=True)
class LocalModelStatus:
    installation: str = "unknown"
    service: str = "unknown"
    selected: bool | None = None
    detail: str = ""
    id: str = PRIMARY

    @property
    def outcome(self) -> str:
        if self.detail == SKIPPED:
            return "SKIP"
        if self.detail:
            return "FAIL"
        if self.installation == "absent" and self.selected is False:
            return "SKIP"
        if self.service == "healthy" and self.installation == "installed":
            return "PASS"
        return "FAIL" if self.selected else "WARN"


def model_status(record: MachineRecord, runtime: OpenClawStatus) -> LocalModelStatus:
    if runtime.installed is None:
        return LocalModelStatus(detail=SKIPPED)
    try:
        session = openclaw_session(record)
        if session is None:
            raise MachineError("Guest unavailable.")
        command = shlex.join(
            ("/usr/bin/python3", "-c", guest_program(), "model-status", record.backend)
        )
        result = session.run("agent", command, timeout=15)
        if result.returncode:
            raise ValueError
        data = json.loads(result.stdout)
        installation, service, selected = (
            data["installation"],
            data["service"],
            data["selected"],
        )
        if (
            installation not in ("installed", "absent", "partial", "unknown")
            or service not in ("healthy", "absent", "unhealthy", "unknown")
            or (selected is not None and type(selected) is not bool)
        ):
            raise ValueError
        detail = ""
        if selected is None:
            detail = "Could not verify the default agent's model selection."
        elif data.get("conflict"):
            detail = "Cannot verify ownership of the configured starter model."
        elif installation == "unknown" or service == "unknown":
            detail = "Could not verify the local model files or service ownership."
        return LocalModelStatus(installation, service, selected, detail)
    except (MachineError, KeyError, TypeError, ValueError):
        return LocalModelStatus(detail="Could not verify the local model on the guest.")
