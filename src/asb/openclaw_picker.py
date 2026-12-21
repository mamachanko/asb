"""Guided OpenClaw release choices in interactive and text terminals."""

from collections.abc import Callable
from dataclasses import dataclass
from queue import Empty, Queue
from threading import Lock, Thread

import typer
from rich.text import Text

from asb._guest_openclaw import exact_release
from asb.create_runtime import choose_menu, prompt_value
from asb.machine import (
    Inventory,
    MachineError,
    MachineRecord,
    observe_machine,
)
from asb.machine_picker import MachineChoice, MachinePicker
from asb.openclaw import (
    GatewayAvailability,
    OpenClawStatus,
    gateway_availability,
    gateway_status,
)
from asb.openclaw_recovery import RecoveryAssessment, select_release
from asb.openclaw_releases import resolve_tag, suggested_releases
from asb.setup_output import scrub_setup_detail
from asb.terminal_ui import (
    clear_screen_input,
    current_screen_fd,
    discard_terminal_input,
)
from asb.theme import GOOD
from asb.waiting import WaitIndicator, waiting


def gateway_ready(machine: str, detail: str, *, resume: bool) -> str:
    actions = {
        "tui": "Open terminal UI",
        "ui": "Open web UI",
        "shell": "Open agent shell",
        "logs": "View logs",
    }
    if not resume:
        actions["local-model"] = "Set up a local model"
    actions["finish"] = "Finish"
    choice = choose_menu(
        "Install OpenClaw",
        tuple(actions.values()),
        detail=[
            machine,
            Text(),
            Text.assemble(("✓ ", GOOD), "OpenClaw gateway is ready"),
            detail,
        ],
        cancel_label="Finish",
        cancel_on_row=True,
        require_detail=True,
    )
    return "finish" if choice is None else tuple(actions)[choice]


def confirm_start(machine: str) -> bool:
    detail = (
        "Start the machine to inspect OpenClaw. "
        "Cancelling afterwards leaves it running."
    )
    if current_screen_fd() is not None:
        return (
            choose_menu(
                f"Start {machine}?",
                ("Cancel", "Start machine"),
                detail=[detail],
                require_detail=True,
                cancel_label="Cancel",
            )
            == 1
        )
    discard_terminal_input()
    typer.echo(detail)
    return typer.confirm(f"Start {machine}?", default=False)


def _menu(
    title: str,
    choices: list[str],
    *,
    detail: str = "",
    cancel: str = "Cancel",
    target: str = "",
) -> int | None:
    if target:
        detail = f"{target}\n{detail}"
    if current_screen_fd() is not None:
        return choose_menu(
            title,
            choices,
            detail=detail.splitlines(),
            require_detail=bool(target),
            cancel_label=cancel,
            cancel_on_row=cancel in choices,
        )
    typer.echo(title, err=True)
    if detail:
        typer.echo(detail, err=True)
    for index, label in enumerate(choices, 1):
        typer.echo(f"  {index}. {label}", err=True)
    if cancel not in choices:
        typer.echo(f"  0. {cancel}", err=True)
    while True:
        choice = typer.prompt("Choice", default=1, err=True)
        if choice == 0:
            return None
        if 1 <= choice <= len(choices):
            return choice - 1
        typer.echo("Choose a listed number.", err=True)


def confirm_local_model(machine: str) -> bool:
    if (fd := current_screen_fd()) is not None:
        clear_screen_input(fd)
    return (
        _menu(
            "Set up a local model?",
            ["Cancel", "Set up model"],
            target=machine,
            detail=(
                "Runs on the same machine as OpenClaw with no provider login.\n"
                "Download LFM2.5 1.2B Instruct (731 MB plus the CPU runtime).\n"
                "We recommend 4 GB RAM. On smaller machines, allow 2 GiB swap.\n"
                "Quality is experimental. First replies in fresh sessions took\n"
                "over ten minutes in our trial."
            ),
        )
        == 1
    )


def choose_gateway_action(
    machine: str, title: str, availability: GatewayAvailability, status: OpenClawStatus
) -> str | None:
    if availability == "absent":
        choice = _menu(
            "Install OpenClaw?",
            ["Cancel", "Install and connect"],
            target=machine,
            detail=f"Choose a release to install before opening the {title}.",
        )
        return "install" if choice == 1 else None
    if availability == "interrupted":
        choices = ["Cancel", "Resume installation"]
        detail = "Choose a release"
        if requested := status.recovery.installation.requested:
            choices.append("Change release")
            detail = f"Resume {requested}"
        choice = _menu(
            "OpenClaw installation incomplete",
            choices,
            target=machine,
            detail=f"{detail} before opening the {title}.",
        )
        return {1: "resume", 2: "change"}.get(choice)
    if availability == "unhealthy":
        choice = _menu(
            "Unhealthy gateway",
            ["Cancel", "Restore gateway", "View gateway logs"],
            target=machine,
            detail=(
                f"{scrub_setup_detail(status.detail)}\n"
                f"Restore OpenClaw {status.version} before opening the {title}."
            ),
        )
        return {1: "resume", 2: "logs"}.get(choice)
    detail = (
        "Installation running. Wait for it to finish."
        if availability == "busy"
        else status.detail
    )
    choice = _menu(
        f"Cannot open the {title}",
        ["Cancel", "Recheck"],
        target=machine,
        detail=scrub_setup_detail(detail),
    )
    return "recheck" if choice == 1 else None


_STARTED = "The machine started. Cancelling leaves it running."


def retry_release(
    machine: str,
    version: str,
    *,
    failure: str = "",
    back: bool = False,
    started: bool = False,
) -> str:
    cancel = "Back" if back else "Finish"
    while True:
        action = _menu(
            f"OpenClaw installation incomplete on {machine}",
            [f"Retry {version}", "Choose another release", cancel],
            detail=failure or (_STARTED if started else ""),
            cancel=cancel,
        )
        if action in (None, 2):
            if failure and current_screen_fd() is not None:
                # The outer CLI reports this after restoring the calling terminal.
                raise MachineError(failure)
            raise typer.Exit(1 if failure else 0)
        if action == 0:
            return version
        try:
            return choose_release(machine, back=True, started=started)
        except typer.Exit as exit:
            if exit.exit_code:
                raise


def choose_release(machine: str, *, back: bool = False, started: bool = False) -> str:
    cancel = "Back" if back else "Cancel"
    notice = _STARTED if started else ""
    title = f"Choose an OpenClaw release for {machine}"
    manual = "Enter an exact version"
    while True:
        try:
            with waiting("Fetching OpenClaw releases from npm…"):
                stable, beta = suggested_releases()
            break
        except MachineError as error:
            while True:
                choice = _menu(
                    title,
                    ["Retry", manual],
                    detail=f"{notice}\n{error}".strip(),
                    cancel=cancel,
                )
                if choice is None:
                    raise typer.Exit() from error
                if choice == 0:
                    break
                if version := _manual_release():
                    return version
    releases = [*stable]
    labels = [f"{stable[0]} · Latest stable", *stable[1:]]
    if beta:
        releases.append(beta)
        labels.append(f"{beta} · Latest beta")
    while True:
        choice = _menu(title, [*labels, manual], detail=notice, cancel=cancel)
        if choice is None:
            raise typer.Exit()
        if choice < len(releases):
            return releases[choice]
        if version := _manual_release():
            return version


def _manual_release() -> str | None:
    def validate(value: str) -> str:
        if not exact_release(value.strip()):
            raise typer.BadParameter("Enter an exact release such as 2026.11.12.")
        return value.strip()

    if current_screen_fd() is not None:
        return prompt_value("Exact OpenClaw version", validate=validate)
    while True:
        try:
            value = typer.prompt("Exact OpenClaw version (0 to go back)", err=True)
            if value == "0":
                return None
            return validate(value)
        except typer.BadParameter as error:
            typer.echo(str(error), err=True)


@dataclass(frozen=True)
class RecoveryChoice(MachineChoice):
    expected: RecoveryAssessment | None = None
    version: str | None = None


def _recovery_row(
    record: MachineRecord, version: str | None, lookup: Callable[[str], str]
) -> RecoveryChoice:
    try:
        state = observe_machine(record)
        status = gateway_status(record, state)
    except MachineError as error:
        return RecoveryChoice(
            record,
            unavailable=f"Unknown · {scrub_setup_detail(str(error))}",
            failed=True,
        )
    availability = gateway_availability(record, state, status)
    if availability == "stopped":
        return RecoveryChoice(record, "Stopped · Start and inspect")
    if availability == "busy":
        return RecoveryChoice(record, unavailable="Busy · Installation running")
    recovery = status.recovery
    if recovery.recoverable or availability == "healthy":
        try:
            choice = select_release(recovery.installation, version, lookup)
        except MachineError as error:
            return RecoveryChoice(record, unavailable=str(error), failed=True)
        if choice.conflicts_with:
            return RecoveryChoice(
                record,
                unavailable=(
                    f"Installed {choice.conflicts_with} · Cannot use {choice.version}"
                ),
            )
        if availability == "healthy":
            return RecoveryChoice(record, unavailable=f"Healthy · {status.version}")
        if recovery.action == "restore":
            return RecoveryChoice(
                record,
                f"Restore gateway · {choice.version}",
                expected=recovery,
                version=choice.version,
            )
        saved = recovery.installation.requested
        requested = choice.version or "Choose release"
        if saved and choice.version != saved:
            requested = f"{saved} → {choice.version}"
        return RecoveryChoice(
            record,
            f"Resume installation · {requested}",
            expected=recovery,
            version=choice.version,
            alternative="Change release" if choice.version else "",
        )
    if availability == "absent":
        return RecoveryChoice(record, unavailable="Not installed")
    return RecoveryChoice(
        record,
        unavailable=f"Unknown · {scrub_setup_detail(status.detail)}",
        failed=True,
    )


class RecoveryPicker:
    def __init__(self, inventory: Inventory, picker: MachinePicker):
        self.inventory = inventory
        self.rows: dict[str, RecoveryChoice] = {}
        self.results: Queue[RecoveryChoice | WaitIndicator | None]
        self.picker = picker
        picker.poll = self.poll
        picker.require_detail = True
        picker.empty = "No recoverable work. Try machine status or openclaw install."

    def load(self) -> list[MachineChoice]:
        # Each refresh owns a fresh queue. Late replies cannot overwrite it.
        self.results = results = Queue()
        self.picker.activity = None
        version = self.version
        pending: Queue[MachineRecord] = Queue()
        self.rows.clear()
        errors = []
        # A scan shares one tag result. Saved requests never wait for npm.
        lock = Lock()
        resolved: str | MachineError | None = None

        def lookup(tag: str) -> str:
            nonlocal resolved
            with lock:
                if resolved is None:
                    results.put(WaitIndicator(f"Resolving OpenClaw {tag} on npm…"))
                    try:
                        resolved = resolve_tag(tag)
                    except MachineError as error:
                        resolved = error
                    finally:
                        results.put(None)
                if isinstance(resolved, MachineError):
                    raise MachineError(str(resolved))
                return resolved

        for record in self.inventory.records(errors=errors):
            if record.inventory_id != self.picker.inventory_id:
                self.rows[record.id] = RecoveryChoice(
                    record, unavailable="Inventory identity mismatch", failed=True
                )
            elif not record.openclaw_install_allowed:
                self.rows[record.id] = RecoveryChoice(record, unavailable="Needs setup")
            else:
                self.rows[record.id] = RecoveryChoice(
                    record, unavailable="Pending", pending=True
                )
                pending.put(record)
        for error in errors:
            self.rows[error] = RecoveryChoice(None, unavailable=error, failed=True)

        def check():
            while results is self.results:
                try:
                    record = pending.get_nowait()
                except Empty:
                    return
                results.put(_recovery_row(record, version, lookup))

        for _ in range(min(pending.qsize(), 8)):
            Thread(target=check, daemon=True).start()
        return list(self.rows.values())

    def poll(self) -> list[MachineChoice]:
        while True:
            try:
                row = self.results.get_nowait()
            except Empty:
                return list(self.rows.values())
            if isinstance(row, RecoveryChoice):
                self.rows[row.key] = row
            else:
                self.picker.activity = row

    def pick(
        self, *, changed: bool, visual: bool, version: str | None
    ) -> tuple[MachineRecord, RecoveryAssessment | None]:
        self.version = version
        record = self.picker.pick(
            self.inventory,
            self.load,
            recheck=self.inventory.require_unchanged,
            changed=changed,
            visual=visual,
        )
        self.results = Queue()
        if record is None:
            raise typer.Exit()
        return record, self.rows[record.id].expected

    def choose_version(self, record: MachineRecord) -> str:
        release = self.rows[record.id].version
        if self.picker.chose_alternative or release is None:
            return choose_release(record.name, back=True)
        return release
