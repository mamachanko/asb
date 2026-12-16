import json
import os
from collections.abc import Iterator
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from urllib import request
from urllib.error import HTTPError
from urllib.parse import urlencode

from asb.machine import INVENTORY_LABEL, MACHINE_LABEL, MachineError, MachineRecord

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
    def identity(self) -> tuple[str, str]:
        return self.location, self.server_type

    @property
    def total_monthly(self) -> Decimal:
        return self.server_monthly + self.ipv4_monthly + self.ipv6_monthly


@dataclass(frozen=True)
class PublicNetwork:
    ipv4: bool = True
    ipv6: bool = True

    def price(self, offer: Offer) -> Offer:
        return replace(
            offer,
            ipv4_monthly=offer.ipv4_monthly if self.ipv4 else Decimal(0),
            ipv6_monthly=offer.ipv6_monthly if self.ipv6 else Decimal(0),
        )


def cloud_token() -> str:
    token = os.environ.get("HCLOUD_TOKEN", "").strip()
    if not token:
        raise MachineError(
            "Set HCLOUD_TOKEN to a token from the intended Hetzner Cloud project. "
            "In the Hetzner Console, open the project and go to Security → API Tokens. "
            "Read access previews offers. Purchasing requires read and write access."
        )
    return token


def _request(
    path: str, token: str, *, missing_ok: bool = False, method: str = "GET"
) -> dict | None:
    query = request.Request(f"{_API}{path}", method=method)
    query.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with request.urlopen(query, timeout=10) as response:
            data = json.load(response)
            if not isinstance(data, dict):
                raise ValueError
            return data
    except HTTPError as error:
        if error.code == 404 and missing_ok:
            return None
        if error.code in {401, 403}:
            raise MachineError(
                "Hetzner rejected HCLOUD_TOKEN. Check the token in the intended "
                "Hetzner Cloud project's Security → API Tokens."
            ) from error
        raise MachineError(
            f"Hetzner Cloud request failed (HTTP {error.code}). Try again."
        ) from error
    except OSError as error:
        raise MachineError("Could not reach Hetzner Cloud. Try again.") from error
    except ValueError as error:
        raise MachineError("Hetzner Cloud returned invalid JSON.") from error


def _get(path: str, token: str) -> dict:
    response = _request(path, token)
    assert response is not None
    return response


def get_resource_by_id(token: str, resource: str, native_id: str | int) -> dict | None:
    response = _request(f"/{resource}s/{native_id}", token, missing_ok=True)
    if response is None:
        return None
    try:
        item = response[resource]
        if type(item["id"]) is int and str(item["id"]) == str(native_id):
            return item
    except (KeyError, TypeError):
        pass
    raise MachineError(f"Hetzner returned an invalid {resource} identity.")


def primary_ip_id_by_address(token: str, address: str) -> int | None:
    try:
        matches = list(_list(token, "primary_ips", ip=address))
        if not matches:
            return None
        (item,) = matches
        native_id = item["id"]
        if type(native_id) is int and native_id > 0 and item["ip"] == address:
            return native_id
    except (KeyError, TypeError, ValueError):
        pass
    raise MachineError(f"Hetzner returned an ambiguous Primary IP for {address}.")


def _list(token: str, resource: str, **filters: str) -> Iterator[dict]:
    page = 1
    while True:
        query = urlencode({"per_page": 50, "page": page, **filters})
        response = _get(f"/{resource}?{query}", token)
        yield from response[resource]
        next_page = response["meta"]["pagination"]["next_page"]
        if next_page is None:
            return
        if not isinstance(next_page, int) or next_page <= page:
            raise ValueError("Invalid next page")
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
        for server_type in _list(token, "server_types"):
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


def ownership_labels(record: MachineRecord) -> dict[str, str]:
    return {INVENTORY_LABEL: record.inventory_id, MACHINE_LABEL: record.id}


def firewall_name(record: MachineRecord) -> str:
    return f"asb-{record.id}-ssh"


def _owned_resource(
    record: MachineRecord, token: str, resource: str, name: str, known_id: str | None
) -> dict | None:
    labels = ownership_labels(record)
    selector = ",".join(f"{key}={value}" for key, value in labels.items())
    try:
        by_labels = list(_list(token, resource, label_selector=selector))
        by_name = list(_list(token, resource, name=name))
        if not by_labels and not by_name:
            return None
        if (
            len(by_labels) == len(by_name) == 1
            and type(by_labels[0]["id"]) is int
            and by_labels[0]["id"] > 0
            and by_labels[0]["id"] == by_name[0]["id"]
            and by_labels[0]["name"] == name
            and all(
                by_labels[0]["labels"].get(key) == value
                for key, value in labels.items()
            )
            and (known_id is None or str(by_labels[0]["id"]) == known_id)
        ):
            return by_labels[0]
    except (KeyError, TypeError, ValueError) as error:
        raise MachineError(
            f"Hetzner returned an invalid {resource} identity."
        ) from error
    raise MachineError(
        f"Hetzner ownership is ambiguous for {name!r}. Check the {resource} in "
        f"Hetzner Console for ASB labels matching {record.id}."
    )


def get_owned_server(record: MachineRecord, token: str) -> dict | None:
    server = _owned_resource(record, token, "servers", record.name, record.provider_id)
    if server is None:
        return None
    allocation = record.hetzner
    assert allocation is not None
    try:
        if (
            server["location"]["name"] == allocation.location
            and server["server_type"]["name"] == allocation.server_type
            and server["server_type"]["architecture"] == allocation.architecture
            and server["image"]["name"] == record.image
            and isinstance(server["status"], str)
        ):
            return server
    except (KeyError, TypeError) as error:
        raise MachineError("Hetzner returned an invalid server identity.") from error
    raise MachineError("Hetzner server identity differs from the recorded purchase.")


def power_on_server(server_id: int, token: str) -> None:
    _request(f"/servers/{server_id}/actions/poweron", token, method="POST")


def get_owned_firewall(record: MachineRecord, token: str) -> dict | None:
    allocation = record.hetzner
    assert allocation is not None
    return _owned_resource(
        record, token, "firewalls", firewall_name(record), allocation.firewall_id
    )


def assigned_primary_ips(server: dict) -> dict[str, int]:
    try:
        network = server["public_net"]
        ids = {}
        for family in ("ipv4", "ipv6"):
            interface = network[family]
            native_id = 0 if interface is None else interface["id"]
            if type(native_id) is not int or native_id < 0:
                raise ValueError
            if native_id:
                ids[family] = native_id
        if len(set(ids.values())) == len(ids):
            return ids
    except (KeyError, TypeError, ValueError):
        pass
    raise MachineError("Hetzner returned invalid Primary IP identities.")
