"""Own each Hetzner allocation in a separate local OpenTofu state."""

import hashlib
import hmac
import ipaddress
import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Iterable, Iterator
from pathlib import Path

from asb.command_stream import stream_command
from asb.hetzner import (
    Offer,
    PublicNetwork,
    assigned_primary_ips,
    cloud_token,
    firewall_name,
    get_owned_firewall,
    get_owned_server,
    load_catalog,
    ownership_labels,
    power_on_server,
)
from asb.hetzner_first_boot import first_boot_cloud_config
from asb.hetzner_guest import (
    SSH_IDENTITY_RECOVERY,
    GuestIdentity,
    GuestSSH,
    GuestSSHError,
    GuestSSHIdentityError,
    GuestSSHTransientConnectError,
    render_guest_cloud_config,
)
from asb.hetzner_map import location_name
from asb.hetzner_setup import (
    ExistingMachineRebootRequired,
    HetznerSetupInterrupted,
    HetznerSetupUnknown,
    complete_hetzner_setup,
    guest_session,
)
from asb.machine import (
    HETZNER_BASELINE,
    HETZNER_IMAGE,
    HetznerAllocation,
    Inventory,
    MachineError,
    MachineRecord,
    ProvisionError,
    SetupProgress,
    _atomic_json,
    _save,
)
from asb.machine_recovery import recovery_command, resume_command
from asb.setup_output import scrub_setup_detail
from asb.ssh_identity import OperatorKey

_SERVER = "hcloud_server.machine"
_FIREWALL = "hcloud_firewall.ssh"
_PLAN = "purchase.tfplan"
# renovate: datasource=terraform-provider depName=hetznercloud/hcloud
_PROVIDER_VERSION = "1.71.0"


class OfferChanged(MachineError):
    """The confirmed offer no longer matches the provider catalog."""


class OfferSoldOut(MachineError):
    """Hetzner rejected the purchase without allocating the server."""


def tofu_directory(record: MachineRecord) -> Path:
    return record.root / ".asb" / "hetzner" / record.id


def _ingress(allocation: HetznerAllocation) -> list[str]:
    return [
        source
        for enabled, source in (
            (allocation.ipv4_enabled, "0.0.0.0/0"),
            (allocation.ipv6_enabled, "::/0"),
        )
        if enabled
    ]


def _write_config(
    record: MachineRecord, allocation: HetznerAllocation, key: OperatorKey
):
    identity = GuestIdentity(record.name, key.public_key, record.id)
    user_data = render_guest_cloud_config(
        identity, first_boot=first_boot_cloud_config()
    )
    user_data = user_data.replace("${", "$${").replace("%{", "%%{")
    labels = ownership_labels(record)
    _atomic_json(
        tofu_directory(record) / "machine.tf.json",
        {
            "terraform": {
                "required_providers": {
                    "hcloud": {
                        "source": "hetznercloud/hcloud",
                        "version": _PROVIDER_VERSION,
                    }
                }
            },
            "resource": {
                "hcloud_firewall": {
                    "ssh": {
                        "name": firewall_name(record),
                        "labels": labels,
                        "rule": [
                            {
                                "direction": "in",
                                "protocol": "tcp",
                                "port": "22",
                                "source_ips": _ingress(allocation),
                            }
                        ],
                    }
                },
                "hcloud_server": {
                    "machine": {
                        "name": record.name,
                        "location": allocation.location,
                        "server_type": allocation.server_type,
                        "image": record.image,
                        "labels": labels,
                        "user_data": user_data,
                        "firewall_ids": ["${hcloud_firewall.ssh.id}"],
                        "public_net": {
                            "ipv4_enabled": allocation.ipv4_enabled,
                            "ipv6_enabled": allocation.ipv6_enabled,
                        },
                    }
                },
            },
        },
    )


def _tofu_errors(result: subprocess.CompletedProcess[str]) -> Iterator[dict]:
    for stream in (result.stdout, result.stderr):
        for line in stream.splitlines():
            if not line.lstrip().startswith("{"):
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict) or event.get("type") != "diagnostic":
                continue
            diagnostic = event.get("diagnostic")
            if (
                isinstance(diagnostic, dict)
                and diagnostic.get("severity") == "error"
                and isinstance(diagnostic.get("summary"), str)
                and diagnostic["summary"].strip()
            ):
                yield diagnostic


def _tofu_reason(stderr: str, errors: Iterable[dict]) -> str:
    for diagnostic in errors:
        address = diagnostic.get("address")
        prefix = f"{address}: " if address in (_SERVER, _FIREWALL) else ""
        parts = []
        for field in ("summary", "detail"):
            value = diagnostic.get(field)
            if isinstance(value, str) and value.strip():
                text = scrub_setup_detail(value.strip().splitlines()[0])
                if text and text not in parts:
                    parts.append(text)
        if parts:
            reason = " — ".join(parts)[:400].rstrip(".")
            return f" {prefix}{reason}."
    # Plain CLI errors can be followed by configuration excerpts.
    for line in stderr.splitlines():
        if line.strip().startswith("Error:"):
            return " " + scrub_setup_detail(line)[:400].rstrip(".") + "."
    return ""


class _OpenTofu:
    def __init__(
        self, record: MachineRecord, token: str, progress: SetupProgress | None
    ):
        self.directory = tofu_directory(record)
        self.progress = progress
        self.env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("TF_", "TOFU_", "HCLOUD_"))
        }
        self.env.update(HCLOUD_TOKEN=token, TF_IN_AUTOMATION="1", TF_INPUT="0")

    def _run(self, *args: str, timeout: int = 180):
        command = ["tofu", *args]
        try:
            if self.progress is not None and args[0] in {"plan", "apply"}:
                return stream_command(
                    command,
                    self._show_progress,
                    cwd=self.directory,
                    env=self.env,
                    timeout=timeout,
                    stdin=subprocess.DEVNULL,
                )
            return subprocess.run(
                command,
                cwd=self.directory,
                env=self.env,
                capture_output=True,
                text=True,
                timeout=timeout,
                errors="replace",
            )
        except subprocess.TimeoutExpired as error:
            raise MachineError(f"OpenTofu {args[0]} timed out.") from error
        except OSError as error:
            raise MachineError(
                f"Cannot run OpenTofu {args[0]} in {self.directory}."
            ) from error

    def _show_progress(self, line: str) -> None:
        assert self.progress is not None
        try:
            event = json.loads(line)
            event_type = event.get("type")
            if (
                event_type == "change_summary"
                and event["changes"]["operation"] == "plan"
            ):
                self.progress.output("OpenTofu prepared the machine creation plan.")
                return
            hook = event["hook"]
            resource = {
                _SERVER: "Hetzner server",
                _FIREWALL: "Hetzner SSH firewall",
            }[hook["resource"]["addr"]]
        except (AttributeError, KeyError, TypeError, ValueError):
            return
        if event_type == "refresh_start":
            self.progress.output(f"Checking existing {resource}.")
        elif hook.get("action") == "create":
            if event_type == "apply_start":
                self.progress.output(f"Creating {resource}.")
            elif event_type == "apply_complete":
                self.progress.output(f"Created {resource}.")
            elif event_type == "apply_errored":
                self.progress.output(f"Failed to create {resource}.")
            elif event_type == "apply_progress":
                elapsed = hook.get("elapsed_seconds")
                if type(elapsed) is int and 0 <= elapsed <= 600:
                    self.progress.output(f"Creating {resource} for {elapsed}s.")

    def _checked(self, *args: str, timeout: int = 180) -> str:
        result = self._run(*args, timeout=timeout)
        if result.returncode:
            raise MachineError(
                f"OpenTofu {args[0]} failed (exit {result.returncode})."
                f"{_tofu_reason(result.stderr, _tofu_errors(result))} "
                f"Check the OpenTofu workspace at {self.directory}."
            )
        return result.stdout

    def init(self) -> None:
        if not (self.directory / "machine.tf.json").is_file():
            raise MachineError(
                f"Preserve and inspect the OpenTofu state at {self.directory}."
            )
        self._checked("init", "-input=false", "-no-color")

    def resource_values(self) -> dict[str, dict]:
        if not (self.directory / "terraform.tfstate").exists():
            return {}
        try:
            state = json.loads(self._checked("show", "-json"))
            module = (state.get("values") or {}).get("root_module") or {}
            resources = module.get("resources", [])
            values = {resource["address"]: resource["values"] for resource in resources}
            if (
                module.get("child_modules")
                or len(values) != len(resources)
                or set(values) - {_SERVER, _FIREWALL}
                or not all(
                    re.fullmatch(r"[1-9][0-9]*", str(value["id"]))
                    for value in values.values()
                )
            ):
                raise ValueError
            return values
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise MachineError(
                f"OpenTofu state is ambiguous in {self.directory}."
            ) from error

    def state(self) -> dict[str, str]:
        return {
            address: str(values["id"])
            for address, values in self.resource_values().items()
        }

    def plan(self, firewall_id: str | None) -> None:
        firewall_state = {_FIREWALL: firewall_id} if firewall_id else {}
        if self.state() != firewall_state:
            raise MachineError(
                "OpenTofu state differs from the recorded machine configuration."
            )
        self._checked("plan", "-input=false", "-json", f"-out={_PLAN}")
        try:
            plan = json.loads(self._checked("show", "-json", _PLAN))
            changes = plan["resource_changes"]
            actions = {
                change["address"]: change["change"]["actions"] for change in changes
            }
            desired = {
                _SERVER: ["create"],
                _FIREWALL: ["no-op"] if firewall_id else ["create"],
            }
            if len(actions) != len(changes) or actions != desired:
                raise ValueError
        except (ValueError, KeyError, TypeError) as error:
            raise MachineError(
                "OpenTofu plan differs from the machine you reviewed."
            ) from error

    def apply(self) -> bool:
        result = self._run("apply", "-input=false", "-json", _PLAN, timeout=600)
        if result.returncode == 0:
            return True
        errors = list(_tofu_errors(result))
        for diagnostic in errors:
            if diagnostic.get("address") == _SERVER and re.search(
                r"\(resource_unavailable(?:,|\))", diagnostic["summary"]
            ):
                return False
        raise MachineError(
            f"OpenTofu apply exited with status {result.returncode}."
            f"{_tofu_reason(result.stderr, errors)} "
            "Resume to locate the machine in the original Hetzner project."
        )

    def verify_binding(
        self, server_id: str, firewall_id: str, *, recover_pending: bool
    ) -> None:
        expected = {_FIREWALL: firewall_id, _SERVER: server_id}
        state = self.state()
        if state == expected:
            return
        if not recover_pending:
            raise MachineError("OpenTofu state differs from the recorded allocation.")
        if any(expected[address] != native_id for address, native_id in state.items()):
            raise MachineError(
                "OpenTofu state conflicts with the owned Hetzner resources."
            )
        for address, native_id in expected.items():
            if address not in state:
                self._checked("import", "-input=false", "-no-color", address, native_id)
        if self.state() != expected:
            raise MachineError("OpenTofu could not verify the recovered state.")


def _verified_firewall(
    record: MachineRecord, allocation: HetznerAllocation, token: str
) -> str:
    firewall = get_owned_firewall(record, token)
    if firewall is not None:
        try:
            (rule,) = firewall["rules"]
            if (
                rule["direction"] == "in"
                and rule["protocol"] == "tcp"
                and rule["port"] == "22"
                and set(rule["source_ips"]) == set(_ingress(allocation))
                and not rule.get("destination_ips")
            ):
                return str(firewall["id"])
        except (KeyError, TypeError, ValueError):
            pass
    raise MachineError(
        "SSH ingress firewall differs from the reviewed network settings."
    )


def _ssh_address(server: dict, allocation: HetznerAllocation, firewall_id: str) -> str:
    try:
        network = server["public_net"]
        firewalls = {(str(item["id"]), item["status"]) for item in network["firewalls"]}
        if firewalls != {(firewall_id, "applied")}:
            raise MachineError(
                "Expected the ASB SSH firewall to be applied to the server."
            )
        ipv4 = ipaddress.IPv4Address((network["ipv4"] or {}).get("ip") or "0.0.0.0")
        ipv6 = ipaddress.IPv6Network((network["ipv6"] or {}).get("ip") or "::/128")
        if (
            allocation.ipv4_enabled == ipv4.is_unspecified
            or allocation.ipv6_enabled == ipv6.network_address.is_unspecified
        ):
            raise MachineError(
                "Hetzner public IP allocation differs from the reviewed offer."
            )
        return str(ipv4 if allocation.ipv4_enabled else ipv6.network_address + 1)
    except (KeyError, TypeError, ValueError) as error:
        raise MachineError(
            "Hetzner reported invalid networking for the owned server."
        ) from error


def verify_hetzner_network(
    record: MachineRecord, server: dict, token: str
) -> tuple[str, str]:
    allocation = record.hetzner
    assert allocation is not None
    firewall_id = _verified_firewall(record, allocation, token)
    return firewall_id, _ssh_address(server, allocation, firewall_id)


def owned_guest_session(record: MachineRecord, server: dict, token: str) -> GuestSSH:
    """Recheck the network of the owned server before using its pinned session."""
    allocation = record.hetzner
    assert allocation is not None
    firewall_id, address = verify_hetzner_network(record, server, token)
    if (firewall_id, address) != (allocation.firewall_id, allocation.address):
        raise MachineError(
            "Owned guest networking differs from the verified host record."
        )
    return guest_session(record)


class GuestAccessUnavailable(MachineError):
    """The recorded host has not been verified or is no longer running."""


def running_guest_session(record: MachineRecord) -> GuestSSH:
    """Open the pinned session for the running, verified provider resource."""
    if record.hetzner is None:
        raise MachineError("The operation requires a recorded Hetzner guest.")
    if not record.provisioned:
        raise GuestAccessUnavailable(f"To verify access, run: {resume_command(record)}")
    token = cloud_token()
    server = get_owned_server(record, token)
    if server is None or server["status"] != "running":
        raise GuestAccessUnavailable(
            f"The recorded Hetzner server {record.name!r} is not running."
        )
    return owned_guest_session(record, server, token)


def start_guest(record: MachineRecord) -> None:
    """Start an owned, stopped guest and wait for its pinned SSH session."""
    token = cloud_token()
    server = get_owned_server(record, token)
    if server is None or server["status"] != "off":
        raise MachineError(
            "The recorded server is no longer off. Check machine status."
        )
    owned_guest_session(record, server, token)
    power_on_server(server["id"], token)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        server = get_owned_server(record, token)
        if server is None:
            raise MachineError("The recorded server disappeared during startup.")
        if server["status"] == "running":
            ssh = owned_guest_session(record, server, token)
            try:
                if ssh.run("agent", "true", timeout=10).returncode == 0:
                    return
            except GuestSSHTransientConnectError:
                pass
        time.sleep(2)
    raise MachineError("Timed out waiting for the agent account after startup.")


def _token_digest(machine_id: str, token: str) -> str:
    return hashlib.sha256(f"{machine_id}:{token}".encode()).hexdigest()


def _verify_purchase_token(record: MachineRecord, token: str) -> None:
    allocation = record.hetzner
    assert allocation is not None
    digest = allocation.purchase_token_digest
    if digest is None:
        raise MachineError(
            "This pending purchase has no recorded token binding. Check for its "
            "resources in the original Hetzner project before starting a new purchase."
        )
    if not hmac.compare_digest(digest, _token_digest(record.id, token)):
        raise MachineError(
            "Restore the HCLOUD_TOKEN used for the purchase review, "
            f"then review a current offer for {record.name!r}."
        )


def _reconcile(
    record: MachineRecord, token: str, tofu: _OpenTofu, *, resuming: bool
) -> None:
    allocation = record.hetzner
    assert allocation is not None
    if allocation.deletion is not None:
        raise MachineError(
            f"Deletion has started. Retry with: {recovery_command(record, 'delete')}"
        )
    if allocation.purchase_state in {"confirmed", "rejected"}:
        _verify_purchase_token(record, token)
    server = get_owned_server(record, token)
    if allocation.purchase_state in {"confirmed", "rejected"} and server is None:
        raise MachineError(
            "There is no allocated server. Run machine create in a terminal to "
            "review and confirm a current offer."
        )
    if server is None or allocation.purchase_state not in {"applying", "allocated"}:
        raise MachineError(
            "Cannot establish ownership of an allocated server. Use a token from "
            f"the original Hetzner project and check for server {record.name!r} "
            f"· ASB ID {record.id}. "
            f"Inspect the OpenTofu state at {tofu.directory} "
            "before taking further action."
        )
    firewall_id, address = verify_hetzner_network(record, server, token)
    if allocation.address is not None and address != allocation.address:
        raise MachineError("The SSH address differs from the recorded allocation.")
    if resuming:
        tofu.init()
    server_id = str(server["id"])
    tofu.verify_binding(
        server_id,
        firewall_id,
        recover_pending=resuming and allocation.purchase_state == "applying",
    )
    record.provider_id = server_id
    if record.step == "intent":
        record.step = "allocated"
    # Legacy records rely on their original OpenTofu addresses during deletion.
    if allocation.purchase_state == "applying" and not allocation.primary_ip_ids:
        allocation.primary_ip_ids = assigned_primary_ips(server)
    allocation.purchase_state = "allocated"
    allocation.purchase_token_digest = None
    allocation.project_token_digest = _token_digest(record.id, token)
    allocation.firewall_id = firewall_id
    allocation.address = address
    _save(record)


def _setup_failure(record: MachineRecord, error: BaseException) -> ProvisionError:
    detail = str(error) or "Setup monitoring interrupted."
    if isinstance(error, (KeyboardInterrupt, HetznerSetupInterrupted)):
        return ProvisionError(record, detail, interrupted=True)
    allocation = record.hetzner
    assert allocation is not None
    diagnostic = None
    if isinstance(error, GuestSSHIdentityError):
        allocation.setup_issue = "identity"
        diagnostic = SSH_IDENTITY_RECOVERY
    elif isinstance(error, GuestSSHError):
        allocation.setup_issue = "ssh"
    elif isinstance(error, HetznerSetupUnknown):
        allocation.setup_issue = "unknown"
    else:
        allocation.setup_issue = None
    record.error = None if isinstance(error, ExistingMachineRebootRequired) else detail
    try:
        _save(record)
    except MachineError as save_error:
        detail = f"{detail} Could not record failure: {save_error}"
    return ProvisionError(record, detail, diagnostic=diagnostic)


def purchase_hetzner(
    inventory: Inventory,
    name: str,
    token: str,
    offer: Offer,
    key: OperatorKey,
    network: PublicNetwork,
    progress: SetupProgress | None = None,
) -> MachineRecord:
    if shutil.which("tofu") is None:
        raise MachineError("Install OpenTofu and put tofu on PATH to allocate a VPS.")
    allocation = HetznerAllocation(
        location=offer.location,
        server_type=offer.server_type,
        architecture=offer.architecture,
        currency=offer.currency,
        server_monthly=str(offer.server_monthly),
        ipv4_monthly=str(offer.ipv4_monthly),
        ipv6_monthly=str(offer.ipv6_monthly),
        ipv4_enabled=network.ipv4,
        ipv6_enabled=network.ipv6,
        ssh_public_key_path=str(key.path) if key.path is not None else None,
        ssh_key_fingerprint=key.fingerprint,
        ssh_agent_public_key=key.public_key if key.path is None else None,
    )

    def make_record(machine_id: str, inventory_id: str) -> MachineRecord:
        allocation.purchase_token_digest = _token_digest(machine_id, token)
        return MachineRecord(
            id=machine_id,
            name=name,
            context="hetzner",
            daemon_id=None,
            endpoint=None,
            inventory_id=inventory_id,
            root=inventory.root,
            backend="hetzner",
            baseline=HETZNER_BASELINE,
            image=HETZNER_IMAGE,
            hetzner=allocation,
        )

    existing = next(
        (record for record in inventory.records() if record.name == name), None
    )
    lock = (
        inventory.reserve(name, make_record)
        if existing is None
        else inventory.locked_record(existing.id, "retry purchase")
    )
    with lock as record:
        previous = record.hetzner
        if (
            previous is None
            or previous.purchase_state not in {"confirmed", "rejected"}
            or previous.deletion is not None
        ):
            raise ProvisionError(
                record,
                f"Machine name {name!r} is already recorded in this inventory.",
            )
        tofu = _OpenTofu(record, token, progress)
        _verify_purchase_token(record, token)
        allocation.purchase_token_digest = _token_digest(record.id, token)
        try:
            if get_owned_server(record, token) is not None:
                raise MachineError(
                    "An owned server already exists. Resume to verify it."
                )
            if previous.firewall_id is not None:
                allocation.firewall_id = _verified_firewall(record, allocation, token)
            if progress:
                progress.step(f"Preparing to create {name} on Hetzner")
            tofu.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
            _write_config(record, allocation, key)
            tofu.init()
            tofu.plan(allocation.firewall_id)
            if not any(
                network.price(current) == offer for current in load_catalog(token)
            ):
                raise OfferChanged("Offer changed while preparing the OpenTofu plan.")
            record.hetzner = allocation
            record.error = None
            allocation.purchase_state = "applying"
            _save(record)
            if progress:
                progress.verified("Creation plan checked")
                progress.step(f"Creating {name} in {location_name(offer.location)}")
            if (
                not tofu.apply()
                and get_owned_server(record, token) is None
                and _SERVER not in tofu.state()
            ):
                allocation.firewall_id = _verified_firewall(record, allocation, token)
                allocation.purchase_state = "rejected"
                _save(record)
                raise OfferSoldOut("Hetzner reported that the reviewed offer sold out.")
            _reconcile(record, token, tofu, resuming=False)
            complete_hetzner_setup(record, progress, None)
            return record
        except (OfferSoldOut, OfferChanged):
            raise
        except (KeyboardInterrupt, OSError, MachineError) as error:
            raise _setup_failure(record, error) from error


def resume_hetzner(
    inventory: Inventory,
    selected: MachineRecord,
    token: str,
    progress: SetupProgress | None = None,
    host_key_console: Path | str | None = None,
) -> MachineRecord:
    with inventory.locked_record(selected, "resume") as record:
        try:
            if progress:
                progress.step(f"Checking {record.name} on Hetzner")
            _reconcile(record, token, _OpenTofu(record, token, progress), resuming=True)
        except KeyboardInterrupt as error:
            raise _setup_failure(record, error) from error
        except MachineError as error:
            # A failed reconciliation has no new guest setup result to record.
            raise ProvisionError(
                record,
                str(error),
                diagnostic="Check the original Hetzner project and OpenTofu state.",
            ) from error
        try:
            complete_hetzner_setup(record, progress, host_key_console)
        except (KeyboardInterrupt, MachineError) as error:
            raise _setup_failure(record, error) from error
    return record
