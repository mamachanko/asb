import json
import os
import shlex
import sys
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, nullcontext, redirect_stdout
from dataclasses import asdict
from difflib import get_close_matches
from functools import partial
from pathlib import Path
from typing import Annotated, ClassVar

import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text

from asb.cli_help import HelpCommand, HelpGroup
from asb.create_runtime import (
    Backend,
    CancelCreation,
    choose_backend,
    choose_menu,
    confirm_step,
    preflight_hetzner,
    prompt_value,
)
from asb.deletion_approval import DeletionImpactChanged, recheck_deletion_target
from asb.doctor_report import last_report
from asb.doctor_ui import explore, summary
from asb.hetzner import PublicNetwork
from asb.hetzner_cli import HetznerChoices, create_hetzner, offer_label, show_allocation
from asb.hetzner_delete import HetznerDeletionPlan
from asb.hetzner_guest import (
    SSH_IDENTITY_RECOVERY,
    GuestSSHError,
    GuestSSHIdentityError,
)
from asb.hetzner_setup import last_verified_hetzner_step
from asb.hetzner_visit import SSH_RECOVERY, verify_hetzner_login
from asb.local_model import model_status
from asb.machine import (
    BASELINE,
    DEFAULT_SHELL_HOME,
    DEFAULT_SHELL_USER,
    DeletionPlan,
    DockerTarget,
    Inventory,
    MachineBusy,
    MachineError,
    MachineNotFound,
    MachineRecord,
    ProvisionError,
    QualifiedMachineID,
    SelectionChanged,
    UncertainAllocationError,
    create_machine,
    delete_machine,
    docker_target,
    doctor_machine,
    is_machine_id,
    machine_shell,
    observe_machine,
    observe_status,
    plan_deletion,
    plan_record_deletion,
    resume_machine,
    run_machine_command,
    terminal_runner,
    validate_name,
)
from asb.machine_assessment import assess
from asb.machine_doctor import collect
from asb.machine_picker import MachineChoice, MachinePicker
from asb.machine_recovery import (
    asb_command,
    recovery_command,
    resume_command,
    setup_diagnostic,
)
from asb.machine_review import review_deletion, show_machines
from asb.openclaw import OpenClawStatus, connect_codex, gateway_status, openclaw_session
from asb.setup_display import setup_display
from asb.signal_link import (
    SignalLink,
    confirm_cleanup,
    pending_cleanup,
    saved_link,
)
from asb.status_report import model_guidance, model_summary, next_step, show_status
from asb.task_menu import BackToMenu, Task
from asb.terminal_ui import (
    Click,
    TypedText,
    clear_screen_input,
    current_screen_fd,
    discard_terminal_input,
    draw_frame,
    interactive_screen,
    mouse_enabled,
    output_size,
    preserve_terminal,
    read_frame_event,
    set_choices,
    supports_interactive_screen,
)
from asb.theme import GOOD, button, heading
from asb.waiting import waiting


class _MachineGroup(HelpGroup):
    aliases: ClassVar[dict[str, str]] = {
        "sh": "shell",
        "st": "status",
        "rm": "delete",
        "login": "codex-login",
    }


machine_app = typer.Typer(
    cls=_MachineGroup,
    help="Find, check or enter a machine",
    context_settings={"help_option_names": ["-h", "--help"]},
)


def require_command(ctx: typer.Context, next_step: str) -> None:
    typer.echo("A command is required.\n", err=True)
    with redirect_stdout(sys.stderr):
        help_text = ctx.get_help()
    if help_text:
        typer.echo(help_text, err=True)
    typer.echo(f"\n{next_step}", err=True)
    raise typer.Exit(2)


@machine_app.callback(invoke_without_command=True)
def machines(
    ctx: typer.Context,
    project: Annotated[
        Path | None,
        typer.Option(
            "-p",
            "--project",
            help="Use the local ASB inventory at this project directory.",
        ),
    ] = None,
) -> None:
    ctx.obj = project
    if ctx.invoked_subcommand is None:
        if not _terminal():
            command = _command(ctx, "create")
            require_command(ctx, f"To create a machine, run: {command}")
        from asb.machine_dashboard import show_dashboard

        with _report_error():
            inventory = Inventory.discover(project)
            records = inventory.records()
            if records:
                selected = show_dashboard(
                    inventory,
                    records,
                    selected_id=ctx.meta.get("asb.dashboard_selection"),
                    run_action=partial(_dashboard_action, inventory),
                )
                if selected is not None:
                    ctx.meta["asb.dashboard_selection"] = selected
                    raise BackToMenu
            else:
                _empty_inventory(ctx)


def _command(ctx: typer.Context, *args: str) -> str:
    project = ctx.obj
    options = ("--project", str(Path(project).resolve())) if project is not None else ()
    return asb_command("machine", *options, *args)


def _setup_action(record: MachineRecord) -> str:
    if record.backend == "hetzner":
        diagnostic = setup_diagnostic(record)
        if diagnostic:
            return diagnostic
    command = resume_command(record)
    return f"Resume with: {command}"


def _completion_records(ctx: typer.Context) -> list[MachineRecord]:
    group = ctx.parent
    while group is not None and "project" not in group.params:
        group = group.parent
    project = group.params["project"] if group else None
    try:
        return Inventory.discover(project).records()
    except (MachineError, OSError):
        return []


def name_choices(ctx: typer.Context, incomplete: str) -> list[str]:
    return sorted(
        {
            value
            for record in _completion_records(ctx)
            for value in (record.name, record.id)
            if value.startswith(incomplete)
        }
    )


def _id_choices(ctx: typer.Context, incomplete: str) -> list[str]:
    return [r.id for r in _completion_records(ctx) if r.id.startswith(incomplete)]


def _terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def resolve_target(
    inventory: Inventory, selector: str, action: str
) -> tuple[MachineRecord, bool]:
    """Resolve an exact target or explicitly choose a spelling correction."""
    try:
        return inventory.resolve(selector), False
    except MachineNotFound:
        correction = _suggest_correction(inventory, selector, action)
        if correction is None:
            raise
        return correction, True


def _suggest_correction(
    inventory: Inventory,
    selector: str,
    action: str,
    *,
    recheck: Callable[[MachineRecord], MachineRecord] | None = None,
) -> MachineRecord | None:
    if not _terminal() or is_machine_id(selector):
        return None

    def load():
        records = {record.name: record for record in inventory.records()}
        if selector in records:
            return []
        names = get_close_matches(selector, records)
        return [MachineChoice(records[name]) for name in names]

    choices = load()
    if not choices:
        return None
    picker = MachinePicker(
        f"{action} · No match for {selector!r}. Did you mean…", "Select"
    )
    if not supports_interactive_screen():
        typer.echo(picker.title)
    record = picker.pick(
        inventory, load, initial=choices, recheck=recheck or inventory.require_unchanged
    )
    if record is None:
        typer.echo("Cancelled.")
        raise typer.Exit()
    return record


@contextmanager
def _report_error() -> Iterator[None]:
    try:
        yield
    except MachineError as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(1) from error


def _ready(record: MachineRecord) -> None:
    typer.echo(f"{record.name} is ready.")
    typer.echo(f"  Machine     {record.name} · Docker · {record.context}")
    tools = (
        "Codex, Claude Code, T3 Code, and Vim"
        if record.baseline == BASELINE
        else "Codex and Vim"
    )
    typer.echo(f"  Baseline    Ubuntu 24.04 · packages updated · {tools} verified")
    typer.echo(
        f"  Access      {record.shell_user} in {record.shell_home}"
        " · non-root shell verified"
    )
    typer.echo(f"  Record      {record.path}")
    typer.echo(f"Enter it with: {recovery_command(record, 'shell')}")


def _new_name(name: str, backend: Backend | None = None) -> str:
    try:
        validate_name(name)
    except MachineError as error:
        raise typer.BadParameter(str(error)) from error
    if backend == Backend.hetzner and name.endswith("-"):
        raise typer.BadParameter(
            "A Hetzner machine name must end with a letter or digit."
        )
    return name


def _prompt_name(default: str, runtime: Backend, *, visual: bool) -> str | None:
    validate = partial(_new_name, backend=runtime)
    if visual:
        return prompt_value("Machine name", default=default, validate=validate)

    def parse(value: str) -> str | None:
        if value == ":cancel":
            raise CancelCreation
        if value == ":back":
            return None
        return validate(value)

    typer.echo("Enter :back to go back or :cancel to cancel.")
    return typer.prompt("Name", default=default, value_proc=parse)


def _confirm_docker(
    inventory: Inventory, target: DockerTarget, name: str, *, visual: bool
) -> bool:
    detail = (
        f"  Machine     {name}",
        f"  Runs on     Docker · {target.context} · {target.endpoint}",
        "  Baseline    Ubuntu 24.04 · Codex · Claude Code · T3 Code · Vim",
        f"  Access      {DEFAULT_SHELL_USER} in {DEFAULT_SHELL_HOME}"
        " · non-root shell · no published ports",
        "  Files       Machine files survive a stop and are removed on deletion.",
        f"  Inventory   {inventory.root / '.asb'}",
    )
    if visual:
        choice = choose_menu(
            "Review Docker machine",
            ("Create machine", "Cancel"),
            detail=detail,
            require_detail=True,
        )
        if choice == 1:
            raise CancelCreation
        return choice == 0
    typer.echo("\n" + "\n".join(detail) + "\n")
    discard_terminal_input()
    return confirm_step("Create this machine?")


def _create_new(
    ctx: typer.Context,
    inventory: Inventory,
    backend: Backend | None,
    name: str | None,
    *,
    guided: bool,
    terminal: bool,
    visual: bool,
    ssh_key: Path | None,
    network: PublicNetwork,
    verbose: bool,
) -> MachineRecord | None:
    retry_args = ["create", "--backend", "hetzner"]
    if name:
        retry_args.extend(("--name", name))
    if ssh_key:
        retry_args.extend(("--ssh-key", str(ssh_key)))
    if not network.ipv4:
        retry_args.append("--no-public-ipv4")
    if not network.ipv6:
        retry_args.append("--no-public-ipv6")
    if verbose:
        retry_args.append("--verbose")
    runtime, entered = ctx.meta.pop(
        "asb.create_defaults", (backend or Backend.hetzner, name)
    )
    if (
        entered
        and name is None
        and any(item.name == entered for item in inventory.records())
    ):
        entered = None
    choices = HetznerChoices()
    while True:
        set_choices()
        if backend is None:
            choice = choose_backend(visual=visual, selected=runtime)
            if choice is None:
                ctx.meta["asb.create_defaults"] = runtime, entered
                break
            if choice != runtime:
                choices = HetznerChoices()
            runtime = choice
        provider = "Hetzner Cloud" if runtime == Backend.hetzner else "Docker"
        set_choices(runtime=provider)
        preparation = None
        if runtime == Backend.hetzner:
            preparation = preflight_hetzner(
                terminal=terminal,
                visual=visual,
                return_to_runtime=backend is None,
                retry_command=_command(ctx, *retry_args),
            )
            if preparation is None:
                if backend is not None:
                    break
                continue
            catalog = preparation.offers
        while True:
            if name is None:
                set_choices(runtime=provider)
                value = _prompt_name(
                    entered or inventory.suggest_name(), runtime, visual=visual
                )
                if value is None:
                    break
                if value != entered:
                    choices.key = None
                entered = value
            assert entered is not None
            set_choices(runtime=provider, name=entered)
            if preparation is not None:
                record = create_hetzner(
                    inventory,
                    entered,
                    terminal=terminal,
                    ssh_key=ssh_key,
                    network=network,
                    verbose=verbose,
                    token=preparation.token,
                    initial_catalog=catalog,
                    choices=choices,
                    can_go_back=guided,
                )
                if record is not None or not terminal:
                    return record
                catalog = None
            else:
                target = docker_target()
                if not guided or _confirm_docker(
                    inventory, target, entered, visual=visual
                ):
                    return _setup_docker(
                        inventory, entered, target, visual=visual, verbose=verbose
                    )
            if name is not None:
                break
        if backend is not None:
            break
    raise CancelCreation


def _setup_docker(
    inventory: Inventory,
    name: str,
    target: DockerTarget,
    *,
    visual: bool,
    verbose: bool,
) -> MachineRecord:
    if not visual:
        typer.echo(f"Setting up {name} on Docker context {target.context}.", err=True)
    with setup_display(
        verbose, screen_title=f"Setting up Docker machine · {name}"
    ) as progress:
        return create_machine(inventory, name, target, progress)


def _set_resume_choices(record: MachineRecord) -> None:
    if record.hetzner:
        set_choices(
            runtime="Hetzner Cloud",
            resume=record.name,
            offer=offer_label(record.hetzner),
        )
    else:
        set_choices(runtime="Docker", resume=record.name)


def _setup_result(record: MachineRecord) -> str:
    host = "Host" if record.backend == "hetzner" else "Container"
    return f"{record.name} is ready. {host} and agent environment verified."


def _show_setup_ready(record: MachineRecord, screen: ExitStack | None = None) -> bool:
    # Setup has succeeded. Interrupting the optional handoff means Finish.
    while True:
        try:
            with interactive_screen() as fd:
                action = _choose_ready_action(record, fd)
            if action != "signal":
                return action == "shell"
            if screen:
                screen.close()
            _signal_link(record)
        except BackToMenu:
            continue
        except MachineError as error:
            typer.echo(f"Error: {error}", err=True)
        except KeyboardInterrupt:
            return False


def _choose_ready_action(record: MachineRecord, fd: int) -> str:
    clear_screen_input(fd)
    console = Console(force_terminal=True)
    user = "agent" if record.backend == "hetzner" else record.shell_user
    actions = ("shell", "signal", "finish")
    focus = 0
    while True:
        size = output_size()
        lines = [Text(), heading(f"{record.name} is ready"), Text()]
        if record.backend == "docker":
            lines.extend(
                [
                    Text.assemble(("✓ ", GOOD), "Container ready"),
                    Text.assemble(("✓ ", GOOD), "Agent environment ready"),
                    Text(),
                ]
            )
        if size.lines < 10:
            lines = [line for line in lines if line]
        if size.lines < 7:
            lines = lines[:1] if size.lines >= 5 else []
        hits = []
        labels = (f"Open {user} shell", "[L] Link Signal", "[Esc] Finish")
        for index, (action, text) in enumerate(zip(actions, labels, strict=True)):
            if index == focus:
                text = "[Enter] " + text
            label = button(text, index == focus)
            if not hits or lines[-1].cell_len + 2 + label.cell_len > size.columns:
                lines.append(Text())
            else:
                lines[-1].append("  ")
            left = lines[-1].cell_len + 1
            lines[-1].append_text(label)
            hits.append((action, len(lines), left, lines[-1].cell_len))
        if len(lines) + 1 < size.lines:
            hint = "Tab / Shift-Tab to focus"
            if mouse_enabled():
                hint = "Click or use Tab / Shift-Tab"
            lines.append(Text(hint))
        draw_frame(console, lines, size)
        event = read_frame_event(fd, size, text=True)
        if event in ("next", "right"):
            focus = (focus + 1) % len(actions)
        elif event in ("previous", "left"):
            focus = (focus - 1) % len(actions)
        elif event in ("activate", TypedText(" ")):
            return actions[focus]
        if event in ("cancel", TypedText("q")):
            return "finish"
        if event in (TypedText("l"), TypedText("L")):
            return "signal"
        if isinstance(event, Click):
            for action, row, left, right in hits:
                if event.y == row and left <= event.x <= right:
                    return action


def _show_setup_error(
    error: ProvisionError,
    host_key_console: Path | None,
    *,
    visual: bool,
) -> None:
    record = error.record
    hetzner = record.backend == "hetzner"
    outcome = "paused" if error.interrupted else "failed"
    typer.echo(f"Setup {outcome} for {record.name}: {error}", err=True)
    if not visual:
        typer.echo(f"Record: {record.path}", err=True)
        if record.provider_id is not None:
            label = "Hetzner server" if hetzner else "Docker container"
            typer.echo(f"{label}: {record.provider_id}", err=True)
    if not hetzner:
        typer.echo(_setup_action(record), err=True)
        return

    allocation = record.hetzner
    assert allocation is not None
    if visual or error.interrupted:
        if record.provider_id is not None:
            billing = "Hetzner allocation is billable while it exists."
        elif allocation.purchase_state == "applying":
            billing = "Allocation unconfirmed. Resources may already be billable."
        else:
            billing = "No server allocation recorded."
        typer.echo(f"Billing: {billing}", err=True)
    verified = last_verified_hetzner_step(record)
    if verified or error.interrupted:
        typer.echo(f"Last verified: {verified or 'No allocation verified'}", err=True)
    if error.interrupted and record.provider_id is not None:
        if record.step == "allocated":
            if allocation.first_boot_detail:
                typer.echo(
                    f"Last observed first boot: {allocation.first_boot_detail}",
                    err=True,
                )
            typer.echo(
                "Cloud-init and Ubuntu security updates run on the guest "
                "independently of ASB.",
                err=True,
            )
        elif record.step == "baseline":
            typer.echo("Resume to continue agent furnishing and checks.", err=True)

    diagnostic = error.diagnostic or setup_diagnostic(record)
    if diagnostic:
        typer.echo(diagnostic, err=True)
        if host_key_console is not None:
            option = shlex.join(("--host-key-console", str(host_key_console)))
            typer.echo(f"Verify the evidence supplied with {option}.", err=True)
    else:
        command = resume_command(record, host_key_console)
        typer.echo(f"Resume with: {command}", err=True)


Selector = Annotated[
    str | None,
    typer.Argument(help="Machine name or ID.", autocompletion=name_choices),
]
VerboseSetup = Annotated[
    bool, typer.Option("-v", "--verbose", help="Show detailed setup output.")
]
HostKeyConsole = Annotated[
    Path | None,
    typer.Option(help="Require the host key to match this Hetzner console banner."),
]


# Typer requires a value for string options. A NUL cannot occur in argv.
_PICK_SETUP = "\0"


class _CreateCommand(HelpCommand):
    def parse_args(self, ctx: typer.Context, args: list[str]) -> list[str]:
        if not ctx.resilient_parsing:
            for index, arg in enumerate(args):
                if arg == "-rv":
                    raise typer.BadParameter("Use -r -v to resume with verbose output.")
                if arg in ("-r", "--resume") and (
                    index + 1 == len(args) or args[index + 1].startswith("-")
                ):
                    args.insert(index + 1, _PICK_SETUP)
        return super().parse_args(ctx, args)


def _pick_setup(
    ctx: typer.Context, inventory: Inventory, host_key_console: Path | None
) -> MachineRecord | None:
    def load():
        choices = []
        errors = []
        for record in inventory.records(errors=errors):
            if record.setup_complete and not record.reboot_pending:
                continue
            if record.hetzner:
                blocked = setup_diagnostic(record)
                if record.setup_complete and blocked:
                    blocked = f"Reboot pending. {blocked}"
                if blocked:
                    choices.append(MachineChoice(record, unavailable=blocked))
                    continue
                verified = last_verified_hetzner_step(record)
            elif host_key_console is not None:
                choices.append(
                    MachineChoice(
                        record,
                        unavailable="--host-key-console applies to Hetzner machines.",
                    )
                )
                continue
            else:
                verified = {
                    "allocated": "Docker container",
                    "packages": "Ubuntu packages",
                    "baseline": "Agent environment",
                }.get(record.step)
            detail = f"Last verified: {verified or 'No allocation verified'}"
            choices.append(MachineChoice(record, detail))
        choices.extend(
            MachineChoice(None, unavailable=error, failed=True) for error in errors
        )
        return choices

    picker = ctx.meta.setdefault(
        "asb.setup_picker", MachinePicker("Resume machine setup", "Resume")
    )
    choices = load()
    if all(row.unavailable for row in choices):
        typer.echo("No unfinished setup can continue.")
        for row in choices:
            typer.echo(f"  {row.label}")
        typer.echo(f"Inspect recorded machines with: {_command(ctx, 'status')}")
        typer.echo(f"Create a machine with: {_command(ctx, 'create')}")
        return None
    selected = picker.pick(
        inventory, load, initial=choices, recheck=inventory.require_unchanged
    )
    if selected is None:
        typer.echo("Cancelled.")
        raise BackToMenu
    return selected


def resume_setup(
    ctx: typer.Context,
    selector: Selector = None,
    verbose: VerboseSetup = False,
    host_key_console: HostKeyConsole = None,
) -> None:
    """Resume machine setup by name or ID.

    Omit the target in a terminal to choose an unfinished setup.
    """
    create(
        ctx,
        resume=selector if selector is not None else _PICK_SETUP,
        verbose=verbose,
        host_key_console=host_key_console,
    )


@machine_app.command("create", cls=_CreateCommand)
def create(
    ctx: typer.Context,
    name: Annotated[
        str | None, typer.Option("-n", "--name", help="Name for the new machine.")
    ] = None,
    backend: Annotated[
        Backend | None, typer.Option("-b", "--backend", help="Machine backend.")
    ] = None,
    verbose: VerboseSetup = False,
    ssh_key: Annotated[
        Path | None,
        typer.Option(help="Use this Hetzner SSH public key instead of choosing one."),
    ] = None,
    host_key_console: HostKeyConsole = None,
    public_ipv4: Annotated[
        bool | None,
        typer.Option("--public-ipv4/--no-public-ipv4", help="Hetzner public IPv4."),
    ] = None,
    public_ipv6: Annotated[
        bool | None,
        typer.Option("--public-ipv6/--no-public-ipv6", help="Hetzner public IPv6."),
    ] = None,
    resume: Annotated[
        str | None,
        typer.Option(
            "-r",
            "--resume",
            metavar="[NAME_OR_ID]",
            help="Choose an unfinished setup in a terminal or recheck a target.",
            autocompletion=name_choices,
        ),
    ] = None,
    resume_id: Annotated[
        str | None,
        typer.Option(
            "--resume-id",
            help="Resume by exact ASB ID if a name is ambiguous.",
            autocompletion=_id_choices,
        ),
    ] = None,
) -> None:
    """Create and verify a machine, or resume its setup.

    When guided setup completes in an interactive screen, choose to open
    the agent shell, link Signal or finish. A text-only terminal prints
    both commands.
    Use -r -v to choose an unfinished setup with verbose output.
    Press Ctrl+C during setup to pause.
    """
    if resume is not None and resume_id is not None:
        raise typer.BadParameter("Use either --resume or --resume-id.")
    if resume_id is not None:
        resume = resume_id
    if host_key_console is not None and resume is None:
        raise typer.BadParameter("Use --host-key-console when resuming setup.")
    incomplete = name is None or backend is None
    terminal = _terminal()
    guided = resume is None and incomplete and terminal
    if resume is not None:
        creation_options = {
            "--name": name,
            "--backend": backend,
            "--ssh-key": ssh_key,
            "--public-ipv4" if public_ipv4 else "--no-public-ipv4": public_ipv4,
            "--public-ipv6" if public_ipv6 else "--no-public-ipv6": public_ipv6,
        }
        for option, value in creation_options.items():
            if value is not None:
                raise typer.BadParameter(f"Cannot use {option} when resuming setup.")
        if resume == _PICK_SETUP and not terminal:
            raise typer.BadParameter("Provide a machine name or ID outside a terminal.")
    elif incomplete and not guided:
        typer.echo(
            "Provide --name and --backend to create a machine in a script.", err=True
        )
        example = _command(ctx, "create", "--backend", "docker", "--name", "sandbox")
        typer.echo(f"Example: {example}", err=True)
        raise typer.Exit(2)

    if name is not None:
        _new_name(name)

    with _report_error(), ExitStack() as screen:
        inventory = Inventory.discover(ctx.obj)
        visual = supports_interactive_screen()
        selected = None
        if resume == _PICK_SETUP:
            selected = _pick_setup(ctx, inventory, host_key_console)
            if selected is None:
                return
            resume = selected.name
        elif terminal and resume is not None and resume_id is None:
            selected, _ = resolve_target(inventory, resume, "Resume machine setup")
            resume = selected.name
        elif visual and resume_id is not None:
            selected = inventory.resolve(resume_id, stable_id_only=True)
        elif visual:
            visual = guided or backend == Backend.hetzner
        try:
            if visual:
                screen.enter_context(interactive_screen())
            if resume is not None:
                if not visual:
                    typer.echo(f"Resuming setup for {resume}.", err=True)
                name_to_show = selected.name if selected is not None else resume
                provider = selected.backend.capitalize() if selected else "Hetzner"
                if selected is not None:
                    _set_resume_choices(selected)
                title = f"Setting up {provider} machine · {name_to_show}"
                with setup_display(verbose, screen_title=title) as progress:
                    record = resume_machine(
                        inventory,
                        selected if selected is not None else resume,
                        progress,
                        host_key_console=host_key_console,
                        stable_id_only=resume_id is not None,
                    )
            else:
                record = _create_new(
                    ctx,
                    inventory,
                    backend,
                    name,
                    guided=guided,
                    terminal=terminal,
                    visual=visual,
                    ssh_key=ssh_key,
                    network=PublicNetwork(
                        public_ipv4 is not False, public_ipv6 is not False
                    ),
                    verbose=verbose,
                )
            if record is None:
                return
            if record.backend == "hetzner" and (
                not record.setup_complete or assess(record).readiness != "ready"
            ):
                raise ProvisionError(record, "Guest readiness could not be verified.")
        except (CancelCreation, KeyboardInterrupt) as error:
            if isinstance(error, KeyboardInterrupt) and current_screen_fd() is None:
                raise
            screen.close()
            typer.echo("Cancelled.")
            raise BackToMenu from error
        except ProvisionError as error:
            screen.close()
            _show_setup_error(error, host_key_console, visual=visual)
            raise typer.Exit(1) from error
        open_shell = visual and _show_setup_ready(record, screen)
        screen.close()
        if visual:
            typer.echo(_setup_result(record))
            if open_shell:
                raise typer.Exit(
                    _open_machine_shell(record, start=False, terminal=True)
                )
        elif record.backend == "hetzner":
            if terminal:
                typer.echo(f"{record.name} · Host ready · Agent environment ready")
                command = recovery_command(record, "shell")
                typer.echo(f"Enter it with: {command}")
            else:
                show_allocation(record)
        else:
            _ready(record)
        if terminal and not visual:
            typer.echo(f"Link Signal with: {recovery_command(record, 'signal-link')}")


_DOCKER_STATES = {"exited": "Stopped", "dead": "Dead", "missing": "Missing"}
_NO_MACHINES = "No machines in this project."


def _empty_inventory(ctx: typer.Context) -> None:
    typer.echo(_NO_MACHINES)
    typer.echo(f"Create one with: {_command(ctx, 'create')}")
    try:
        if pending_cleanup(Inventory.discover(ctx.obj)):
            typer.echo(f"Review reminders with {_command(ctx, 'signal-cleanup')}")
    except MachineError as error:
        typer.echo(f"Cannot check Signal reminders. {error}", err=True)


@machine_app.command("ls", cls=HelpCommand)
def list_machines(
    ctx: typer.Context,
    ids: Annotated[
        bool,
        typer.Option(
            "-i",
            "--ids",
            help="Print names and stable ASB IDs without contacting providers.",
        ),
    ] = False,
) -> None:
    """List machines, provider state and recorded readiness."""
    with _report_error():
        inventory = Inventory.discover(ctx.obj)
        records = inventory.records()
    if ids:
        for record in records:
            typer.echo(f"{record.name}\t{record.id}")
        return
    if not records:
        _empty_inventory(ctx)
        return
    visual = supports_interactive_screen()
    rows = []
    label = "Checking machine power states…"
    with ExitStack() as waits:
        waits.enter_context(waiting(label))
        for record in records:
            try:
                observed = observe_machine(record)
            except MachineError as error:
                observed = "unavailable"
                waits.close()
                typer.echo(f"{record.name}: {error}", err=True)
                waits.enter_context(waiting(label))
            if observed == "missing" and record.step == "intent":
                observed = "pending"
            state = _DOCKER_STATES.get(observed, observed.capitalize())
            rows.append((record, state, assess(record)))
    if visual:
        show_machines(rows, _command(ctx, "ls", "--ids"))
        return

    table = Table(box=None, pad_edge=False)
    has_hetzner = any(record.backend == "hetzner" for record in records)
    table.add_column("NAME")
    table.add_column("ID", no_wrap=True)
    table.add_column("BACKEND")
    table.add_column("STATE")
    table.add_column("RECORDED SETUP")
    table.add_column("LAST CHECK" if has_hetzner else "LAST READINESS CHECK")
    if has_hetzner:
        table.add_column("LAST SUCCESSFUL CHECK", no_wrap=True)
    for record, state, assessment in rows:
        columns = [record.name, record.id, record.backend.capitalize(), state]
        setup = assessment.saved_setup if record.hetzner else assessment.setup_label
        if assessment.reboot_pending and assessment.complete:
            setup += "\nReboot pending"
        columns.append(setup)
        columns.append(assessment.last_check)
        if record.backend == "hetzner":
            columns.append(record.last_hetzner_success_at or "Pending")
        table.add_row(*columns)
    Console(highlight=False, markup=False).print(table)


def _script_target(
    ctx: typer.Context,
    command: str,
    candidates: list[MachineRecord],
    *,
    inventory: Inventory,
    options: tuple[str, ...] = (),
) -> MachineRecord:
    if len(candidates) == 1:
        return candidates[0]
    selector = inventory.display_selector(candidates[0])
    example = _command(ctx, command, selector, *options)
    typer.echo(f"Choose a machine by name or ID. Example: {example}", err=True)
    raise typer.Exit(2)


def _access_choice(
    record: MachineRecord,
    *,
    admin: bool,
    interactive: bool,
    check_running: Callable[[MachineRecord], str] | None,
) -> MachineChoice:
    try:
        state = observe_machine(record)
        if state == "running" and check_running:
            if reason := check_running(record):
                return MachineChoice(record, unavailable=reason)
        elif interactive and record.backend == "hetzner" and state == "running":
            verify_hetzner_login(record, admin=admin)
    except GuestSSHIdentityError as error:
        return MachineChoice(
            record, unavailable=f"{error} {SSH_IDENTITY_RECOVERY}", failed=True
        )
    except GuestSSHError as error:
        return MachineChoice(record, unavailable=f"{error} {SSH_RECOVERY}", failed=True)
    except MachineError as error:
        return MachineChoice(record, unavailable=str(error), failed=True)
    if state == "running":
        return MachineChoice(record, "Running")
    if state == "exited" or (interactive and state in ("created", "off")):
        return MachineChoice(record, "Stopped")
    return MachineChoice(record, unavailable=state.capitalize())


def access_choices(
    inventory: Inventory,
    *,
    terminal: bool,
    eligible: Callable[[MachineRecord], bool],
    admin: bool = False,
    check_running: Callable[[MachineRecord], str] | None = None,
) -> list[MachineChoice]:
    errors = []
    with waiting("Checking machine access…"):
        choices = [
            _access_choice(
                record, admin=admin, interactive=terminal, check_running=check_running
            )
            if eligible(record)
            else MachineChoice(
                record, unavailable=f"Needs setup · {record.setup_detail}"
            )
            for record in inventory.records(errors=errors if terminal else None)
        ]
    choices.extend(
        MachineChoice(None, unavailable=error, failed=True) for error in errors
    )
    return choices


def _choose_access(
    ctx: typer.Context,
    inventory: Inventory,
    *,
    require_setup: bool = False,
    check_running: Callable[[MachineRecord], str] | None = None,
    admin: bool = False,
    start: bool = False,
    picker: MachinePicker,
) -> MachineRecord:
    terminal = _terminal()

    def load():
        return access_choices(
            inventory,
            terminal=terminal,
            eligible=lambda record: (
                record.shell_allowed and (not require_setup or record.setup_complete)
            ),
            admin=admin,
            check_running=check_running,
        )

    choices = load()
    if not choices:
        raise MachineError(f"{_NO_MACHINES} Create one with: {_command(ctx, 'create')}")
    if not terminal:
        candidates = [row.record for row in choices if not row.unavailable]
        failed = [row.record.name for row in choices if row.failed]
        if failed:
            raise MachineError(
                f"Could not check {', '.join(failed)}. Specify the machine to open."
            )
        if not candidates:
            if len(choices) == 1 and not choices[0].record.shell_allowed:
                return choices[0].record
            raise MachineError(
                f"No machine is ready to enter. Run '{_command(ctx, 'ls')}'."
            )
        options = ("--admin",) if admin else ()
        return _script_target(
            ctx,
            "shell",
            candidates,
            inventory=inventory,
            options=("--start", *options) if start else options,
        )
    record = picker.pick(
        inventory,
        load,
        allow_sole=picker.selected_id is None,
        recheck=inventory.require_unchanged,
        initial=choices,
    )
    if record is None:
        typer.echo("Cancelled.")
        raise BackToMenu
    return record


def _confirm_text_deletion(question: str) -> bool:
    discard_terminal_input()
    return typer.confirm(question, default=False)


def _delete_hetzner(
    inventory: Inventory,
    deletion: HetznerDeletionPlan,
    *,
    preview: bool,
    yes: bool,
) -> str | None:
    typer.echo(f"Delete {deletion.name} · ASB ID {deletion.machine_id}")
    typer.echo(f"  Project     {deletion.root}")
    typer.echo(f"  Inventory   {deletion.root / '.asb'} · {deletion.inventory_id}")
    typer.echo(f"  OpenTofu    {deletion.directory}")
    typer.echo(
        f"  Server      {deletion.server_id or 'none'} · {deletion.server_state}"
    )
    firewall_state = "present" if deletion.firewall_present else "missing"
    typer.echo(f"  Firewall    {deletion.firewall_id or 'none'} · {firewall_state}")
    for ip in deletion.primary_ips:
        typer.echo(f"  Primary {ip.family.upper()}  {ip.native_id} · {ip.state}")
    if deletion.requires_destroy:
        typer.echo(
            "  Impact      Permanently deletes the machine-managed resources. "
            "Deleting the server erases its disk, machine files, and Hetzner Backups."
        )
    else:
        typer.echo(
            "  Impact      Removes the local machine state after verifying cleanup."
        )
    if preview:
        typer.echo("Preview only. A later delete resolves and checks its target again.")
        typer.echo(f"To delete, run {recovery_command(deletion, 'delete', '--yes')}")
        return
    action = "Permanently delete" if deletion.requires_destroy else "Finish cleanup for"
    if not yes and not _confirm_text_deletion(
        f"{action} {deletion.name} ({deletion.machine_id}) on Hetzner Cloud?"
    ):
        return "Cancelled."
    return _apply_deletion(inventory, deletion)


def _allocation_recovery(error: UncertainAllocationError) -> str:
    return f"{error}\nRecover with: {resume_command(error.record)}"


def _apply_deletion(
    inventory: Inventory,
    deletion: DeletionPlan | HetznerDeletionPlan,
    *,
    visual: bool = False,
) -> str:
    try:
        delete_machine(inventory, deletion)
    except DeletionImpactChanged:
        raise
    except UncertainAllocationError as error:
        raise MachineError(_allocation_recovery(error)) from error
    except MachineError as error:
        if isinstance(deletion, DeletionPlan):
            raise
        command = recovery_command(deletion, "delete")
        raise MachineError(
            f"{error}\nRecord preserved. Retry with: {command}"
        ) from error
    destroyed = (
        deletion.requires_destroy
        if isinstance(deletion, HetznerDeletionPlan)
        else deletion.state != "missing"
    )
    result = "Deleted" if destroyed else "Removed the inventory record for"
    suffix = "" if visual else f" ({deletion.machine_id})"
    message = f"{result} {deletion.name}{suffix}."
    target = QualifiedMachineID(deletion.inventory_id, deletion.machine_id)
    return message + _signal_reminder(inventory, target, deletion.name)


def _signal_reminder(
    inventory: Inventory, target: QualifiedMachineID | str, name: str | None = None
) -> str:
    try:
        link = saved_link(inventory.root, target, name)
    except MachineError as error:
        return f"\n{error} Check Linked devices on the bot phone."
    if link is None:
        return ""
    command = asb_command("machine", "--project", str(inventory.root), "signal-cleanup")
    return f"\n{_removal_steps(link)}\nReview reminders with {command}"


def _pick_permanent_deletion(inventory: Inventory) -> None:
    plans: dict[str, DeletionPlan | HetznerDeletionPlan] = {}

    def load():
        plans.clear()
        errors = []
        choices = []
        with waiting("Checking ownership and resources…"):
            for record in inventory.records(errors=errors):
                try:
                    plan = plan_record_deletion(inventory, record)
                except UncertainAllocationError as error:
                    reason = _allocation_recovery(error).replace("\n", " ")
                    choices.append(
                        MachineChoice(record, unavailable=reason, failed=True)
                    )
                    continue
                except MachineError as error:
                    choices.append(
                        MachineChoice(record, unavailable=str(error), failed=True)
                    )
                    continue
                if isinstance(plan, DeletionPlan):
                    if plan.state == "paused":
                        choices.append(
                            MachineChoice(
                                record, unavailable="Unpause the container first."
                            )
                        )
                        continue
                    state = plan.state
                else:
                    state = plan.server_state
                plans[record.id] = plan
                choices.append(MachineChoice(record, f"{state} · {record.id}"))
        choices.extend(
            MachineChoice(None, unavailable=error, failed=True) for error in errors
        )
        return choices

    choices = load()
    if not choices:
        typer.echo(_NO_MACHINES)
        return
    picker = MachinePicker(
        "Select a machine to delete", "Delete permanently", destructive=True
    )
    while True:
        chosen = picker.pick(
            inventory,
            load,
            initial=choices,
            changed=choices is None,
            recheck=partial(recheck_deletion_target, inventory),
        )
        if chosen is None:
            typer.echo("Cancelled.")
            return
        try:
            result = _apply_deletion(inventory, plans[chosen.id])
        except DeletionImpactChanged:
            choices = None
            continue
        typer.echo(result)
        return


@machine_app.command(cls=HelpCommand)
def delete(
    ctx: typer.Context,
    selector: Selector = None,
    plan: Annotated[
        bool, typer.Option("--plan", help="Preview deletion without changing anything.")
    ] = False,
    yes: Annotated[
        bool,
        typer.Option(
            "-y", "--yes", help="Skip review with a stable ASB ID or a terminal choice."
        ),
    ] = False,
) -> None:
    """Permanently delete a machine and its files.

    Run asb rm to review a machine before deleting it.
    With asb rm -y, your choice authorizes deletion.
    In scripts, pass a stable ASB ID with --yes.
    Check Signal reminders later with asb machine signal-cleanup.
    """
    if selector is None and not plan and not yes:
        return deletion_task(ctx).run()
    _delete(ctx, selector, plan=plan, yes=yes)


class _BackToMachinePicker(Exception):
    """The operator backed out of the selected machine's review."""


def deletion_task(ctx: typer.Context) -> Task:
    picker = MachinePicker("Select a machine to delete", "Review")

    def run() -> None:
        while True:
            try:
                _delete(ctx, None, plan=False, yes=False, review_picker=picker)
                return
            except _BackToMachinePicker:
                continue

    return Task("Review deletion", "asb rm", run)


def _delete(
    ctx: typer.Context,
    selector: str | None,
    *,
    plan: bool,
    yes: bool,
    review_picker: MachinePicker | None = None,
) -> None:
    if plan and yes:
        raise typer.BadParameter("Use --plan by itself to preview deletion.")
    requires_id = (
        "--yes requires the stable ASB ID shown by 'machine ls --ids' or --plan. "
        "Names can be reused."
    )
    if yes and not _terminal() and not is_machine_id(selector or ""):
        raise typer.BadParameter(requires_id)
    if selector is None and not _terminal():
        raise typer.BadParameter("Provide a machine name or ID outside a terminal.")
    if not plan and not yes and not _terminal():
        typer.echo(
            "Deletion needs confirmation in a terminal. "
            "Use --plan to preview, then delete the stable ASB ID with --yes.",
            err=True,
        )
        raise typer.Exit(2)
    with _report_error(), ExitStack() as screen:
        inventory = Inventory.discover(ctx.obj)
        if yes and selector is None:
            _pick_permanent_deletion(inventory)
            return
        correction = None
        if selector is not None and not is_machine_id(selector):
            correction = _suggest_correction(
                inventory,
                selector,
                "Preview deletion" if plan else "Review deletion",
                recheck=partial(recheck_deletion_target, inventory),
            )
            if correction is not None:
                yes = False
            elif yes:
                raise typer.BadParameter(requires_id)
        visual = not plan and not yes and supports_interactive_screen()
        fd = screen.enter_context(interactive_screen()) if visual else None
        picked = selector is None
        chosen = None
        if selector is None:
            records = inventory.records()
            if not records:
                screen.close()
                typer.echo(_NO_MACHINES)
                return
            if len(records) == 1:
                selector = records[0].qualified_id
            else:
                picker = review_picker or MachinePicker(
                    "Select a machine to delete", "Preview" if plan else "Review"
                )
                chosen = picker.pick(
                    inventory,
                    lambda: [MachineChoice(item) for item in inventory.records()],
                    recheck=partial(recheck_deletion_target, inventory),
                )
                if chosen is None:
                    screen.close()
                    typer.echo("Cancelled.")
                    raise BackToMenu
                selector = chosen.qualified_id
        if visual:
            draw_frame(
                Console(),
                [
                    heading("Review deletion"),
                    Text(),
                    Text("Checking ownership and resources…"),
                ],
                output_size(),
            )
        try:
            deletion = (
                plan_record_deletion(inventory, correction)
                if correction is not None
                else plan_deletion(inventory, selector, stable_id_only=yes or picked)
            )
        except UncertainAllocationError as error:
            raise MachineError(_allocation_recovery(error)) from error
        if deletion is None:
            screen.close()
            inventory_path = inventory.root / ".asb"
            typer.echo(
                f"ASB machine {selector} is already absent from {inventory_path}."
            )
            if not plan and (reminder := _signal_reminder(inventory, selector)):
                typer.echo(reminder.lstrip())
            return
        result = _review_deletion(
            inventory,
            screen,
            fd,
            deletion,
            plan=plan,
            yes=yes,
            can_go_back=chosen is not None,
        )
        if result:
            typer.echo(result)


def _review_deletion(
    inventory: Inventory,
    screen: ExitStack,
    fd: int | None,
    deletion: DeletionPlan | HetznerDeletionPlan,
    *,
    plan: bool,
    yes: bool,
    can_go_back: bool = False,
) -> str | None:
    if fd is not None:
        if isinstance(deletion, DeletionPlan) and deletion.state == "paused":
            screen.close()
        else:
            approved = review_deletion(deletion, fd, can_go_back=can_go_back)
            if not approved:
                screen.close()
                if approved is None and can_go_back:
                    raise _BackToMachinePicker
                typer.echo("Cancelled.")
                raise BackToMenu
            draw_frame(
                Console(),
                [
                    heading(deletion.name),
                    Text(),
                    Text("Applying and verifying cleanup…"),
                ],
                output_size(),
            )
            result = _apply_deletion(inventory, deletion, visual=True)
            screen.close()
            return result
    if isinstance(deletion, HetznerDeletionPlan):
        return _delete_hetzner(inventory, deletion, preview=plan, yes=yes)
    missing = deletion.state == "missing"
    action = "Remove the inventory record for" if missing else "Permanently delete"
    typer.echo(f"Delete {deletion.name} · ASB ID {deletion.machine_id}")
    typer.echo(f"  Project     {deletion.root}")
    typer.echo(f"  Inventory   {deletion.root / '.asb'} · {deletion.inventory_id}")
    typer.echo(f"  Docker      {deletion.target.context} · {deletion.target.endpoint}")
    typer.echo(f"  Engine      {deletion.target.daemon_id}")
    typer.echo(f"  Container   {deletion.native_id}")
    typer.echo(f"  State       {deletion.state}")
    if missing:
        typer.echo(
            "  Impact      Removes the inventory record for the missing container."
        )
    else:
        typer.echo(
            "  Impact      Permanently removes the container writable layer and "
            "all files inside it, including the agent home directory."
        )
        typer.echo("              Attached volumes and host bind-mounted files remain.")
        typer.echo(
            "              A running container gets 10 seconds to stop, "
            "then Docker terminates it."
        )
    if deletion.state == "paused":
        command = shlex.join(
            (
                "docker",
                "--context",
                deletion.target.context,
                "container",
                "unpause",
                deletion.native_id,
            )
        )
        hint = f"Unpause this container before deleting it.\nRun {command}"
        if plan:
            typer.echo(f"Preview only. {hint}")
            return
        raise MachineError(f"Container is paused. Record preserved.\n{hint}")
    if plan:
        typer.echo("Preview only. A later delete resolves and checks its target again.")
        command = recovery_command(deletion, "delete", "--yes")
        typer.echo(f"To delete, run {command}")
        return
    if not yes and not _confirm_text_deletion(
        f"{action} {deletion.name} ({deletion.machine_id}), "
        f"Docker container {deletion.native_id} on {deletion.target.context}?"
    ):
        return "Cancelled."
    return _apply_deletion(inventory, deletion)


def _choose_diagnostic(
    ctx: typer.Context, inventory: Inventory, command: str, *, json_output: bool = False
) -> MachineRecord | None:
    picker = (
        MachinePicker("Inspect a machine", "Inspect")
        if command == "status"
        else MachinePicker("Check a machine", "Check")
    )

    def load():
        errors = []
        choices = [
            MachineChoice(
                record,
                assess(record).last_check
                if record.setup_complete
                else f"Incomplete ({record.step})",
            )
            for record in inventory.records(errors=errors)
        ]
        choices.extend(
            MachineChoice(None, unavailable=error, failed=True) for error in errors
        )
        return choices

    choices = load()
    if not choices:
        if command == "doctor":
            command = _command(ctx, "create")
            raise MachineError(f"{_NO_MACHINES} Create one with: {command}")
        _empty_inventory(ctx)
        return None
    if (
        json_output
        and not sys.stderr.isatty()
        and (len(choices) > 1 or choices[0].failed)
    ):
        raise typer.BadParameter(
            "Provide a machine name or ID when stderr is redirected."
        )
    record = picker.pick(inventory, load, allow_sole=True, initial=choices)
    if record is None:
        typer.echo("Cancelled.")
    return record


@machine_app.command(cls=HelpCommand)
def status(
    ctx: typer.Context,
    selector: Selector = None,
    json_output: Annotated[
        bool, typer.Option("-j", "--json", help="Print machine status as JSON.")
    ] = False,
    details: Annotated[
        bool,
        typer.Option(
            "-d", "--details", help="Include IDs, local times and infrastructure."
        ),
    ] = False,
) -> None:
    """Show provider state, setup, readiness, gateway and local model health.

    Omit the name or ID in a terminal to select from the inventory.
    """
    with _report_error():
        if selector is None and not (
            _terminal() or (json_output and sys.stdin.isatty() and sys.stderr.isatty())
        ):
            raise typer.BadParameter("Provide a machine name or ID outside a terminal.")
        inventory = Inventory.discover(ctx.obj)
        if selector is None:
            with redirect_stdout(sys.stderr) if json_output else nullcontext():
                record = _choose_diagnostic(
                    ctx, inventory, "status", json_output=json_output
                )
                if record is None:
                    return
        else:
            with redirect_stdout(sys.stderr) if json_output else nullcontext():
                record, _ = resolve_target(inventory, selector, "Inspect a machine")
        if not json_output and (sys.stdout.isatty() or details):
            show_status(
                record,
                details=details,
                ambiguous=inventory.display_selector(record) != record.name,
            )
            return
        result = observe_status(record)
        runtime = gateway_status(record, result.state)
        model = model_status(record, runtime)
    if json_output:
        gateway = {
            "installed": runtime.installed,
            "version": runtime.version,
            "gateway": runtime.gateway,
            "detail": runtime.detail,
        }
        typer.echo(
            json.dumps(
                {**asdict(result), "openclaw": gateway, "local_model": asdict(model)},
                indent=2,
            )
        )
        return
    state = _DOCKER_STATES.get(result.state, result.state.capitalize())
    assessment = assess(record)
    setup = (
        f"{'Completed' if assessment.complete else 'Incomplete'} ({result.setup_step})"
    )
    readiness = assessment.last_check
    if assessment.checked_at:
        readiness += f" · {assessment.checked_at}"
    for label, value in (
        ("Machine", result.name),
        ("Machine ID", result.id),
        ("Backend", result.backend.capitalize()),
        *([("Context", result.context)] if result.backend == "docker" else []),
        (
            "Hetzner server ID"
            if result.backend == "hetzner"
            else "Docker container ID",
            result.provider_id,
        ),
        ("State", state),
        ("Setup", setup),
        ("Last readiness check", readiness),
    ):
        typer.echo(f"{label:<22}{value}")
    if record.backend == "hetzner":
        last_success = record.last_hetzner_success_at or "Pending"
        typer.echo(f"{'Last successful check':<22}{last_success}")
    installation = {None: "Unknown", False: "Not installed", True: "Installed"}
    typer.echo(
        f"OpenClaw              {runtime.version or installation[runtime.installed]}"
    )
    if runtime.installed is not False:
        typer.echo(
            f"Gateway               {runtime.gateway.capitalize()} · {runtime.detail}"
        )
    if assessment.detail:
        typer.echo(f"{'Setup detail':<22}{assessment.detail}")
    typer.echo(f"Local model           {model_summary(model)}")
    if action := next_step(record, result, runtime) or model_guidance(record, model):
        typer.echo(action)


def _check_reboot(record: MachineRecord) -> None:
    if record.setup_complete and record.reboot_pending:
        raise MachineError(_setup_action(record))


def _prepare_terminal_handoff(stop: Callable[[], None] | None) -> None:
    if stop:
        stop()
    discard_terminal_input()


def _open_machine_shell(
    record: MachineRecord, *, start: bool, terminal: bool, admin: bool = False
) -> int:
    try:
        with waiting(f"Connecting to {record.name}…") as stop, preserve_terminal():
            return machine_shell(
                record,
                start=start,
                terminal=terminal,
                admin=admin,
                handoff=partial(_prepare_terminal_handoff, stop),
            )
    except GuestSSHIdentityError as error:
        raise MachineError(f"{error}\n{SSH_IDENTITY_RECOVERY}") from error
    except GuestSSHError as error:
        raise MachineError(f"{error}\n{SSH_RECOVERY}") from error


def confirm_machine_start(question: str, action: str) -> bool:
    if supports_interactive_screen():
        return (
            choose_menu(question, (action, "Cancel"), selected=1, cancel_label="Cancel")
            == 0
        )
    discard_terminal_input()
    return typer.confirm(question, default=False)


def _authorize_start(
    record: MachineRecord,
    *,
    command: str,
    start: bool,
    admin: bool = False,
) -> bool:
    if start:
        return True
    with waiting(f"Checking power for {record.name}…"):
        state = observe_machine(record)
    if state not in ("exited", "created", "off"):
        return False
    if not _terminal():
        options = ("--admin",) if admin else ()
        retry = recovery_command(record, command, "--start", *options)
        raise MachineError(f"{record.name} is stopped. To start it, run: {retry}")
    intent = "open an admin shell" if admin else "open a shell"
    if command == "codex-login":
        intent = "sign in to Codex"
    elif command == "signal-link":
        intent = "link Signal"
    if not confirm_machine_start(
        f"Start {record.name} and {intent}?", "Start and connect"
    ):
        typer.echo("Cancelled.")
        raise BackToMenu
    return True


def _access_picker(*, login: bool, admin: bool = False) -> MachinePicker:
    if login:
        return MachinePicker("Sign in to Codex", "Sign in")
    return MachinePicker("Open admin shell" if admin else "Open agent shell", "Open")


def _pick_and_connect(
    ctx: typer.Context,
    inventory: Inventory,
    picker: MachinePicker,
    *,
    login: bool = False,
    admin: bool = False,
    start: bool = False,
) -> int:
    while True:
        record = _choose_access(
            ctx, inventory, require_setup=login, admin=admin, start=start, picker=picker
        )
        try:
            return _access(record, start=start, login=login, admin=admin)
        except BackToMenu:
            if picker.selected_id is None:
                raise


def access_task(ctx: typer.Context, *, login: bool = False) -> Task:
    picker = _access_picker(login=login)

    def run() -> None:
        with _report_error():
            code = _pick_and_connect(
                ctx, Inventory.discover(ctx.obj), picker, login=login
            )
        if code:
            action = "Codex sign-in" if login else "Shell"
            typer.echo(f"{action} exited with status {code}.", err=True)
            raise typer.Exit(code)

    return Task(picker.title, "asb m login" if login else "asb sh", run)


@machine_app.command(cls=HelpCommand)
def shell(
    ctx: typer.Context,
    selector: Selector = None,
    start: Annotated[
        bool, typer.Option("-s", "--start", help="Start a stopped machine.")
    ] = False,
    admin: Annotated[
        bool,
        typer.Option(
            "-a", "--admin", help="Sign in as Hetzner admin or Docker container root."
        ),
    ] = False,
) -> None:
    """Open an agent shell in a machine."""
    with _report_error():
        inventory = Inventory.discover(ctx.obj)
        if selector is not None:
            record, corrected = resolve_target(
                inventory, selector, "Open admin shell" if admin else "Open agent shell"
            )
            if corrected:
                start = False
            code = _access(record, start=start, admin=admin)
        else:
            picker = _access_picker(login=False, admin=admin)
            code = _pick_and_connect(ctx, inventory, picker, admin=admin, start=start)
    raise typer.Exit(code)


def _removal_steps(link: SignalLink) -> str:
    phone = "On the bot phone"
    if link.account_id is None:
        phone = "Link unconfirmed. On the phone used to scan the code"
    return (
        f"{phone}, open Signal → Settings → Linked devices.\n"
        f"Remove {link.device_name} if it is still listed."
    )


@machine_app.command("signal-cleanup", cls=HelpCommand)
def signal_cleanup(ctx: typer.Context) -> None:
    """Review Signal device reminders for deleted machines.

    In a terminal, select a device and confirm after checking the phone.
    Outside a terminal, list pending reminders without clearing them.
    """

    with _report_error():
        inventory = Inventory.discover(ctx.obj)
        reminders = pending_cleanup(inventory)
        if not reminders:
            typer.echo("No pending Signal reminders.")
            return
        if supports_interactive_screen():
            choice = choose_menu(
                "Select a Signal device to check",
                [link.device_name for link in reminders],
                cancel_label="Cancel",
            )
            if choice is None:
                return
            reminders = [reminders[choice]]
        elif _terminal():
            for index, link in enumerate(reminders, 1):
                typer.echo(f"  {index}. {link.device_name}")
            typer.echo("  0. Cancel")
            while True:
                answer = typer.prompt("Signal device", type=int)
                if answer == 0:
                    return
                if 1 <= answer <= len(reminders):
                    reminders = [reminders[answer - 1]]
                    break
        for link in reminders:
            typer.echo(QualifiedMachineID(link.inventory_id, link.machine_id))
            typer.echo(_removal_steps(link))
            if _terminal() and typer.confirm(
                "Confirm the device is absent and clear this local reminder?",
                default=False,
            ):
                confirm_cleanup(inventory, link)
                typer.echo(
                    f"You confirmed removal of {link.device_name}. "
                    "ASB did not verify removal with Signal."
                )


@machine_app.command("signal-link", cls=HelpCommand)
def signal_link(
    ctx: typer.Context,
    selector: Selector = None,
    start: Annotated[
        bool, typer.Option("-s", "--start", help="Start a stopped machine.")
    ] = False,
) -> None:
    """Link the machine to Signal with the bot phone.

    Omit the name or ID in a terminal to choose a machine.
    Scan the QR in your browser. If the page cannot open, ASB shows the
    same QR in your interactive terminal. The guest agent needs signal-cli
    with JSON-RPC support. Repeat the command to verify an existing ASB link.
    """
    with _report_error():
        if selector is None and not _terminal():
            raise typer.BadParameter("Provide a machine name or ID outside a terminal.")
        inventory = Inventory.discover(ctx.obj)
        if selector is not None:
            record, corrected = resolve_target(inventory, selector, "Link Signal")
            return _signal_link(record, start=start and not corrected)
        from asb.signal_link import signal_unavailable

        picker = MachinePicker(
            "Link Signal",
            "Link",
            empty="No machine can link Signal. Check setup and signal-cli.",
        )
        while True:
            record = _choose_access(
                ctx,
                inventory,
                picker=picker,
                require_setup=True,
                check_running=signal_unavailable,
            )
            try:
                return _signal_link(record, start=start)
            except BackToMenu:
                if picker.selected_id is None:
                    raise


def _signal_link(record: MachineRecord, *, start: bool = False) -> None:
    from asb.signal_browser import CANCELLED
    from asb.signal_channel import connect_signal
    from asb.signal_cli import link_interactively
    from asb.signal_link import SignalRetry, signal_session

    _check_reboot(record)
    if not record.setup_complete or not record.shell_allowed:
        raise MachineError(
            f"Finish setting up {record.name} first. {_setup_action(record)}"
        )
    start = _authorize_start(record, command="signal-link", start=start)
    with Inventory(record.root).locked_record(record, "link Signal on") as current:
        with waiting(f"Connecting to {current.name}…"):
            session = signal_session(current, start=start)
        try:
            link = link_interactively(current, session, _terminal())
        except SignalRetry as error:
            raise MachineError(
                f"{error}\nRetry: {recovery_command(current, 'signal-link')}"
            ) from error
        except KeyboardInterrupt:
            typer.echo(CANCELLED)
            return
        typer.echo(f"Signal device linked: {link.device_name}")
        with waiting("Connecting the Signal channel…"):
            message = connect_signal(
                current, session, link, retry=recovery_command(current, "signal-link")
            )
        typer.echo(message, err=True)


@machine_app.command("codex-login", cls=HelpCommand)
def codex_login(
    ctx: typer.Context,
    selector: Selector = None,
    start: Annotated[
        bool, typer.Option("-s", "--start", help="Start a stopped machine.")
    ] = False,
) -> None:
    """Sign in to Codex and connect OpenClaw if it has no primary model.

    OpenClaw reuses the machine's Codex login, settings, plugins and conversations.
    """
    with _report_error():
        if selector is None and not _terminal():
            raise typer.BadParameter("Provide a machine name or ID outside a terminal.")
        inventory = Inventory.discover(ctx.obj)
        if selector is not None:
            record, corrected = resolve_target(inventory, selector, "Sign in to Codex")
            if corrected:
                start = False
            code = _access(record, start=start, login=True)
        else:
            picker = _access_picker(login=True)
            code = _pick_and_connect(ctx, inventory, picker, login=True, start=start)
    raise typer.Exit(code)


def _connect_codex(record: MachineRecord) -> None:
    try:
        with Inventory(record.root).locked_record(
            record, "connect Codex to"
        ) as current:
            session = openclaw_session(current)
            if session is None:
                raise MachineError
            message = connect_codex(session, lambda line: typer.echo(line, err=True))
    except MachineError:
        message = "Signed in to Codex. Could not check OpenClaw on this machine."
    if message:
        typer.echo(message, err=True)


def _access(
    record: MachineRecord,
    *,
    start: bool,
    admin: bool = False,
    login: bool = False,
) -> int:
    _check_reboot(record)
    if login and (not record.setup_complete or not record.shell_allowed):
        action = _setup_action(record)
        raise MachineError(f"Finish furnishing {record.name} first. {action}")
    if not record.shell_allowed:
        action = _setup_action(record)
        raise MachineError(
            f"{record.name} needs setup. {record.setup_detail}\n{action}"
        )
    start = _authorize_start(
        record,
        command="codex-login" if login else "shell",
        start=start,
        admin=admin,
    )
    if not login:
        if admin:
            role = "admin" if record.backend == "hetzner" else "container root"
            typer.echo(f"Opening an admin shell on {record.name} as {role}.", err=True)
        return _open_machine_shell(
            record, start=start, terminal=_terminal(), admin=admin
        )
    codex = "/home/agent/.local/bin/codex" if record.backend == "hetzner" else "codex"
    target = MachineChoice(record).label
    typer.echo(f"Sign in to Codex as {record.shell_user} on {target}", err=True)
    try:
        with waiting(f"Connecting to {record.name}…") as stop, preserve_terminal():
            code = run_machine_command(
                record,
                (codex, "login", "--device-auth"),
                start=start,
                terminal=_terminal(),
                run=terminal_runner(partial(_prepare_terminal_handoff, stop)),
            )
        if code == 0 and record.openclaw_interface_allowed:
            _connect_codex(record)
        return code
    except GuestSSHIdentityError as error:
        raise MachineError(f"{error}\n{SSH_IDENTITY_RECOVERY}") from error
    except GuestSSHError as error:
        raise MachineError(f"{error}\n{SSH_RECOVERY}") from error


@machine_app.command(cls=HelpCommand)
def doctor(
    ctx: typer.Context,
    selector: Selector = None,
    *,
    last: Annotated[
        bool, typer.Option("--last", help="Read the latest diagnosis offline.")
    ] = False,
    as_json: Annotated[
        bool, typer.Option("--json", "-j", help="Print the full redacted report.")
    ] = False,
    details: Annotated[
        bool, typer.Option("--details", "-d", help="Print all evidence.")
    ] = False,
    review: Annotated[
        bool, typer.Option("--review", help="Browse checks interactively.")
    ] = False,
    prepare: Annotated[
        bool,
        typer.Option("--prepare", hidden=True),
    ] = False,
    archive: Annotated[
        Path | None,
        typer.Option(
            "--archive",
            exists=True,
            dir_okay=False,
            help="Use a local pinned benchmark ZIP.",
        ),
    ] = None,
) -> None:
    """Check readiness, security, updates, OpenClaw and the local model."""
    if sum((as_json, review, details)) > 1 or (last and (prepare or archive)):
        raise typer.BadParameter(
            "Choose one output mode. Scanner options require a new diagnosis."
        )
    with _report_error():
        inventory = Inventory.discover(ctx.obj)
        guided = selector is None and (
            _terminal() or (as_json and sys.stdin.isatty() and sys.stderr.isatty())
        )
        if guided:
            with redirect_stdout(sys.stderr) if as_json else nullcontext():
                record = _choose_diagnostic(
                    ctx, inventory, "doctor", json_output=as_json
                )
            if record is None:
                return
        elif selector is None:
            records = inventory.records()
            if not records:
                command = _command(ctx, "create")
                raise MachineError(f"{_NO_MACHINES} Create one with: {command}")
            record = _script_target(ctx, "doctor", records, inventory=inventory)
        else:
            record, guided = (
                (inventory.resolve(selector), False)
                if as_json or last
                else resolve_target(inventory, selector, "Run doctor")
            )
        _run_doctor(
            inventory,
            record,
            guided=guided,
            last=last,
            as_json=as_json,
            details=details,
            review=review,
            archive=archive,
        )


def _run_doctor(
    inventory,
    record,
    *,
    guided,
    last=False,
    as_json=False,
    details=False,
    review=False,
    archive=None,
):
    def progress(label):
        return (
            nullcontext() if as_json else waiting(f"Doctor · {record.name} · {label}")
        )

    diagnosis = model = None
    if last:
        report = last_report(inventory.recheck(record))
        if not report:
            raise MachineError(f"No diagnosis yet for {record.name}. Run doctor first.")
    else:
        try:
            diagnosis = doctor_machine(
                inventory,
                record if guided else record.qualified_id,
                stable_id_only=True,
                progress=progress,
            )
        except (SelectionChanged, MachineBusy):
            raise
        except MachineError:
            diagnosis = None
        record = inventory.recheck(record)
        if diagnosis and diagnosis.openclaw is not None:
            with progress("Checking local model…"):
                model = model_status(record, diagnosis.openclaw)
        try:
            report = collect(inventory, record, diagnosis, model, progress, archive)
        except MachineBusy:
            typer.echo(f"Recheck with: {recovery_command(record, 'doctor')}", err=True)
            raise
    if as_json:
        typer.echo(json.dumps(report, ensure_ascii=False))
    else:
        console = Console(
            highlight=False, color_system=None if "NO_COLOR" in os.environ else "auto"
        )
        if review and not explore(console, report, last):
            details = True
        summary(console, report, last, details)
        if diagnosis:
            _readiness_summary(record, diagnosis, model, report)
    if report["exit_code"]:
        raise typer.Exit(1)


def _readiness_summary(record, diagnosis, model, report):
    typer.echo(f"Readiness checks for {record.name}")
    passed = []
    for check in diagnosis.checks:
        if check.passed and check.name != "Hetzner":
            passed.append(f"PASS  {check.name}")
            continue
        result = "SKIP" if check.passed is None else "PASS" if check.passed else "FAIL"
        detail = f" · {check.detail}" if check.detail else ""
        typer.echo(f"  {result}  {check.name}{detail}")
    if passed:
        typer.echo("  " + "  ·  ".join(passed))
    if not diagnosis.passed:
        if "identity" in diagnosis.recovery:
            typer.echo(SSH_IDENTITY_RECOVERY, err=True)
        elif "ssh" in diagnosis.recovery:
            typer.echo(SSH_RECOVERY, err=True)
        elif "retry" in diagnosis.recovery:
            typer.echo(f"Recheck with: {recovery_command(record, 'doctor')}", err=True)
        elif "reboot" in diagnosis.recovery:
            typer.echo(_setup_action(record), err=True)
        elif "setup" in diagnosis.recovery:
            action = _setup_action(record)
            typer.echo(f"{record.name} needs setup. {action}", err=True)
        elif diagnosis.openclaw is not None:
            typer.echo(
                f"{record.name} passed machine checks. OpenClaw needs attention.",
                err=True,
            )
        else:
            typer.echo(f"{record.name} has failed readiness checks.", err=True)
        recovery = diagnosis.openclaw.recovery if diagnosis.openclaw else None
        if recovery and recovery.recoverable:
            if recovery.action == "restore":
                logs = recovery_command(record, "logs")
                typer.echo(f"Inspect OpenClaw logs with: {logs}", err=True)
            command = recovery_command(record, "install", "--resume")
            typer.echo(f"Recover OpenClaw with: {command}", err=True)
        raise typer.Exit(1)
    if model is not None:
        typer.echo(f"  {model.outcome}  Local model · {model_summary(model)}")
        if guidance := model_guidance(record, model):
            typer.echo(guidance, err=True)
        if model.outcome == "FAIL":
            raise typer.Exit(1)
    if report["exit_code"]:
        typer.echo(f"{record.name} is ready for agent access. See the findings above.")
    else:
        typer.echo(f"{record.name} is ready.")


def _shell_result(code: int, *, admin: bool = False) -> str:
    role = "admin" if admin else "agent"
    status = f" Shell exited with status {code}." if code else ""
    return f"Disconnected from {role} shell.{status}"


def _dashboard_action(
    inventory: Inventory,
    action: str,
    record: MachineRecord,
    runtime: OpenClawStatus | None,
) -> str | None:
    """Return a dashboard notice, or None to keep the printed result visible."""
    record = (
        recheck_deletion_target(inventory, record)
        if action == "delete"
        else inventory.require_unchanged(record)
    )
    if action in ("install", "recover", "change", "inspect", "logs", "tui", "ui"):
        from asb.openclaw_cli import dashboard_gateway

        return dashboard_gateway(record, action, runtime)
    if action == "delete":
        with waiting("Checking ownership and resources…"):
            deletion = plan_record_deletion(inventory, record)
        with ExitStack() as screen:
            fd = (
                screen.enter_context(interactive_screen())
                if supports_interactive_screen()
                else None
            )
            return _review_deletion(
                inventory,
                screen,
                fd,
                deletion,
                plan=False,
                yes=False,
            )
    if action == "signal-link":
        _signal_link(record)
        return None
    if action in ("shell", "admin", "login"):
        code = _access(
            record,
            start=False,
            admin=action == "admin",
            login=action == "login",
        )
        if action == "login":
            if code:
                typer.echo(f"Codex sign-in exited with status {code}.", err=True)
            return None
        return _shell_result(code, admin=action == "admin")
    if action == "status":
        show_status(
            record,
            details=False,
            ambiguous=inventory.display_selector(record) != record.name,
        )
    if action == "doctor":
        _run_doctor(inventory, record, guided=True)
    if action == "review":
        report = last_report(record)
        if not report:
            raise MachineError("No saved diagnosis.")
        console = Console(highlight=False)
        if explore(console, report):
            return "Reviewed saved diagnosis."
        summary(console, report, True, True)
        return None
    if action == "resume":
        state = observe_machine(record)
        start = state in ("exited", "created") or (
            state == "missing" and record.step == "intent" and not record.hetzner
        )
        if start:
            if not confirm_machine_start(
                f"Start {record.name} and resume setup?", "Start and resume"
            ):
                return "Cancelled."
        elif state != "running":
            raise MachineError(f"Power changed for {record.name}. Check its status.")
        visual = supports_interactive_screen()
        title = f"Setting up {record.backend.capitalize()} machine · {record.name}"
        try:
            with interactive_screen() if visual else nullcontext():
                _set_resume_choices(record)
                with setup_display(False, screen_title=title) as progress:
                    resumed = resume_machine(
                        inventory, record, progress, allow_start=start
                    )
                    if (
                        not resumed.setup_complete
                        or assess(resumed).readiness != "ready"
                    ):
                        raise ProvisionError(
                            resumed, "Guest readiness could not be verified."
                        )
        except ProvisionError as error:
            _show_setup_error(error, None, visual=visual)
            return None
        if not visual:
            return f"{resumed.name} is ready."
        if not _show_setup_ready(resumed):
            return _setup_result(resumed)
        typer.echo(_setup_result(resumed))
        return _shell_result(_open_machine_shell(resumed, start=False, terminal=True))
