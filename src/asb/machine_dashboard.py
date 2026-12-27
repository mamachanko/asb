"""Browse a local inventory and run actions on the selected machine."""

from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime

import typer
from rich.console import Console
from rich.text import Text

from asb.doctor_report import last_report
from asb.hetzner_guest import SSH_IDENTITY_RECOVERY
from asb.hetzner_map import location_chart, location_name
from asb.hetzner_visit import SSH_RECOVERY, HetznerVisit, observe_hetzner_visit
from asb.machine import (
    Inventory,
    MachineError,
    MachineRecord,
    ReadinessCheck,
    observe_machine,
)
from asb.machine_assessment import assess, docker_state_issue
from asb.machine_picker import MachineChoice, MachinePicker
from asb.machine_recovery import setup_diagnostic
from asb.openclaw import (
    GATEWAY,
    GatewayAvailability,
    OpenClawStatus,
    gateway_availability,
    gateway_status,
)
from asb.task_menu import BackToMenu, ExitMenu
from asb.terminal_ui import (
    Click,
    TypedText,
    bracketed_paste,
    draw_frame,
    inline_height,
    interactive_screen,
    output_size,
    read_frame_event,
    return_to_menu,
    supports_interactive_screen,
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
    check: ReadinessCheck, *, provider: bool = False, labelled: bool = False
) -> Text:
    if check.passed is True:
        marker, color = "✓", GOOD
    elif check.passed is False:
        marker, color = "!", WARN
    else:
        marker, color = "·", MUTED
    detail = " ".join(check.detail.split())
    if check.passed is None and not labelled and not detail.startswith("Unknown"):
        detail = f"Unknown · {detail}"
    if check.passed is False and not (
        provider or labelled or detail.startswith("Unreachable")
    ):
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
    power: str
    provider: ReadinessCheck
    checked_at: str
    last_success_at: str | None
    openclaw: OpenClawStatus


def _gateway_line(
    view: HetznerVisit | _DockerVisit, availability: GatewayAvailability
) -> Text:
    runtime = view.openclaw
    if availability == "busy":
        check = ReadinessCheck(GATEWAY, None, "Busy · Installation running")
    elif availability == "setup":
        check = ReadinessCheck(GATEWAY, None, "Needs setup")
    elif availability == "stopped":
        check = ReadinessCheck(GATEWAY, None, "Stopped · Start to inspect")
    elif runtime is None:
        assert isinstance(view, HetznerVisit)
        return _check_line(view.gateway)
    elif availability == "interrupted":
        saved = runtime.recovery.installation.requested
        release = f"requested {saved}" if saved else "Choose release"
        check = ReadinessCheck(GATEWAY, False, f"Interrupted · {release}")
    elif availability == "absent":
        check = ReadinessCheck(GATEWAY, None, "Not installed")
    elif availability in ("healthy", "unhealthy"):
        healthy = runtime.gateway == "healthy"
        detail = (
            f"Healthy · {runtime.detail}"
            if healthy
            else f"Unhealthy · {runtime.version} · {runtime.detail}"
        )
        check = ReadinessCheck(GATEWAY, healthy, detail)
    else:
        return _check_line(ReadinessCheck(GATEWAY, None, runtime.detail))
    return _check_line(check, labelled=True)


class _Dashboard:
    def __init__(self, inventory: Inventory, records: list[MachineRecord]):
        self.inventory = inventory
        self.inventory_id = inventory.identity()
        self.all_records = sorted(records, key=lambda record: record.name)
        self.records = self.all_records.copy()
        self.query = ""
        self.selected = 0
        self.last_visible_id: str | None = None
        self.choose_machine = True
        self.focus = 0
        self.view: HetznerVisit | _DockerVisit | None = None
        self.availability: GatewayAvailability = "unknown"
        self.notice = ""
        self.too_small = False
        self.hits: list[_Hit] = []
        self.report = None

    @property
    def record(self) -> MachineRecord:
        return self.records[self.selected]

    @property
    def _ssh_unreachable(self) -> bool:
        return isinstance(self.view, HetznerVisit) and self.view.ssh_unreachable

    def _filter(self, query: str) -> bool:
        previous = self.record.id if self.records else None
        target = previous or self.last_visible_id
        self.query = query
        self.records = [
            record
            for record in self.all_records
            if query.casefold() in MachineChoice(record).label.casefold()
        ]
        self.last_visible_id = None if self.records else target
        self.focus = 0
        self.selected = next(
            (i for i, record in enumerate(self.records) if record.id == target), 0
        )
        if not self.records or self.record.id != previous:
            self.notice = ""
            self.choose_machine = True
            self.view = None
            return bool(self.records)
        return False

    def reload(self) -> None:
        if self.inventory.identity() != self.inventory_id:
            raise MachineError("Inventory identity changed.")
        self.all_records = sorted(self.inventory.records(), key=lambda row: row.name)
        self._filter(self.query)
        if not self.records:
            self._filter("")

    @property
    def openclaw(self) -> OpenClawStatus | None:
        return self.view.openclaw if self.view else None

    def _gateway_actions(self) -> tuple[tuple[str, str], ...]:
        runtime = self.openclaw
        if not self.view or self.availability in ("setup", "busy"):
            return ()
        logs = (("logs", "View gateway logs"),)
        if self.availability == "stopped":
            return (("inspect", "Start and inspect"), *logs)
        if not runtime:
            return ()
        recovery = runtime.recovery
        if recovery.action == "resume":
            resume = (("recover", "Resume installation"),)
            if recovery.can_change_release:
                return (*resume, ("change", "Change release"))
            return resume
        if recovery.action == "install":
            return (("install", "Install OpenClaw"),)
        if recovery.action == "restore":
            return (("recover", "Restore gateway"), *logs)
        return logs if runtime.installed else ()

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
        if not self.records:
            return ()
        actions = (
            ("check", "Retry SSH" if self._ssh_unreachable else "Refresh"),
            ("status", "Status"),
            ("doctor", "Run doctor"),
            *([("review", "Review findings")] if self.report else []),
            *self._gateway_actions(),
            ("delete", "Review deletion"),
            ("close", "Close"),
        )
        view = self.view
        if not view or self._ssh_unreachable:
            return actions
        if isinstance(view, HetznerVisit):
            if view.ssh_identity_conflict:
                return actions
            if (
                assess(self.record).next_action("running") == "resume"
                and view.provider.passed
                and self.recovery is None
            ):
                actions = (("resume", "Resume setup"), *actions)
            if not view.ssh.passed and view.power != "off":
                return actions
        elif (view.power == "pending" or not docker_state_issue(view.power)) and assess(
            self.record
        ).next_action(view.power) == "resume":
            actions = (("resume", "Resume setup"), *actions)
        if self.record.shell_allowed and view.power in (
            "running",
            "exited",
            "created",
            "off",
        ):
            if self.record.openclaw_interface_allowed:
                actions = (
                    ("tui", "Open terminal UI"),
                    ("ui", "Open web UI"),
                    *actions,
                )
            if self.record.setup_complete:
                actions = (
                    ("login", "Sign in to Codex"),
                    ("signal-link", "Link Signal"),
                    *actions,
                )
            return (
                ("shell", "Open agent shell"),
                ("admin", "Open admin shell"),
                *actions,
            )
        return actions

    def _refresh(self, progress=nullcontext) -> None:
        self.view = None
        self.report = None
        try:
            self.report = last_report(self.record)
        except MachineError as error:
            self.notice = str(error)
        try:
            self.inventory.recheck(self.record, require_unchanged=True)
            if self.record.backend == "hetzner":
                self.view = observe_hetzner_visit(self.record, progress=progress)
            else:
                with progress("Checking Docker container status…"):
                    state = observe_machine(self.record)
                if state == "missing" and self.record.step == "intent":
                    state = "pending"
                detail = {"pending": "Pending", "exited": "Stopped"}.get(state)
                with progress("Checking OpenClaw gateway…"):
                    runtime = gateway_status(self.record, state)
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
                    runtime,
                )
            self.availability = gateway_availability(
                self.record, self.view.power, self.openclaw
            )
        except MachineError as error:
            self.notice = str(error)

    def _machine_rows(self, width: int, height: int, lines: list[Text]) -> None:
        count = max(1, inline_height(height) - 17 - self._ssh_unreachable)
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
        last = Text("  Last doctor             ", MUTED)
        if self.report:
            date = (
                datetime.fromisoformat(self.report["checked_at"])
                .astimezone()
                .strftime("%d %b %Y")
            )
            last.append(
                f"{date} · {self.report['outcome']}",
                WARN if self.report["exit_code"] else GOOD,
            )
        else:
            last.append("No diagnosis yet", INK)
        if view is None:
            return [last]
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
        allocation = self.record.hetzner
        show_map = (
            allocation and width >= 96 and height >= 22 and not self._ssh_unreachable
        )
        if height >= 16:
            checked = Text(f"     Checked {view.checked_at}", MUTED)
            if rows and not show_map and rows[-1].cell_len + checked.cell_len <= width:
                rows[-1].append_text(checked)
            else:
                rows.append(checked)
        rows.append(_check_line(view.provider, provider=True))
        if isinstance(view, HetznerVisit):
            rows.extend(
                _check_line(check) for check in (view.ssh, view.host, view.agent)
            )
        rows.append(_gateway_line(view, self.availability))
        if show_map:
            rows.append(Text())
        assessment = assess(self.record)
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
        rows.append(last)
        if allocation and show_map:
            panel_width = min(33, width // 3)
            for row, panel in zip(
                rows, _location_panel(allocation.location, panel_width), strict=False
            ):
                row.truncate(width - panel_width - 2, overflow="ellipsis", pad=True)
                row.append("  ")
                row.append_text(panel)
        return rows

    def _action_rows(self, width: int, limit: int) -> tuple[list[Text], list[_Hit]]:
        rows = [Text("  ")]
        gap = " " if width < 96 else "  "
        buttons = []
        for index, (action, label) in enumerate(self._actions()):
            if index:
                if rows[-1].cell_len + len(gap) + 4 + len(label) > width:
                    rows.append(Text("  "))
                else:
                    rows[-1].append(gap)
            row = rows[-1]
            first = row.cell_len + 1
            row.append_text(
                button(
                    ("▸ " if index == self.focus else "  ") + label, index == self.focus
                )
            )
            buttons.append(_Hit(first, row.cell_len, len(rows), action))
        if len(rows) <= limit:
            return rows, buttons
        first = max(0, buttons[min(self.focus, len(buttons) - 1)].row - limit)
        return rows[first : first + limit], [
            _Hit(hit.left, hit.right, hit.row - first, hit.target)
            for hit in buttons
            if first < hit.row <= first + limit
        ]

    def _notice(self) -> str | None:
        notice = self.notice
        if isinstance(self.view, HetznerVisit):
            if self._ssh_unreachable:
                notice = SSH_RECOVERY
            elif self.view.ssh_identity_conflict:
                notice = SSH_IDENTITY_RECOVERY
            elif self.view.save_error:
                notice = f"Check not saved. {self.view.save_error}"
            elif self.recovery and not notice:
                notice = "Close for recovery instructions."
        return notice

    def frame(self, width: int, height: int) -> list[Text]:
        self.hits.clear()
        count = len(self.records)
        machine_count = f"{count} {'machine' if count == 1 else 'machines'}"
        lines = [
            Text.assemble(
                heading("Machines"),
                (f"  {self.inventory.root.name}  ·  {machine_count}", MUTED),
            ),
            Text(f"  Filter: {self.query}", MUTED),
        ]
        if not self.records:
            return [*lines, Text("No matching machines."), hints(("Esc", "Clear"))]
        self._machine_rows(width, height, lines)
        details = self._readiness_rows(width, height)
        notice = self._notice()
        limit = max(1, height - len(lines) - 2 - bool(notice) - min(2, len(details)))
        actions, buttons = self._action_rows(width, limit)
        footer_rows = len(actions) + 2 + bool(notice)
        self.too_small = width < 28 or height < len(lines) + footer_rows + bool(details)
        if self.too_small:
            self.hits.clear()
            return [
                heading("Machines"),
                Text("Enlarge window", WARN),
                hints(("Esc", "Clear" if self.query else "Close")),
            ][: max(1, height - 1)]
        lines.extend(details[: max(0, height - len(lines) - footer_rows)])
        if notice:
            lines.append(Text(f"  {' '.join(notice.split())}", INFO))
        self.hits.extend(
            _Hit(hit.left, hit.right, len(lines) + hit.row, hit.target)
            for hit in buttons
        )
        lines.extend(actions)
        footer = hints(
            ("↑↓", "Machine"),
            ("Tab", "Actions"),
            ("Enter", "Select"),
            ("Esc", "Clear" if self.query else "Close"),
        )
        if footer.cell_len > width:
            footer = hints(
                ("Tab", "Actions"), ("Esc", "Clear" if self.query else "Close")
            )
        lines.append(footer)
        return lines[: max(1, height - 1)]

    def _handle(self, event: str | Click | TypedText | None) -> str | None:
        actions = tuple(action for action, _ in self._actions())
        if event == "cancel" and not self.query:
            return "close"
        if event == "cancel" or event == "backspace":
            return (
                "select"
                if self._filter("" if event == "cancel" else self.query[:-1])
                else None
            )
        if isinstance(event, TypedText):
            if event.value == "R" and self.records:
                return "check"
            return "select" if self._filter(self.query + event.value) else None
        if self.too_small or not self.records:
            return None
        if event in ("next", "previous", "left", "right"):
            self.focus = (self.focus + (1 if event in ("next", "right") else -1)) % len(
                actions
            )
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

    def _text(self) -> str:
        while True:
            if self.notice:
                typer.echo(self.notice)
                self.notice = ""
            if self.choose_machine:

                def load():
                    self.reload()
                    return [MachineChoice(record) for record in self.records]

                choice = MachinePicker("Machines", "Select").pick(self.inventory, load)
                if choice is None:
                    return "close"
                self.selected = next(
                    i for i, record in enumerate(self.records) if record.id == choice.id
                )
                self.choose_machine = False
            self._refresh()
            typer.echo(MachineChoice(self.record).label)
            for row in self._readiness_rows(80, 18):
                typer.echo(row.plain)
            if notice := self._notice():
                typer.echo(notice)
            actions = self._actions()[:-1]
            for i, (_, label) in enumerate(actions, 1):
                typer.echo(f"  {i}. {label}")
            typer.echo("  0. Back")
            index = typer.prompt("Action", type=int)
            if index == 0:
                self.choose_machine = True
            elif 1 <= index <= len(actions):
                return actions[index - 1][0]

    def browse(self) -> str:
        if not supports_interactive_screen():
            return self._text()
        refresh = True
        console = Console(highlight=False, force_terminal=True)
        with bracketed_paste(), interactive_screen() as fd:
            while True:
                size = output_size()
                if refresh:
                    preview = [
                        heading("Machines"),
                        Text(
                            f"  Refreshing {self.record.name} · {self.record.backend}",
                            INFO,
                        ),
                        hints(("Ctrl+C", "Exit")),
                    ]
                    draw_frame(console, preview[: max(1, size.lines - 2)], size)
                    self._refresh(progress=waiting)
                    size = output_size()
                    self.focus = min(self.focus, len(self._actions()) - 1)
                    refresh = False
                draw_frame(console, self.frame(*size), size)
                action = self._handle(read_frame_event(fd, size, text=True))
                if action == "select":
                    self.notice = ""
                    refresh = True
                elif action:
                    return action


def show_dashboard(
    inventory: Inventory,
    records: list[MachineRecord],
    *,
    selected_id: str | None = None,
    run_action: Callable[[str, MachineRecord, OpenClawStatus | None], str | None],
) -> str | None:
    dashboard = _Dashboard(inventory, records)
    dashboard.selected = next(
        (i for i, record in enumerate(dashboard.records) if record.id == selected_id), 0
    )
    try:
        while dashboard.records:
            action = dashboard.browse()
            if action == "close":
                if dashboard.records and dashboard.recovery:
                    Console().print(Text(dashboard.recovery), soft_wrap=True)
                return dashboard.record.id if dashboard.records else None
            try:
                notice = (
                    "Checks refreshed."
                    if action == "check"
                    else run_action(action, dashboard.record, dashboard.openclaw)
                )
            except MachineError as error:
                typer.echo(f"Error: {error}", err=True)
                notice = None
            except BackToMenu:
                # The command already reported the cancellation.
                dashboard.reload()
                dashboard.notice = ""
                continue
            except typer.Exit as exit:
                notice = "Cancelled." if not exit.exit_code else None
            if notice is None and not return_to_menu("Dashboard"):
                raise ExitMenu
            previous_focus = dashboard.focus
            dashboard.reload()
            if action == "review":
                dashboard.focus = previous_focus
            dashboard.notice = notice or ""
            if (
                notice
                and supports_interactive_screen()
                and action
                in {"delete", "resume", "admin", "shell", "ui", "tui", "inspect"}
            ):
                typer.echo(notice)
                dashboard.notice = ""
        if dashboard.notice:
            typer.echo(dashboard.notice)
        typer.echo("No machines in this project.")
    except (KeyboardInterrupt, typer.Abort, EOFError):
        return
