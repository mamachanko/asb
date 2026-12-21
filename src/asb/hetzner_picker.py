"""Rich terminal offer picker for guided Hetzner creation."""

import select
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from math import log1p
from operator import attrgetter
from queue import Empty, Queue
from threading import Thread

from rich.console import Console
from rich.text import Text

from asb import theme
from asb.hetzner import Offer, recommend_offer
from asb.hetzner_map import distance_km, location_chart, location_name
from asb.ip_location import IpLocation, lookup_ip_location
from asb.machine import MachineError
from asb.terminal_ui import (
    Click,
    draw_frame,
    inline_height,
    interactive_screen,
    output_size,
    read_event,
)

_CPU, _RAM, _COST, _ARCH = theme.WARN, theme.INFO, theme.GOOD, theme.ACCENT
_DISK = "#d8ca79"
_INK, _MUTED, _EDGE = theme.INK, theme.MUTED, theme.EDGE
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
    line: Text, value: float, minimum: float, maximum: float, width: int, color: str
) -> None:
    # Normalize by the smallest visible capacity so a 20 GB disk and one
    # CPU start at the same point when both comparison ranges double.
    ratio = log1p(value / minimum) / log1p(maximum / minimum) if value > 0 else 0
    units = round(width * 8 * ratio)
    whole, eighths = divmod(max(1, units) if value > 0 else 0, 8)
    partial = "▏▎▍▌▋▊▉"[eighths - 1] if eighths else ""
    line.append("█" * whole + partial, style=f"bold {color}")
    line.append("─" * (width - whole - bool(partial)), style=_EDGE)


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
        can_go_back: bool = False,
    ) -> None:
        self.expanded = False
        self.sort = 0
        self.focus = "rows"
        self.hits: list[_Hit] = []
        self.overlay = _LocationOverlay()
        self.reload_catalog = reload_catalog
        self.notice = ""
        self.selected_row: int | None = None
        self.cancel_label = "Back" if can_go_back else "Cancel"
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
        self.name_width = max([4, *(len(offer.server_type) for offer in offers)])
        self.price_width = max([7, *(len(self._price(offer)) for offer in offers)])
        self.arch_width = max([4, *(len(offer.architecture) for offer in offers)])

    def _scale(self, visible: list[Offer]) -> None:
        self.capacity_range = {}
        self.capacity_digits = {}
        for name, *_ in _CAPACITIES:
            values = [getattr(offer, name) for offer in visible]
            self.capacity_range[name] = (
                min((value for value in values if value > 0), default=1),
                max(values, default=0),
            )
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

    def _actions(self, width: int) -> list[tuple[str, str]]:
        expansion = "Show preferred offers" if self.expanded else "Show all offers"
        sort, _ = _SORTS[self.sort]
        sort_label = f"Sort: {sort}" if width >= 95 else sort.replace(" ", "")
        actions = [
            ("toggle", f"[A] {expansion}"),
            ("sort", f"[S] {sort_label}"),
            ("refresh", "[R] Refresh"),
            ("cancel", f"[Esc] {self.cancel_label}"),
        ]
        if self.selected is not None:
            actions.insert(
                0, ("review", "[Enter] Review" if width >= 95 else "↵ Review")
            )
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
        return f"{offer.total_monthly:.2f} {offer.currency}/mo"

    def _offer_head(self, offer: Offer | None, width: int) -> Text:
        gap = " " * (4 if width >= 76 else 2 if width >= 52 else 1)
        city_width = 13 if width >= 76 else 11 if width >= 52 else 4
        if offer is None:
            return Text(
                f"   {'PLAN':{self.name_width}}{gap}{'MONTHLY':>{self.price_width}}"
                f"{gap}{'LOCATION' if city_width >= 8 else 'SITE':{city_width}}"
                f"{gap}ARCH",
                _MUTED,
            )
        city = location_name(offer.location) if city_width > 4 else offer.location
        marker = " ▸ " if offer == self.selected else "   "
        head = Text.assemble(
            (marker, f"bold {_RAM}"),
            (f"{offer.server_type:{self.name_width}}{gap}", f"bold {_INK}"),
            (f"{self._price(offer):>{self.price_width}}", f"bold {_COST}"),
            (f"{gap}{city:{city_width}}{gap}", _INK),
        )
        if head.cell_len + self.arch_width + len(gap) + 1 <= width:
            head.append(f"{offer.architecture:{self.arch_width}}{gap}", _ARCH)
        if not offer.available:
            head.append("Sold out" if head.cell_len + 8 <= width else "✕", theme.DANGER)
        elif offer == self.recommended:
            head.append("★ Recommended" if head.cell_len + 13 <= width else "★", _CPU)
        return head

    def _capacity_row(self, offer: Offer, width: int) -> Text:
        indent = 3
        for abbreviated, gap in ((False, 3 if width >= 72 else 2), (True, 1)):
            labels = []
            for name, full, short, _ in _CAPACITIES:
                template = short if abbreviated else full
                value = getattr(offer, name)
                padding = self.capacity_digits[name]
                labels.append(template.format(f"{value:>{padding}g}"))
            label_width = sum(map(len, labels))
            bar_width = min(24, (width - indent - 2 * gap - label_width - 3) // 3)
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
                    row,
                    getattr(offer, name),
                    *self.capacity_range[name],
                    bar_width,
                    color,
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
                row.stylize_before(f"on {theme.SELECTION}")
            if not offer.available:
                row.stylize("dim")
        return rows

    def _buttons(self, width: int, height: int) -> list[tuple[Text, list[_Hit]]]:
        rows: list[tuple[Text, list[_Hit]]] = [(Text(), [])]
        for target, label in self._actions(width):
            if width < 35 and height < 14 and target not in {"review", "toggle"}:
                continue
            focused = self.focus == target
            label = ("▸" if focused else " ") + label
            button = theme.button(label, focused, _COST if target == "review" else _RAM)
            buttons, hits = rows[-1]
            if buttons and buttons.cell_len + 1 + button.cell_len > width:
                buttons, hits = Text(), []
                rows.append((buttons, hits))
            if buttons:
                buttons.append(" ")
            start = buttons.cell_len + 1
            buttons.append_text(button)
            buttons.truncate(width, overflow="ellipsis")
            hits.append(_Hit(start, buttons.cell_len, 0, target))
        return rows

    def _help(self, width: int, height: int) -> Text:
        if width < 35 and height < 14:
            return theme.hints(("L", "Locate"), ("Esc", self.cancel_label))
        line = theme.hints(("↑↓", "Browse"), ("Tab", "Move"), ("L", "Locate"))
        if line.cell_len > width:
            return theme.hints(("↑↓", "Browse"), ("L", "Locate"))
        return line

    def frame(self, width: int, height: int) -> list[Text]:
        self.hits.clear()
        side = min(52, max(24, width * 27 // 100)) if width >= 77 and height >= 8 else 0
        left = width - side - 2 if side else width
        header = theme.heading("Choose an offer")
        subtitle = "Hetzner Cloud · Monthly incl. public IPs"
        lines = [header]
        if width >= 67:
            header.append(f"    {subtitle}", _MUTED)
        elif height >= 12:
            lines.append(Text(subtitle, _MUTED))
        if height >= 28:
            lines.append(Text())
        if width >= 52 and height >= 17:
            lines.append(self._offer_head(None, left))
        buttons = self._buttons(width, height)
        status = self.notice or ("No available offers" if self.selected is None else "")
        # Favor another pair of capacity rows in short, wide terminals.
        scale = "Bars · log scale for visible offers"
        inline_scale = height < 17 and header.cell_len + 4 + len(scale) <= width
        if inline_scale:
            header.append("    " + scale, _MUTED)
        reserve = (height >= 11 and not inline_scale) or (
            bool(status) and height >= len(lines) + len(buttons) + 4
        )
        footer_height = len(buttons) + 1 + reserve
        body_height = max(1, height - 1 - len(lines) - footer_height)
        locations: list[Text] = []
        if side:
            chart_height = min(
                side // 2, max(0, body_height - 4 - bool(self.overlay.origin))
            )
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
        # Spend spare height on breathing room without losing the first
        # nine offers. Omit the gap after the last visible plan.
        gap = 0
        if choices and detail:
            gap = max(0, min(2, available_rows // min(9, len(choices)) - row_height))
        limit = (available_rows + gap) // (row_height + gap)
        selected_index = choices.index(self.selected) if self.selected in choices else 0
        target_row = limit // 2 if self.selected_row is None else self.selected_row
        offset = min(
            max(0, selected_index - min(target_row, limit - 1)),
            max(0, len(choices) - limit),
        )
        if self.selected is not None and self.selected_row is None:
            self.selected_row = selected_index - offset
        visible = choices[offset : offset + limit]
        self._scale(visible)
        for offer in visible:
            if pane:
                pane.extend(Text() for _ in range(gap))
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
        if reserve:
            label = "All" if self.expanded else "Preferred"
            scope = f"{label} · {offset + 1}-{offset + len(visible)} of {len(choices)}"
            summary = Text(status or scope, _CPU if status else _MUTED)
            if not inline_scale and summary.cell_len + len(scale) + 4 <= width:
                summary.append("    " + scale, _MUTED)
            elif not status:
                summary = Text(scale, _MUTED)
            lines.append(summary)
        for button_row, hits in buttons:
            number = len(lines) + 1
            if number <= height - 1:
                self.hits.extend(
                    _Hit(hit.left, hit.right, number, hit.target) for hit in hits
                )
            lines.append(button_row)
        lines.append(self._help(width, height))
        if self.focus != "rows" and not any(
            hit.target == self.focus for hit in self.hits
        ):
            self.focus = "rows"
        return lines[: max(1, height - 1)]

    def pick(self) -> Offer | None:
        """Choose one available offer or cancel in an interactive POSIX terminal."""
        console = Console(highlight=False, force_terminal=True)
        with interactive_screen() as fd:
            while True:
                self.overlay.update()
                size = output_size()
                # Keep the comparison rows in short terminals. Reserve one
                # line for a compact trail once the column headers fit.
                height = inline_height(size.lines - int(size.lines >= 18))
                draw_frame(console, self.frame(size.columns, height), size)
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
                        draw_frame(console, self.frame(size.columns, height), size)
                        try:
                            self.refresh(self.reload_catalog())
                        except MachineError as error:
                            self.notice = str(error)
                    break
