"""Rich terminal offer picker for guided Hetzner creation."""

import select
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from math import sqrt
from operator import attrgetter
from queue import Empty, Queue
from threading import Thread

from rich.console import Console
from rich.text import Text

from asb.hetzner import Offer, recommend_offer
from asb.hetzner_map import distance_km, location_chart, location_name
from asb.ip_location import IpLocation, lookup_ip_location
from asb.machine import MachineError
from asb.terminal_ui import (
    Click,
    draw_frame,
    interactive_screen,
    output_size,
    read_event,
)

_CPU, _RAM, _COST, _ARCH = "#ffb369", "#65d8ff", "#9ae79e", "#c5a1ff"
_DISK = "#d8ca79"
_INK, _MUTED, _EDGE, _HIGHLIGHT = "#e9f4f4", "#9bb6bd", "#477681", "#152b33"
_PREFERRED = ("fsn1", "nbg1", "hel1")


@dataclass(frozen=True)
class _Hit:
    left: int
    right: int
    row: int
    target: Offer | str


_SORTS: tuple[tuple[str, Callable[[Offer], Decimal | float]], ...] = (
    ("Price ↑", attrgetter("total_monthly")),
    ("CPU ↓", lambda offer: -offer.cores),
    ("RAM ↓", lambda offer: -offer.memory_gb),
    ("Disk ↓", lambda offer: -offer.disk_gb),
)
_CAPACITIES = (
    ("cores", "{} vCPU", "{} CPU", _CPU),
    ("memory_gb", "{} GB RAM", "{}G RAM", _RAM),
    ("disk_gb", "{} GB disk", "{}G disk", _DISK),
)


def _price_order(offer: Offer) -> tuple[Decimal, str, str]:
    return offer.total_monthly, offer.location, offer.server_type


def _add_meter(
    line: Text, value: float, maximum: float, width: int, color: str
) -> None:
    # The square-root scale gives small offers room to differ in fractional cells.
    units = round(width * 8 * sqrt(value / maximum)) if maximum else 0
    whole, eighths = divmod(max(1, units) if value > 0 else 0, 8)
    partial = "▏▎▍▌▋▊▉"[eighths - 1] if eighths else ""
    line.append("█" * whole + partial, style=f"bold {color}")
    line.append("─" * (width - whole - bool(partial)), style="#4c6672")


class _LocationOverlay:
    def __init__(self) -> None:
        self.origin: IpLocation | None = None
        self.status = "Your location is off"
        self._results: Queue[IpLocation | None] | None = None

    @property
    def pending(self) -> bool:
        return self._results is not None

    def toggle(self) -> None:
        if self.pending or self.origin is not None:
            self._results = None
            self.origin = None
            self.status = "Your location is off"
            return
        results: Queue[IpLocation | None] = Queue()
        self._results = results
        self.status = "Looking up IP via ipwho.is…"
        Thread(target=lambda: results.put(lookup_ip_location()), daemon=True).start()

    def update(self) -> bool:
        if self._results is None:
            return False
        try:
            self.origin = self._results.get_nowait()
        except Empty:
            return False
        self._results = None
        self.status = (
            "Approximate IP location"
            if self.origin
            else ("IP lookup unavailable · retry")
        )
        return True

    def labels(self, code: str) -> list[Text]:
        if not self.origin:
            return [Text(f" {self.status}", _MUTED)]
        labels = [Text(f" ● {self.origin.label} · IP estimate", _ARCH)]
        distance = distance_km(code, self.origin)
        if distance is not None:
            labels.append(Text(f"   ≈ {distance:,.0f} km apart", _MUTED))
        return labels


class OfferPicker:
    """Keep terminal browsing state for one guided create invocation."""

    def __init__(
        self,
        offers: list[Offer],
        *,
        reload_catalog: Callable[[], list[Offer]],
    ) -> None:
        self.expanded = False
        self.sort = 0
        self.focus = "rows"
        self.hits: list[_Hit] = []
        self.overlay = _LocationOverlay()
        self.reload_catalog = reload_catalog
        self.notice = ""
        self.selected_row: int | None = None
        self._set_offers(offers, None)

    def _set_offers(self, offers: list[Offer], anchor: Offer | None) -> None:
        self.offers = sorted(offers, key=_price_order)
        self.recommended = (
            recommend_offer(offers)
            if any(offer.available for offer in offers)
            else None
        )
        self.selected = next(
            (
                offer
                for offer in self.offers
                if anchor and offer.available and offer.identity == anchor.identity
            ),
            self.recommended,
        )
        self.preferred: list[Offer] = []
        for location in _PREFERRED:
            in_location = [offer for offer in self.offers if offer.location == location]
            in_location.sort(key=lambda offer: not offer.available)
            self.preferred.extend(in_location[:3])
        for offer in (self.recommended, self.selected):
            if offer is not None and offer not in self.preferred:
                self.preferred.append(offer)
        self.name_width = max((len(offer.server_type) for offer in offers), default=0)
        self.price_width = max((len(self._price(offer)) for offer in offers), default=0)
        self.capacity_max = {}
        self.capacity_digits = {}
        for name, *_ in _CAPACITIES:
            values = [getattr(offer, name) for offer in offers]
            self.capacity_max[name] = max(values, default=0)
            self.capacity_digits[name] = max(
                (len(f"{value:g}") for value in values), default=0
            )

    def refresh(self, offers: list[Offer], *, notice: str = "") -> None:
        previous = self.selected
        self._set_offers(offers, previous)
        unavailable = previous is not None and (
            self.selected is None or previous.identity != self.selected.identity
        )
        if unavailable:
            self.selected_row = None
        if self.selected is None:
            self.notice = "No available offers. Press R to refresh."
            if unavailable:
                self.notice = f"Previous offer unavailable. {self.notice}"
        elif notice:
            self.notice = notice
        elif unavailable:
            self.notice = "Previous offer unavailable. Selected the recommendation."
        else:
            self.notice = "Prices and availability refreshed."

    @property
    def choices(self) -> list[Offer]:
        _, sort_key = _SORTS[self.sort]
        offers = self.offers if self.expanded else self.preferred or self.offers
        return sorted(offers, key=lambda offer: (sort_key(offer), _price_order(offer)))

    def _actions(self) -> list[tuple[str, str]]:
        expansion = "Show preferred offers" if self.expanded else "Show all offers"
        sort, _ = _SORTS[self.sort]
        actions = [("toggle", expansion), ("sort", f"Sort: {sort}")]
        if self.selected is not None:
            actions.insert(0, ("review", "Review"))
        actions.append(("refresh", "Refresh"))
        actions.append(("cancel", "Cancel"))
        return actions

    def handle(self, event: str | Click | None) -> Offer | str | None:
        if isinstance(event, Click):
            target = next(
                (
                    hit.target
                    for hit in self.hits
                    if hit.row == event.y and hit.left <= event.x <= hit.right
                ),
                None,
            )
            if isinstance(target, Offer):
                self.selected, self.focus = target, "rows"
                self.selected_row = None
                return None
            event = target
        if event == "activate":
            event = self.focus
        if event in {"rows", "review"}:
            return self.selected
        if event in {"cancel", "refresh"}:
            return event
        if event == "locate":
            self.overlay.toggle()
        if event == "sort":
            self.sort = (self.sort + 1) % len(_SORTS)
            self.selected_row = None
        if event == "toggle":
            self.expanded = not self.expanded
            if self.selected not in self.choices:
                self.selected = self.recommended
            self.focus = "rows"
            self.selected_row = None
        if event in {"next", "previous"}:
            step = 1 if event == "next" else -1
            actions = [
                "rows",
                *(hit.target for hit in self.hits if isinstance(hit.target, str)),
            ]
            self.focus = actions[(actions.index(self.focus) + step) % len(actions)]
        if event in {"up", "down"} and self.selected is not None:
            available = [offer for offer in self.choices if offer.available]
            step = 1 if event == "down" else -1
            self.selected = available[
                (available.index(self.selected) + step) % len(available)
            ]
            self.focus = "rows"
            self.selected_row = None
        return None

    def _location_label(self, code: str) -> Text:
        city = location_name(code)
        if city == code:
            return Text(f" {code} · map unavailable", _MUTED)
        return Text(f" ◆ {city} · {code}", _CPU)

    def _location_rows(self, width: int, chart_height: int) -> list[Text]:
        if self.selected is None:
            return []
        code = self.selected.location
        labels = [self._location_label(code), *self.overlay.labels(code)]
        if chart_height == 0:
            return labels
        inner = width - 2
        chart = location_chart(code, self.overlay.origin, inner, chart_height)

        def frame(line: Text) -> Text:
            line.truncate(inner, overflow="ellipsis", pad=True)
            return Text.assemble(("│", _EDGE), line, ("│", _EDGE))

        return [
            Text("╭" + "─" * inner + "╮", _EDGE),
            *(frame(line) for line in chart),
            *(frame(line) for line in labels),
            Text("╰" + "─" * inner + "╯", _EDGE),
        ]

    @staticmethod
    def _price(offer: Offer) -> str:
        return f"{offer.total_monthly:.2f} {offer.currency}"

    def _offer_head(self, offer: Offer, width: int) -> Text:
        marker = " ▸ " if offer == self.selected else "   "
        location = location_name(offer.location) if width >= 55 else offer.location
        head = Text.assemble(
            (marker, _RAM),
            (f"{offer.server_type:{self.name_width}}  ", f"bold {_INK}"),
            (f"{self._price(offer):>{self.price_width}}", f"bold {_COST}"),
        )
        if not offer.available:
            head.append(f"  {location}  Sold out", _MUTED)
        else:
            head.append(f"  {location}", _INK)
            if offer == self.recommended:
                head.append("  ★ Recommended" if width >= 54 else "  ★", _CPU)
            if width >= 42:
                head.append(f"  {offer.architecture}", _ARCH)
        return head

    def _capacity_row(self, offer: Offer, width: int) -> Text:
        indent = 3
        for abbreviated, gap in ((False, 2), (True, 1)):
            labels = []
            for name, full, short, _ in _CAPACITIES:
                template = short if abbreviated else full
                value = getattr(offer, name)
                padding = self.capacity_digits[name]
                labels.append(template.format(f"{value:>{padding}g}"))
            label_width = sum(map(len, labels))
            bar_width = min(12, (width - indent - 2 * gap - label_width - 3) // 3)
            if bar_width >= 4:
                break
        row = Text(" " * indent)
        for (name, _, _, color), label in zip(_CAPACITIES, labels, strict=True):
            if row.cell_len > indent:
                row.append(" " * gap)
            row.append(label, color)
            if bar_width >= 4:
                row.append(" ")
                _add_meter(
                    row, getattr(offer, name), self.capacity_max[name], bar_width, color
                )
        return row

    def _offer_rows(self, offer: Offer, width: int, detail: bool) -> list[Text]:
        head = self._offer_head(offer, width)
        if detail:
            rows = [head, self._capacity_row(offer, width)]
        else:
            capacity = f"{offer.cores}C {offer.memory_gb:g}G RAM {offer.disk_gb}G disk"
            if head.cell_len + len(capacity) + 2 <= width:
                head.append(f"  {capacity}", _MUTED)
            rows = [head]
        for row in rows:
            row.truncate(width, overflow="ellipsis", pad=True)
            if offer == self.selected:
                row.stylize_before(f"on {_HIGHLIGHT}")
            if not offer.available:
                row.stylize("dim")
        return rows

    def _buttons(self, width: int, height: int) -> list[tuple[Text, list[_Hit]]]:
        rows: list[tuple[Text, list[_Hit]]] = [(Text(), [])]
        padding = " " if width >= 70 else ""
        for target, label in self._actions():
            if width < 35 and height < 14 and target not in {"review", "toggle"}:
                continue
            button = f"{padding}{label}{padding}"
            buttons, hits = rows[-1]
            if buttons and buttons.cell_len + 1 + len(button) > width:
                buttons, hits = Text(), []
                rows.append((buttons, hits))
            if buttons:
                buttons.append(" ")
            active = self.focus == target or (
                target == "review" and self.focus == "rows"
            )
            style = (
                f"bold underline black on {_RAM}"
                if active
                else f"bold {_INK} on #31434e"
            )
            start = buttons.cell_len + 1
            buttons.append(button, style)
            buttons.truncate(width, overflow="ellipsis")
            hits.append(_Hit(start, buttons.cell_len, 0, target))
        return rows

    def _help(self, width: int) -> Text:
        for label in (
            "↑ ↓ browse · Enter · Tab focus · A offers · S sort · R refresh"
            " · L locate · Esc cancel",
            "↑ ↓ · Enter · A offers · S sort · R refresh · L locate · Esc cancel",
            "↑ ↓ · Enter · Tab · A S R · L locate · Esc",
            "↑↓ · Enter · A S R · L locate · Esc",
            "↑↓ · Enter · A S R L · Esc",
            "↑↓ · A S R L · Esc",
        ):
            if len(label) + 2 <= width:
                break
        return Text(f"  {label}", _MUTED)

    def frame(self, width: int, height: int) -> list[Text]:
        self.hits.clear()
        side = min(39, max(24, width // 4)) if width >= 77 and height >= 8 else 0
        left = width - side - 2 if side else width
        header = Text.assemble(
            ("  asb", f"bold {_RAM}"),
            ("  /  machine create", f"bold {_INK}"),
        )
        subtitle = "Hetzner Cloud · Monthly incl. public IPs"
        lines = [header]
        if width >= 67:
            header.append(f"    {subtitle}", _MUTED)
        elif height >= 12:
            lines.append(Text(f"  {subtitle}", _MUTED))
        buttons = self._buttons(width, height)
        footer_height = len(buttons) + 1
        status = self.notice or ("No available offers" if self.selected is None else "")
        # Reserve a line for provider feedback even when the catalog must scroll.
        if status and height >= footer_height + 3:
            footer_height += 1
        body_height = max(1, height - 1 - len(lines) - footer_height)
        locations: list[Text] = []
        if side:
            chart_height = min(9, max(0, body_height - 4 - bool(self.overlay.origin)))
            side_rows = self._location_rows(side, chart_height)
        else:
            side_rows = []
            if height >= 10:
                chart_height = 3 if body_height >= 14 and width >= 27 else 0
                locations = self._location_rows(min(40, width), chart_height)

        choices = self.choices
        available_rows = max(1, body_height - len(locations))
        pane: list[Text] = []
        detail = available_rows >= 2
        row_height = 2 if detail else 1
        limit = max(1, available_rows // row_height)
        selected_index = choices.index(self.selected) if self.selected in choices else 0
        target_row = limit // 2 if self.selected_row is None else self.selected_row
        offset = min(
            max(0, selected_index - min(target_row, limit - 1)),
            max(0, len(choices) - limit),
        )
        if self.selected is not None and self.selected_row is None:
            self.selected_row = selected_index - offset
        for offer in choices[offset : offset + limit]:
            for line in self._offer_rows(offer, left, detail):
                if offer.available:
                    self.hits.append(_Hit(1, left, len(lines) + len(pane) + 1, offer))
                pane.append(line)

        for index in range(min(body_height, max(len(pane), len(side_rows)))):
            line = pane[index] if index < len(pane) else Text()
            if index < len(side_rows):
                line.truncate(left, overflow="ellipsis", pad=True)
                line.append("  ")
                line.append_text(side_rows[index])
            lines.append(line)
        lines.extend(locations)
        if status and footer_height > len(buttons) + 1:
            lines.append(Text(f"  {status}", _CPU))
        for button_row, hits in buttons:
            number = len(lines) + 1
            if number <= height - 1:
                self.hits.extend(
                    _Hit(hit.left, hit.right, number, hit.target) for hit in hits
                )
            lines.append(button_row)
        lines.append(self._help(width))
        if self.focus != "rows" and not any(
            hit.target == self.focus for hit in self.hits
        ):
            self.focus = "rows"
        return lines[: max(1, height - 1)]

    def pick(self) -> Offer | None:
        """Choose one available offer or cancel in a mouse-enabled POSIX terminal."""
        console = Console(highlight=False, force_terminal=True)
        try:
            with interactive_screen() as fd:
                while True:
                    self.overlay.update()
                    size = output_size()
                    draw_frame(console, self.frame(size.columns, size.lines), size)
                    while size == output_size() and not self.overlay.update():
                        timeout = 0.1 if self.overlay.pending else 0.25
                        if not select.select([fd], [], [], timeout)[0]:
                            continue
                        result = self.handle(read_event(fd))
                        if result == "cancel":
                            return None
                        if isinstance(result, Offer):
                            self.notice = ""
                            return result
                        if result == "refresh":
                            self.notice = "Refreshing prices and availability…"
                            draw_frame(
                                console, self.frame(size.columns, size.lines), size
                            )
                            try:
                                self.refresh(self.reload_catalog())
                            except MachineError as error:
                                self.notice = str(error)
                        break
        except KeyboardInterrupt:
            return None
