"""Look up an approximate public IP location after the operator opts in."""

import json
from dataclasses import dataclass
from urllib import request


@dataclass(frozen=True)
class IpLocation:
    label: str
    point: tuple[float, float]


def lookup_ip_location() -> IpLocation | None:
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
        return IpLocation(label or "Your location", (longitude, latitude))
    except (OSError, KeyError, TypeError, ValueError, OverflowError):
        return None
