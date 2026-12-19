"""One-shot terminal report for machine status."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from rich.console import Console
from rich.control import Control
from rich.segment import ControlType
from rich.text import Text

from asb.hetzner_guest import SSH_IDENTITY_RECOVERY
from asb.local_model import LocalModelStatus, model_status
from asb.machine import MachineRecord, MachineStatus, observe_status, recorded_status
from asb.machine_assessment import assess, docker_state_issue
from asb.machine_recovery import (
    local_model_command,
    recovery_command,
    resume_command,
    setup_diagnostic,
)
from asb.machine_review import machine_location
from asb.openclaw import OpenClawStatus, gateway_status
from asb.terminal_ui import output_size
from asb.theme import ACCENT, GOOD, INFO, INK, MUTED, WARN, heading
from asb.waiting import waiting, waiting_console


def _when(value: str, details: bool) -> str:
    try:
        checked = datetime.fromisoformat(value).astimezone()
    except (ValueError, TypeError):
        return "Time unknown"
    if details:
        return checked.strftime("%Y-%m-%d %H:%M:%S %Z")
    age = (datetime.now(UTC) - checked).total_seconds()
    for seconds, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if age >= seconds:
            count = int(age // seconds)
            return f"{count} {unit}{'s' if count > 1 else ''} ago"
    return "Just now"


@contextmanager
def _preview(
    record: MachineRecord, *, details: bool, ambiguous: bool
) -> Iterator[None]:
    """Keep local facts on stderr until the provider confirms the machine."""
    console = waiting_console()
    if console is None:
        yield
        return
    console.size = output_size()
    # Keep rows intact when narrowing to 80 columns. Reserve a line for the wait.
    width = min(console.width, 80)
    rows = _machine_lines(record, None, details=details, ambiguous=ambiguous)
    if len(rows) >= console.height:
        rows = _machine_lines(record, None, details=False, ambiguous=ambiguous)
        rows = [line for line in rows if line][: console.height - 1]
    with console:
        for line in rows:
            console.print(line, width=width, no_wrap=True, overflow="ellipsis")
    try:
        with waiting("Checking machine power…"):
            yield
    finally:
        with console:
            for _ in rows:
                console.control(
                    Control((ControlType.CURSOR_UP, 1), (ControlType.ERASE_IN_LINE, 2))
                )


def show_status(
    record: MachineRecord,
    *,
    details: bool,
    ambiguous: bool,
) -> None:
    with _preview(record, details=details, ambiguous=ambiguous):
        result = observe_status(record)

    console = Console()
    with console:
        for line in _machine_lines(
            record, result, details=details, ambiguous=ambiguous
        ):
            console.print(line, soft_wrap=True)

    with waiting("Checking gateway health…"):
        runtime = gateway_status(record, result.state)
    for line in _gateway_lines(record, result, runtime):
        console.print(line, soft_wrap=True)
    with waiting("Checking local model…"):
        model = model_status(record, runtime)
    marker, style = {
        "SKIP": ("·", MUTED),
        "PASS": ("✓", GOOD),
        "FAIL": ("!", WARN),
        "WARN": ("!", WARN),
    }[model.outcome]
    lines = [Text(f"{marker}  Local model   {model_summary(model)}", style)]
    action = next_step(record, result, runtime) or model_guidance(record, model)
    if action:
        lines.extend([Text(), Text(action, INFO)])
    for line in lines:
        console.print(line, soft_wrap=True)


def _machine_lines(
    record: MachineRecord,
    result: MachineStatus | None,
    *,
    details: bool,
    ambiguous: bool,
) -> list[Text]:
    if result is None:
        result = recorded_status(record)
        power, style = "Power pending", MUTED
    else:
        power = "Stopped" if result.state == "exited" else result.state.capitalize()
        style = GOOD if result.state == "running" else WARN
    place = machine_location(record)
    allocation = record.hetzner
    if allocation and allocation.server_type:
        place += f" · {allocation.server_type}"
    lines = [
        heading("Machine status"),
        Text(),
        Text.assemble(
            (record.name, f"bold {INK}"),
            ("  ·  ", MUTED),
            (power, style),
        ),
        Text(f"{record.backend.capitalize()} · {place}", MUTED),
        Text(),
    ]
    if ambiguous and not details:
        lines.append(Text(f"   Machine ID      {result.id}", MUTED))
    if details:
        fields = [
            ("Machine ID", result.id),
            ("Provider ID", result.provider_id or "Pending"),
        ]
        if allocation:
            fields.extend(
                [
                    ("Location", allocation.location),
                    ("Architecture", allocation.architecture),
                    ("Address", allocation.address),
                    ("Firewall ID", allocation.firewall_id),
                ]
            )
        else:
            fields.extend([("Endpoint", record.endpoint), ("Engine", record.daemon_id)])
        lines.extend(
            Text(f"   {label:<16}{value}", MUTED) for label, value in fields if value
        )
        lines.append(Text())
    assessment = assess(record)
    if assessment.complete:
        lines.append(Text("✓  Saved setup   Complete", GOOD))
    else:
        lines.append(Text(f"!  Saved setup   Incomplete ({result.setup_step})", WARN))
    if assessment.reboot_pending:
        lines.append(Text("!  Awaiting reboot verification", WARN))
    if assessment.detail and (not assessment.reboot_pending or record.error):
        lines.append(Text(f"   {assessment.detail}", MUTED))
    check = assessment.last_check
    if assessment.checked_at:
        check += f" · {_when(assessment.checked_at, details)}"
    lines.append(Text(f"   Last readiness check   {check}"))
    if allocation:
        success = record.last_hetzner_success_at
        if success and success != result.checked_at:
            lines.append(
                Text(f"   Last successful check  {_when(success, details)}", MUTED)
            )
    return lines


def _gateway_lines(
    record: MachineRecord, result: MachineStatus, runtime: OpenClawStatus
) -> list[Text]:
    title = Text("OpenClaw", f"bold {ACCENT}")
    if runtime.version:
        title.append(f"  {runtime.version}", INK)
    lines = [Text(), title]
    if result.state != "running" or not record.shell_allowed:
        lines.append(Text(f"·  Skipped · {runtime.detail}", MUTED))
    elif runtime.gateway == "healthy":
        lines.append(Text("✓  Gateway healthy", GOOD))
        service = runtime.detail.removeprefix(f"OpenClaw {runtime.version} · ")
        lines.append(Text(f"   {service}", MUTED))
    elif runtime.installed is False:
        lines.append(Text("·  Not installed", MUTED))
    else:
        label = {
            "identity": "SSH identity check failed",
            "ssh": "SSH unreachable",
            "access": "Guest unreachable",
        }.get(runtime.access_issue, f"Gateway {runtime.gateway}")
        lines.append(Text(f"!  {label}", WARN))
        lines.append(Text(f"   {runtime.detail}", MUTED))
    return lines


def next_step(
    record: MachineRecord,
    result: MachineStatus,
    runtime: OpenClawStatus,
) -> str | None:
    if runtime.access_issue == "identity" or (
        record.hetzner and record.hetzner_setup_issue == "identity"
    ):
        return SSH_IDENTITY_RECOVERY
    doctor = recovery_command(record, "doctor")
    if runtime.access_issue:
        return doctor
    if record.hetzner:
        diagnostic = setup_diagnostic(record, result.state)
        if diagnostic:
            return diagnostic
    elif issue := docker_state_issue(result.state):
        return issue
    action = assess(record).next_action(result.state)
    if action == "resume":
        return f"Resume with: {resume_command(record)}"
    if action == "power_on":
        return "Start the server in Hetzner Console when needed."
    if action == "start":
        return recovery_command(record, "shell", "--start")
    if action == "doctor":
        return doctor
    return gateway_command(record, runtime)


def gateway_command(
    record: MachineRecord,
    runtime: OpenClawStatus,
) -> str | None:
    if runtime.interrupted:
        return recovery_command(record, "install", "--resume")
    if runtime.installed is False:
        return recovery_command(record, "install")
    if runtime.gateway == "unhealthy":
        return recovery_command(record, "logs")
    return None


def model_summary(model: LocalModelStatus) -> str:
    selection = {True: "selected", False: "not selected", None: "selection unknown"}
    summary = (
        f"{model.id} · {model.installation} · service {model.service}"
        f" · {selection[model.selected]}"
    )
    if model.detail:
        summary += f" · {model.detail}"
    return summary


def model_guidance(record: MachineRecord, model: LocalModelStatus) -> str | None:
    if model.outcome not in ("FAIL", "WARN"):
        return None
    if model.detail or (model.selected and model.installation == "absent"):
        return (
            "Review the OpenClaw configuration and local model ownership with: "
            + recovery_command(record, "shell")
        )
    if model.outcome == "WARN":
        return f"Remove the unused installation with: {local_model_command(record, 'remove')}"
    return f"Repair with: {local_model_command(record, 'install')}"
