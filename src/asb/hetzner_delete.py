"""Verify, preview, and retire an ASB-managed Hetzner allocation."""

import hmac
import ipaddress
import json
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from asb.deletion_approval import recheck_deletion_target, verify_impact
from asb.hetzner import (
    assigned_primary_ips,
    cloud_token,
    get_owned_firewall,
    get_owned_server,
    get_resource_by_id,
    primary_ip_id_by_address,
)
from asb.hetzner_provision import (
    _FIREWALL,
    _PLAN,
    _PROVIDER_VERSION,
    _SERVER,
    _OpenTofu,
    _token_digest,
    tofu_directory,
)
from asb.machine import (
    HetznerDeletionProgress,
    Inventory,
    MachineError,
    MachineRecord,
    _save,
)
from asb.machine_recovery import resume_command


@dataclass(frozen=True)
class PrimaryIP:
    family: str
    native_id: int
    state: str
    attached_address: str | None


@dataclass(frozen=True)
class HetznerDeletionPlan:
    root: Path
    machine_id: str
    name: str
    inventory_id: str
    directory: Path
    server_id: str | None
    firewall_id: str | None
    server_state: str
    firewall_present: bool
    primary_ips: tuple[PrimaryIP, ...]

    @property
    def requires_destroy(self) -> bool:
        return self.server_state != "missing" or self.firewall_present


def _workspace(tofu: _OpenTofu) -> None:
    directory = tofu.directory
    config = directory / "machine.tf.json"
    try:
        if directory.resolve() != directory or any(
            (directory / name).is_symlink()
            for name in ("machine.tf.json", "terraform.tfstate", ".terraform")
        ):
            raise ValueError
        if not directory.exists():
            return
        if any(
            path.name != config.name
            and path.name.endswith((".tf", ".tf.json", ".tofu", ".tofu.json"))
            for path in directory.iterdir()
        ):
            raise ValueError
        if not config.exists() and not (directory / "terraform.tfstate").exists():
            return
        settings = json.loads(config.read_text())
        resources = settings["resource"]
        if (
            set(settings) != {"terraform", "resource"}
            or settings["terraform"]
            != {
                "required_providers": {
                    "hcloud": {
                        "source": "hetznercloud/hcloud",
                        "version": _PROVIDER_VERSION,
                    }
                }
            }
            or set(resources) != {"hcloud_server", "hcloud_firewall"}
            or set(resources["hcloud_server"]) != {"machine"}
            or set(resources["hcloud_firewall"]) != {"ssh"}
            or set(resources["hcloud_server"]["machine"])
            != {
                "name",
                "location",
                "server_type",
                "image",
                "labels",
                "user_data",
                "firewall_ids",
                "public_net",
            }
            or set(resources["hcloud_firewall"]["ssh"]) != {"name", "labels", "rule"}
        ):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise MachineError(
            f"OpenTofu workspace at {directory} differs from ASB's configuration. "
            "Inspect the workspace before retrying deletion."
        ) from error


def _ip_address(family: str, value: str) -> str:
    if family == "ipv4":
        return str(ipaddress.IPv4Address(value))
    return str(ipaddress.IPv6Network(value))


def _state_addresses(values: dict) -> dict[str, str]:
    return {
        family: _ip_address(family, values[field])
        for family, field in (("ipv4", "ipv4_address"), ("ipv6", "ipv6_network"))
        if values.get(field)
    }


def _primary_ips(
    record: MachineRecord,
    token: str,
    server_id: str | None,
    server: dict | None,
    server_state: dict | None,
) -> tuple[PrimaryIP, ...]:
    allocation = record.hetzner
    assert allocation is not None
    try:
        live = assigned_primary_ips(server) if server else {}
        live_addresses = {
            family: _ip_address(family, server["public_net"][family]["ip"])
            for family in live
        }
        state_addresses = _state_addresses(server_state or {})
        if allocation.deletion is not None:
            ids = allocation.deletion.primary_ips
        elif allocation.primary_ip_ids:
            ids = allocation.primary_ip_ids
        elif server_id is not None:
            # Older records only saved addresses in OpenTofu state.
            expected_families = {
                family
                for family, enabled in (
                    ("ipv4", allocation.ipv4_enabled),
                    ("ipv6", allocation.ipv6_enabled),
                )
                if enabled
            }
            if not expected_families <= state_addresses.keys():
                raise ValueError
            if any(
                state_addresses.get(family) != address
                for family, address in live_addresses.items()
            ):
                raise MachineError(
                    f"Attached Primary IPs {live} differ from the recorded addresses. "
                    "Check their ownership in the Hetzner Console."
                )
            ids = {
                family: native_id
                for family, address in state_addresses.items()
                if (
                    native_id := live.get(family)
                    or primary_ip_id_by_address(token, address)
                )
            }
        else:
            ids = {}
        if any(ids.get(family) != native_id for family, native_id in live.items()):
            raise MachineError(
                "Attached Primary IPs differ from the recorded IDs. "
                f"Hetzner reports {live}. Check their ownership in the Hetzner Console."
            )
        result = []
        for family, native_id in sorted(ids.items()):
            item = get_resource_by_id(token, "primary_ip", native_id)
            address = live_addresses.get(family)
            if item is None:
                if address is not None:
                    raise ValueError
                state = "missing"
            else:
                if item["type"] != family or type(item["auto_delete"]) is not bool:
                    raise ValueError
                assigned_here = (
                    item["assignee_type"] == "server"
                    and str(item["assignee_id"]) == server_id
                )
                if address is not None and (
                    not assigned_here or _ip_address(family, item["ip"]) != address
                ):
                    raise ValueError
                if address is None and assigned_here and server is not None:
                    raise ValueError
                state = (
                    "auto-delete with server"
                    if address is not None and item["auto_delete"]
                    else "retained · check in Hetzner Console"
                )
            result.append(PrimaryIP(family, native_id, state, address))
        return tuple(result)
    except (KeyError, TypeError, ValueError) as error:
        raise MachineError(
            "Cannot verify the Primary IP identities. Check the original allocation "
            "and OpenTofu state before retrying deletion."
        ) from error


def _provider_resources(
    record: MachineRecord, token: str, server_id: str | None, firewall_id: str | None
) -> tuple[dict | None, dict | None]:
    server = get_owned_server(record, token)
    firewall = get_owned_firewall(record, token)
    for kind, known_id, item in (
        ("server", server_id, server),
        ("firewall", firewall_id, firewall),
    ):
        if (item is not None and known_id != str(item["id"])) or (
            item is None
            and known_id is not None
            and get_resource_by_id(token, kind, known_id) is not None
        ):
            raise MachineError(
                f"Hetzner ownership or OpenTofu binding could not be verified for "
                f"{kind} {known_id or item['id']}. "
                "Inspect the original project and state."
            )
    if firewall is not None:
        try:
            applied_to = firewall["applied_to"]
            if not isinstance(applied_to, list) or any(
                item["type"] != "server" or str(item["server"]["id"]) != server_id
                for item in applied_to
            ):
                raise ValueError
        except (KeyError, TypeError, ValueError) as error:
            raise MachineError(
                f"Firewall {firewall_id} has unverified attachments. Review it in the "
                "Hetzner Console before retrying deletion."
            ) from error
    if server is not None:
        protection = server.get("protection")
        if (
            not isinstance(protection, dict)
            or type(protection.get("delete")) is not bool
        ):
            raise MachineError(
                f"Cannot verify deletion protection for server {server_id}."
            )
        if protection["delete"]:
            raise MachineError(
                f"Server {server_id} has Hetzner deletion protection enabled. "
                "Review it in the Hetzner Console before retrying deletion."
            )
    return server, firewall


def _inspect_deletion(record: MachineRecord, token: str) -> HetznerDeletionPlan:
    allocation = record.hetzner
    assert allocation is not None
    tofu = _OpenTofu(record, token, None)
    _workspace(tofu)
    state = tofu.resource_values()
    tracked = allocation.deletion
    ids = {}
    for address, recorded_id, confirmed_id in (
        (_SERVER, record.provider_id, tracked.server_id if tracked else None),
        (_FIREWALL, allocation.firewall_id, tracked.firewall_id if tracked else None),
    ):
        state_id = str(state[address]["id"]) if address in state else None
        known = {value for value in (recorded_id, confirmed_id, state_id) if value}
        if len(known) > 1 or (
            tracked is not None and known and confirmed_id not in known
        ):
            raise MachineError("OpenTofu state differs from the recorded Hetzner IDs.")
        ids[address] = next(iter(known), None)
    server_id, firewall_id = ids[_SERVER], ids[_FIREWALL]
    server, firewall = _provider_resources(record, token, server_id, firewall_id)
    if (
        tracked is None
        and allocation.purchase_state == "applying"
        and server_id is None
    ):
        raise MachineError(
            "The prior Hetzner purchase may still be unresolved. "
            f"Check the original Hetzner project and run: {resume_command(record)}"
        )
    if server is None and firewall is None:
        digest = (
            tracked.token_digest
            if tracked
            else allocation.project_token_digest or allocation.purchase_token_digest
        )
        if not digest or not hmac.compare_digest(
            digest, _token_digest(record.id, token)
        ):
            raise MachineError(
                "Cannot verify absence in the original Hetzner project. "
                "Use the HCLOUD_TOKEN previously verified for this allocation and "
                "check the server, firewall, and Primary IPs in the Hetzner Console."
            )
    if (server is not None and _SERVER not in state) or (
        firewall is not None and _FIREWALL not in state
    ):
        raise MachineError(
            "Owned Hetzner resources are missing from the OpenTofu state. "
            f"Inspect {tofu.directory} before retrying deletion."
        )
    return HetznerDeletionPlan(
        root=record.root,
        machine_id=record.id,
        name=record.name,
        inventory_id=record.inventory_id,
        directory=tofu.directory,
        server_id=server_id,
        firewall_id=firewall_id,
        server_state=server["status"] if server is not None else "missing",
        firewall_present=firewall is not None,
        primary_ips=_primary_ips(record, token, server_id, server, state.get(_SERVER)),
    )


def _prepare_destroy(tofu: _OpenTofu, path: Path, preview: HetznerDeletionPlan) -> None:
    expected = {}
    if preview.server_state != "missing":
        expected[_SERVER] = preview.server_id
    if preview.firewall_present:
        expected[_FIREWALL] = preview.firewall_id
    tofu._checked("plan", "-destroy", "-input=false", "-no-color", f"-out={path}")
    try:
        planned = json.loads(tofu._checked("show", "-json", str(path)))
        if planned.get("errored") or planned.get("complete") is False:
            raise ValueError
        changes = planned["resource_changes"]
        actual = {}
        for item in changes:
            address, change = item["address"], item["change"]
            if (
                address in actual
                or item.get("mode") != "managed"
                or item.get("provider_name", "").split("/", 1)[-1]
                != "hetznercloud/hcloud"
                or any(
                    key in item
                    for key in (
                        "deposed",
                        "previous_address",
                        "module_address",
                        "index",
                    )
                )
                or change["actions"] != ["delete"]
                or change["after"] is not None
            ):
                raise ValueError
            actual[address] = str(change["before"]["id"])
            if address == _SERVER:
                expected_ips = {
                    ip.family: ip.attached_address
                    for ip in preview.primary_ips
                    if ip.attached_address is not None
                }
                if _state_addresses(change["before"]) != expected_ips:
                    raise ValueError
        if actual != expected:
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise MachineError(
            "OpenTofu deletion plan differs from the verified Hetzner resources."
        ) from error


def plan_hetzner_deletion(record: MachineRecord) -> HetznerDeletionPlan:
    token = cloud_token()
    preview = _inspect_deletion(record, token)
    if preview.requires_destroy:
        tofu = _OpenTofu(record, token, None)
        with TemporaryDirectory(prefix="asb-delete-") as temporary:
            _prepare_destroy(tofu, Path(temporary) / "destroy.tfplan", preview)
    return preview


def _record_deletion(
    record: MachineRecord, token: str, plan: HetznerDeletionPlan
) -> MachineRecord:
    record = recheck_deletion_target(Inventory(record.root), record)
    assert record.hetzner is not None
    record.hetzner.deletion = HetznerDeletionProgress(
        token_digest=_token_digest(record.id, token),
        server_id=plan.server_id,
        firewall_id=plan.firewall_id,
        primary_ips={ip.family: ip.native_id for ip in plan.primary_ips},
    )
    _save(record)
    return record


def delete_hetzner(record: MachineRecord, preview: HetznerDeletionPlan) -> None:
    token = cloud_token()
    current = _inspect_deletion(record, token)
    verify_impact(preview, current)
    tofu = _OpenTofu(record, token, None)
    apply_error = None
    if preview.requires_destroy:
        with TemporaryDirectory(prefix="asb-delete-") as temporary:
            path = Path(temporary) / "destroy.tfplan"
            _prepare_destroy(tofu, path, preview)
            verify_impact(current, _inspect_deletion(record, token))
            record = _record_deletion(record, token, current)
            try:
                tofu._checked(
                    "apply", "-input=false", "-no-color", str(path), timeout=600
                )
            except MachineError as error:
                apply_error = error
    else:
        record = _record_deletion(record, token, current)
    final = _inspect_deletion(record, token)
    if final.requires_destroy:
        detail = f"{apply_error} " if apply_error else ""
        raise MachineError(f"{detail}Hetzner resources are still present.")
    retained = [
        f"{ip.family.upper()} {ip.native_id}"
        for ip in final.primary_ips
        if ip.state != "missing"
    ]
    if retained:
        raise MachineError(
            f"Primary IPs still present: {', '.join(retained)}. "
            "Check the Network section of the original Hetzner project in the Console, "
            "resolve the retained IPs, then retry deletion."
        )
    if preview.requires_destroy and tofu.state():
        raise MachineError(
            "OpenTofu still records resources after apply. "
            "Inspect its state and retry deletion."
        )
    recheck_deletion_target(Inventory(record.root), record)
    _remove_local_state(record)


def _remove_local_state(record: MachineRecord) -> None:
    directory = tofu_directory(record)
    try:
        for name in (
            "terraform.tfstate",
            "terraform.tfstate.backup",
            _PLAN,
            "machine.tf.json",
        ):
            (directory / name).unlink(missing_ok=True)
        record.report_path.unlink(missing_ok=True)
        record.path.unlink()
    except OSError as error:
        raise MachineError(
            f"Hetzner resources are absent but local cleanup failed: {error}"
        ) from error
