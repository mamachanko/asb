"""Manage and connect to OpenClaw on a recorded machine."""

import os
import shlex
import sys
from collections.abc import Callable
from contextlib import ExitStack, nullcontext, suppress
from functools import partial
from pathlib import Path
from time import monotonic
from typing import Annotated

import typer

from asb import machine_cli
from asb._guest_openclaw import InstallState, exact_release
from asb._starter_model import PRIMARY
from asb.cli_help import HelpCommand, HelpGroup
from asb.hetzner_provision import GuestAccessUnavailable
from asb.local_model import install_model, remove_model
from asb.machine import (
    ContainerStopped,
    Inventory,
    MachineBusy,
    MachineError,
    MachineRecord,
    SelectionChanged,
    observe_machine,
)
from asb.machine_cli import _report_error, require_command
from asb.machine_picker import MachineChoice, MachinePicker
from asb.machine_recovery import asb_command, local_model_command, recovery_command
from asb.openclaw import (
    INSTALL_OPERATION,
    GatewayAvailability,
    NeedsGatewayCheck,
    OpenClawStatus,
    check_docker_interface,
    check_gateway,
    connect_codex,
    gateway_availability,
    inspect_install,
    inspect_release,
    install_openclaw,
    openclaw_session,
    recheck_installation,
    require_interface_target,
    run_tui,
    start_for_install,
)
from asb.openclaw_logs import read_logs
from asb.openclaw_picker import (
    RecoveryPicker,
    choose_gateway_action,
    choose_release,
    confirm_local_model,
    confirm_start,
    gateway_ready,
    retry_release,
)
from asb.openclaw_recovery import RecoveryAssessment, select_release
from asb.openclaw_releases import TAGS, resolve_tag
from asb.setup_display import setup_display
from asb.setup_output import scrub_setup_detail
from asb.signal_channel import connect_saved_signal
from asb.task_menu import BackToMenu, Task, run_tasks
from asb.terminal_ui import (
    clear_picker,
    current_screen_fd,
    has_posix_terminal,
    input_hint,
    interactive_screen,
    preserve_terminal,
    return_to_menu,
    set_choices,
    supports_interactive_screen,
)
from asb.waiting import waiting

openclaw_app = typer.Typer(
    cls=HelpGroup,
    help=(
        "Install or recover OpenClaw, open the TUI or Control UI, or read logs."
        "\n\nRun without a command in a terminal to choose a task."
    ),
)
Selector = Annotated[
    str | None,
    typer.Argument(
        help="Recorded machine name or ID.", autocompletion=machine_cli.name_choices
    ),
]


@openclaw_app.callback(invoke_without_command=True)
def openclaw(
    ctx: typer.Context,
    project: Annotated[
        Path | None,
        typer.Option("-p", "--project", help="Use the inventory at this project."),
    ] = None,
) -> None:
    ctx.obj = project
    if ctx.invoked_subcommand is None and machine_cli._terminal():
        run_tasks("OpenClaw", openclaw_tasks(ctx, interfaces=True))
    elif ctx.invoked_subcommand is None:
        options = ("--project", str(project.expanduser().resolve())) if project else ()
        command = asb_command("openclaw", *options, "install", "--help")
        require_command(ctx, f"See gateway installation options with: {command}")


def openclaw_tasks(ctx: typer.Context, *, interfaces: bool = False) -> tuple[Task, ...]:
    options = ("-p", str(ctx.obj)) if ctx.obj else ()
    command = shlex.join(("asb", "oc", *options))
    install_picker = MachinePicker("Install OpenClaw", "Install")
    recover_picker = MachinePicker("Recover OpenClaw", "Recover")
    log_picker = MachinePicker("OpenClaw logs", "View logs")
    tasks = (
        Task(
            install_picker.title,
            f"{command} install",
            lambda: _install(ctx, install_picker, from_menu=True),
        ),
        Task(
            recover_picker.title,
            f"{command} install -r",
            lambda: _install(ctx, recover_picker, resume=True, from_menu=True),
        ),
        Task("View gateway logs", f"{command} logs", lambda: _logs(ctx, log_picker)),
    )
    if not interfaces:
        return tasks
    model_picker = MachinePicker("Set up a local model", "Set up")
    return (
        *tasks,
        _interface_task(ctx, "Open terminal UI", f"{command} tui", open_tui),
        _interface_task(ctx, "Open web UI", f"{command} ui", show_ui),
        Task(
            model_picker.title,
            f"{command} local-model install",
            lambda: _with_machine(ctx, model_picker, None, False, guided_local_model),
        ),
    )


def _interface_task(ctx: typer.Context, title: str, command: str, launch) -> Task:
    picker = MachinePicker(title, "Open")

    connect = partial(_menu_interface, launch)
    return Task(
        title,
        command,
        lambda: _with_machine(ctx, picker, None, False, connect, quick_connect=True),
    )


def _menu_interface(
    launch, record: MachineRecord, *, start: bool = False
) -> int | None:
    code = launch(record, start=start)
    if code in (0, 130):
        raise BackToMenu
    return code


def select_machine(
    ctx: typer.Context,
    selector: str | None,
    picker: MachinePicker,
    *,
    visual: bool = True,
    changed: bool = False,
    installing: bool = False,
    interface: bool = False,
    quick_connect: bool = False,
) -> tuple[MachineRecord | None, bool]:
    if selector is None and not machine_cli._terminal():
        raise typer.BadParameter("Provide a machine name or ID outside a terminal.")

    def eligible(record: MachineRecord) -> bool:
        if interface:
            return record.openclaw_interface_allowed
        return record.openclaw_install_allowed if installing else record.shell_allowed

    inventory = Inventory.discover(ctx.obj)
    if selector is not None:
        record, corrected = machine_cli.resolve_target(
            inventory, selector, picker.title
        )
        machine_cli._check_reboot(record)
        if interface and record.shell_user != "agent":
            raise MachineError(f"OpenClaw requires an agent account on {record.name}.")
        if not eligible(record):
            action = machine_cli._setup_action(record)
            raise MachineError(
                f"{record.name} needs setup. {record.setup_detail} {action}"
            )
        return record, corrected

    if quick_connect and not changed and picker.selected_id is None:
        errors = []
        candidates = [r for r in inventory.records(errors=errors) if eligible(r)]
        if len(candidates) == 1 and not errors:
            return candidates[0], False

    def load():
        return machine_cli.access_choices(inventory, terminal=True, eligible=eligible)

    choices = load()
    if not choices:
        raise MachineError("No machine in this project has verified guest access.")
    record = picker.pick(
        inventory,
        load,
        allow_sole=picker.selected_id is None,
        recheck=inventory.require_unchanged,
        visual=visual,
        initial=choices,
        changed=changed,
    )
    return record, False


class _Interrupted(Exception):
    """Report the last verified step after restoring the calling terminal."""


@openclaw_app.command(cls=HelpCommand)
def install(
    ctx: typer.Context,
    selector: Selector = None,
    resume: Annotated[
        bool,
        typer.Option(
            "-r", "--resume", help="Recover an interrupted install or gateway."
        ),
    ] = False,
    version: Annotated[
        str | None,
        typer.Option(
            "-V",
            "--version",
            help="Exact release, latest or beta. Required for fresh scripted installs.",
        ),
    ] = None,
    verbose: Annotated[
        bool,
        typer.Option(
            "-v", "--verbose", help="Show additional installer and service activity."
        ),
    ] = False,
    start: Annotated[
        bool, typer.Option("-s", "--start", help="Start a stopped machine.")
    ] = False,
) -> None:
    """Install or recover the OpenClaw gateway as agent.

    With no primary model, installation reuses the machine's ChatGPT sign-in
    and shares its Codex settings, plugins and conversations.

    On the guided success screen, press Enter to open the terminal UI or Esc to
    finish. Choose Set up a local model to review the optional download.
    Supply both the machine and version to install without opening a UI.

    Run asb oc install -r to choose an unfinished installation or an unhealthy gateway.
    Recovery never starts a fresh installation.
    """
    title = "Recover OpenClaw" if resume else "Install OpenClaw"
    if version and selector is not None:
        title += f" {version}"
    picker = MachinePicker(title, "Recover" if resume else "Install")
    try:
        _install(
            ctx,
            picker,
            selector,
            resume=resume,
            version=version,
            verbose=verbose,
            start=start,
        )
    except BackToMenu:
        typer.echo("Cancelled.")


def _install(
    ctx: typer.Context,
    picker: MachinePicker,
    selector: str | None = None,
    *,
    resume: bool = False,
    version: str | None = None,
    verbose: bool = False,
    start: bool = False,
    from_menu: bool = False,
) -> None:
    if version is not None and version not in TAGS and not exact_release(version):
        raise typer.BadParameter(
            "Choose latest, beta or an exact release such as 2026.11.12.",
            param_hint="--version",
        )
    guided = machine_cli._terminal() and (selector is None or version is None)
    visual = (
        guided
        and supports_interactive_screen()
        and sys.stderr.isatty()
        and not os.getenv("CI")
    )
    try:
        with _report_error(), interactive_screen() if visual else nullcontext() as fd:
            recovery = None
            if resume and selector is None and guided:
                inventory = Inventory.discover(ctx.obj)
                errors = []
                if not inventory.records(errors=errors) and not errors:
                    create = machine_cli._command(ctx, "create")
                    raise MachineError(
                        f"No machines in this project. Create one with: {create}"
                    )
                recovery = RecoveryPicker(inventory, picker)
            changed = False
            while True:
                set_choices()
                expected = None
                if recovery:
                    selected, expected = recovery.pick(
                        changed=changed, visual=visual, version=version
                    )
                else:
                    selected, corrected = select_machine(
                        ctx,
                        selector,
                        picker,
                        visual=visual,
                        changed=changed,
                        installing=True,
                    )
                    if corrected:
                        start = False
                if selected is None:
                    raise typer.Exit()
                inventory = Inventory(selected.root)
                set_choices(target=MachineChoice(selected).label)
                try:
                    choice = (
                        recovery.choose_version(selected)
                        if recovery and expected
                        else version
                    )
                    with inventory.locked_record(selected, INSTALL_OPERATION) as record:
                        if recovery and expected is None:
                            _start_for_inspection(inventory, record, start)
                            changed = False
                            start = False
                            continue
                        detail = _install_on(
                            inventory,
                            record,
                            choice,
                            start=start,
                            guided=guided,
                            verbose=verbose,
                            resume=resume,
                            back=picker.selected_id is not None,
                            expected=expected,
                        )
                    break
                except (SelectionChanged, MachineBusy) as error:
                    if selector is not None or (
                        isinstance(error, MachineBusy) and not recovery
                    ):
                        raise
                    changed = True
                    start = False
                except typer.Exit as exit:
                    if exit.exit_code or picker.selected_id is None:
                        raise
                    changed = False
                    start = False
            action = "finish"
            if fd is not None:
                # Only the optional handoff can still be interrupted.
                with suppress(KeyboardInterrupt):
                    action = gateway_ready(
                        MachineChoice(record).label, detail, resume=resume
                    )
    except _Interrupted as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(130) from error
    except typer.Exit as exit:
        if exit.exit_code:
            raise
        raise BackToMenu from exit
    _gateway_result(record, detail)
    with _report_error():
        if action == "shell":
            raise typer.Exit(
                machine_cli._open_machine_shell(record, start=False, terminal=True)
            )
        handoffs = {
            "tui": open_tui,
            "ui": show_ui,
            "logs": show_logs,
            "local-model": guided_local_model,
        }
        if handoff := handoffs.get(action):
            if from_menu and action in ("tui", "ui"):
                code = _menu_interface(handoff, record)
            else:
                code = handoff(record)
            if code is None:
                raise BackToMenu
            raise typer.Exit(code)


def dashboard_gateway(
    record: MachineRecord,
    action: str,
    runtime: OpenClawStatus | None,
) -> str | None:
    if action == "ui":
        return "Cancelled." if show_ui(record) is None else "Forwarding stopped."
    if action == "tui":
        code = open_tui(record)
        if code is None:
            return "Cancelled."
        return f"Terminal UI exited with status {code}." if code else "Chat closed."
    if action == "logs":
        code = show_logs(record)
        return "Cancelled." if code is None else None
    inventory = Inventory(record.root)
    try:
        with interactive_screen() if supports_interactive_screen() else nullcontext():
            if action == "inspect":
                with inventory.locked_record(record, INSTALL_OPERATION) as current:
                    if not _start_for_inspection(inventory, current, False):
                        return "Cancelled."
                return f"Started {record.name}."
            assert runtime is not None
            _install_selected(record, action, runtime)
    except _Interrupted as error:
        raise MachineError(str(error)) from error
    return None


def _install_selected(
    record: MachineRecord, action: str, runtime: OpenClawStatus
) -> None:
    inventory = Inventory(record.root)
    expected = runtime.recovery
    resume = action != "install"
    if resume and not expected.recoverable:
        raise SelectionChanged("OpenClaw recovery changed.")
    if not resume and expected.action != "install":
        raise SelectionChanged("OpenClaw installation changed.")
    version = None
    if action == "change" or expected.installation == InstallState():
        set_choices(target=MachineChoice(record).label)
        version = choose_release(record.name, back=True)
    with inventory.locked_record(record, INSTALL_OPERATION) as current:
        detail = _install_on(
            inventory,
            current,
            version,
            start=False,
            guided=True,
            verbose=False,
            resume=resume,
            expected=expected,
        )
    _gateway_result(record, detail)


def _gateway_result(record: MachineRecord, detail: str) -> None:
    typer.echo(f"{record.name} OpenClaw gateway is ready. {detail}")


def _start_for_inspection(
    inventory: Inventory, record: MachineRecord, start: bool
) -> bool:
    if not start and not confirm_start(record.name):
        return False
    with waiting(f"Starting {record.name}…"):
        inventory.recheck(record, require_unchanged=True)
        if observe_machine(record) not in ("exited", "created", "off"):
            raise SelectionChanged("Machine power changed.")
        start_for_install(record)
    return True


def _install_on(
    inventory: Inventory,
    record: MachineRecord,
    version: str | None,
    *,
    start: bool,
    guided: bool,
    verbose: bool,
    resume: bool,
    back: bool = False,
    expected: RecoveryAssessment | None = None,
) -> str:
    visual = current_screen_fd() is not None
    if machine_cli._terminal():
        label = MachineChoice(record).label
        if inventory.display_selector(record) != record.name:
            label += f" · {record.id}"
    else:
        label = f"{record.name} ({record.backend.capitalize()}, {record.id})"

    def show_request() -> None:
        if version and exact_release(version):
            set_choices(target=label, release=f"OpenClaw {version}")
        else:
            set_choices(target=label)

    clear_picker()
    if visual:
        show_request()
    else:
        typer.echo(f"Target: {label}", err=True)
    progress = None

    def retry() -> str:
        release = ("--version", version) if version else ()
        power = ("--start",) if start else ()
        mode = ("--resume",) if resume else ()
        return recovery_command(record, "install", *mode, *release, *power)

    def lookup(tag: str) -> str:
        try:
            with waiting(f"Resolving OpenClaw {tag} on npm…"):
                return resolve_tag(tag)
        except MachineError as error:
            raise MachineError(
                f"{error} Supply an exact release with --version.\nRetry: {retry()}"
            ) from error

    def recheck(evidence: InstallState | RecoveryAssessment):
        show_request()
        with waiting("Rechecking the machine and OpenClaw release…"):
            return recheck_installation(inventory, record, evidence)

    try:
        with waiting(f"Checking power for {record.name}…"):
            state = observe_machine(record)
        if expected and state != "running":
            raise SelectionChanged("Machine power changed.")
        stopped = state in ("exited", "created", "off")
        if stopped:
            if not start and not machine_cli._terminal():
                raise MachineError(
                    f"{record.name} is stopped. To start it, run: {retry()} --start"
                )
            if not start and not confirm_start(record.name):
                raise typer.Exit()
            start = True
        with setup_display(
            verbose,
            screen_title=f"Install OpenClaw on {record.name}",
            retain_on=MachineError,
        ) as progress:
            if stopped:
                stage = f"Starting {record.name}"
                progress.step(stage)
                try:
                    inventory.recheck(record, require_unchanged=True)
                    start_for_install(record)
                except SelectionChanged:
                    raise
                except MachineError as error:
                    raise MachineError(
                        f"Starting {record.name}: {error}\nRetry: {retry()}"
                    ) from error
                progress.complete(stage)
            stage = "Checking OpenClaw ownership and agent access"
            progress.step(stage)
            session = openclaw_session(record)
            if session is None:
                raise MachineError(
                    "The recorded guest must be running to install OpenClaw."
                )
            evidence = inspect_release(
                session,
                resume=resume,
                expected=expected,
                resolving_tag=version in TAGS,
                choosing_release=version is None and guided,
            )
            already_healthy = False
            if isinstance(evidence, RecoveryAssessment):
                already_healthy = resume and evidence.condition == "healthy"
                if resume and evidence.condition == "absent":
                    fresh = recovery_command(
                        record, "install", *(("--version", version) if version else ())
                    )
                    raise MachineError(
                        f"OpenClaw is not installed. For a fresh install, run: {fresh}"
                    )
                installation = evidence.installation
            else:
                installation = evidence
            progress.complete(stage)
            supplied = version
            choice = select_release(installation, supplied, lookup)
            version = choice.version
            if supplied in TAGS:
                if choice.resolved_tag:
                    message = f"OpenClaw {supplied} resolved to {version}."
                    session = recheck(evidence)
                else:
                    message = (
                        f"Resuming saved OpenClaw {version} without looking up "
                        f"{supplied}. "
                        "To change it, pass an exact release with --version."
                    )
                if visual:
                    progress.verified(message)
                else:
                    typer.echo(message, err=True)
            if choice.conflicts_with:
                raise MachineError(
                    f"OpenClaw {choice.conflicts_with} is installed. "
                    f"Cannot change to {choice.version}."
                )
            if already_healthy:
                inventory.require_unchanged(record)
                return f"OpenClaw {choice.version} is already healthy. No changes made."
            offer_retry = (
                supplied is None and not resume and bool(installation.requested)
            )
            if guided and (offer_retry or version is None):
                if version:
                    version = retry_release(
                        record.name, version, back=back, started=stopped
                    )
                else:
                    version = choose_release(record.name, back=back, started=stopped)
                session = recheck(evidence)
            if version is None:
                if resume:
                    raise typer.BadParameter(
                        "There is no saved release. Pass --version with an exact "
                        "release, latest or beta to resume."
                    )
                else:
                    raise typer.BadParameter(
                        "For a fresh install, pass --version with latest, beta or "
                        "an exact release such as 2026.11.12."
                    )
            show_request()
            while True:
                inventory.recheck(record, require_unchanged=True)
                try:
                    check = install_openclaw(
                        session, installation, version, progress, resume=resume
                    )
                    break
                except MachineError as error:
                    progress.fail()
                    try:
                        with waiting("Checking installation state…"):
                            installation = inspect_install(session)
                    except MachineError as inspection:
                        raise MachineError(
                            f"{error}\n{inspection}\nRetry: {retry()}"
                        ) from error
                    if installation.version:
                        logs = recovery_command(record, "logs")
                        raise MachineError(
                            f"{error}\nInspect logs: {logs}\nRetry: {retry()}"
                        ) from error
                    if not guided or installation.requested != version:
                        raise MachineError(f"{error}\nRetry: {retry()}") from error
                    set_choices(target=label)
                    try:
                        version = retry_release(
                            record.name,
                            version,
                            failure=f"{error}\nRetry: {retry()}",
                        )
                    finally:
                        show_request()
                    session = recheck(installation)
            message = ""
            if not resume or installation.version is None:
                progress.step("Checking for a Codex sign-in")
                message = connect_codex(
                    session, lambda line: progress.output(line, immediate=True)
                )
                progress.complete("Checked Codex setup")
            progress.step("Checking the Signal channel")
            signal = connect_saved_signal(
                record, session, retry=recovery_command(record, "signal-link")
            )
            progress.complete("Checked the Signal channel")
            messages = "\n".join(filter(None, (message, signal)))
            if messages:
                if visual:
                    return f"{check.detail}\n{messages}"
                typer.echo(messages, err=True)
    except (KeyboardInterrupt, typer.Abort) as error:
        last_verified = (
            progress and progress.last_completed
        ) or f"Selected {record.name}"
        raise _Interrupted(
            f"Interrupted. Last verified: {last_verified}.\n"
            f"Remote work may continue. Wait for it to finish.\nRetry: {retry()}"
        ) from error
    return check.detail


VerboseConnection = Annotated[
    bool, typer.Option("-v", "--verbose", help="Show connection timings on stderr.")
]


class _ConnectionTimer:
    def __init__(self, verbose: bool):
        self.verbose = verbose
        self.reset()

    def reset(self) -> None:
        self.previous = monotonic()

    def mark(self, stage: str) -> None:
        now = monotonic()
        if self.verbose:
            typer.echo(f"Timing  {stage}  {now - self.previous:.3f}s", err=True)
        self.previous = now


@openclaw_app.command(cls=HelpCommand)
def tui(
    ctx: typer.Context,
    selector: Selector = None,
    start: Annotated[
        bool, typer.Option("-s", "--start", help="Start a stopped machine.")
    ] = False,
    verbose: VerboseConnection = False,
) -> None:
    """Chat through the machine's running gateway in the native OpenClaw TUI.

    Run in an interactive terminal. Omit the machine name or ID to choose a target.
    If OpenClaw is absent, choose a release to install and continue into chat.
    Resume an interrupted install or restore the installed gateway to connect.
    ASB checks gateway health before connecting as agent. Exit chat to return here.
    On a verified Hetzner machine, a healthy return uses pinned SSH and skips
    live ownership and firewall checks. Use machine status for a live check.
    """
    if not machine_cli._terminal():
        raise typer.BadParameter("OpenClaw chat requires an interactive terminal.")
    picker = MachinePicker("Open terminal UI", "Open")
    try:
        _with_machine(
            ctx,
            picker,
            selector,
            start,
            partial(open_tui, verbose=verbose),
            quick_connect=True,
        )
    except BackToMenu:
        typer.echo("Cancelled.", err=True)


def open_tui(
    record: MachineRecord, *, start: bool = False, verbose: bool = False
) -> int | None:
    return open_gateway(
        record,
        start=start,
        verbose=verbose,
        launch=_launch_tui,
        title="terminal UI",
    )


_Launch = Callable[[MachineRecord, _ConnectionTimer, bool], int]


def _launch_checked(
    record: MachineRecord, timer: _ConnectionTimer, launch: _Launch, *, quick: bool
) -> int:
    try:
        code = launch(record, timer, quick)
    except (SelectionChanged, MachineBusy):
        raise
    except MachineError:
        # A fallback attempt has just completed full gateway diagnostics.
        if quick:
            _diagnose_connection(record, timer.verbose)
        raise
    if code not in (0, 130):
        _diagnose_connection(record, timer.verbose)
    return code


def open_gateway(
    record: MachineRecord,
    *,
    start: bool = False,
    verbose: bool,
    launch: _Launch,
    title: str,
) -> int | None:
    if record.shell_user != "agent":
        raise MachineError(f"OpenClaw requires an agent account on {record.name}.")
    timer = _ConnectionTimer(verbose)
    try:
        return _launch_checked(record, timer, launch, quick=True)
    except (NeedsGatewayCheck, MachineBusy):
        timer.mark("Switching to full gateway checks")
    inventory = Inventory(record.root)
    while True:
        inventory.recheck(record, require_unchanged=True)
        timer = _ConnectionTimer(verbose)
        try:
            with waiting(f"Checking power for {record.name}…"):
                power = observe_machine(record)
        except MachineError as error:
            timer.mark("Power check failed")
            status = OpenClawStatus(None, None, "unknown", str(error))
            if not _prepare_gateway(record, "unknown", status, title):
                return None
            continue
        try:
            timer.mark("Power check")
            stopped = power in ("exited", "created", "off")
            if stopped:
                if not start and not machine_cli.confirm_machine_start(
                    f"Start {MachineChoice(record).label} and open the {title}?",
                    "Start and connect",
                ):
                    return None
                timer.reset()
                with inventory.locked_record(record, "start") as current:
                    _start_for_inspection(inventory, current, True)
                    power = observe_machine(current)
                timer.mark("Machine start")
            with waiting(f"Checking OpenClaw on {record.name}…"):
                status = check_gateway(record, power, started=stopped)
                availability = gateway_availability(record, power, status)
            timer.mark("Gateway check")
            if availability == "healthy":
                return _launch_checked(record, timer, launch, quick=False)
            if not _prepare_gateway(record, availability, status, title):
                return None
        except MachineBusy as error:
            status = OpenClawStatus(None, None, "unknown", str(error))
            if not _prepare_gateway(record, "unknown", status, title):
                return None
        start = False


def _diagnose_connection(record: MachineRecord, verbose: bool) -> None:
    """Keep the original launch error or exit code if diagnostics also fail."""
    timer = _ConnectionTimer(verbose)
    try:
        with waiting(f"Checking OpenClaw on {record.name}…"):
            status = check_gateway(record, "running", started=False)
        if status.gateway == "healthy" and not verbose:
            return
        detail = status.detail
    except MachineError as error:
        detail = str(error)
    finally:
        timer.mark("Full gateway diagnostics")
    typer.echo(f"Gateway diagnostics: {scrub_setup_detail(detail)}", err=True)


def _prepare_gateway(
    record: MachineRecord,
    availability: GatewayAvailability,
    status: OpenClawStatus,
    title: str,
) -> bool:
    try:
        with interactive_screen() if supports_interactive_screen() else nullcontext():
            action = choose_gateway_action(
                MachineChoice(record).label, title, availability, status
            )
            if action is None:
                return False
            if action == "recheck":
                return True
            if action != "logs":
                _install_selected(record, action, status)
                return True
        if show_logs(record) is None:
            return False
        return return_to_menu("Recovery")
    except _Interrupted as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(130) from error
    except typer.Exit as exit:
        if exit.exit_code:
            raise
        # Back from release selection returns to a fresh gateway assessment.
        return True


def _launch_tui(record: MachineRecord, timer: _ConnectionTimer, quick: bool) -> int:
    pinned = quick and record.backend == "hetzner"
    if quick and record.backend == "docker":
        with waiting(f"Checking power for {record.name}…"):
            try:
                power = observe_machine(record)
            except MachineError as error:
                raise NeedsGatewayCheck from error
        timer.mark("Power check")
        if power != "running":
            raise NeedsGatewayCheck
        with waiting(f"Checking gateway health on {record.name}…"):
            check_docker_interface(record, "tui")
        timer.mark("Gateway check")
    with waiting(f"Connecting to {record.name}…") as stop, preserve_terminal():

        def handoff() -> None:
            require_interface_target(record)
            machine_cli._prepare_terminal_handoff(stop)
            timer.mark("SSH login and gateway check" if pinned else "Terminal handoff")
            typer.echo(f"Opening OpenClaw on {MachineChoice(record).label}", err=True)

        if pinned:
            from asb.openclaw_ssh import run_pinned_tui

            return run_pinned_tui(record, handoff)
        return run_tui(record, handoff=handoff)


@openclaw_app.command(cls=HelpCommand)
def logs(
    ctx: typer.Context,
    selector: Selector = None,
    start: Annotated[
        bool, typer.Option("-s", "--start", help="Start a stopped machine.")
    ] = False,
    follow: Annotated[
        bool,
        typer.Option("-f", "--follow", help="Stream new entries until interrupted."),
    ] = False,
) -> None:
    """Show recent OpenClaw gateway logs."""
    picker = MachinePicker("OpenClaw logs", "View logs")
    try:
        _logs(ctx, picker, selector, start, follow)
    except BackToMenu:
        typer.echo("Cancelled.", err=True)


def _logs(
    ctx: typer.Context,
    picker: MachinePicker,
    selector: str | None = None,
    start: bool = False,
    follow: bool = False,
    *,
    model: bool = False,
) -> None:
    action = partial(show_logs, follow=follow, model=model)
    _with_machine(ctx, picker, selector, start, action, interface=False)


def _with_machine(
    ctx: typer.Context,
    picker: MachinePicker,
    selector: str | None,
    start: bool,
    action,
    *,
    interface: bool = True,
    quick_connect: bool = False,
) -> None:
    with _report_error():
        changed = False
        while True:
            record, corrected = select_machine(
                ctx,
                selector,
                picker,
                changed=changed,
                interface=interface,
                quick_connect=quick_connect,
            )
            if corrected:
                start = False
            if record is None:
                raise BackToMenu
            try:
                code = action(record, start=start)
            except SelectionChanged:
                if selector is not None:
                    raise
                changed = True
                start = False
            else:
                if code is not None:
                    raise typer.Exit(code)
                if picker.selected_id is None:
                    raise BackToMenu
                changed = False


def show_logs(
    record: MachineRecord,
    *,
    follow: bool = False,
    start: bool = False,
    model: bool = False,
) -> int | None:
    service = "local model" if model else "gateway"

    def stream(start: bool) -> int:
        with waiting(f"Fetching {service} logs from {record.name}…") as stop:
            return read_logs(
                record,
                follow=follow,
                start=start,
                connected=partial(machine_cli._prepare_terminal_handoff, stop)
                if stop or has_posix_terminal()
                else None,
                model=model,
            )

    try:
        return stream(start)
    except (ContainerStopped, GuestAccessUnavailable):
        if start or observe_machine(record) not in ("exited", "created", "off"):
            raise
    if not machine_cli._terminal():
        options = ("--follow",) if follow else ()
        command = local_model_command if model else recovery_command
        retry = command(record, "logs", "--start", *options)
        raise MachineError(f"{record.name} is stopped. To start it, run: {retry}")
    if not machine_cli.confirm_machine_start(
        f"Start {record.name} and read {service} logs?", "Start and read logs"
    ):
        return None
    return stream(True)


@openclaw_app.command(cls=HelpCommand)
def ui(
    ctx: typer.Context,
    selector: Selector = None,
    start: Annotated[
        bool, typer.Option("-s", "--start", help="Start a stopped machine.")
    ] = False,
    verbose: VerboseConnection = False,
    pair: Annotated[
        bool | None,
        typer.Option(
            "--pair/--no-pair",
            help="Force or skip pairing. By default, pair on first use.",
        ),
    ] = None,
) -> None:
    """Open the Control UI in your default browser.

    Run in an interactive terminal. Omit the machine name or ID to choose a target.
    If OpenClaw is absent, choose a release to install and continue to the browser.
    Resume an interrupted install or restore the installed gateway to connect.
    ASB opens a private local tunnel and sends a pairing link on first use.
    Later opens use saved browser access. Hetzner pairing needs HCLOUD_TOKEN.
    Healthy Hetzner returns use pinned SSH and skip live ownership and firewall
    checks. Use machine status for a live check. Press o to pair again, r to
    reopen or retry, or Ctrl+C to stop forwarding.
    """
    if not machine_cli._terminal():
        raise typer.BadParameter("The Control UI requires an interactive terminal.")
    picker = MachinePicker("Open web UI", "Open")
    try:
        _with_machine(
            ctx,
            picker,
            selector,
            start,
            partial(show_ui, verbose=verbose, pair=pair),
            quick_connect=True,
        )
    except BackToMenu:
        typer.echo("Cancelled.", err=True)


def show_ui(
    record: MachineRecord,
    *,
    start: bool = False,
    verbose: bool = False,
    pair: bool | None = None,
) -> int | None:
    return open_gateway(
        record,
        start=start,
        verbose=verbose,
        launch=partial(_launch_ui, pair=pair),
        title="Control UI",
    )


def _launch_ui(
    record: MachineRecord, timer: _ConnectionTimer, quick: bool, *, pair: bool | None
) -> int:
    import tty

    from asb.openclaw_ui import BrowserLaunch, UIControls, open_ui, saved_dashboard_path

    path = saved_dashboard_path(record)
    if pair is None:
        pair = path is None
        if (
            pair
            and record.backend == "hetzner"
            and not os.getenv("HCLOUD_TOKEN", "").strip()
        ):
            pair = False
            typer.echo(
                "Trying saved browser access. To pair, set HCLOUD_TOKEN and run\n"
                + recovery_command(record, "ui", "--pair"),
                err=True,
            )

    target = MachineChoice(record).label
    displayed = None
    connection_label = f"Connecting to the Control UI on {target}…"

    def connecting() -> None:
        pending.close()
        if displayed is not None:
            timer.reset()
        pending.enter_context(waiting(connection_label))

    def mark(stage: str) -> None:
        if timer.verbose:
            pending.close()
            timer.mark(stage)
            pending.enter_context(waiting(connection_label))

    def connected(address: str, opened: bool) -> None:
        nonlocal displayed
        pending.close()
        tty.tcflush(fd, tty.TCIFLUSH)
        if not opened:
            typer.echo("Could not open the default browser.", err=True)
        if displayed != address:
            typer.echo(f"{target} · Control UI · {address}")
            displayed = address
        action = "reopen" if opened else "retry"
        pending.enter_context(
            input_hint(f"[r] {action}   [o] pair browser   [Ctrl+C] stop forwarding")
        )

    fd = sys.stdin.fileno()
    saved = tty.tcgetattr(fd)
    try:
        # Waiting for the terminal to drain can stall a failed handoff.
        tty.setcbreak(fd, tty.TCSANOW)
        with ExitStack() as pending:
            return open_ui(
                record,
                BrowserLaunch(path=path or "/", pair=pair, quick=quick),
                UIControls(
                    fd=fd, connecting=connecting, connected=connected, mark=mark
                ),
            )
    finally:
        tty.tcsetattr(fd, tty.TCSANOW, saved)
        tty.tcflush(fd, tty.TCIFLUSH)


local_model_app = typer.Typer(
    cls=HelpGroup,
    help="Manage the optional local starter model.",
    no_args_is_help=True,
)
openclaw_app.add_typer(local_model_app, name="local-model")


@local_model_app.command("install", cls=HelpCommand)
def install_local_model(
    ctx: typer.Context,
    selector: Selector = None,
    start: Annotated[
        bool, typer.Option("-s", "--start", help="Start a stopped machine.")
    ] = False,
) -> None:
    """Set up, verify or repair the starter model on a healthy gateway.

    Downloads experimental LFM2.5 1.2B Instruct (731 MB) plus a CPU runtime.
    First replies can take over ten minutes. Omit the target in a terminal to pick.
    """
    picker = MachinePicker("Set up a local model", "Set up")
    try:
        _with_machine(ctx, picker, selector, start, setup_local_model)
    except BackToMenu:
        typer.echo("Cancelled.", err=True)


def guided_local_model(record: MachineRecord, *, start: bool = False) -> int | None:
    with interactive_screen() if supports_interactive_screen() else nullcontext():
        if not confirm_local_model(MachineChoice(record).label):
            return None
    return setup_local_model(record, start=start)


def _model_power(
    inventory: Inventory, record: MachineRecord, action: str, start: bool
) -> tuple[str, bool] | None:
    with waiting("Checking machine power…"):
        power = observe_machine(record)
    if power not in ("exited", "created", "off"):
        return power, False
    if not start and not machine_cli._terminal():
        retry = local_model_command(record, action, "--start")
        raise MachineError(f"{record.name} is stopped. To start it, run: {retry}")
    if not _start_for_inspection(inventory, record, start):
        return None
    with waiting("Checking machine power…"):
        return observe_machine(record), True


def setup_local_model(record: MachineRecord, *, start: bool = False) -> int | None:
    inventory = Inventory(record.root)
    with inventory.locked_record(record, "install a local model on") as current:
        power_check = _model_power(inventory, current, "install", start)
        if power_check is None:
            return None
        power, started = power_check
        with waiting(f"Checking OpenClaw on {current.name}…"):
            status = check_gateway(current, power, started=started)
            state = gateway_availability(current, power, status)
        if state == "absent":
            fresh = recovery_command(current, "install")
            raise MachineError(
                f"OpenClaw is not installed. Choose a release with: {fresh}"
            )
        if state in ("interrupted", "unhealthy"):
            recovery = recovery_command(current, "install", "--resume")
            raise MachineError(f"Recover OpenClaw before local model setup: {recovery}")
        retry = local_model_command(current, "install")
        logs = local_model_command(current, "logs")
        if state == "busy":
            raise MachineError(f"OpenClaw is busy. Wait, then retry: {retry}")
        if state != "healthy":
            raise MachineError(
                f"Cannot verify a healthy gateway ({state}). {status.detail}"
            )
        typer.echo(
            f"Target: {current.name} · experimental LFM2.5 1.2B Instruct "
            "(731 MB plus CPU runtime). First replies can take over ten minutes.",
            err=True,
        )
        progress = None
        try:
            with setup_display(
                False, screen_title=f"Set up a local model on {current.name}"
            ) as progress:
                selected = install_model(current, progress)
        except SelectionChanged:
            raise
        except MachineError as error:
            gateway_logs = recovery_command(current, "logs")
            raise MachineError(
                f"{error}\nModel logs: {logs}\n"
                f"Gateway logs: {gateway_logs}\nRetry: {retry}"
            ) from error
        except (KeyboardInterrupt, typer.Abort) as error:
            last = (progress and progress.last_completed) or "Verified gateway health"
            typer.echo(
                f"Interrupted. Last verified: {last}.\n"
                f"Guest work may continue. Wait, then retry: {retry}\n"
                f"Model logs: {logs}",
                err=True,
            )
            raise typer.Exit(130) from error
    if not selected:
        typer.echo(f"{record.name} starter model service verified. Model not selected.")
        return 0
    typer.echo(f"{record.name} gateway verified the starter model {PRIMARY}.")
    return 0


@local_model_app.command("logs", cls=HelpCommand)
def local_model_logs(
    ctx: typer.Context,
    selector: Selector = None,
    start: Annotated[
        bool, typer.Option("-s", "--start", help="Start a stopped machine.")
    ] = False,
    follow: Annotated[
        bool,
        typer.Option("-f", "--follow", help="Stream new entries until interrupted."),
    ] = False,
) -> None:
    """Show recent starter model service logs, even after a failed setup.

    Omit the machine name or ID in a terminal to choose one. Press Ctrl+C to
    stop following. Use openclaw logs for the gateway.
    """
    picker = MachinePicker("Local model logs", "View logs")
    try:
        _logs(ctx, picker, selector, start, follow, model=True)
    except BackToMenu:
        typer.echo("Cancelled.", err=True)


@local_model_app.command("remove", cls=HelpCommand)
def remove_local_model(
    ctx: typer.Context,
    selector: Selector = None,
    start: Annotated[
        bool, typer.Option("-s", "--start", help="Start a stopped machine.")
    ] = False,
) -> None:
    """Remove the managed starter model, stopping its service and freeing disk space.

    Keep the gateway and any replacement primary. Omit the machine name or ID
    in a terminal to choose one. Repeat after interruption to finish cleanup.
    """
    picker = MachinePicker("Remove local model", "Remove", destructive=True)
    try:
        _with_machine(ctx, picker, selector, start, _remove_local_model)
    except BackToMenu:
        typer.echo("Cancelled.", err=True)


def _remove_local_model(record: MachineRecord, *, start: bool = False) -> int | None:
    inventory = Inventory(record.root)
    with inventory.locked_record(record, "remove a local model from") as current:
        if _model_power(inventory, current, "remove", start) is None:
            return None
        retry = local_model_command(current, "remove")
        try:
            with waiting(f"Removing the starter model from {current.name}…"):
                removed = remove_model(current)
        except SelectionChanged:
            raise
        except MachineError as error:
            logs = local_model_command(current, "logs")
            raise MachineError(
                f"{error}\nModel logs: {logs}\nRetry: {retry}"
            ) from error
        except (KeyboardInterrupt, typer.Abort) as error:
            typer.echo(
                f"Interrupted. Guest work may continue. Wait, then retry: {retry}",
                err=True,
            )
            raise typer.Exit(130) from error
    if removed:
        typer.echo(f"{record.name} starter model removed. The gateway is healthy.")
    else:
        typer.echo(f"{record.name} has no managed starter model.")
    return 0
