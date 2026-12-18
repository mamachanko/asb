"""Rich project inventory with current observations and direct shell access."""

import select
from dataclasses import dataclass
from datetime import UTC, datetime

from rich.console import Console
from rich.text import Text

from asb.hetzner_guest import SSH_IDENTITY_RECOVERY
from asb.hetzner_map import location_chart, location_name
from asb.hetzner_visit import SSH_RECOVERY, HetznerVisit, observe_hetzner_visit
from asb.machine import (
    Inventory,
    MachineError,
    MachineRecord,
    ReadinessCheck,
    machine_shell,
    observe_machine,
)
from asb.machine_assessment import assess, docker_state_issue
from asb.machine_recovery import recovery_command, resume_command, setup_diagnostic
from asb.terminal_ui import (
    Click,
    draw_frame,
    interactive_screen,
    output_size,
    read_event,
)
from asb.theme import (
    EDGE,
    GOOD,
    INFO,
    INK,
    MUTED,
    SELECTION,
    WARN,
    button,
    heading,
    hints,
)
from asb.waiting import waiting


@dataclass(frozen=True)
class _Hit:
    left: int
    right: int
    row: int
    target: int | str

    def includes(self, click: Click) -> bool:
        return self.row == click.y and self.left <= click.x <= self.right


def _check_line(
    check: ReadinessCheck, *, provider: bool = False, absent: bool = False
) -> Text:
    if check.passed is True:
        marker, color = "✓", GOOD
    elif check.passed is False:
        marker, color = "!", WARN
    else:
        marker, color = "·", MUTED
    detail = " ".join(check.detail.split())
    if check.passed is None and not absent and not detail.startswith("Unknown"):
        detail = f"Unknown · {detail}"
    if check.passed is False and not (provider or detail.startswith("Unreachable")):
        detail = f"Failed · {detail}"
    return Text.assemble(
        (f"  {marker}  ", color), (f"{check.name:<18}", INK), (detail, color)
    )


def _location_panel(location: str, width: int) -> list[Text]:
    def border(line: Text) -> Text:
        line.truncate(width - 2, pad=True)
        return Text.assemble(("│", EDGE), line, ("│", EDGE))

    edge = "─" * (width - 2)
    return [
        Text(f"╭{edge}╮", EDGE),
        border(Text("  SERVER LOCATION", INK)),
        *(border(line) for line in location_chart(location, None, width - 2, 7)),
        border(Text(f" ◆ {location_name(location)} · {location}", WARN)),
        Text(f"╰{edge}╯", EDGE),
    ]


@dataclass(frozen=True)
class _DockerVisit:
    state: str
    provider: ReadinessCheck
    checked_at: str
    last_success_at: str | None


class _Dashboard:
    def __init__(self, inventory: Inventory, records: list[MachineRecord]):
        self.inventory = inventory
        self.records = sorted(records, key=lambda record: record.name)
        self.selected = 0
        self.focus = 0
        self.view: HetznerVisit | _DockerVisit | None = None
        self.notice = ""
        self.too_small = False
        self.hits: list[_Hit] = []

    @property
    def record(self) -> MachineRecord:
        return self.records[self.selected]

    @property
    def _ssh_unreachable(self) -> bool:
        return isinstance(self.view, HetznerVisit) and self.view.ssh_unreachable

    @property
    def recovery(self) -> str | None:
        if (
            isinstance(self.view, HetznerVisit)
            and not self._ssh_unreachable
            and not self.view.ssh_identity_conflict
            and (not self.record.setup_complete or self.record.reboot_pending)
        ):
            return setup_diagnostic(self.record)
        return None

    def _actions(self) -> tuple[tuple[str, str], ...]:
        if self._ssh_unreachable:
            return (("check", "Retry SSH"), ("close", "Close"))
        actions = (("check", "Check again"), ("close", "Close"))
        if isinstance(self.view, HetznerVisit):
            if (
                self.view.provider.passed is True
                and assess(self.record).next_action("running") == "resume"
                and not self.view.ssh_identity_conflict
                and self.recovery is None
            ):
                actions = (("resume", "Resume setup"), *actions)
            if self.view.ssh.passed is True and self.record.shell_allowed:
                actions = (("shell", "Open agent shell"), *actions)
            return actions
        if not isinstance(self.view, _DockerVisit):
            return actions
        if self.view.state != "pending" and docker_state_issue(self.view.state):
            return actions
        if self.record.shell_allowed and self.view.state == "running":
            actions = (("shell", "Open shell"), *actions)
        action = assess(self.record).next_action(self.view.state)
        if action == "resume":
            return (("resume", "Resume setup"), *actions)
        if action == "doctor":
            return (("doctor", "Check readiness"), *actions)
        if action == "start":
            return (("start", "Show start command"), *actions)
        return actions

    def _refresh(self) -> None:
        self.view = None
        try:
            self.records[self.selected] = self.inventory.resolve(
                self.record.qualified_id
            )
            if self.record.backend == "hetzner":
                self.view = observe_hetzner_visit(self.record)
            else:
                state = observe_machine(self.record)
                if state == "missing" and self.record.step == "intent":
                    state = "pending"
                detail = {"pending": "Pending", "exited": "Stopped"}.get(state)
                self.view = _DockerVisit(
                    state,
                    ReadinessCheck(
                        "Docker",
                        state == "running",
                        detail or docker_state_issue(state) or state.capitalize(),
                    ),
                    datetime.now(UTC).isoformat(timespec="seconds"),
                    self.record.checked_at
                    if assess(self.record).readiness == "ready"
                    else None,
                )
        except MachineError as error:
            self.notice = str(error)

    def _machine_rows(self, width: int, height: int, lines: list[Text]) -> None:
        count = max(1, min(6, height - 19 - self._ssh_unreachable))
        first = max(0, self.selected - count + 1)
        for index in range(first, min(first + count, len(self.records))):
            record = self.records[index]
            selected = index == self.selected
            color = INFO if selected else INK
            label = Text(f" {'▸' if selected else ' '}  {record.name}", f"bold {color}")
            allocation = record.hetzner
            backend = (
                f"{allocation.server_type}  ·  Hetzner / "
                f"{location_name(allocation.location)}"
                if allocation
                else f"Docker / {record.context}"
            )
            label.append(f"   {backend}", INK)
            if selected:
                label.stylize(f"on {SELECTION}")
            lines.append(label)
            self.hits.append(_Hit(1, width, len(lines), index))

    def _readiness_rows(self, width: int, height: int) -> list[Text]:
        view = self.view
        if view is None:
            return []
        rows = []
        if isinstance(view, HetznerVisit):
            if self.record.reboot_pending:
                title, color = "Reboot pending", WARN
            elif view.ssh.passed:
                title, color = "Ready for agent shell", GOOD
            elif view.ssh_unreachable:
                title, color = "SSH unreachable", WARN
            else:
                title, color = "Agent shell unavailable", WARN
            rows.append(Text(f"  ●  {title}", f"bold {color}"))
        rows.append(Text(f"     Checked {view.checked_at}", MUTED))
        if height > 20:
            rows.append(Text())
        checks = view.checks if isinstance(view, HetznerVisit) else (view.provider,)
        rows.extend(
            _check_line(
                check,
                provider=i == 0,
                absent=isinstance(view, HetznerVisit)
                and check is view.gateway
                and view.gateway_absent,
            )
            for i, check in enumerate(checks)
        )
        if height > 20:
            rows.append(Text())
        assessment = assess(self.record)
        if isinstance(view, _DockerVisit):
            rows.append(Text(f"  Last readiness check    {assessment.last_check}", INK))
        rows.extend(
            (
                Text.assemble(
                    ("  Last successful check   ", MUTED),
                    (view.last_success_at or "Pending", INK),
                ),
                Text.assemble(
                    ("  Saved setup             ", MUTED),
                    (assessment.saved_setup, INK),
                ),
            )
        )
        allocation = self.record.hetzner
        if allocation and width >= 96 and height >= 22 and not self._ssh_unreachable:
            panel_width = min(33, width // 3)
            for row, panel in zip(
                rows, _location_panel(allocation.location, panel_width), strict=False
            ):
                row.truncate(width - panel_width - 2, overflow="ellipsis", pad=True)
                row.append("  ")
                row.append_text(panel)
        return rows

    def _actions_fit(self, width: int) -> bool:
        return width >= sum(len(label) + 6 for _, label in self._actions()) + 2

    def _action_rows(self, width: int, first_row: int) -> list[Text]:
        actions = self._actions()
        packed = self._actions_fit(width)
        rows = [Text("  ")]
        for index, (action, label) in enumerate(actions):
            if not packed and index:
                rows.append(Text("  "))
            row = rows[-1]
            first = row.cell_len + 1
            row.append_text(
                button(
                    ("▸ " if index == self.focus else "  ") + label, index == self.focus
                )
            )
            self.hits.append(
                _Hit(first, row.cell_len, first_row + len(rows) - 1, action)
            )
            row.append("  ")
        return rows

    def frame(self, width: int, height: int) -> list[Text]:
        self.hits.clear()
        count = len(self.records)
        machine_count = f"{count} {'machine' if count == 1 else 'machines'}"
        lines = [
            heading("Machines"),
            Text(f"  {self.inventory.root.name}  ·  {machine_count}", MUTED),
            Text(),
            Text("  MACHINES", MUTED),
        ]
        self._machine_rows(width, height, lines)
        if height > 20:
            lines.append(Text())
        details = self._readiness_rows(width, height)
        notice = self.notice
        if isinstance(self.view, HetznerVisit):
            if self._ssh_unreachable:
                notice = SSH_RECOVERY
            elif self.view.ssh_identity_conflict:
                notice = SSH_IDENTITY_RECOVERY
            elif self.view.save_error:
                notice = f"Check not saved. {self.view.save_error}"
            elif self.recovery:
                notice = "Close for recovery instructions."
        action_rows = 1 if self._actions_fit(width) else len(self._actions())
        footer_rows = action_rows + 2 + bool(notice)
        self.too_small = width < 28 or height < len(lines) + footer_rows + bool(details)
        if self.too_small:
            self.hits.clear()
            return [
                heading("Machines"),
                Text("Enlarge window", WARN),
                hints(("Esc", "Close")),
            ][: max(1, height - 1)]
        lines.extend(details[: max(0, height - len(lines) - footer_rows)])
        if notice:
            lines.append(Text(f"  {' '.join(notice.split())}", INFO))
        lines.extend(self._action_rows(width, len(lines) + 1))
        footer = hints(
            ("↑↓", "Machine"), ("Tab", "Actions"), ("Enter", "Select"), ("Esc", "Close")
        )
        if footer.cell_len > width:
            footer = hints(("Tab", "Actions"), ("Esc", "Close"))
        lines.append(footer)
        return lines[: max(1, height - 1)]

    def _handle(self, event: str | Click | None) -> str | None:
        actions = tuple(action for action, _ in self._actions())
        if event == "cancel":
            return "close"
        if self.too_small:
            return None
        if event in ("next", "previous"):
            self.focus = (self.focus + (1 if event == "next" else -1)) % len(actions)
        elif event in ("up", "down"):
            index = (self.selected + (1 if event == "down" else -1)) % len(self.records)
            if index != self.selected:
                self.selected, self.focus = index, 0
                return "select"
        elif event == "activate":
            return actions[self.focus]
        elif isinstance(event, Click):
            hit = next((hit for hit in self.hits if hit.includes(event)), None)
            if hit is None:
                return None
            if isinstance(hit.target, int):
                self.selected, self.focus = hit.target, 0
                return "select"
            self.focus = actions.index(hit.target)
            return hit.target
        return None

    def browse(self, *, refresh: bool) -> str:
        console = Console(highlight=False, force_terminal=True)
        with interactive_screen() as fd:
            while True:
                size = output_size()
                if refresh:
                    notice, self.notice = self.notice, f"Checking {self.record.name}…"
                    self.view = None
                    draw_frame(console, self.frame(*size), size)
                    self.notice = notice
                    self._refresh()
                    refresh = False
                draw_frame(console, self.frame(*size), size)
                while size == output_size():
                    if select.select([fd], [], [], 0.25)[0]:
                        action = self._handle(read_event(fd))
                        if action in ("shell", "resume", "doctor", "start", "close"):
                            return action
                        if action in ("check", "select"):
                            self.focus = 0
                            self.notice = (
                                "Checks refreshed." if action == "check" else ""
                            )
                            refresh = True
                        break


def show_dashboard(
    inventory: Inventory,
    records: list[MachineRecord],
) -> None:
    dashboard = _Dashboard(inventory, records)
    try:
        action = dashboard.browse(refresh=True)
        while action == "shell":
            try:
                with waiting(f"Connecting to {dashboard.record.name}…") as stop:
                    code = machine_shell(
                        dashboard.record, start=False, terminal=True, handoff=stop
                    )
            except MachineError as error:
                recovery = (
                    f" {SSH_RECOVERY}" if dashboard.record.backend == "hetzner" else ""
                )
                dashboard.notice = f"{error}{recovery}"
            else:
                dashboard.notice = (
                    "Disconnected from agent shell."
                    if dashboard.record.backend == "hetzner"
                    else "Disconnected from shell."
                )
                if code:
                    dashboard.notice += f" Shell exited with status {code}."
            action = dashboard.browse(refresh=True)
        if action == "resume":
            recovery = f"Resume with: {resume_command(dashboard.record)}"
        elif action == "doctor":
            recovery = f"Check with: {recovery_command(dashboard.record, 'doctor')}"
        elif action == "start":
            command = recovery_command(dashboard.record, "shell", "--start")
            recovery = f"Start and connect with: {command}"
        else:
            recovery = dashboard.recovery
        if recovery:
            Console().print(Text(recovery), soft_wrap=True)
    except KeyboardInterrupt:
        return
