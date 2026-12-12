import os
import re
import select
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from time import monotonic

import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text

from asb.create_runtime import choose_menu, prompt_value
from asb.hetzner import (
    Offer,
    PublicNetwork,
    cloud_token,
    load_catalog,
    recommend_offer,
)
from asb.hetzner_map import location_name
from asb.hetzner_picker import select_offer as select_visual_offer
from asb.hetzner_projects import select_project
from asb.hetzner_provision import (
    OfferChanged,
    OfferSoldOut,
    purchase_hetzner,
    resume_hetzner,
    tofu_directory,
)
from asb.machine import (
    HETZNER_IMAGE,
    Inventory,
    MachineError,
    MachineRecord,
    ProvisionError,
)
from asb.setup_display import setup_display
from asb.ssh_identity import (
    OperatorKey,
    agent_keys,
    configured_agent,
    load_operator_key,
)
from asb.terminal_ui import (
    Click,
    current_screen_fd,
    draw_frame,
    interactive_screen,
    output_size,
    read_event,
    supports_interactive_screen,
)

_CONSOLE_HOST = "console.hetzner.com"
_CONSOLE_PROJECTS = f"https://{_CONSOLE_HOST}/projects"
_REVIEW_QUIET_SECONDS = 1.0


def _location(offer: Offer) -> str:
    city = location_name(offer.location)
    return f"{city} ({offer.location})" if city != offer.location else city


def select_offer(
    offers: list[Offer],
    selected: Offer | None,
    *,
    reload_catalog: Callable[[], list[Offer]],
    notice: str,
) -> Offer | None:
    if supports_interactive_screen():
        return select_visual_offer(
            offers, selected, reload_catalog=reload_catalog, notice=notice
        )
    offer = (
        selected
        if selected is not None and selected.available
        else recommend_offer(offers)
    )
    console = Console(highlight=False, markup=False)
    if notice:
        console.print(notice)
    console.print(
        f"Recommended: {_location(offer)} · {offer.server_type}"
        f" · {offer.total_monthly:.2f} {offer.currency}/month"
    )
    return offer if typer.confirm("Review this offer?", default=True) else None


def _pick_agent_key(keys: list[OperatorKey]) -> OperatorKey | None:
    if not supports_interactive_screen():
        console = Console(highlight=False, markup=False)
        for number, key in enumerate(keys, 1):
            console.print(f"{number}. {key.label} · {key.fingerprint}")
        choices = {str(number): key for number, key in enumerate(keys, 1)}
        while True:
            answer = typer.prompt("Choose an SSH key (number or q to cancel)").strip()
            if answer.lower() == "q":
                return None
            if answer in choices:
                return choices[answer]

    console = Console(force_terminal=True)
    selected = 0
    try:
        with interactive_screen() as fd:
            while True:
                size = output_size()
                visible = max(1, size.lines - 5)
                first = min(
                    max(0, selected - visible // 2), max(0, len(keys) - visible)
                )
                rows = keys[first : first + visible]
                lines = [
                    Text("Choose an SSH key", "bold"),
                    Text("Source · local SSH agent", "dim"),
                    Text(),
                ]
                for index, key in enumerate(rows, first):
                    label = Text(key.label)
                    label.truncate(
                        max(8, size.columns - len(key.fingerprint) - 5),
                        overflow="ellipsis",
                    )
                    active = index == selected
                    line = Text("> " if active else "  ", "reverse" if active else "")
                    line.append(label)
                    line.append(f" · {key.fingerprint}")
                    lines.append(line)
                lines.append(
                    Text("↑ ↓ move · Enter or click select · Esc cancel", "dim")
                )
                draw_frame(console, lines, size)
                event = read_event(fd)
                if event == "cancel":
                    return None
                if event == "activate":
                    return keys[selected]
                if isinstance(event, Click) and 4 <= event.y < 4 + len(rows):
                    return rows[event.y - 4]
                if event in ("up", "previous"):
                    selected = max(0, selected - 1)
                if event in ("down", "next"):
                    selected = min(len(keys) - 1, selected + 1)
    except KeyboardInterrupt:
        return None


def _select_operator_key(name: str, path: Path | None) -> OperatorKey | None:
    if path is not None:
        return load_operator_key(path)
    keys = agent_keys(configured_agent(name))
    if not keys:
        return load_operator_key(None)
    return keys[0] if len(keys) == 1 else _pick_agent_key(keys)


def _token_prefix(token: str) -> str | None:
    # Hetzner documents the first 32 characters as a public identifier.
    if len(token) == 64 and token.isascii() and token.isalnum():
        return token[:32]
    return None


def _review(
    inventory: Inventory,
    name: str,
    project: str,
    offer: Offer,
    network: PublicNetwork,
    key: OperatorKey | None,
    token: str,
) -> None:
    def money(amount: Decimal) -> str:
        return f"{amount:.2f} {offer.currency}"

    console = Console(highlight=False, markup=False)
    table = Table(
        title="Review machine" if key else "Hetzner offer preview",
        box=None,
        pad_edge=False,
        show_header=False,
    )
    table.add_column(style="bold")
    table.add_column()
    table.add_row("Machine", name)
    project_label = (
        f"{project} (HCLOUD_PROJECT)"
        if project == os.environ.get("HCLOUD_PROJECT", "").strip()
        else project
    )
    table.add_row("Hetzner project (operator-attested)", project_label)
    if key is not None and (prefix := _token_prefix(token)):
        table.add_row("Public API token prefix", prefix)
    table.add_row("Available offer", f"{_location(offer)} · {offer.server_type}")
    table.add_row(
        "Capacity",
        f"{offer.architecture} · {offer.cores} vCPU · {offer.memory_gb:g} GB RAM"
        f" · {offer.disk_gb} GB disk",
    )
    table.add_row("Image", f"Ubuntu 24.04 LTS ({HETZNER_IMAGE})")
    if key is not None:
        if key.label:
            table.add_row("SSH agent key", key.label)
        table.add_row("SSH key fingerprint", key.fingerprint)
    table.add_row("Server", money(offer.server_monthly))
    table.add_row("Public IPv4", money(offer.ipv4_monthly) if network.ipv4 else "Off")
    table.add_row("Public IPv6", money(offer.ipv6_monthly) if network.ipv6 else "Off")
    table.add_row("Ingress firewall", "TCP 22 (SSH) on selected public IP families")
    table.add_row("Estimated monthly total", money(offer.total_monthly))
    console.print(table)
    typer.echo(f"ASB inventory  {inventory.root / '.asb'}")
    console.print("Prices include applicable VAT.")
    if key is not None:
        console.print(
            "Confirm in Hetzner Console that the HCLOUD_TOKEN used for this review "
            "was issued by the displayed project. Create machine starts billing "
            "that project."
        )


class _ReviewAction(StrEnum):
    create = "Create machine"
    change = "Change offer"
    cancel = "Cancel"


def _decision() -> _ReviewAction:
    choices = {
        "y": _ReviewAction.create,
        "yes": _ReviewAction.create,
        "b": _ReviewAction.change,
        "back": _ReviewAction.change,
        "n": _ReviewAction.cancel,
        "no": _ReviewAction.cancel,
    }
    while True:
        reply = (
            typer.prompt(
                "Create machine? (y/N, b to change offer)",
                default="n",
                show_default=False,
            )
            .strip()
            .lower()
        )
        if reply in choices:
            return choices[reply]


def _screen_status(title: str) -> None:
    if current_screen_fd() is not None:
        draw_frame(Console(force_terminal=True), [Text(title, "bold")], output_size())


def _review_buttons(
    width: int, focused: int, ready: bool
) -> tuple[list[Text], list[tuple[int, int, int]]]:
    rows = [Text()]
    hits = []
    for index, action in enumerate(_ReviewAction):
        primary = action == _ReviewAction.create
        marker = "> " if index == focused else "  "
        label = f"{marker}{action} "
        if rows[-1] and rows[-1].cell_len + len(label) + 1 > width:
            rows.append(Text())
        line = rows[-1]
        if line:
            line.append(" ")
        left = line.cell_len + 1
        style = "bold #e9f4f4 on #31434e"
        if primary and not ready:
            style = "dim on #31434e"
        elif index == focused:
            style = "bold black on #9ae79e" if primary else "bold black on #65d8ff"
        line.append(label, style)
        hits.append((len(rows) - 1, left, line.cell_len))
    return rows, hits


def _screen_review(
    fd: int,
    name: str,
    project: str,
    offer: Offer,
    network: PublicNetwork,
    key: OperatorKey,
    token: str,
) -> _ReviewAction:
    import termios

    console = Console(force_terminal=True)

    def price(amount: Decimal) -> str:
        return f"{amount:.2f} {offer.currency}"

    ipv4 = price(offer.ipv4_monthly) if network.ipv4 else "off"
    ipv6 = price(offer.ipv6_monthly) if network.ipv6 else "off"
    key_source = (
        f"Local SSH agent · {key.label}"
        if key.path is None
        else f"File · {key.path.name}"
    )
    protocols = " and ".join(
        family
        for enabled, family in ((network.ipv4, "IPv4"), (network.ipv6, "IPv6"))
        if enabled
    )
    heading = Text.assemble(
        ("asb", "bold #c5a1ff"), ("  /  Review machine", "bold #e9f4f4")
    )
    details = [
        Text(f"{name} · {offer.server_type} · {_location(offer)}", "bold"),
        Text(
            f"{offer.architecture} · {offer.cores} vCPU · {offer.memory_gb:g} GB RAM"
            f" · {offer.disk_gb} GB disk · Ubuntu 24.04 LTS",
            "#9bb6bd",
        ),
        Text.assemble(
            ("Estimated total · ", "bold"),
            (price(offer.total_monthly), "bold #9ae79e"),
            "/month incl. VAT",
        ),
        Text(f"Server {price(offer.server_monthly)} · IPv4 {ipv4} · IPv6 {ipv6}"),
        Text(f"Project (operator-attested) · {project}"),
        Text(f"SSH key · {key_source}"),
        Text(key.fingerprint, "#9bb6bd"),
        Text(f"Ingress · SSH (TCP 22) over {protocols}", "#9bb6bd"),
    ]
    if prefix := _token_prefix(token):
        details.insert(5, Text(f"Public API token prefix · {prefix}", "#9bb6bd"))
    attestation = [
        Text(f"Confirm at {_CONSOLE_HOST} that HCLOUD_TOKEN belongs to this project."),
        Text("Create machine starts billing the token's project.", "bold yellow"),
    ]
    actions = list(_ReviewAction)
    focused = 0
    rendered = None

    # Enter may still be repeating from the offer or key picker.
    termios.tcflush(fd, termios.TCIFLUSH)
    ready_at = monotonic() + _REVIEW_QUIET_SECONDS
    while True:
        size = output_size()
        remaining = max(0.0, ready_at - monotonic())
        quiet = remaining == 0
        frame = (size, focused, quiet)
        if frame != rendered:
            body = [
                line
                for detail in details
                for line in detail.wrap(console, size.columns, overflow="fold")
            ]
            warnings = [
                line
                for detail in attestation
                for line in detail.wrap(console, size.columns, overflow="fold")
            ]
            buttons, hits = _review_buttons(size.columns, focused, quiet)
            available = max(0, size.lines - len(buttons) - 3)
            spare = available - len(body) - len(warnings)
            fits = spare >= 0 and size.columns >= len(_ReviewAction.create) + 2
            ready = quiet and fits
            if not fits:
                body = body[:available]
                warnings = []
                buttons, hits = _review_buttons(size.columns, focused, ready)
                help_text = "Enlarge the terminal to review the full quote · Esc cancel"
            elif quiet:
                help_text = "← → move · Enter or click select · Esc cancel"
            else:
                help_text = "Release Enter to enable Create machine · Esc cancel"
            lines = [heading, *([Text()] if spare >= 3 else []), *body]
            if spare >= 2:
                lines.append(Text())
            lines.extend(warnings)
            if spare >= 1:
                lines.append(Text())
            first_action = len(lines) + 1
            draw_frame(console, [*lines, *buttons, Text(help_text, "dim")], size)
            rendered = frame
        if not select.select([fd], [], [], min(0.25, remaining) if remaining else 0.25)[
            0
        ]:
            continue
        event = read_event(fd)
        if event == "cancel":
            return _ReviewAction.cancel
        if event in ("up", "previous"):
            focused = (focused - 1) % len(actions)
        elif event in ("down", "next"):
            focused = (focused + 1) % len(actions)
        elif isinstance(event, Click):
            selection = next(
                (
                    index
                    for index, (row, left, right) in enumerate(hits)
                    if event.y == first_action + row and left <= event.x <= right
                ),
                None,
            )
            if selection is None:
                continue
            focused = selection
        elif event != "activate":
            continue
        if event == "activate" or isinstance(event, Click):
            if focused != 0 or ready:
                return actions[focused]
            ready_at = monotonic() + _REVIEW_QUIET_SECONDS


def create_hetzner(
    inventory: Inventory,
    name: str,
    *,
    terminal: bool,
    ssh_key: Path | None,
    network: PublicNetwork,
    verbose: bool,
    project: str | None = None,
    token: str | None = None,
    initial_catalog: list[Offer] | None = None,
) -> MachineRecord | None:
    if name.endswith("-"):
        raise MachineError("A Hetzner machine name must end with a letter or digit.")
    if not network.ipv4 and not network.ipv6:
        raise MachineError("Choose at least one public IP family for SSH.")
    token = cloud_token() if token is None else token
    screen_fd = current_screen_fd()
    if project is None:
        project = select_project(inventory, terminal=terminal)
        if project is None:
            if screen_fd is None:
                typer.echo("Cancelled.")
            return

    sold_out: set[tuple[str, str]] = set()

    def refresh_catalog(*, explicit: bool = False) -> list[Offer]:
        nonlocal offers
        latest = load_catalog(token)
        if explicit:
            sold_out.clear()
        offers = [
            network.price(replace(offer, available=False))
            if offer.identity in sold_out
            else network.price(offer)
            for offer in latest
        ]
        return offers

    if initial_catalog is None:
        _screen_status("Loading Hetzner offers")
        offers = refresh_catalog()
    else:
        offers = [network.price(offer) for offer in initial_catalog]
    if not terminal:
        _review(inventory, name, project, recommend_offer(offers), network, None, token)
        typer.echo("Preview only. Open a terminal to confirm a purchase.")
        return
    selected = None
    key = None
    notice = ""
    while (
        offer := select_offer(
            offers,
            selected,
            reload_catalog=lambda: refresh_catalog(explicit=True),
            notice=notice,
        )
    ) is not None:
        notice = ""
        if key is None:
            _screen_status("Finding local SSH keys")
            key = _select_operator_key(name, ssh_key)
            if key is None:
                break
        if screen_fd is None:
            _review(inventory, name, project, offer, network, key, token)
            decision = _decision()
        else:
            decision = _screen_review(
                screen_fd, name, project, offer, network, key, token
            )
        if decision == _ReviewAction.cancel:
            break
        if decision == _ReviewAction.change:
            selected = offer
            continue
        _screen_status("Checking the reviewed quote")
        refresh_catalog()
        selected = next(
            (refreshed for refreshed in offers if refreshed.identity == offer.identity),
            None,
        )
        if selected != offer:
            notice = "Offer changed. Select and review a current offer to continue."
            continue
        try:
            with setup_display(verbose) as progress:
                return purchase_hetzner(
                    inventory, name, project, token, offer, key, network, progress
                )
        except (OfferSoldOut, OfferChanged) as error:
            notice = f"{error} Select and review a current offer to continue."
            if isinstance(error, OfferSoldOut):
                sold_out.add(offer.identity)
            refresh_catalog()
            selected = next(
                (
                    refreshed
                    for refreshed in offers
                    if refreshed.available and refreshed.identity == offer.identity
                ),
                None,
            )
    if screen_fd is None:
        typer.echo("Cancelled.")


def _console_project_id(value: str) -> str:
    value = value.strip()
    if re.fullmatch(r"[1-9][0-9]*", value):
        return value
    url = re.fullmatch(
        r"https://console\.hetzner\.(?:com|cloud)/projects/([1-9][0-9]*)(?:/[^?#]*)?",
        value,
    )
    if url is not None:
        return url[1]
    raise MachineError("Enter the numeric project ID or its Hetzner Console URL.")


def _read_console_banner() -> str | None:
    lines = []
    for prefix in ("ASB machine", "ASB host key"):
        value = prompt_value(
            f"Enter the {prefix} line",
            detail=("Use the login banner in the authenticated Hetzner Console.",),
        )
        if value is None:
            return None
        lines.append(f"{prefix} {value.strip().removeprefix(prefix + ' ')}")
    confirmed = choose_menu(
        "Trust this Hetzner Console banner?",
        ("Back", "Verify host identity and continue"),
        detail=lines,
    )
    return "\n".join(lines) if confirmed == 1 else None


def verify_allocation(
    inventory: Inventory,
    record: MachineRecord,
    token: str,
    resume_command: str,
    *,
    verbose: bool,
) -> MachineRecord:
    allocation = record.hetzner
    assert allocation is not None and record.provider_id is not None
    console_url = _CONSOLE_PROJECTS
    notice = ""
    while True:
        choice = choose_menu(
            "Waiting for host identity",
            ("Enter console banner", "Set Console project link", "Finish later"),
            detail=(
                f"{record.name} allocated on Hetzner Cloud.",
                f"Project {record.context} · Server {record.provider_id}"
                f" · {allocation.address}",
                Text(console_url, f"link {console_url}"),
                "Match the project and server, then open its Console icon.",
                "Cloud-init runs on the server. ASB verification is pending.",
                notice or "Wait for the login banner to show both ASB lines.",
                "To resume from a file, save both lines as host-key.txt.",
                resume_command,
            ),
            footer="↑ ↓ move · Enter or click select · Esc finish later",
        )
        if choice in (None, 2):
            return record
        if choice == 1:
            project_id = prompt_value(
                "Hetzner Console project URL or ID",
                detail=(
                    "Copy the URL of the project you confirmed in Hetzner Console.",
                    f"{_CONSOLE_PROJECTS}/<project-id>/servers",
                ),
                validate=_console_project_id,
            )
            if project_id is not None:
                console_url = (
                    f"{_CONSOLE_PROJECTS}/{project_id}"
                    f"/servers/{record.provider_id}/overview"
                )
            continue
        banner = _read_console_banner()
        if banner is None:
            continue
        try:
            with setup_display(
                verbose, screen_title="Verifying Hetzner setup"
            ) as progress:
                return resume_hetzner(inventory, record.id, token, progress, banner)
        except ProvisionError as error:
            allocation = error.record.hetzner
            assert allocation is not None
            if allocation.host_public_key is not None:
                raise
            record = error.record
            notice = str(error)


def show_allocation(record: MachineRecord) -> None:
    allocation = record.hetzner
    assert allocation is not None
    typer.echo(f"{record.name} allocated on Hetzner Cloud.")
    typer.echo(f"  Project     {record.context}")
    typer.echo(f"  Server ID   {record.provider_id}")
    typer.echo(f"  Firewall ID {allocation.firewall_id}")
    typer.echo(f"  Address     {allocation.address}")
    typer.echo(f"  Record      {record.path}")
    typer.echo(f"  OpenTofu    {tofu_directory(record)}")
    if record.provisioned:
        typer.echo(f"Host ready · verified at {allocation.host_verified_at}")
        if allocation.reboot_pending:
            typer.echo("Reboot pending after security updates.")
        if record.step == "ready" and allocation.agent_verified_at:
            typer.echo(
                f"Agent environment ready · verified at {allocation.agent_verified_at}"
            )
    else:
        typer.echo("Waiting for host identity.")
        typer.echo(
            f"Go to {_CONSOLE_PROJECTS}, choose the project, and select server "
            f"{record.provider_id}. Open its Console icon and wait for the banner."
        )
        typer.echo("Save the 'ASB machine' and 'ASB host key' lines in host-key.txt.")
        typer.echo("Cloud-init runs on the server. ASB verification is pending.")
