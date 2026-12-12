"""Draw the terminal map from Natural Earth's public-domain 1:110m land data."""

import math
import zlib
from dataclasses import dataclass
from functools import cache, lru_cache
from importlib.resources import files

from rich.text import Text


# Coordinates are representative city locations, to match the offer's location label.
@dataclass(frozen=True)
class _Place:
    name: str
    point: tuple[float, float]
    bounds: tuple[int, int, int, int]


_EUROPE = (-14, 35, 38, 66)
_WORLD = (-180, 180, -90, 90)
_LOCATIONS = {
    "ash": _Place("Ashburn", (-77.49, 39.04), (-97, -57, 26, 52)),
    "fsn1": _Place("Falkenstein", (12.37, 50.48), _EUROPE),
    "hel1": _Place("Helsinki", (24.94, 60.17), _EUROPE),
    "hil": _Place("Hillsboro", (-122.99, 45.52), (-141, -102, 30, 58)),
    "nbg1": _Place("Nuremberg", (11.08, 49.45), _EUROPE),
    "sin": _Place("Singapore", (103.82, 1.35), (86, 124, -13, 14)),
}
_BRAILLE_BITS = ((1, 8), (2, 16), (4, 32), (64, 128))
_GRID_WIDTH = 720


@dataclass(frozen=True)
class IpLocation:
    label: str
    point: tuple[float, float]


def location_name(code: str) -> str:
    place = _LOCATIONS.get(code)
    return place.name if place else code


def distance_km(code: str, origin: IpLocation) -> float | None:
    place = _LOCATIONS.get(code)
    if place is None:
        return None
    longitude, latitude = map(math.radians, place.point)
    origin_longitude, origin_latitude = map(math.radians, origin.point)
    haversine = (
        math.sin((latitude - origin_latitude) / 2) ** 2
        + math.cos(latitude)
        * math.cos(origin_latitude)
        * math.sin((longitude - origin_longitude) / 2) ** 2
    )
    return 12742 * math.asin(math.sqrt(min(1, haversine)))


@cache
def _land() -> bytes:
    return zlib.decompress(files("asb").joinpath("hetzner-land.z").read_bytes())


@lru_cache(maxsize=32)
def _basemap(
    bounds: tuple[int, int, int, int], width: int, height: int
) -> tuple[str, ...]:
    west, east, south, north = bounds
    land = _land()
    rows = []
    for row in range(height):
        cells = []
        for column in range(width):
            bits = 0
            for dot_row, dot_weights in enumerate(_BRAILLE_BITS):
                y = north - (row + (dot_row + 0.5) / 4) * (north - south) / height
                grid_row = int((90 - y) * 2) * _GRID_WIDTH
                for dot_column, weight in enumerate(dot_weights):
                    x = west + (column + (dot_column + 0.5) / 2) * (east - west) / width
                    if land[grid_row + int((x + 180) * 2)]:
                        bits |= weight
            cells.append(chr(0x2800 + bits) if bits else " ")
        rows.append("".join(cells))
    return tuple(rows)


def location_chart(
    code: str, origin: IpLocation | None, width: int, height: int
) -> list[Text]:
    place = _LOCATIONS.get(code)
    west, east, south, north = bounds = place.bounds if place else _WORLD
    if origin:
        longitude, latitude = origin.point
        if not (west < longitude < east and south < latitude < north):
            west, east, south, north = bounds = _WORLD

    def cell(point: tuple[float, float]) -> tuple[int, int]:
        longitude, latitude = point
        return (
            min(width - 1, max(0, int((longitude - west) / (east - west) * width))),
            min(height - 1, max(0, int((north - latitude) / (north - south) * height))),
        )

    target = cell(place.point) if place else None
    source = cell(origin.point) if origin else None
    lines = []
    for row, cells in enumerate(_basemap(bounds, width, height)):
        line = Text(style="#5eaaa9 on #112831")
        for column, glyph in enumerate(cells):
            position = (column, row)
            if position == target:
                line.append("◉" if position == source else "◆", "bold #ffbe73")
            elif position == source:
                line.append("●", "bold #c1a0ff")
            else:
                line.append(glyph)
        lines.append(line)
    return lines
