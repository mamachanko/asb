import json
import shlex
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, nullcontext, redirect_stdout
from dataclasses import asdict
from functools import partial
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text

from asb.cli_help import HelpCommand, HelpGroup
from asb.create_runtime import (
    Backend,
    HetznerPreparation,
    choose_backend,
    choose_menu,
    preflight_hetzner,
    prompt_value,
)
from asb.hetzner import PublicNetwork
from asb.hetzner_cli import create_hetzner, show_allocation
from asb.hetzner_delete import HetznerDeletionPlan
from asb.hetzner_guest import (
    SSH_IDENTITY_RECOVERY,
    GuestSSHError,
    GuestSSHIdentityError,
)
from asb.hetzner_setup import last_verified_hetzner_step
from asb.hetzner_visit import SSH_RECOVERY
from asb.machine import (
    DEFAULT_SHELL_HOME,
    DEFAULT_SHELL_USER,
    ID_PATTERN,
    DeletionPlan,
    DockerTarget,
    Inventory,
    MachineError,
    MachineRecord,
    ProvisionError,
    UncertainAllocationError,
    create_machine,
    delete_machine,
    docker_target,
    doctor_machine,
    machine_shell,
    observe_machine,
    observe_status,
    plan_deletion,
    resume_machine,
    run_machine_command,
    validate_name,
)
from asb.machine_recovery import (
    asb_command,
    resume_command,
    setup_diagnostic,
    shell_command,
    shell_selector,
)
from asb.machine_review import machine_location, review_deletion, show_machines
from asb.openclaw import gateway_status
from asb.setup_display import setup_display
from asb.status_report import status_report
from asb.terminal_ui import (
    Click,
    clear_screen_input,
    current_screen_fd,
    draw_frame,
    interactive_screen,
    output_size,
    read_frame_event,
    supports_interactive_screen,
)
from asb.theme import GOOD, button, heading
from asb.waiting import waiting

machine_app = typer.Typer(
    cls=HelpGroup,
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
            "--project", help="Use the local ASB inventory at this project directory."
        ),
    ] = None,
) -> None:
    ctx.obj = project
    if ctx.invoked_subcommand is None:
        if not supports_interactive_screen():
            command = _command(ctx, "create")
            require_command(ctx, f"To create a machine, run: {command}")
        from asb.machine_dashboard import show_dashboard

        with _report_error():
            inventory = Inventory.discover(project)
            records = inventory.records()
        if records:
            show_dashboard(inventory, records, explicit_project=project is not None)
        else:
            _empty_inventory(ctx)


def _command(ctx: typer.Context, *args: str, project: Path | None = None) -> str:
    if project is None:
        project = ctx.obj
    options = ("--project", str(Path(project).resolve())) if project is not None else ()
    return asb_command("machine", *options, *args)


def _setup_action(
    ctx: typer.Context,
    inventory: Inventory,
    record: MachineRecord,
    state: str | None = None,
) -> str:
    if record.backend == "hetzner":
        diagnostic = setup_diagnostic(
            record, state, explicit_project=ctx.obj is not None
        )
        if diagnostic:
            return diagnostic
    command = resume_command(inventory, record, explicit_project=ctx.obj is not None)
    return f"Resume with: {command}"


def _name_choices(ctx: typer.Context, incomplete: str) -> list[str]:
    try:
        project = ctx.parent.params.get("project") if ctx.parent is not None else None
        records = Inventory.discover(project).records()
    except (MachineError, OSError):
        return []
    return sorted(
        value
        for record in records
        for value in (record.name, record.id)
        if value.startswith(incomplete)
    )


def _terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


@contextmanager
def _report_error() -> Iterator[None]:
    try:
        yield
    except MachineError as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(1) from error


def _ready(ctx: typer.Context, record: MachineRecord) -> None:
    typer.echo(f"{record.name} is ready.")
    typer.echo(f"  Machine     {record.name} · Docker · {record.context}")
    typer.echo("  Baseline    Ubuntu 24.04 · packages updated · Codex and Vim verified")
    typer.echo(
        f"  Access      {record.shell_user} in {record.shell_home}"
        " · non-root shell verified"
    )
    typer.echo(f"  Record      {record.path}")
    typer.echo(f"Enter it with: {_command(ctx, 'shell', record.name)}")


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


def _confirm_docker(
    inventory: Inventory, target: DockerTarget, name: str, *, visual: bool
) -> bool:
    detail = (
        f"  Machine     {name}",
        f"  Runs on     Docker · {target.context} · {target.endpoint}",
        "  Baseline    Ubuntu 24.04 · Codex · Vim",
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
            cancel_label="Cancel",
        )
        return choice == 0
    typer.echo("\n" + "\n".join(detail) + "\n")
    return typer.confirm("Create this machine?", default=True)


def _choose_creation(
    inventory: Inventory,
    backend: Backend | None,
    name: str | None,
    *,
    terminal: bool,
    visual: bool,
    retry_command: str,
) -> tuple[Backend, str, HetznerPreparation | None] | None:
    while True:
        runtime = backend or choose_backend(visual=visual)
        if runtime is None:
            return None
        preparation = None
        if runtime == Backend.hetzner:
            preparation = preflight_hetzner(
                terminal=terminal,
                visual=visual,
                return_to_runtime=backend is None,
                retry_command=retry_command,
            )
            if preparation is None:
                if backend is not None:
                    return None
                continue
        if name is not None:
            return runtime, name, preparation
        default = inventory.suggest_name()

        validate = partial(_new_name, backend=runtime)
        entered = (
            prompt_value("Machine name", default=default, validate=validate)
            if visual
            else typer.prompt("Name", default=default, value_proc=validate)
        )
        if entered is not None:
            return runtime, entered, preparation
        if backend is not None:
            return None


def _create_new(
    ctx: typer.Context,
    inventory: Inventory,
    backend: Backend | None,
    name: str | None,
    *,
    guided: bool,
    terminal: bool,
    visual: bool,
    screen: ExitStack,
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
    selection = _choose_creation(
        inventory,
        backend,
        name,
        terminal=terminal,
        visual=visual,
        retry_command=_command(ctx, *retry_args),
    )
    if selection is None:
        screen.close()
        typer.echo("Cancelled.")
        return None
    runtime, name, preparation = selection
    if runtime == Backend.hetzner:
        assert preparation is not None
        record = create_hetzner(
            inventory,
            name,
            terminal=terminal,
            ssh_key=ssh_key,
            network=network,
            verbose=verbose,
            token=preparation.token,
            initial_catalog=preparation.offers,
        )
        if visual and record is None:
            screen.close()
            typer.echo("Cancelled.")
        return record
    target = docker_target()
    confirmed = not guided or _confirm_docker(inventory, target, name, visual=visual)
    if not confirmed:
        screen.close()
        typer.echo("Cancelled.")
        return None
    if not visual:
        typer.echo(f"Setting up {name} on Docker context {target.context}.", err=True)
    with setup_display(
        verbose, screen_title=f"Setting up Docker machine · {name}"
    ) as progress:
        return create_machine(inventory, name, target, progress)


def _show_setup_ready(record: MachineRecord, fd: int) -> bool:
    clear_screen_input(fd)
    console = Console(force_terminal=True)
    user = "agent" if record.backend == "hetzner" else record.shell_user
    shell = button(f"[Enter] Open {user} shell", True)
    finish = button("[Esc] Finish", False)
    while True:
        size = output_size()
        lines = [
            heading(f"{record.name} is ready"),
            Text(),
            Text.assemble(
                ("✓ ", GOOD),
                "Host ready" if record.backend == "hetzner" else "Container ready",
            ),
            Text.assemble(("✓ ", GOOD), "Agent environment ready"),
            Text(),
        ]
        if size.lines < 9:
            lines = [line for line in lines if line]
        if size.lines < 6:
            lines = lines[:1] if size.lines >= 4 else []
        shell_row = len(lines) + 1
        if shell.cell_len + 2 + finish.cell_len <= size.columns:
            lines.append(Text.assemble(shell, "  ", finish))
            finish_start = shell.cell_len + 3
        else:
            lines.extend((shell, finish))
            finish_start = 1
        draw_frame(console, lines, size)
        event = read_frame_event(fd, size)
        if event == "activate":
            return True
        if event == "cancel":
            return False
        if isinstance(event, Click):
            if event.y == shell_row and 1 <= event.x <= shell.cell_len:
                return True
            if (
                event.y == len(lines)
                and finish_start <= event.x < finish_start + finish.cell_len
            ):
                return False


def _show_setup_error(
    ctx: typer.Context,
    inventory: Inventory,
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
        typer.echo(_setup_action(ctx, inventory, record), err=True)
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

    diagnostic = error.diagnostic or setup_diagnostic(
        record, explicit_project=ctx.obj is not None
    )
    if diagnostic:
        typer.echo(diagnostic, err=True)
        if host_key_console is not None:
            option = shlex.join(("--host-key-console", str(host_key_console)))
            typer.echo(f"Verify the evidence supplied with {option}.", err=True)
    else:
        command = resume_command(
            inventory,
            record,
            explicit_project=ctx.obj is not None,
            host_key_console=host_key_console,
        )
        typer.echo(f"Resume with: {command}", err=True)


@machine_app.command("create", cls=HelpCommand)
def create(
    ctx: typer.Context,
    name: Annotated[str | None, typer.Option(help="Name for the new machine.")] = None,
    backend: Annotated[Backend | None, typer.Option(help="Machine backend.")] = None,
    verbose: Annotated[bool, typer.Option(help="Show detailed setup output.")] = False,
    ssh_key: Annotated[
        Path | None,
        typer.Option(help="Use this Hetzner SSH public key instead of choosing one."),
    ] = None,
    host_key_console: Annotated[
        Path | None,
        typer.Option(help="Require the host key to match this Hetzner console banner."),
    ] = None,
    public_ipv4: Annotated[
        bool,
        typer.Option("--public-ipv4/--no-public-ipv4", help="Hetzner public IPv4."),
    ] = True,
    public_ipv6: Annotated[
        bool,
        typer.Option("--public-ipv6/--no-public-ipv6", help="Hetzner public IPv6."),
    ] = True,
    resume: Annotated[
        str | None,
        typer.Option(help="Resume setup by name or ID.", autocompletion=_name_choices),
    ] = None,
    resume_id: Annotated[
        str | None,
        typer.Option(
            "--resume-id", help="Resume by exact ASB ID if a name is ambiguous."
        ),
    ] = None,
) -> None:
    """Create and verify a machine, or resume its setup.

    When guided setup completes in an interactive screen, choose to open
    the agent shell or finish. A text-only terminal prints the shell command.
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
        if name is not None or backend is not None:
            raise typer.BadParameter("Use --resume by itself to resume setup.")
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
        if visual and resume is not None:
            selected = inventory.resolve(resume, stable_id_only=resume_id is not None)
        elif visual:
            visual = guided or backend == Backend.hetzner
        try:
            fd = screen.enter_context(interactive_screen()) if visual else None
            if resume is not None:
                if not visual:
                    typer.echo(f"Resuming setup for {resume}.", err=True)
                name_to_show = selected.name if selected is not None else resume
                provider = selected.backend.capitalize() if selected else "Hetzner"
                title = f"Setting up {provider} machine · {name_to_show}"
                with setup_display(verbose, screen_title=title) as progress:
                    record = resume_machine(
                        inventory,
                        selected.id if selected is not None else resume,
                        progress,
                        host_key_console=host_key_console,
                        stable_id_only=selected is not None or resume_id is not None,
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
                    screen=screen,
                    ssh_key=ssh_key,
                    network=PublicNetwork(public_ipv4, public_ipv6),
                    verbose=verbose,
                )
            if record is None:
                return
            if record.backend == "hetzner" and (
                not record.setup_complete or record.recorded_readiness != "ready"
            ):
                raise ProvisionError(record, "Guest readiness could not be verified.")
            open_shell = fd is not None and _show_setup_ready(record, fd)
        except KeyboardInterrupt:
            if current_screen_fd() is None:
                raise
            screen.close()
            typer.echo("Cancelled.")
            return
        except ProvisionError as error:
            screen.close()
            _show_setup_error(ctx, inventory, error, host_key_console, visual=visual)
            raise typer.Exit(1) from error
        screen.close()
        if open_shell:
            raise typer.Exit(_open_machine_shell(record, start=False, terminal=True))
        if record.backend == "hetzner":
            if visual:
                typer.echo(
                    f"{record.name} is ready. Host and agent environment verified."
                )
            elif terminal:
                typer.echo(f"{record.name} · Host ready · Agent environment ready")
                command = shell_command(
                    inventory, record, explicit_project=ctx.obj is not None
                )
                typer.echo(f"Enter it with: {command}")
            else:
                show_allocation(record)
        elif visual:
            typer.echo(
                f"{record.name} is ready. Container and agent environment verified."
            )
        else:
            _ready(ctx, record)


_DOCKER_STATES = {"exited": "Stopped", "dead": "Dead", "missing": "Missing"}
_READINESS = {"unknown": "Pending", "ready": "Passed", "failed": "Failed"}
_NO_MACHINES = "No machines in this project."


def _empty_inventory(ctx: typer.Context) -> None:
    typer.echo(_NO_MACHINES)
    typer.echo(f"Create one with: {_command(ctx, 'create')}")


@machine_app.command("ls", cls=HelpCommand)
def list_machines(
    ctx: typer.Context,
    ids: Annotated[
        bool,
        typer.Option(
            "--ids", help="Print names and stable ASB IDs without contacting providers."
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
            checked = _READINESS[record.recorded_readiness]
            if record.backend == "hetzner" and not record.checked_at:
                checked = "Not checked"
            rows.append((record, state, checked))
    if visual:
        show_machines(rows, _command(ctx, "ls", "--ids"))
        return

    table = Table(box=None, pad_edge=False)
    has_hetzner = any(record.backend == "hetzner" for record in records)
    table.add_column("NAME")
    table.add_column("ID", no_wrap=True)
    table.add_column("BACKEND")
    table.add_column("STATE")
    if has_hetzner:
        table.add_column("RECORDED SETUP")
    table.add_column("LAST CHECK" if has_hetzner else "LAST READINESS CHECK")
    if has_hetzner:
        table.add_column("LAST SUCCESSFUL CHECK", no_wrap=True)
    for record, state, checked in rows:
        columns = [record.name, record.id, record.backend.capitalize(), state]
        if has_hetzner:
            columns.append(record.setup_detail if record.backend == "hetzner" else "")
        columns.append(checked)
        if record.backend == "hetzner":
            columns.append(record.last_hetzner_success_at or "Pending")
        table.add_row(*columns)
    Console(highlight=False, markup=False).print(table)


def _machine_choice_label(record: MachineRecord) -> str:
    return f"{record.name} · {record.backend.capitalize()} · {machine_location(record)}"


def _choose_machine(
    ctx: typer.Context,
    command: str,
    candidates: list[MachineRecord],
    *,
    options: tuple[str, ...] = (),
    inventory: Inventory | None = None,
) -> MachineRecord:
    if len(candidates) == 1:
        return candidates[0]
    if not _terminal():
        record = candidates[0]
        selector = (
            record.name if inventory is None else shell_selector(inventory, record)
        )
        if selector is None:
            typer.echo("Run the command in a terminal to choose a machine.", err=True)
        else:
            example = _command(ctx, command, selector, *options)
            typer.echo(f"Choose a machine by name or ID. Example: {example}", err=True)
        raise typer.Exit(2)

    if supports_interactive_screen():
        title = {
            "shell": "Open admin shell" if "--admin" in options else "Open agent shell",
            "doctor": "Check a machine",
        }.get(command, "Choose a machine")
        index = choose_menu(
            title,
            [_machine_choice_label(item) for item in candidates],
            cancel_label="Cancel",
        )
        if index is None:
            typer.echo("Cancelled.")
            raise typer.Exit()
        return candidates[index]
    for index, record in enumerate(candidates, 1):
        typer.echo(f"  {index}. {_machine_choice_label(record)}")
    while True:
        choice = typer.prompt("Machine", type=int)
        if 1 <= choice <= len(candidates):
            return candidates[choice - 1]
        typer.echo(f"Choose a number from 1 to {len(candidates)}.")


def _choose_shell(
    ctx: typer.Context, inventory: Inventory, *, options: tuple[str, ...]
) -> MachineRecord:
    records = inventory.records()
    if len(records) == 1 and not records[0].shell_allowed:
        return records[0]
    candidates = []
    unavailable = []
    with waiting("Checking machines for shell access…"):
        for record in records:
            if record.shell_allowed:
                try:
                    if observe_machine(record) in {"running", "exited"}:
                        candidates.append(record)
                except MachineError:
                    unavailable.append(record)
    if unavailable and candidates:
        names = ", ".join(record.name for record in unavailable)
        raise MachineError(f"Could not check {names}. Specify the machine to open.")
    if not candidates:
        if unavailable:
            names = ", ".join(record.name for record in unavailable)
            raise MachineError(f"Could not check {names}. Run '{_command(ctx, 'ls')}'.")
        raise MachineError(
            f"No machine is ready to enter. Run '{_command(ctx, 'ls')}'."
        )
    return _choose_machine(
        ctx, "shell", candidates, options=options, inventory=inventory
    )


def _delete_hetzner(
    ctx: typer.Context,
    inventory: Inventory,
    deletion: HetznerDeletionPlan,
    *,
    preview: bool,
    yes: bool,
) -> None:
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
        typer.echo(
            f"To delete, run {_command(ctx, 'delete', deletion.machine_id, '--yes')}"
        )
        return
    action = "Permanently delete" if deletion.requires_destroy else "Finish cleanup for"
    if not yes and not typer.confirm(
        f"{action} {deletion.name} ({deletion.machine_id}) on Hetzner Cloud?",
        default=False,
    ):
        typer.echo("Cancelled.")
        return
    typer.echo(_apply_deletion(ctx, inventory, deletion))


def _apply_deletion(
    ctx: typer.Context,
    inventory: Inventory,
    deletion: DeletionPlan | HetznerDeletionPlan,
    *,
    visual: bool = False,
) -> str:
    try:
        delete_machine(inventory, deletion)
    except MachineError as error:
        if isinstance(deletion, DeletionPlan):
            raise
        command = _command(ctx, "delete", deletion.machine_id, project=inventory.root)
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
    return f"{result} {deletion.name}{suffix}."


Selector = Annotated[
    str | None,
    typer.Argument(help="Machine name or ID.", autocompletion=_name_choices),
]


@machine_app.command(cls=HelpCommand)
def delete(
    ctx: typer.Context,
    selector: Selector = None,
    plan: Annotated[
        bool, typer.Option("--plan", help="Preview deletion without changing anything.")
    ] = False,
    yes: Annotated[
        bool, typer.Option("--yes", help="Confirm deletion using a stable ASB ID.")
    ] = False,
) -> None:
    """Permanently delete a machine and its files."""
    if plan and yes:
        raise typer.BadParameter("Use --plan by itself to preview deletion.")
    if yes and (selector is None or not ID_PATTERN.fullmatch(selector)):
        raise typer.BadParameter(
            "--yes requires the stable ASB ID shown by 'machine ls --ids' or --plan. "
            "Names can be reused."
        )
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
        visual = not plan and not yes and supports_interactive_screen()
        fd = screen.enter_context(interactive_screen()) if visual else None
        picked = selector is None
        if selector is None:
            records = inventory.records()
            if not records:
                screen.close()
                typer.echo(_NO_MACHINES)
                return
            if visual and len(records) > 1:
                choice = choose_menu(
                    "Select a machine to delete",
                    [_machine_choice_label(item) for item in records],
                    cancel_label="Cancel",
                )
                if choice is None:
                    screen.close()
                    typer.echo("Cancelled.")
                    return
                selector = records[choice].id
            else:
                selector = _choose_machine(ctx, "delete", records).id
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
            deletion = plan_deletion(inventory, selector, stable_id_only=yes or picked)
        except UncertainAllocationError as error:
            command = _command(
                ctx, "create", "--resume", error.machine_id, project=inventory.root
            )
            raise MachineError(f"{error}\nRecover with: {command}") from error
        if deletion is None:
            screen.close()
            inventory_path = inventory.root / ".asb"
            typer.echo(
                f"ASB machine {selector} is already absent from {inventory_path}."
            )
            return
        if fd is not None:
            if isinstance(deletion, DeletionPlan) and deletion.state == "paused":
                screen.close()
            else:
                if not review_deletion(deletion, fd):
                    screen.close()
                    typer.echo("Cancelled.")
                    return
                draw_frame(
                    Console(),
                    [
                        heading(deletion.name),
                        Text(),
                        Text("Applying and verifying cleanup…"),
                    ],
                    output_size(),
                )
                result = _apply_deletion(ctx, inventory, deletion, visual=True)
                screen.close()
                typer.echo(result)
                return
        if isinstance(deletion, HetznerDeletionPlan):
            _delete_hetzner(ctx, inventory, deletion, preview=plan, yes=yes)
            return
        missing = deletion.state == "missing"
        action = "Remove the inventory record for" if missing else "Permanently delete"
        typer.echo(f"Delete {deletion.name} · ASB ID {deletion.machine_id}")
        typer.echo(f"  Project     {deletion.root}")
        typer.echo(f"  Inventory   {deletion.root / '.asb'} · {deletion.inventory_id}")
        typer.echo(
            f"  Docker      {deletion.target.context} · {deletion.target.endpoint}"
        )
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
            typer.echo(
                "              Attached volumes and host bind-mounted files remain."
            )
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
            typer.echo(
                "Preview only. A later delete resolves and checks its target again."
            )
            command = _command(ctx, "delete", deletion.machine_id, "--yes")
            typer.echo(f"To delete, run {command}")
            return
        if not yes and not typer.confirm(
            f"{action} {deletion.name} ({deletion.machine_id}), "
            f"Docker container {deletion.native_id} on {deletion.target.context}?",
            default=False,
        ):
            typer.echo("Cancelled.")
            return
        typer.echo(_apply_deletion(ctx, inventory, deletion))


def _choose_status(
    ctx: typer.Context, records: list[MachineRecord]
) -> MachineRecord | None:
    if len(records) > 1 and supports_interactive_screen():
        choice = choose_menu(
            "Inspect a machine",
            [_machine_choice_label(record) for record in records],
            cancel_label="Cancel",
        )
        return records[choice] if choice is not None else None
    try:
        return _choose_machine(ctx, "status", records)
    except (typer.Abort, KeyboardInterrupt):
        return None


@machine_app.command(cls=HelpCommand)
def status(
    ctx: typer.Context,
    selector: Selector = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print machine status as JSON.")
    ] = False,
    details: Annotated[
        bool,
        typer.Option("--details", help="Include IDs, local times and infrastructure."),
    ] = False,
) -> None:
    """Show provider state, setup progress, last readiness and live OpenClaw health.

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
                records = inventory.records()
                if not records:
                    _empty_inventory(ctx)
                    return
                if len(records) > 1 and json_output and not sys.stderr.isatty():
                    raise typer.BadParameter(
                        "Provide a machine name or ID when stderr is redirected."
                    )
                record = _choose_status(ctx, records)
                if record is None:
                    typer.echo("Cancelled.")
                    return
                if len(records) > 1:
                    record = inventory.resolve(record.id, stable_id_only=True)
        else:
            record = inventory.resolve(selector)
        result = observe_status(record)
        runtime = gateway_status(record, result.state)
    if json_output:
        gateway = {
            "installed": runtime.installed,
            "version": runtime.version,
            "gateway": runtime.gateway,
            "detail": runtime.detail,
        }
        typer.echo(json.dumps({**asdict(result), "openclaw": gateway}, indent=2))
        return
    if sys.stdout.isatty() or details:
        console = Console()
        with _report_error():
            target = shell_selector(inventory, record)
        for line in status_report(
            record,
            result,
            runtime,
            details=details,
            selector=target,
            explicit_project=ctx.obj is not None,
        ):
            console.print(line, soft_wrap=True)
        return
    state = _DOCKER_STATES.get(result.state, result.state.capitalize())
    setup = (
        f"Incomplete ({result.setup_step})"
        if result.setup_detail is not None
        else f"Completed ({result.setup_step})"
    )
    if record.reboot_pending:
        setup = "Awaiting reboot verification"
    readiness = (
        "Not checked"
        if result.checked_at is None
        else f"{_READINESS[result.readiness]} · {result.checked_at}"
    )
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
    project = ("--project", str(record.root)) if ctx.obj is not None else ()
    target = shell_selector(inventory, record, stable_id_only=True) or shell_selector(
        inventory, record
    )
    args = (target,) if target else ()
    if runtime.installed is False:
        typer.echo(asb_command("openclaw", *project, "install", *args))
    elif runtime.gateway == "unhealthy":
        typer.echo(asb_command("openclaw", *project, "logs", *args))
    if result.setup_detail is not None:
        typer.echo(f"{'Setup detail':<22}{result.setup_detail}")
        with _report_error():
            typer.echo(_setup_action(ctx, inventory, record, result.state))


def _open_machine_shell(
    record: MachineRecord, *, start: bool, terminal: bool, admin: bool = False
) -> int:
    try:
        with waiting(f"Connecting to {record.name}…") as stop:
            return machine_shell(
                record, start=start, terminal=terminal, admin=admin, handoff=stop
            )
    except GuestSSHIdentityError as error:
        raise MachineError(f"{error}\n{SSH_IDENTITY_RECOVERY}") from error
    except GuestSSHError as error:
        raise MachineError(f"{error}\n{SSH_RECOVERY}") from error


@machine_app.command(cls=HelpCommand)
def shell(
    ctx: typer.Context,
    selector: Selector = None,
    start: Annotated[
        bool, typer.Option("--start", help="Start a stopped machine.")
    ] = False,
    admin: Annotated[
        bool,
        typer.Option(
            "--admin", help="Sign in as Hetzner admin or Docker container root."
        ),
    ] = False,
) -> None:
    """Open an agent shell in a machine."""
    with _report_error():
        inventory = Inventory.discover(ctx.obj)
        options = ("--admin",) if admin else ()
        record = (
            inventory.resolve(selector)
            if selector is not None
            else _choose_shell(
                ctx, inventory, options=("--start", *options) if start else options
            )
        )
        if not record.shell_allowed:
            action = _setup_action(ctx, inventory, record)
            raise MachineError(
                f"{record.name} needs setup. {record.setup_detail}\n{action}"
            )
        terminal = _terminal()
        needs_start = False
        if record.backend == "docker" and not start:
            with waiting(f"Checking power for {record.name}…"):
                needs_start = observe_machine(record) == "exited"
        if needs_start:
            if not terminal:
                retry_selector = shell_selector(
                    inventory, record, stable_id_only=admin or selector == record.id
                )
                if retry_selector is None:
                    raise MachineError(
                        f"{record.name} is stopped. Choose it in a terminal to start."
                    )
                command = _command(ctx, "shell", retry_selector, "--start", *options)
                raise MachineError(
                    f"{record.name} is stopped. To start it, run: {command}"
                )
            shell_description = "an admin shell" if admin else "a shell"
            question = f"Start {record.name} and open {shell_description}?"
            if supports_interactive_screen():
                start = (
                    choose_menu(
                        question,
                        ("Start and connect", "Cancel"),
                        selected=1,
                        cancel_label="Cancel",
                    )
                    == 0
                )
            else:
                start = typer.confirm(question, default=False)
            if not start:
                typer.echo("Cancelled.")
                return
        if admin:
            role = "admin" if record.backend == "hetzner" else "container root"
            typer.echo(f"Opening an admin shell on {record.name} as {role}.", err=True)
        code = _open_machine_shell(record, start=start, terminal=terminal, admin=admin)
    raise typer.Exit(code)


@machine_app.command("codex-login", cls=HelpCommand)
def codex_login(
    ctx: typer.Context,
    selector: Annotated[str, typer.Argument(help="Machine name or stable ASB ID.")],
) -> None:
    """Sign in to Codex on a furnished machine using the device flow."""
    with _report_error():
        inventory = Inventory.discover(ctx.obj)
        record = inventory.resolve(selector)
        if not record.setup_complete:
            action = _setup_action(ctx, inventory, record)
            raise MachineError(f"Finish furnishing {record.name} first. {action}")
        codex = (
            "/home/agent/.local/bin/codex" if record.backend == "hetzner" else "codex"
        )
        try:
            code = run_machine_command(
                record,
                (codex, "login", "--device-auth"),
                start=False,
                terminal=_terminal(),
            )
        except GuestSSHIdentityError as error:
            raise MachineError(f"{error}\n{SSH_IDENTITY_RECOVERY}") from error
        except GuestSSHError as error:
            raise MachineError(f"{error}\n{SSH_RECOVERY}") from error
    raise typer.Exit(code)


@machine_app.command(cls=HelpCommand)
def doctor(ctx: typer.Context, selector: Selector = None) -> None:
    """Check a machine's readiness."""
    with _report_error():
        inventory = Inventory.discover(ctx.obj)
        if selector is None:
            records = inventory.records()
            if not records:
                command = _command(ctx, "create")
                raise MachineError(f"{_NO_MACHINES} Create one with: {command}")
            record = _choose_machine(ctx, "doctor", records)
        else:
            record = inventory.resolve(selector)
        with waiting(f"Checking readiness for {record.name}…"):
            diagnosis = doctor_machine(inventory, record.id)
        if record.backend == "hetzner" and "setup" in diagnosis.recovery:
            record = inventory.resolve(record.id, stable_id_only=True)
    typer.echo(f"Readiness checks for {record.name}")
    for check in diagnosis.checks:
        result = "SKIP" if check.passed is None else "PASS" if check.passed else "FAIL"
        detail = f" · {check.detail}" if check.detail else ""
        typer.echo(f"  {result}  {check.name}{detail}")
    if not diagnosis.passed:
        if "identity" in diagnosis.recovery:
            typer.echo(SSH_IDENTITY_RECOVERY, err=True)
        elif "ssh" in diagnosis.recovery:
            typer.echo(SSH_RECOVERY, err=True)
        elif "setup" in diagnosis.recovery:
            action = _setup_action(ctx, inventory, record)
            typer.echo(f"{record.name} needs setup. {action}", err=True)
        else:
            typer.echo(f"{record.name} has failed readiness checks.", err=True)
        if "openclaw" in diagnosis.recovery:
            project = ("--project", str(inventory.root)) if ctx.obj is not None else ()
            target = shell_selector(inventory, record)
            args = (target,) if target else ()
            logs = asb_command("openclaw", *project, "logs", *args)
            typer.echo(f"Inspect OpenClaw logs with: {logs}", err=True)
            command = asb_command("openclaw", *project, "install", *args)
            typer.echo(f"Recover OpenClaw with: {command}", err=True)
        raise typer.Exit(1)
    typer.echo(f"{record.name} is ready.")
