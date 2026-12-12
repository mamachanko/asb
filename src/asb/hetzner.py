import json
import os
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from urllib import request
from urllib.error import HTTPError

from asb.machine import MachineError

_API = "https://api.hetzner.cloud/v1"


@dataclass(frozen=True)
class Offer:
    location: str
    server_type: str
    architecture: str
    cores: int
    memory_gb: float
    disk_gb: int
    available: bool
    currency: str
    server_monthly: Decimal
    ipv4_monthly: Decimal
    ipv6_monthly: Decimal

    @property
    def total_monthly(self) -> Decimal:
        return self.server_monthly + self.ipv4_monthly + self.ipv6_monthly


def cloud_token() -> str:
    token = os.environ.get("HCLOUD_TOKEN", "").strip()
    if not token:
        raise MachineError(
            "Set HCLOUD_TOKEN to a token from the intended Hetzner Cloud project. "
            "In the Hetzner Console, open the project and go to Security → API Tokens. "
            "Read access is enough to preview an offer."
        )
    return token


def _get(path: str, token: str) -> dict:
    query = request.Request(f"{_API}{path}", method="GET")
    query.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with request.urlopen(query, timeout=10) as response:
            return json.load(response)
    except HTTPError as error:
        if error.code in {401, 403}:
            raise MachineError(
                "Hetzner rejected HCLOUD_TOKEN. Check the token in the intended "
                "Hetzner Cloud project's Security → API Tokens."
            ) from error
        raise MachineError(
            f"Hetzner Cloud catalog request failed (HTTP {error.code}). Try again."
        ) from error
    except OSError as error:
        raise MachineError(
            "Could not reach the Hetzner Cloud catalog. Try again."
        ) from error


def _server_types(token: str) -> Iterator[dict]:
    page = 1
    while True:
        response = _get(f"/server_types?per_page=50&page={page}", token)
        yield from response["server_types"]
        next_page = response["meta"]["pagination"]["next_page"]
        if next_page is None:
            return
        if not isinstance(next_page, int) or next_page <= page:
            raise ValueError("Invalid next catalog page")
        page = next_page


def _monthly_price(price: dict) -> Decimal:
    amount = Decimal(price["price_monthly"]["gross"])
    if not amount.is_finite() or amount < 0:
        raise ValueError("Invalid monthly price")
    return amount


def load_catalog(token: str) -> list[Offer]:
    """Read the project's gross monthly prices and per-location availability."""
    try:
        pricing = _get("/pricing", token)["pricing"]
        currency = pricing["currency"]
        if not isinstance(currency, str) or not currency:
            raise ValueError("Missing pricing currency")
        primary_ips = {
            (ip["type"], price["location"]): _monthly_price(price)
            for ip in pricing["primary_ips"]
            for price in ip["prices"]
        }
        offers = []
        for server_type in _server_types(token):
            locations = {
                location["name"]: location["available"] is True
                for location in server_type["locations"]
            }
            for price in server_type["prices"]:
                location = price["location"]
                if location not in locations or ("ipv4", location) not in primary_ips:
                    continue
                offers.append(
                    Offer(
                        location=location,
                        server_type=server_type["name"],
                        architecture=server_type["architecture"],
                        cores=server_type["cores"],
                        memory_gb=server_type["memory"],
                        disk_gb=server_type["disk"],
                        available=locations[location],
                        currency=currency,
                        server_monthly=_monthly_price(price),
                        ipv4_monthly=primary_ips["ipv4", location],
                        # Primary IPv6 is free and can be omitted from /pricing.
                        ipv6_monthly=primary_ips.get(("ipv6", location), Decimal(0)),
                    )
                )
        return offers
    except (KeyError, TypeError, ValueError, InvalidOperation) as error:
        raise MachineError(
            "Hetzner returned an invalid pricing or catalog response."
        ) from error


def recommend_offer(offers: list[Offer]) -> Offer:
    offer = min(
        (offer for offer in offers if offer.available),
        key=lambda offer: (
            offer.total_monthly,
            offer.location != "fsn1",
            offer.location,
            offer.server_type,
        ),
        default=None,
    )
    if offer is None:
        raise MachineError(
            "There are no available Hetzner offers with public IP pricing."
        )
    return offer
