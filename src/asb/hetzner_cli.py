import os
import select
import sys
from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import StrEnum
from itertools import zip_longest
from pathlib import Path
from time import monotonic

import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text

from asb.create_runtime import CancelCreation, confirm_step
from asb.hetzner import (
    Offer,
    PublicNetwork,
    load_catalog,
    recommend_offer,
)
from asb.hetzner_map import location_name
from asb.hetzner_picker import OfferPicker
from asb.hetzner_provision import (
    OfferChanged,
    OfferSoldOut,
    purchase_hetzner,
    tofu_directory,
)
from asb.machine import (
    HETZNER_IMAGE,
    HetznerAllocation,
    Inventory,
    MachineError,
    MachineRecord,
)
from asb.setup_display import setup_display
from asb.setup_output import scrub_setup_detail
from asb.ssh_identity import (
    OperatorKey,
    agent_keys,
    configured_agent,
    load_operator_key,
)
from asb.terminal_ui import (
    Click,
    clear_screen_input,
    current_screen_fd,
    draw_frame,
    interactive_screen,
    output_size,
    read_event,
    read_frame_event,
    set_choices,
    supports_interactive_screen,
)
from asb.theme import (
    ACCENT,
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

_REVIEW_QUIET_SECONDS = 1.0
_BILLING_NOTICE = "Hetzner bills the project that issued HCLOUD_TOKEN."
_CODING_TOOLS = "Codex · Claude Code · T3 Code"


def _location(offer: Offer | HetznerAllocation) -> str:
    city = location_name(offer.location)
    return f"{city} ({offer.location})" if city != offer.location else city


def offer_label(offer: Offer | HetznerAllocation) -> str:
    return f"{offer.server_type} · {_location(offer)}"


def _select_text_offer(
    offers: list[Offer],
    selected: Offer | None,
    *,
    notice: str,
) -> Offer | None:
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
    return offer if confirm_step("Review this offer?") else None


_KEY_HELP = (
    "ASB installs the public key for admin and agent. Your private key stays local."
)
_KEY_ORIGIN = "Keys from your local OpenSSH agent, separate from Hetzner project keys."
_HOST_KEY_HELP = "The server's host key identifies the machine separately."
_COMPACT_KEY_HELP = (
    "Adds admin/agent public key. Keep private key. Host key identifies VPS."
)


def _key_label(key: OperatorKey) -> str:
    label = key.path.name if key.path else key.label
    if key.path is None and ("/" in label or key.public_key in label):
        return "SSH login key"
    return scrub_setup_detail(label).replace("\n", " ") or "SSH login key"


def _key_source(key: OperatorKey, explicit: bool, *, compact: bool = False) -> str:
    label = _key_label(key)
    if key.path is None:
        return f"Local OpenSSH agent · {label}"
    if compact:
        source = "--ssh-key" if explicit else "Fallback file"
        return f"{source} · {label}"
    return f"Local file · {label}  ({'--ssh-key' if explicit else 'fallback'})"


def _agent_key_frame(
    size: os.terminal_size, keys: list[OperatorKey], selected: int
) -> tuple[list[Text], dict[int, int]]:
    width, height = size
    lines = [heading("Choose an SSH key")]
    footer = hints(("↑↓", "Move"), ("Enter", "Select"), ("Esc", "Back"))
    roomy = height >= 16
    if roomy:
        lines.append(Text())
    lines.extend(
        [
            Text(_KEY_ORIGIN, f"bold {INFO}"),
            Text(_KEY_HELP, INK),
            Text(_HOST_KEY_HELP, MUTED),
        ]
    )
    if roomy:
        lines.append(Text())
    console = Console(width=width)
    lines = [
        row for line in lines for row in line.wrap(console, width, overflow="fold")
    ]
    capacity = height - len(lines) - 2
    stacked = width < 94
    stride = (2 if stacked else 1) + int(roomy and stacked)
    visible = capacity // stride
    if visible < 1 or width < 55:
        return [
            heading("Choose an SSH key"),
            Text("Enlarge terminal to select a key.", WARN),
            hints(("Esc", "Back")),
        ][: max(1, height - 1)], {}
    first = min(max(0, selected - visible // 2), max(0, len(keys) - visible))
    hits = {}
    for index in range(first, min(first + visible, len(keys))):
        key = keys[index]
        active = selected == index
        marker = "  ▸ " if active else "    "
        label = Text(_key_label(key), f"bold {GOOD}" if active else INK)
        label.truncate(
            width - 4 if stacked else min(40, width - 58),
            overflow="ellipsis",
            pad=not stacked,
        )
        row = Text.assemble((marker, GOOD), label)
        fingerprint = Text(key.fingerprint, INFO if active else MUTED)
        rows = [row]
        if stacked:
            rows.append(Text.assemble("    ", fingerprint))
        else:
            row.append("    ")
            row.append(fingerprint)
        for row in rows:
            if active:
                row.pad_right(max(0, width - row.cell_len))
                row.stylize(f"on {SELECTION}")
            lines.append(row)
            hits[len(lines)] = index
        if roomy and stacked:
            lines.append(Text())
    if roomy and not stacked and len(lines) < height - 2:
        lines.append(Text())
    lines.append(footer)
    return lines, hits


def _pick_agent_key(
    keys: list[OperatorKey], previous: OperatorKey | None
) -> OperatorKey | None:
    selected = next(
        (
            i
            for i, key in enumerate(keys)
            if previous and key.fingerprint == previous.fingerprint
        ),
        0,
    )
    if not supports_interactive_screen():
        typer.echo(_KEY_ORIGIN)
        typer.echo(_KEY_HELP)
        typer.echo(_HOST_KEY_HELP)
        for number, key in enumerate(keys, 1):
            typer.echo(f"{number}. {_key_label(key)} · {key.fingerprint}")
        choices = {str(number): key for number, key in enumerate(keys, 1)}
        while True:
            answer = typer.prompt(
                "Choose an SSH key (number, b to go back, q to cancel)",
                default=str(selected + 1),
            ).strip()
            if answer.lower() in {"q", "cancel"}:
                raise CancelCreation
            if answer.lower() in {"b", "back"}:
                return None
            if answer in choices:
                return choices[answer]

    console = Console(force_terminal=True)
    with interactive_screen() as fd:
        clear_screen_input(fd)
        while True:
            size = output_size()
            lines, hits = _agent_key_frame(size, keys, selected)
            draw_frame(console, lines, size)
            event = read_frame_event(fd, size)
            if event == "cancel":
                return None
            if event == "activate" and hits:
                return keys[selected]
            if isinstance(event, Click) and event.y in hits and output_size() == size:
                return keys[hits[event.y]]
            if event in ("up", "previous"):
                selected = max(0, selected - 1)
            if event in ("down", "next"):
                selected = min(len(keys) - 1, selected + 1)


def _operator_keys(name: str, path: Path | None) -> list[OperatorKey]:
    if path is not None:
        return [load_operator_key(path)]
    keys = agent_keys(configured_agent(name))
    if not keys:
        try:
            return [load_operator_key(None)]
        except MachineError as error:
            raise MachineError(
                "No usable keys in the local OpenSSH agent or the fallback file "
                "id_ed25519.pub. Unlock your agent or pass --ssh-key with a public key."
            ) from error
    return keys


def _review(
    inventory: Inventory,
    name: str,
    offer: Offer,
    network: PublicNetwork,
    key: OperatorKey | None,
    *,
    explicit: bool,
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
    table.add_row("Available offer", f"{_location(offer)} · {offer.server_type}")
    table.add_row(
        "Capacity",
        f"{offer.architecture} · {offer.cores} vCPU · {offer.memory_gb:g} GB RAM"
        f" · {offer.disk_gb} GB disk",
    )
    table.add_row("Image", f"Ubuntu 24.04 LTS ({HETZNER_IMAGE})")
    table.add_row("Coding tools", _CODING_TOOLS)
    if key is not None:
        table.add_row("SSH login key", _key_source(key, explicit))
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
        console.print(_KEY_HELP)
        console.print(_HOST_KEY_HELP)
        console.print("Creating this machine starts billing.")
        console.print(_BILLING_NOTICE)


class _ReviewAction(StrEnum):
    create = "Create machine"
    change = "Change offer"
    cancel = "Cancel"


def _decision() -> _ReviewAction | None:
    if sys.stdin.isatty():
        if os.name != "posix":
            raise MachineError("Purchase confirmation requires a POSIX terminal.")
        typer.echo("Wait for the prompt. ASB discards early replies to avoid charges.")
        fd = sys.stdin.fileno()
        clear_screen_input(fd)
        while select.select([fd], [], [], _REVIEW_QUIET_SECONDS)[0]:
            clear_screen_input(fd)
        clear_screen_input(fd)
    choices = {
        "y": _ReviewAction.create,
        "yes": _ReviewAction.create,
        "b": None,
        "back": None,
        "n": _ReviewAction.cancel,
        "no": _ReviewAction.cancel,
    }
    while True:
        reply = (
            typer.prompt(
                "Create machine? (y/N, b to go back, n to cancel)",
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
        active = index == focused
        control = button(
            f"{'▸ ' if active else '  '}{action}",
            active and (ready or not primary),
            GOOD if primary else INFO,
        )
        if primary and not ready:
            control.stylize("dim")
        if rows[-1] and rows[-1].cell_len + control.cell_len + 2 > width:
            rows.append(Text())
        line = rows[-1]
        if line:
            line.append("  ")
        left = line.cell_len + 1
        line.append(control)
        hits.append((len(rows) - 1, left, line.cell_len))
    return rows, hits


def _review_frame(
    size: os.terminal_size,
    name: str,
    offer: Offer,
    network: PublicNetwork,
    key: OperatorKey,
    *,
    explicit: bool = False,
    focused: int = 0,
    quiet: bool = True,
) -> tuple[list[Text], list[tuple[int, int, int]], bool]:
    width, height = size
    console = Console(width=width)

    def price(amount: Decimal) -> str:
        return f"{amount:.2f} {offer.currency}"

    def wrap_groups(*groups: list[Text]) -> list[list[Text]]:
        return [
            [
                row
                for line in group
                for row in line.wrap(console, width, overflow="fold")
            ]
            for group in groups
        ]

    ipv4 = price(offer.ipv4_monthly) if network.ipv4 else "off"
    ipv6 = price(offer.ipv6_monthly) if network.ipv6 else "off"
    families = [
        family
        for enabled, family in ((network.ipv4, "IPv4"), (network.ipv6, "IPv6"))
        if enabled
    ]
    protocols = " and ".join(families)
    machine = Text.assemble(
        (name, f"bold {INK}"),
        (" · ", EDGE),
        (offer_label(offer), f"bold {INFO}"),
    )
    capacity = Text(
        f"{offer.architecture} · {offer.cores} vCPU · {offer.memory_gb:g} GB RAM"
        f" · {offer.disk_gb} GB disk",
        INK,
    )
    total = Text.assemble(
        (price(offer.total_monthly) + "/month", f"bold {GOOD}"),
        ("  incl. VAT", MUTED),
    )
    stacked_overview = [
        machine,
        Text.assemble(capacity, (" · Ubuntu 24.04 LTS", MUTED)),
        Text.assemble(("Estimated total  ", f"bold {ACCENT}"), total),
    ]
    rates = Text(
        f"Server {price(offer.server_monthly)} · IPv4 {ipv4} · IPv6 {ipv6}", MUTED
    )
    if width >= 100 and height >= 20:
        left = [
            Text("MACHINE", f"bold {ACCENT}"),
            machine,
            capacity,
            Text("Ubuntu 24.04 LTS", MUTED),
        ]
        right = [
            Text("Estimated total", f"bold {ACCENT}"),
            total,
            Text(f"Server {price(offer.server_monthly)}", INK),
            Text(f"IPv4 {ipv4} · IPv6 {ipv6}", MUTED),
        ]
        column = 60
        left = [row for line in left for row in line.wrap(console, column - 4)]
        overview = []
        for row, cost in zip_longest(left, right, fillvalue=Text()):
            line = row.copy()
            line.pad_right(column - line.cell_len)
            line.append(cost)
            overview.append(line)
    else:
        overview = [*stacked_overview, rates]
    fingerprint = Text(key.fingerprint, INFO)
    access = [
        Text.assemble(
            ("SSH LOGIN  ", f"bold {ACCENT}"),
            (_key_source(key, explicit), f"bold {INK}"),
        ),
        fingerprint,
        Text(_KEY_HELP, INK),
        Text(_HOST_KEY_HELP, MUTED),
        Text(f"Ingress · SSH (TCP 22) over {protocols}", MUTED),
    ]
    billing = [
        Text("Creating this machine starts billing.", f"bold {WARN}"),
        Text(_BILLING_NOTICE, INK),
    ]
    groups = wrap_groups(overview, access, billing)
    buttons, hits = _review_buttons(width, focused, quiet)
    available = height - 3 - len(buttons)
    if sum(map(len, groups)) > available:
        source = Text(_key_source(key, explicit, compact=True), f"bold {INK}")
        source.truncate(width, overflow="ellipsis")
        ingress = f" · SSH TCP 22 {'+'.join(families)}"
        groups = wrap_groups(
            [*stacked_overview, rates.copy().append(ingress)],
            [
                source,
                fingerprint,
                Text(_COMPACT_KEY_HELP, INK),
            ],
            [
                Text(
                    "Creation starts billing in the project that issued HCLOUD_TOKEN.",
                    f"bold {WARN}",
                )
            ],
        )
    spare = available - sum(map(len, groups))
    lines = [heading("Review machine")]
    if spare < 0 or width < 50:
        lines.extend(
            [
                Text("Enlarge terminal to review all charges.", WARN),
                hints(("Esc", "Back")),
            ]
        )
        return lines[: max(1, height - 1)], [], False
    if spare:
        groups[0].append(Text(_CODING_TOOLS, MUTED))
        spare -= 1
    # Give a compact choice list priority over decorative blank rows.
    spare -= 1
    for index, group in enumerate(groups):
        if spare >= (3, 1, 2)[index]:
            lines.append(Text())
        lines.extend(group)
    if spare >= 4:
        lines.append(Text())
    hits = [(len(lines) + 1 + row, left, right) for row, left, right in hits]
    lines.extend(buttons)
    if spare >= 5:
        lines.append(Text())
    if quiet:
        lines.append(hints(("Tab", "Move"), ("Enter", "Select"), ("Esc", "Back")))
    else:
        lines.append(Text("Release Enter for 1s to prevent accidental charges.", WARN))
    return lines, hits, quiet


def _screen_review(
    fd: int,
    name: str,
    offer: Offer,
    network: PublicNetwork,
    key: OperatorKey,
    *,
    explicit: bool,
) -> _ReviewAction | None:
    console = Console(force_terminal=True)
    actions = list(_ReviewAction)
    focused = 0
    rendered = None
    # Enter may still be repeating from the offer or key picker.
    clear_screen_input(fd)
    ready_at = None
    while True:
        size = output_size()
        if rendered is not None and size != rendered[0]:
            ready_at = None
        remaining = (
            _REVIEW_QUIET_SECONDS
            if ready_at is None
            else max(0.0, ready_at - monotonic())
        )
        frame = (size, focused, remaining == 0)
        if frame != rendered:
            lines, hits, ready = _review_frame(
                size,
                name,
                offer,
                network,
                key,
                explicit=explicit,
                focused=focused,
                quiet=remaining == 0,
            )
            draw_frame(console, lines, size)
            rendered = frame
            if not hits:
                ready_at = None
            elif ready_at is None:
                ready_at = monotonic() + _REVIEW_QUIET_SECONDS
        if not select.select([fd], [], [], min(0.25, remaining) if remaining else 0.25)[
            0
        ]:
            continue
        event = read_event(fd)
        if event == "cancel":
            return None
        if output_size() != size or not hits:
            ready_at = rendered = None
            continue
        if event in ("up", "previous"):
            focused = (focused - 1) % len(actions)
        elif event in ("down", "next"):
            focused = (focused + 1) % len(actions)
        elif isinstance(event, Click):
            selection = next(
                (
                    index
                    for index, (row, left, right) in enumerate(hits)
                    if event.y == row and left <= event.x <= right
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


@dataclass
class HetznerChoices:
    picker: OfferPicker | None = None
    key: OperatorKey | None = None
    sold_out: set[tuple[str, str]] = field(default_factory=set)


def _review_with_key(
    inventory: Inventory,
    name: str,
    offer: Offer,
    network: PublicNetwork,
    ssh_key: Path | None,
    choices: HetznerChoices,
) -> OperatorKey | None:
    _screen_status("Finding local SSH keys")
    if ssh_key is not None and choices.key is not None:
        keys = [choices.key]
    else:
        keys = _operator_keys(name, ssh_key)
    fd = current_screen_fd()
    while True:
        key = keys[0] if len(keys) == 1 else _pick_agent_key(keys, choices.key)
        if key is None:
            return None
        choices.key = key
        if fd is None:
            _review(inventory, name, offer, network, key, explicit=ssh_key is not None)
            decision = _decision()
        else:
            decision = _screen_review(
                fd, name, offer, network, key, explicit=ssh_key is not None
            )
        if decision == _ReviewAction.cancel:
            raise CancelCreation
        if decision == _ReviewAction.create:
            return key
        if decision == _ReviewAction.change or len(keys) == 1:
            return None


def create_hetzner(
    inventory: Inventory,
    name: str,
    *,
    terminal: bool,
    ssh_key: Path | None,
    network: PublicNetwork,
    verbose: bool,
    token: str,
    initial_catalog: list[Offer] | None,
    choices: HetznerChoices,
    can_go_back: bool,
) -> MachineRecord | None:
    if name.endswith("-"):
        raise MachineError("A Hetzner machine name must end with a letter or digit.")
    if not network.ipv4 and not network.ipv6:
        raise MachineError("Choose at least one public IP family for SSH.")
    sold_out = choices.sold_out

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

    def refresh_reviewed_offer(reviewed: Offer) -> Offer | None:
        return next(
            (
                offer
                for offer in refresh_catalog()
                if offer.available and offer.identity == reviewed.identity
            ),
            None,
        )

    if initial_catalog is None or sold_out:
        _screen_status("Loading Hetzner offers")
        offers = refresh_catalog()
    else:
        offers = [network.price(offer) for offer in initial_catalog]
    if not terminal:
        _review(inventory, name, recommend_offer(offers), network, None, explicit=False)
        typer.echo("Preview only. Open a terminal to confirm a purchase.")
        return
    selected = None
    notice = ""
    picker = choices.picker
    if picker is not None:
        picker.reload_catalog = lambda: refresh_catalog(explicit=True)
        picker.refresh(offers)
    elif supports_interactive_screen():
        picker = choices.picker = OfferPicker(
            offers,
            reload_catalog=lambda: refresh_catalog(explicit=True),
            can_go_back=can_go_back,
        )
    while True:
        set_choices(runtime="Hetzner Cloud", name=name)
        offer = (
            picker.pick()
            if picker is not None
            else _select_text_offer(offers, selected, notice=notice)
        )
        if offer is None:
            return None
        notice = ""
        set_choices(
            runtime="Hetzner Cloud",
            name=name,
            offer=offer_label(offer),
        )
        key = _review_with_key(inventory, name, offer, network, ssh_key, choices)
        if key is None:
            selected = offer
            continue
        _screen_status("Checking the reviewed quote")
        selected = refresh_reviewed_offer(offer)
        if selected != offer:
            reason = (
                "Previous offer unavailable." if selected is None else "Offer changed."
            )
            notice = f"{reason} Select and review a current offer to continue."
            if picker is not None:
                picker.refresh(offers, notice=notice)
            continue
        try:
            with setup_display(
                verbose, screen_title=f"Setting up Hetzner machine · {name}"
            ) as progress:
                return purchase_hetzner(
                    inventory, name, token, offer, key, network, progress
                )
        except (OfferSoldOut, OfferChanged) as error:
            notice = f"{error} Select and review a current offer to continue."
            if isinstance(error, OfferSoldOut):
                sold_out.add(offer.identity)
            selected = refresh_reviewed_offer(offer)
            if picker is not None:
                picker.refresh(offers, notice=notice)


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
