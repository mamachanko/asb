"""Rich terminal offer picker for guided Hetzner creation."""

import json
import os
import re
import select
import shutil
import sys
from dataclasses import dataclass
from decimal import Decimal
from queue import Empty, Queue
from threading import Thread
from urllib import request

from rich.console import Console
from rich.text import Text

from asb.hetzner import Offer, recommend_offer
from asb.hetzner_map import IpLocation, distance_km, location_chart, location_name

_CPU, _RAM, _COST, _ARCH = "#ffb369", "#65d8ff", "#9ae79e", "#c5a1ff"
_INK, _MUTED, _EDGE, _HIGHLIGHT = "#e9f4f4", "#9bb6bd", "#477681", "#152b33"
_PREFERRED = ("fsn1", "nbg1", "hel1")
_OPEN_SCREEN = "\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1006h"
_CLOSE_SCREEN = "\x1b[?1006l\x1b[?1000l\x1b[?25h\x1b[?1049l"


@dataclass(frozen=True)
class _Click:
    x: int
    y: int


@dataclass(frozen=True)
class _Hit:
    left: int
    right: int
    row: int
    target: Offer | str


def supports_visual_picker() -> bool:
    return (
        os.name == "posix"
        and sys.stdin.isatty()
        and sys.stdout.isatty()
        and os.environ.get("TERM") != "dumb"
    )


def _read_event(fd: int) -> str | _Click | None:
    data = os.read(fd, 1)
    if data == b"\x1b":
        while len(data) < 32 and select.select([fd], [], [], 0.05)[0]:
            byte = os.read(fd, 1)
            if not byte:
                break
            data += byte
            if len(data) > 2 and b"@" <= byte <= b"~":
                break
    mouse = re.fullmatch(rb"\x1b\[<(\d+);(\d+);(\d+)([Mm])", data)
    if mouse:
        button, x, y = map(int, mouse.groups()[:3])
        if button == 0 and mouse[4] == b"M":
            return _Click(x, y)
        return {64: "up", 65: "down"}.get(button)
    return {
        b"": "cancel",
        b"\x03": "cancel",
        b"\x1b": "cancel",
        b"\r": "activate",
        b"\n": "activate",
        b" ": "activate",
        b"\t": "next",
        b"\x1b[Z": "previous",
        b"\x1b[A": "up",
        b"\x1b[B": "down",
        b"\x1b[C": "next",
        b"\x1b[D": "previous",
        b"a": "toggle",
        b"l": "locate",
        b"q": "cancel",
    }.get(data)


def _offer_order(offer: Offer) -> tuple[int, str, Decimal, str]:
    location_order = (
        _PREFERRED.index(offer.location)
        if offer.location in _PREFERRED
        else len(_PREFERRED)
    )
    return location_order, offer.location, offer.total_monthly, offer.server_type


def _add_meter(
    line: Text, value: float, maximum: float, width: int, color: str
) -> None:
    filled = max(1, round(width * value / maximum)) if value > 0 else 0
    line.append("━" * filled, style=f"bold {color}")
    line.append("─" * (width - filled), style="#4c6672")


def _output_size() -> os.terminal_size:
    try:
        size = os.get_terminal_size(sys.stdout.fileno())
        if size.columns > 0 and size.lines > 0:
            return size
    except OSError:
        pass
    return shutil.get_terminal_size()


def _lookup_ip(results: Queue[IpLocation | None]) -> None:
    try:
        # Send only the opt-in IP lookup, without the provider token.
        with request.urlopen(
            "https://ipwho.is/?fields=success,city,latitude,longitude", timeout=4
        ) as response:
            data = json.load(response)
        longitude = float(data["longitude"])
        latitude = float(data["latitude"])
        if data.get("success") is not True or not (
            -180 <= longitude <= 180 and -90 <= latitude <= 90
        ):
            raise ValueError("Invalid IP location")
        label = "".join(
            char for char in str(data.get("city") or "") if char.isprintable()
        ).strip()[:24]
        results.put(IpLocation(label or "Your location", (longitude, latitude)))
    except (OSError, KeyError, TypeError, ValueError, OverflowError):
        results.put(None)


class _LocationOverlay:
    def __init__(self) -> None:
        self.origin: IpLocation | None = None
        self.status = "Your location is off"
        self.pending = False
        self.results: Queue[IpLocation | None] = Queue()

    def toggle(self) -> None:
        if self.pending:
            return
        if self.origin:
            self.origin = None
            self.status = "Your location is off"
            return
        self.pending = True
        self.status = "Looking up IP via ipwho.is…"
        Thread(target=_lookup_ip, args=(self.results,), daemon=True).start()

    def update(self) -> bool:
        try:
            self.origin = self.results.get_nowait()
        except Empty:
            return False
        self.pending = False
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


class _Picker:
    def __init__(self, offers: list[Offer], selected: Offer | None) -> None:
        self.recommended = recommend_offer(offers)
        self.offers = sorted(offers, key=_offer_order)
        self.selected = next(
            (
                offer
                for offer in self.offers
                if selected
                and offer.available
                and (offer.location, offer.server_type)
                == (selected.location, selected.server_type)
            ),
            self.recommended,
        )
        self.preferred: list[Offer] = []
        for location in _PREFERRED:
            in_location = [offer for offer in self.offers if offer.location == location]
            in_location.sort(key=lambda offer: not offer.available)
            self.preferred.extend(in_location[:3])
        for offer in (self.recommended, self.selected):
            if offer not in self.preferred:
                self.preferred.append(offer)
        self.expanded = False
        self.focus = "rows"
        self.hits: list[_Hit] = []
        self.overlay = _LocationOverlay()
        self.cpu_max = max(offer.cores for offer in self.offers)
        self.ram_max = max(offer.memory_gb for offer in self.offers)

    @property
    def choices(self) -> list[Offer]:
        return self.offers if self.expanded else self.preferred

    def _actions(self, width: int) -> list[tuple[str, str]]:
        compact = width < 50
        expansion = "Preferred" if self.expanded else "All offers"
        if compact:
            locate = "Hide IP" if self.overlay.origin else "IP"
        else:
            locate = "Hide my location" if self.overlay.origin else "Locate me by IP"
        return [
            ("review", "Review"),
            ("toggle", expansion),
            ("locate", locate),
            ("cancel", "Cancel"),
        ]

    def handle(self, event: str | _Click | None) -> Offer | str | None:
        if isinstance(event, _Click):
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
                return None
            event = target
        if event == "activate":
            event = self.focus
        if event in {"rows", "review"}:
            return self.selected
        if event == "cancel":
            return "cancel"
        if event == "locate":
            self.overlay.toggle()
        if event == "toggle":
            self.expanded = not self.expanded
            if self.selected not in self.choices:
                self.selected = self.recommended
            self.focus = "rows"
        if event in {"next", "previous"}:
            step = 1 if event == "next" else -1
            actions = ["rows", *(target for target, _ in self._actions(0))]
            self.focus = actions[(actions.index(self.focus) + step) % len(actions)]
        if event in {"up", "down"}:
            available = [offer for offer in self.choices if offer.available]
            step = 1 if event == "down" else -1
            self.selected = available[
                (available.index(self.selected) + step) % len(available)
            ]
            self.focus = "rows"
        return None

    def _offer_rows(self, offer: Offer, width: int, compact: bool) -> list[Text]:
        marker = " ▸ " if offer == self.selected else "   "
        display_location = (
            location_name(offer.location) if width >= 46 else offer.location
        )
        price = (
            f"{offer.total_monthly:.2f} {offer.currency}"
            if offer.available
            else "Sold out"
        )
        head = Text.assemble(
            (marker, _RAM),
            (offer.server_type, f"bold {_INK}"),
            (f"  {display_location}", _INK),
            (f"  {offer.architecture}", _ARCH),
        )
        if offer == self.recommended:
            head.append("  ★ Recommended" if width >= 64 else " ★", _CPU)
        head.truncate(max(1, width - len(price) - 3), overflow="ellipsis")
        head.append(" " * max(1, width - head.cell_len - len(price) - 2))
        head.append(price, f"bold {_COST}" if offer.available else _MUTED)

        detail = Text.assemble(("   ", _INK), (f"{offer.cores} vCPU ", _CPU))
        bar_width = min(12, max(2, (width - 44) // 2))
        _add_meter(detail, offer.cores, self.cpu_max, bar_width, _CPU)
        detail.append(f"   {offer.memory_gb:g} GB RAM ", _RAM)
        _add_meter(detail, offer.memory_gb, self.ram_max, bar_width, _RAM)
        detail.append(f"   {offer.disk_gb} GB disk", _MUTED)
        rows = [head] if compact else [head, detail]
        for row in rows:
            row.truncate(width, overflow="ellipsis", pad=True)
            if offer == self.selected:
                row.stylize_before(f"on {_HIGHLIGHT}")
            if not offer.available:
                row.stylize("dim")
        return rows

    def _location_label(self) -> Text:
        code = self.selected.location
        city = location_name(code)
        if city == code:
            return Text(f" {code} · map unavailable", _MUTED)
        return Text(f" ◆ {city} · {code}", _CPU)

    def _map_rows(self, width: int, height: int) -> list[Text]:
        inner = width - 2
        code = self.selected.location
        chart = location_chart(code, self.overlay.origin, inner, height)

        def frame(line: Text) -> Text:
            line.truncate(inner, overflow="ellipsis", pad=True)
            return Text.assemble(("│", _EDGE), line, ("│", _EDGE))

        return [
            Text("╭" + "─" * inner + "╮", _EDGE),
            frame(Text("  SERVER LOCATION", f"bold {_INK}")),
            *(frame(line) for line in chart),
            frame(self._location_label()),
            *(frame(line) for line in self.overlay.labels(code)),
            Text("╰" + "─" * inner + "╯", _EDGE),
        ]

    def _buttons(self, width: int, row_number: int) -> Text:
        buttons = Text("  " if width >= 50 else "")
        for target, label in self._actions(width):
            active = self.focus == target or (
                target == "review" and self.focus == "rows"
            )
            style = (
                f"bold underline black on {_RAM}"
                if active
                else f"bold {_INK} on #31434e"
            )
            start = buttons.cell_len + 1
            buttons.append(f" {label} " if width >= 50 else label, style)
            self.hits.append(_Hit(start, buttons.cell_len, row_number, target))
            buttons.append(" ")
        return buttons

    def frame(self, width: int, height: int) -> list[Text]:
        self.hits.clear()
        side = min(40, max(23, width // 3)) if width >= 78 and height >= 14 else 0
        left = width - side - 3 if side else width
        stacked = not side and width >= 26 and height >= 23
        choices = self.choices
        lines = [
            Text.assemble(
                ("  asb", f"bold {_RAM}"), ("   /   machine create", f"bold {_INK}")
            ),
            Text("  Hetzner Cloud", _MUTED),
        ]
        if height >= 14:
            lines.append(Text())
        pane = [
            Text.assemble(
                ("  MACHINE CAPACITY", f"bold {_INK}"),
                ("    Monthly incl. public IPs", _MUTED),
            ),
            Text(),
        ]
        footer_rows = 3
        body_height = height - len(lines) - footer_rows - 1
        map_height = min(12, max(1, body_height - 5 - bool(self.overlay.origin)))
        map_rows = self._map_rows(side, map_height) if side else []
        if not side and height >= 11:
            location_rows = (
                self._map_rows(width - 2, 3)
                if stacked
                else [
                    self._location_label(),
                    *self.overlay.labels(self.selected.location),
                ]
            )
        else:
            location_rows = []
        # Keep the location and navigation controls visible when the catalog scrolls.
        pane_limit = body_height - len(location_rows)
        compact = pane_limit - len(pane) < 4
        limit = max(1, (pane_limit - len(pane)) // (1 if compact else 2))
        offset = min(
            max(0, choices.index(self.selected) - limit // 2),
            max(0, len(choices) - limit),
        )
        for offer in choices[offset : offset + limit]:
            for line in self._offer_rows(offer, left, compact):
                if offer.available:
                    self.hits.append(_Hit(1, left, len(lines) + len(pane) + 1, offer))
                pane.append(line)

        for index in range(max(len(pane), len(map_rows))):
            line = pane[index] if index < len(pane) else Text()
            line.truncate(left, overflow="ellipsis", pad=True)
            if index < len(map_rows):
                line.append("  ")
                line.append_text(map_rows[index])
            lines.append(line)
        lines.extend(location_rows)
        lines.append(
            Text.assemble(
                (f"  {self.selected.server_type}", _INK),
                (f"  {self.selected.cores} vCPU", _CPU),
                (f"  {self.selected.memory_gb:g} GB RAM", _RAM),
                (f"  {self.selected.disk_gb} GB disk", _MUTED),
            ),
        )
        lines.append(self._buttons(width, len(lines) + 1))
        help_text = (
            "Click to select · ↑ ↓ browse · Enter · Tab focus · A offers "
            "· L locate · Esc cancel"
            if width >= 88
            else "↑ ↓ · Enter · Tab · A · L · Esc"
        )
        lines.append(Text(f"  {help_text}", _MUTED))
        return lines[: max(1, height - 1)]


def select_offer(offers: list[Offer], selected: Offer | None = None) -> Offer | None:
    """Choose one available offer or cancel in a mouse-enabled POSIX terminal."""
    import termios
    import tty

    picker = _Picker(offers, selected)
    console = Console(highlight=False, force_terminal=True)
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        sys.stdout.write(_OPEN_SCREEN)
        while True:
            size = _output_size()
            console.size = size
            lines = picker.frame(size.columns, size.lines)
            with console.capture() as capture:
                for line in lines:
                    console.print(line, overflow="ellipsis", no_wrap=True)
            sys.stdout.write(
                "\x1b[H" + capture.get().replace("\n", "\x1b[K\n") + "\x1b[J"
            )
            sys.stdout.flush()
            while size == _output_size() and not picker.overlay.update():
                timeout = 0.1 if picker.overlay.pending else 0.25
                if select.select([fd], [], [], timeout)[0]:
                    result = picker.handle(_read_event(fd))
                    if result == "cancel":
                        return None
                    if isinstance(result, Offer):
                        return result
                    break
    except KeyboardInterrupt:
        return None
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        sys.stdout.write(_CLOSE_SCREEN)
        sys.stdout.flush()
