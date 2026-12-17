"""One-shot terminal report for machine status."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from rich.console import Console
from rich.control import Control
from rich.segment import ControlType
from rich.text import Text

from asb.hetzner_guest import SSH_IDENTITY_RECOVERY
from asb.machine import MachineRecord, MachineStatus, observe_status, recorded_status
from asb.machine_recovery import asb_command, recovery_command, setup_diagnostic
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
    selector: str | None,
    explicit_project: bool,
) -> None:
    ambiguous = selector != record.name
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
    lines = _gateway_lines(record, result, runtime)
    project = ("--project", str(record.root)) if explicit_project else ()
    action = _next_step(record, result, runtime, selector, project)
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
    if record.reboot_pending:
        lines.append(Text("!  Awaiting reboot verification", WARN))
        if record.error and result.setup_detail:
            lines.append(Text(f"   {result.setup_detail}", MUTED))
    elif record.setup_complete and result.setup_detail is None:
        lines.append(Text("✓  Saved setup   Complete", GOOD))
    else:
        lines.append(Text(f"!  Saved setup   Incomplete ({result.setup_step})", WARN))
        lines.append(Text(f"   {record.setup_detail}", MUTED))
    readiness = {"unknown": "Pending", "ready": "Passed", "failed": "Failed"}
    check = "Not checked"
    if result.checked_at:
        check = f"{readiness[result.readiness]} · {_when(result.checked_at, details)}"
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


def _next_step(
    record: MachineRecord,
    result: MachineStatus,
    runtime: OpenClawStatus,
    selector: str | None,
    project: tuple[str, ...],
) -> str | None:
    if runtime.access_issue == "identity" or (
        record.hetzner and record.hetzner_setup_issue == "identity"
    ):
        return SSH_IDENTITY_RECOVERY
    doctor = recovery_command(record, selector, "machine", project, "doctor")
    if runtime.access_issue:
        return doctor
    if record.hetzner:
        diagnostic = setup_diagnostic(record, result.state, doctor_command=doctor)
        if diagnostic:
            return diagnostic
    if not record.setup_complete or result.setup_detail is not None:
        option = "--resume" if selector else "--resume-id"
        return asb_command("machine", *project, "create", option, selector or record.id)
    if result.state == "off":
        return "Start the server in Hetzner Console when needed."
    if result.state == "exited":
        return recovery_command(
            record, selector, "machine", project, "shell", start=True
        )
    if result.readiness == "failed":
        return doctor
    return gateway_command(record, runtime, selector, project)


def gateway_command(
    record: MachineRecord,
    runtime: OpenClawStatus,
    selector: str | None,
    project: tuple[str, ...],
) -> str | None:
    if runtime.interrupted or runtime.installed is False:
        requested = runtime.interrupted.requested if runtime.interrupted else None
        return recovery_command(
            record, selector, "openclaw", project, "install", version=requested
        )
    if runtime.gateway == "unhealthy":
        return recovery_command(record, selector, "openclaw", project, "logs")
    return None
