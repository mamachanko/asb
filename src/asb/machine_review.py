"""Review a checked machine deletion plan without changing its target."""

from rich.console import Console
from rich.table import Table
from rich.text import Text

from asb.hetzner_delete import HetznerDeletionPlan
from asb.hetzner_map import location_name
from asb.machine import DeletionPlan, MachineRecord
from asb.machine_assessment import MachineAssessment
from asb.terminal_ui import (
    Click,
    TypedText,
    bracketed_paste,
    clear_screen_input,
    draw_frame,
    mouse_enabled,
    output_size,
    read_frame_event,
)
from asb.theme import DANGER, GOOD, INFO, INK, MUTED, WARN, button, heading, hints

type Plan = DeletionPlan | HetznerDeletionPlan


def machine_location(record: MachineRecord) -> str:
    if record.backend == "docker":
        return record.context
    assert record.hetzner is not None
    return location_name(record.hetzner.location)


def show_machines(
    rows: list[tuple[MachineRecord, str, MachineAssessment]], ids_command: str
) -> None:
    console = Console(highlight=False, markup=False)
    console.print(heading("Machines"))
    console.print()
    table = Table(box=None, pad_edge=False, header_style=f"bold {MUTED}")
    narrow = console.width < 68
    table.add_column("Machine", style=f"bold {INK}")
    if not narrow:
        table.add_column("Backend", style=INFO)
        table.add_column("Location / engine", style=MUTED)
    table.add_column("Power")
    table.add_column("Setup")
    table.add_column("Last check")
    for record, state, assessment in rows:
        name = Text(record.name)
        where = machine_location(record)
        backend = record.backend.capitalize()
        fields = []
        if narrow:
            name.append(f"\n{backend} · {where}", MUTED)
        else:
            fields.extend((backend, where))
        power = GOOD if state == "Running" else WARN
        check = assessment.last_check
        health = {"Passed": GOOD, "Failed": DANGER}.get(check, WARN)
        setup = Text(assessment.setup_label, GOOD if assessment.complete else WARN)
        if assessment.reboot_pending:
            setup.append("\nReboot pending", WARN)
        table.add_row(name, *fields, Text(state, power), setup, Text(check, health))
    console.print(table)
    console.print()
    console.print(Text.assemble(("Stable IDs  ", MUTED), (ids_command, INFO)))


def _impact(plan: Plan) -> tuple[str, str, list[Text]]:
    def line(label: str, message: str, tone: str) -> Text:
        return Text.assemble((f"{label:<14}", f"bold {tone}"), (message, INK))

    if isinstance(plan, DeletionPlan):
        status = "Stopped" if plan.state == "exited" else plan.state.capitalize()
        target = f"Docker  ·  {plan.target.context}  ·  {status}"
        if plan.state == "missing":
            return (
                "Remove record",
                target,
                [
                    Text("The container is already gone.", WARN),
                    Text("Only the local ASB record will be removed.", INK),
                ],
            )
        impact = [
            line("Erased", "Container files, including the home directory", DANGER),
            line("Kept", "Attached volumes and bind-mounted host files", GOOD),
        ]
        if plan.state == "running":
            impact.append(
                line(
                    "Shutdown",
                    "Docker allows 10 seconds before forced termination",
                    WARN,
                )
            )
        return "Delete", target, impact

    target = f"Hetzner Cloud  ·  {plan.server_state.capitalize()}"
    if plan.server_id:
        target += f"  ·  Server {plan.server_id}"
    impact = []
    if plan.server_state != "missing":
        impact.append(
            line("Erased", "Server, disk, agent files and Hetzner Backups", DANGER)
        )
    else:
        impact.append(Text("The server is already gone.", WARN))
    if plan.firewall_present:
        impact.append(line("Firewall", "Delete this machine's SSH firewall", DANGER))
    for ip in plan.primary_ips:
        if ip.state != "missing":
            removed = ip.state == "auto-delete with server"
            action = (
                "Delete with the server"
                if removed
                else "Retained · check billing in Hetzner Console"
            )
            impact.append(
                line(
                    f"Primary {ip.family.upper()}", action, DANGER if removed else WARN
                )
            )
    impact.append(line("Local state", "Remove only after verifying cleanup", MUTED))
    return "Delete" if plan.requires_destroy else "Finish cleanup", target, impact


def _details(plan: Plan) -> list[Text]:
    fields = [
        ("ASB ID", plan.machine_id),
        ("Inventory", f"{plan.root / '.asb'} · {plan.inventory_id}"),
    ]
    if isinstance(plan, DeletionPlan):
        fields.extend(
            [
                ("Endpoint", plan.target.endpoint),
                ("Engine", plan.target.daemon_id),
                ("Container", plan.native_id),
            ]
        )
    else:
        fields.extend(
            [
                ("OpenTofu", str(plan.directory)),
                ("Server", plan.server_id or "None"),
                ("Firewall", plan.firewall_id or "None"),
                *(
                    (ip.family.upper(), f"{ip.native_id} · {ip.state}")
                    for ip in plan.primary_ips
                ),
            ]
        )
    return [Text.assemble((f"{key:<12}", INFO), (value, INK)) for key, value in fields]


@bracketed_paste()
def review_deletion(plan: Plan, fd: int, *, can_go_back: bool) -> bool | None:
    escape = "Back" if can_go_back else "Cancel"
    console = Console(force_terminal=True)
    action, target, impact = _impact(plan)
    clear_screen_input(fd)
    destructive = details = False
    offset = 0
    size = output_size()
    while True:
        current = output_size()
        if current != size:
            destructive = False
            size = current
        rows = [heading("Machine details" if details else "Review deletion"), Text()]
        for line in (Text(plan.name, f"bold {INK}"), Text(target, INFO)):
            rows.extend(line.wrap(console, size.columns, overflow="fold"))
        rows.append(Text())
        content = [
            row
            for line in (_details(plan) if details else impact)
            for row in line.wrap(console, size.columns, overflow="fold")
        ]
        if details:
            visible = max(1, size.lines - len(rows) - 4)
            offset = min(max(offset, 0), max(0, len(content) - visible))
            rows.extend(content[offset : offset + visible])
            rows.extend(
                [
                    Text(),
                    button("Back", True, INFO),
                    hints(("↑↓", "Scroll"), ("D", "Back"), ("Esc", escape)),
                ]
            )
        else:
            cancel = button(
                "▸ Cancel" if not destructive else "  Cancel", not destructive, INFO
            )
            delete = button(
                ("▸ " if destructive else "  ") + action, destructive, DANGER
            )
            more = button("Details", False)
            actions = Text.assemble(cancel, "  ", delete, "  ", more)
            rows.extend(content)
            rows.extend(
                [
                    Text(),
                    Text(
                        "Press Enter or click again to confirm."
                        if mouse_enabled()
                        else "Press Enter to confirm.",
                        DANGER,
                    )
                    if destructive
                    else Text(
                        "This cannot be undone. Cancel is the safe default.", MUTED
                    ),
                    Text(),
                    actions,
                    Text(),
                    hints(
                        ("Tab", "Move"),
                        ("Enter", "Select"),
                        ("D", "Details"),
                        ("Esc", escape),
                    )
                    if size.columns >= 57
                    else hints(("Tab", "Move"), ("Enter", "Select"), ("Esc", escape)),
                ]
            )
            if len(rows) >= size.lines:
                rows = [line for line in rows if line]
            button_row = rows.index(actions) + 1
        small = size.columns < 50 or len(rows) >= size.lines
        if small:
            destructive = False
            rows = [
                heading("Review deletion"),
                Text("Enlarge window to review.", WARN),
                hints(("Esc", escape)),
            ]
        if destructive:
            clear_screen_input(fd)
        draw_frame(console, rows[: max(1, size.lines - 1)], size)
        event = read_frame_event(fd, size, text=True)
        if event == "cancel":
            return None
        if size != output_size() or small:
            continue
        if isinstance(event, TypedText) and event.value.lower() == "d":
            details = not details
            offset = 0
            destructive = False
        elif details:
            if event in ("up", "down"):
                offset += 1 if event == "down" else -1
            if event == "activate" or (
                isinstance(event, Click) and event.y == len(rows) - 1 and event.x <= 6
            ):
                details = False
        elif event in ("next", "previous", "left", "right"):
            destructive = not destructive
        elif event == "activate":
            return destructive
        elif isinstance(event, Click) and event.y == button_row:
            column = event.x
            if column <= cancel.cell_len:
                return False
            column -= cancel.cell_len + 2
            if 1 <= column <= delete.cell_len:
                if destructive:
                    return True
                destructive = True
            column -= delete.cell_len + 2
            if 1 <= column <= more.cell_len:
                details = True
                destructive = False
                offset = 0
