import os
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from asb.hetzner import (
    Offer,
    OperatorKey,
    PublicNetwork,
    cloud_token,
    load_catalog,
    load_operator_key,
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
from asb.terminal_ui import supports_interactive_screen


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
    # a public identifier that can be compared with the Console's activity log.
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
            key = load_operator_key(ssh_key)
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
    if allocation.host_verified_at:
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
