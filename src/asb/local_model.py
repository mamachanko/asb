"""Prepare the starter model on the verified gateway machine."""

import re
import shlex
from importlib.resources import files

from asb.machine import Inventory, MachineError, MachineRecord
from asb.openclaw import InstallProgress, _stage_result, openclaw_session


def guest_program() -> str:
    """Bundle the gateway checks for the standalone guest process."""
    source = files("asb").joinpath("_guest_openclaw.py").read_text(encoding="utf-8")
    model = files("asb").joinpath("_guest_local_model.py").read_text(encoding="utf-8")
    return (
        "import sys, types\n"
        "gateway = types.ModuleType('_guest_openclaw')\n"
        "sys.modules[gateway.__name__] = gateway\n"
        f"exec({source!r}, vars(gateway))\n" + model
    )


def install_model(record: MachineRecord, progress: InstallProgress) -> None:
    stage = "Checking the default agent and local model files"
    progress.step(stage)
    session = openclaw_session(record)
    if session is None:
        raise MachineError("The recorded guest must be running for local model setup.")
    program = guest_program()
    command = shlex.join(("/usr/bin/python3", "-c", program, record.backend))
    Inventory(record.root).recheck(record, require_unchanged=True)

    def event(line: str) -> None:
        if match := re.fullmatch(r"asb:memory:(\d{1,20}):(\d{1,20})", line):
            ram, swap = map(int, match.groups())
            progress.output(
                f"{ram // 2**20} MiB RAM · {swap // 2**20} MiB swap", immediate=True
            )
            if ram < 4_000_000_000:
                progress.output(
                    "Warning: 4 GB RAM recommended. Use 2 GiB swap on small machines.",
                    immediate=True,
                )
        elif line == "asb:model-activation":
            progress.output(
                "Connecting the starter model and checking gateway routing",
                immediate=True,
            )
        elif line == "asb:model-service":
            progress.output(
                "Starting and verifying the starter model service", immediate=True
            )
        elif line == "asb:download:libgomp1.deb":
            progress.output("Downloading the OpenMP library", immediate=True)
        elif line == "asb:download:llama-b13435.tar.gz":
            progress.output("Downloading llama.cpp b13435", immediate=True)
        elif line == "asb:download:LFM2.5-1.2B-Instruct-Q4_K_M.gguf":
            progress.output("Downloading the starter model", immediate=True)

    result = session.run("agent", command, timeout=1800, output=event)
    _stage_result(stage, result)
    progress.complete(stage)
