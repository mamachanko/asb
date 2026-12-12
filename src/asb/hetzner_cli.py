import os
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text

from asb.hetzner import (
    Offer,
    PublicNetwork,
    cloud_token,
    load_catalog,
    recommend_offer,
)
from asb.hetzner_map import location_name
from asb.hetzner_picker import select_offer as select_visual_offer
from asb.hetzner_provision import (
    OfferChanged,
    OfferSoldOut,
    purchase_hetzner,
    tofu_directory,
)
from asb.machine import HETZNER_IMAGE, Inventory, MachineError, MachineRecord
from asb.setup_display import setup_display
from asb.ssh_identity import (
    OperatorKey,
    agent_keys,
    configured_agent,
    load_operator_key,
)
from asb.terminal_ui import (
    Click,
    draw_frame,
    interactive_screen,
    output_size,
    read_event,
    supports_interactive_screen,
)


def _project_label(terminal: bool) -> str:
    project = os.environ.get("HCLOUD_PROJECT", "").strip()
    if project:
        return project
    if not terminal:
        raise MachineError(
            "Set HCLOUD_PROJECT to the project name shown in Hetzner Console."
        )
    while not project:
        project = typer.prompt("Hetzner Cloud project name from the Console").strip()
    return project


def _location(offer: Offer) -> str:
    city = location_name(offer.location)
    return f"{city} ({offer.location})" if city != offer.location else city


def select_offer(offers: list[Offer], selected: Offer | None = None) -> Offer | None:
    if supports_interactive_screen():
        return select_visual_offer(offers, selected)
    offer = (
        selected
        if selected is not None and selected.available
        else recommend_offer(offers)
    )
    console = Console(highlight=False, markup=False)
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
                visible = max(1, size.lines - 4)
                first = min(
                    max(0, selected - visible // 2), max(0, len(keys) - visible)
                )
                rows = keys[first : first + visible]
                lines = [Text("Choose an SSH key", "bold"), Text()]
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
                if isinstance(event, Click) and 3 <= event.y < 3 + len(rows):
                    return rows[event.y - 3]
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
        title="Hetzner purchase review" if key else "Hetzner offer preview",
        box=None,
        pad_edge=False,
        show_header=False,
    )
    table.add_column(style="bold")
    table.add_column()
    table.add_row("Machine", name)
    project_label = (
        f"{project} (HCLOUD_PROJECT)" if os.environ.get("HCLOUD_PROJECT") else project
    )
    table.add_row("Hetzner project (operator label)", project_label)
    # Hetzner documents the first 32 characters of its 64-character tokens as
    # a public identifier separate from the secret portion.
    if key is not None and len(token) == 64 and token.isascii() and token.isalnum():
        table.add_row("Public API token prefix", token[:32])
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
            "was issued by the displayed project. Hetzner charges that project. "
            "Answer yes only after confirming."
        )


def _decision() -> str:
    while True:
        reply = (
            typer.prompt(
                "Purchase this VPS? (y/N, b to choose another offer)",
                default="n",
                show_default=False,
            )
            .strip()
            .lower()
        )
        if reply in {"y", "yes", "n", "no", "b", "back"}:
            return reply


def create_hetzner(
    inventory: Inventory,
    name: str,
    *,
    terminal: bool,
    ssh_key: Path | None,
    network: PublicNetwork,
    verbose: bool,
) -> MachineRecord | None:
    if name.endswith("-"):
        raise MachineError("A Hetzner machine name must end with a letter or digit.")
    if not network.ipv4 and not network.ipv6:
        raise MachineError("Choose at least one public IP family for SSH.")
    token = cloud_token()
    project = _project_label(terminal)

    sold_out = set()

    def catalog() -> list[Offer]:
        return [
            network.price(replace(offer, available=False))
            if offer.identity in sold_out
            else network.price(offer)
            for offer in load_catalog(token)
        ]

    offers = catalog()
    if not terminal:
        _review(inventory, name, project, recommend_offer(offers), network, None, token)
        typer.echo("Preview only. Open a terminal to confirm a purchase.")
        return
    selected = None
    key = None
    while (offer := select_offer(offers, selected)) is not None:
        if key is None:
            key = _select_operator_key(name, ssh_key)
            if key is None:
                break
        _review(inventory, name, project, offer, network, key, token)
        decision = _decision()
        if decision in {"n", "no"}:
            break
        if decision in {"b", "back"}:
            selected = offer
            continue
        offers = catalog()
        selected = next(
            (refreshed for refreshed in offers if refreshed.identity == offer.identity),
            None,
        )
        if selected != offer:
            typer.echo("Offer changed. Select and review a current offer to continue.")
            continue
        try:
            with setup_display(verbose) as progress:
                return purchase_hetzner(
                    inventory, name, project, token, offer, key, network, progress
                )
        except (OfferSoldOut, OfferChanged) as error:
            typer.echo(f"{error} Select and review a current offer to continue.")
            if isinstance(error, OfferSoldOut):
                sold_out.add(offer.identity)
            offers = catalog()
            selected = next(
                (
                    refreshed
                    for refreshed in offers
                    if refreshed.available and refreshed.identity == offer.identity
                ),
                None,
            )
    typer.echo("Cancelled.")


def show_allocation(record: MachineRecord) -> None:
    allocation = record.hetzner
    assert allocation is not None
    typer.echo(f"{record.name} allocated on Hetzner Cloud.")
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
        typer.echo(
            "In the authenticated Hetzner Console, open this server and wait for its "
            "login banner. Save the 'ASB machine' and 'ASB host key' lines in "
            "host-key.txt."
        )
