import os
from decimal import Decimal

import typer
from rich.console import Console
from rich.table import Table

from asb.hetzner import cloud_token, load_catalog, recommend_offer
from asb.machine import Inventory, MachineError

_LOCATIONS = {
    "ash": "Ashburn",
    "fsn1": "Falkenstein",
    "hel1": "Helsinki",
    "hil": "Hillsboro",
    "nbg1": "Nuremberg",
    "sin": "Singapore",
}


def _project_label(terminal: bool) -> str:
    project = os.environ.get("HCLOUD_PROJECT", "").strip()
    if project:
        return f"{project} (HCLOUD_PROJECT)"
    if not terminal:
        raise MachineError(
            "Set HCLOUD_PROJECT to the project name shown in Hetzner Console."
        )
    while not project:
        project = typer.prompt("Hetzner Cloud project name from the Console").strip()
    return project


def preview_offer(inventory: Inventory, name: str, *, terminal: bool) -> None:
    token = cloud_token()
    project = _project_label(terminal)
    offer = recommend_offer(load_catalog(token))

    def money(amount: Decimal) -> str:
        return f"{amount:.2f} {offer.currency}"

    city = _LOCATIONS.get(offer.location)
    location = f"{city} ({offer.location})" if city else offer.location
    console = Console(highlight=False, markup=False)
    if terminal:
        console.print(
            f"Recommended: {location} · {offer.server_type}"
            f" · {money(offer.total_monthly)}/month"
        )
        if not typer.confirm("Review this offer?", default=True):
            typer.echo("Cancelled.")
            return

    table = Table(
        title="Hetzner offer preview", box=None, pad_edge=False, show_header=False
    )
    table.add_column(style="bold")
    table.add_column()
    table.add_row("Machine", name)
    table.add_row("Hetzner project label", project)
    table.add_row("Available offer", f"{location} · {offer.server_type}")
    table.add_row(
        "Capacity",
        f"{offer.architecture} · {offer.cores} vCPU · {offer.memory_gb:g} GB RAM"
        f" · {offer.disk_gb} GB disk",
    )
    table.add_row("Server", money(offer.server_monthly))
    table.add_row("Public IPv4", money(offer.ipv4_monthly))
    table.add_row("Public IPv6", money(offer.ipv6_monthly))
    table.add_row("Estimated monthly total", money(offer.total_monthly))
    console.print(table)
    typer.echo(f"ASB inventory  {inventory.root / '.asb'}")
    console.print(
        "Check the project label against the project that issued HCLOUD_TOKEN."
    )
    console.print("Read-only preview. Prices include applicable VAT.")
    if terminal:
        typer.prompt("Press Enter to cancel", default="", show_default=False)
        typer.echo("Cancelled.")
