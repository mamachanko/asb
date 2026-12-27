import json
import os
import re
import shlex
import subprocess
import tempfile
import uuid
from collections.abc import Callable
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

from asb.command_stream import stream_command
from asb.guest_tools import CODING_TOOLS, coding_tool_checks, tool_install_script
from asb.machine_assessment import assess, docker_state_issue
from asb.setup_output import scrub_setup_detail, ssh_identity_conflict

if TYPE_CHECKING:
    from asb.hetzner_delete import HetznerDeletionPlan
    from asb.openclaw import OpenClawStatus

IMAGE = "ubuntu@sha256:9c7f200c07e3d4a03e7249d2c16bf66a51120fb876aa2242cf31451412543289"
HETZNER_IMAGE = "ubuntu-24.04"
CODEX_VERSION = "0.172.0"
LEGACY_BASELINE = "ubuntu24-operator-v1"
SHARED_AGENT_BASELINE = "ubuntu24-agent-v2"
BASELINE = "ubuntu24-agent-v3"
HETZNER_SIGNAL_BASELINE = "ubuntu24-hetzner-agent-v1"
HETZNER_BASELINE = "ubuntu24-hetzner-agent-v2"
_DOCKER_BASELINES = (LEGACY_BASELINE, SHARED_AGENT_BASELINE, BASELINE)
_BASELINE_USERS = {
    LEGACY_BASELINE: "operator",
    SHARED_AGENT_BASELINE: "agent",
    BASELINE: "agent",
    HETZNER_SIGNAL_BASELINE: "agent",
    HETZNER_BASELINE: "agent",
}
DEFAULT_SHELL_USER = _BASELINE_USERS[BASELINE]
DEFAULT_SHELL_HOME = f"/home/{DEFAULT_SHELL_USER}"
INVENTORY_LABEL = "dev.asb.inventory"
MACHINE_LABEL = "dev.asb.machine"
NAME_PATTERN = re.compile(r"[a-z][a-z0-9-]{0,47}\Z")
ID_PATTERN = re.compile(r"[0-9a-f]{32}\Z")
STEPS = ("intent", "allocated", "packages", "baseline", "ready")
_LEGACY_HOST_KEY_REQUIRED = (
    "Open this server in the authenticated Hetzner Console. Save the two "
    "login banner lines beginning 'ASB machine' and 'ASB host key' in a file "
    "and pass it with --host-key-console. Wait for the banner on first boot."
)
_SETUP_STAGES = {
    "intent": "Allocation",
    "allocated": "Package setup",
    "packages": "Baseline setup",
}


class MachineError(Exception):
    """A machine operation could not be completed safely."""


class MachineNotFound(MachineError):
    """No record matches the supplied selector."""


class MachineBusy(MachineError):
    """Another operation already holds the inventory or machine lock."""


class SelectionChanged(MachineError):
    """The selected local record no longer identifies the same machine."""


@dataclass(frozen=True)
class QualifiedMachineID:
    inventory_id: str
    machine_id: str

    def __str__(self) -> str:
        return f"{self.inventory_id}:{self.machine_id}"

    @classmethod
    def parse(cls, selector: str) -> "QualifiedMachineID | None":
        inventory_id, _, machine_id = selector.partition(":")
        if ID_PATTERN.fullmatch(inventory_id) and ID_PATTERN.fullmatch(machine_id):
            return cls(inventory_id, machine_id)
        return None


def is_machine_id(selector: str) -> bool:
    return bool(ID_PATTERN.fullmatch(selector) or QualifiedMachineID.parse(selector))


class ContainerStopped(MachineError):
    """A command requires an already running container."""


class SetupProgress(Protocol):
    def step(self, label: str, *, polling: bool = False) -> None: ...
    def output(self, line: str) -> None: ...
    def checked(self, result: str) -> None: ...
    def verified(self, result: str) -> None: ...


class ProvisionError(MachineError):
    def __init__(
        self,
        record: "MachineRecord",
        message: str,
        *,
        diagnostic: str | None = None,
        interrupted: bool = False,
    ):
        self.record = record
        self.diagnostic = diagnostic
        self.interrupted = interrupted
        super().__init__(message)


class UncertainAllocationError(MachineError):
    def __init__(self, record: "MachineRecord"):
        self.record = record
        super().__init__(
            f"Allocation of {record.name} is uncertain. Preserving its record."
        )


@dataclass(frozen=True)
class DockerTarget:
    context: str
    daemon_id: str
    endpoint: str


@dataclass(frozen=True)
class DeletionPlan:
    root: Path
    machine_id: str
    name: str
    inventory_id: str
    target: DockerTarget
    recorded_id: str | None
    native_id: str
    state: str


@dataclass(frozen=True)
class ReadinessCheck:
    name: str
    passed: bool | None
    detail: str


type RecoveryAction = Literal["setup", "ssh", "identity", "reboot", "retry"]


@dataclass(frozen=True)
class MachineDiagnosis:
    checks: tuple[ReadinessCheck, ...]
    passed: bool
    recovery: tuple[RecoveryAction, ...] = ()
    openclaw: "OpenClawStatus | None" = None


@dataclass(frozen=True)
class MachineStatus:
    name: str
    id: str
    backend: str
    context: str
    provider_id: str | None
    state: str
    setup_step: str
    setup_detail: str | None
    readiness: str
    checked_at: str | None


@dataclass(frozen=True)
class HetznerDeletionProgress:
    token_digest: str
    server_id: str | None
    firewall_id: str | None
    primary_ips: dict[str, int]


@dataclass
class HetznerAllocation:
    location: str
    server_type: str
    architecture: str
    currency: str
    server_monthly: str
    ipv4_monthly: str
    ipv6_monthly: str
    ipv4_enabled: bool
    ipv6_enabled: bool
    ssh_public_key_path: str | None
    ssh_key_fingerprint: str
    firewall_id: str | None = None
    address: str | None = None
    purchase_state: str = "confirmed"
    host_public_key: str | None = None
    host_verified_at: str | None = None
    last_visit_success_at: str | None = None
    reboot_pending: bool | None = None
    reboot_boot_id: str | None = None
    agent_verified_at: str | None = None
    purchase_token_digest: str | None = None
    ssh_agent_public_key: str | None = None
    project_token_digest: str | None = None
    primary_ip_ids: dict[str, int] = field(default_factory=dict)
    deletion: HetznerDeletionProgress | None = None
    first_boot_detail: str | None = None
    setup_issue: Literal["ssh", "identity", "unknown"] | None = None


@dataclass
class MachineRecord:
    id: str
    name: str
    context: str
    daemon_id: str | None
    endpoint: str | None
    inventory_id: str
    root: Path = field(repr=False)
    provider_id: str | None = None
    version: int = 1
    backend: str = "docker"
    baseline: str = BASELINE
    image: str = IMAGE
    codex_version: str = CODEX_VERSION
    step: str = "intent"
    readiness: str = "unknown"
    checks: list[dict] = field(default_factory=list)
    checked_at: str | None = None
    error: str | None = None
    hetzner: HetznerAllocation | None = None

    def same_target(self, other: "MachineRecord") -> bool:
        return (
            self.root == other.root
            and self.inventory_id == other.inventory_id
            and self.id == other.id
            and self.backend == other.backend
            and self.context == other.context
            and self.endpoint == other.endpoint
            and self.daemon_id == other.daemon_id
            and self.provider_id == other.provider_id
            and self.baseline == other.baseline
            and (
                self.hetzner is None
                or (
                    other.hetzner is not None
                    and self.hetzner.address == other.hetzner.address
                    and self.hetzner.firewall_id == other.hetzner.firewall_id
                    and self.hetzner.host_public_key == other.hetzner.host_public_key
                    and self.hetzner.ssh_key_fingerprint
                    == other.hetzner.ssh_key_fingerprint
                )
            )
        )

    @property
    def target(self) -> DockerTarget:
        if self.backend != "docker" or self.daemon_id is None or self.endpoint is None:
            raise MachineError(f"{self.name} is a Hetzner machine.")
        return DockerTarget(self.context, self.daemon_id, self.endpoint)

    @property
    def qualified_id(self) -> str:
        return str(QualifiedMachineID(self.inventory_id, self.id))

    @property
    def native_name(self) -> str:
        return f"asb-{self.id}"

    @property
    def path(self) -> Path:
        return self.root / ".asb" / "machines" / f"{self.id}.json"

    @property
    def report_path(self) -> Path:
        return self.root / ".asb" / "doctor" / f"{self.id}.json"

    @property
    def shell_user(self) -> str:
        return _BASELINE_USERS[self.baseline]

    @property
    def shell_home(self) -> str:
        return f"/home/{self.shell_user}"

    @property
    def provisioned(self) -> bool:
        if self.hetzner is not None:
            return bool((self.hetzner.host_verified_at or "").strip())
        return self.step in ("baseline", "ready")

    @property
    def reboot_pending(self) -> bool:
        return self.hetzner is not None and self.hetzner.reboot_pending is True

    @property
    def shell_allowed(self) -> bool:
        return self.provisioned and not self.reboot_pending

    @property
    def openclaw_install_allowed(self) -> bool:
        return self.shell_allowed and (self.backend == "hetzner" or self.setup_complete)

    @property
    def openclaw_interface_allowed(self) -> bool:
        return self.openclaw_install_allowed and self.shell_user == "agent"

    @property
    def setup_complete(self) -> bool:
        return self.step == "ready"

    @property
    def hetzner_setup_issue(self) -> Literal["ssh", "identity", "unknown"] | None:
        allocation = self.hetzner
        assert allocation is not None
        if allocation.setup_issue is not None:
            return allocation.setup_issue
        detail = self.error or ""
        if detail.startswith(("Guest SSH ", "Agent environment unknown: ")):
            return "identity" if ssh_identity_conflict(detail) else "ssh"
        if detail.startswith("Guest first boot unverified: "):
            return "unknown"
        return None

    @property
    def setup_detail(self) -> str:
        detail = next(
            (
                " ".join(line.split())
                for line in (self.error or "").splitlines()
                if line.strip()
            ),
            "",
        )
        allocation = self.hetzner
        if allocation is not None:
            issue = self.hetzner_setup_issue
            if detail and detail not in (
                "Setup monitoring interrupted.",
                "Agent environment unknown: furnishing was interrupted.",
            ):
                if (
                    self.step == "allocated"
                    and not allocation.host_public_key
                    and (
                        detail.startswith(
                            "Timed out waiting for an Ed25519 guest SSH host key"
                        )
                        or detail == _LEGACY_HOST_KEY_REQUIRED
                    )
                ):
                    return "First SSH connection pending. Guest health is unknown."
                prefix = {
                    "ssh": "SSH unreachable when last checked. ",
                    "identity": "SSH identity check blocked setup. ",
                    "unknown": "Guest setup could not be verified. ",
                }.get(issue, "Saved setup failure: ")
                detail = prefix + detail
                if self.reboot_pending:
                    detail = "Reboot pending. " + detail
            elif self.reboot_pending:
                return "Reboot pending after security updates."
            elif self.step == "allocated":
                if not allocation.host_public_key:
                    return "First SSH connection pending. Guest health is unknown."
                if allocation.first_boot_detail:
                    return f"Last observed first boot: {allocation.first_boot_detail}"
                return (
                    "SSH host key recorded. First-boot updates have not been verified."
                )
            elif self.step == "packages":
                return (
                    "First-boot updates verified. Host access verification is pending."
                )
            elif self.step == "baseline":
                return "Host verified. Agent environment setup has not completed."
            elif self.step == "ready":
                return "Completed"
        if detail:
            return detail if len(detail) <= 220 else detail[:217] + "..."
        return f"{_SETUP_STAGES.get(self.step, 'Setup')} has not completed."

    @property
    def last_hetzner_success_at(self) -> str | None:
        allocation = self.hetzner
        assert allocation is not None
        return max(
            filter(
                None,
                (
                    allocation.last_visit_success_at,
                    allocation.host_verified_at if self.provisioned else None,
                    allocation.agent_verified_at,
                    self.checked_at if self.readiness == "ready" else None,
                ),
            ),
            default=None,
        )


def _atomic_json(path: Path, value: dict) -> None:
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError as exc:
        raise MachineError(f"Cannot save machine state at {path}: {exc}") from exc
    finally:
        if temporary is not None:
            with suppress(OSError):
                Path(temporary).unlink(missing_ok=True)


def _save(record: MachineRecord) -> None:
    value = asdict(record)
    value.pop("root")
    if record.hetzner is None:
        value.pop("hetzner")
    _atomic_json(record.path, value)


@contextmanager
def _lock(path: Path, operation: str):
    try:
        import fcntl
    except ImportError as exc:
        raise MachineError("Machine operations require POSIX process locks.") from exc
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                stream.seek(0)
                owner = stream.read().strip() or "another operation"
                raise MachineBusy(
                    f"Machine inventory is busy: {owner}. Wait for it to finish."
                ) from exc
            try:
                stream.seek(0)
                stream.truncate()
                stream.write(f"{operation} (process {os.getpid()})")
                stream.flush()
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)
    except OSError as exc:
        raise MachineError(f"Machine state operation failed at {path}: {exc}") from exc


class Inventory:
    def __init__(self, root: Path):
        self.root = root.resolve()

    @classmethod
    def discover(cls, project: Path | None = None) -> "Inventory":
        if project is not None:
            root = project.expanduser().resolve()
            if not root.is_dir():
                raise MachineError(f"Project directory does not exist: {root}")
            return cls(root)
        root = Path.cwd().resolve()
        for candidate in (root, *root.parents):
            if (candidate / ".asb" / "machines").is_dir():
                return cls(candidate)
        return cls(root)

    def record_path(self, machine_id: str) -> Path:
        if not ID_PATTERN.fullmatch(machine_id):
            raise MachineError("Invalid machine ID.")
        return self.root / ".asb" / "machines" / f"{machine_id}.json"

    def records(self, *, errors: list[str] | None = None) -> list[MachineRecord]:
        directory = self.root / ".asb" / "machines"
        try:
            paths = sorted(
                path for path in directory.iterdir() if path.name.endswith(".json")
            )
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise MachineError(
                f"Cannot read machine directory {directory}: {exc}"
            ) from exc
        records = []
        for path in paths:
            try:
                value = json.loads(path.read_text())
                if not isinstance(value, dict) or value.get("version") != 1:
                    raise ValueError("unsupported record version")
                value.setdefault("baseline", LEGACY_BASELINE)
                if value.get("hetzner") is not None:
                    allocation = value["hetzner"]
                    if not isinstance(allocation, dict):
                        raise ValueError("invalid Hetzner allocation")
                    if allocation.get("deletion") is not None:
                        allocation["deletion"] = HetznerDeletionProgress(
                            **allocation["deletion"]
                        )
                    value["hetzner"] = HetznerAllocation(**allocation)
                record = MachineRecord(root=self.root, **value)
                if (
                    not ID_PATTERN.fullmatch(record.id)
                    or path.stem != record.id
                    or not NAME_PATTERN.fullmatch(record.name)
                    or record.step not in STEPS
                    or record.readiness not in ("unknown", "ready", "failed")
                    or not ID_PATTERN.fullmatch(record.inventory_id)
                    or (record.baseline not in _BASELINE_USERS)
                    or record.codex_version != CODEX_VERSION
                    or not isinstance(record.context, str)
                    or not record.context
                    or not _valid_provider_record(record)
                ):
                    raise ValueError("invalid machine identity or state")
                records.append(record)
            except (OSError, ValueError, TypeError) as exc:
                if errors is None:
                    raise MachineError(
                        f"Cannot read machine record {path}: {exc}"
                    ) from exc
                errors.append(f"Cannot read {path.name}: {exc}")
        if len({record.name for record in records}) != len(records):
            raise MachineError("Inventory contains duplicate machine names.")
        return records

    def identity(self) -> str:
        return _read_inventory_identity(self.root / ".asb" / "inventory.json")

    def recheck(
        self, chosen: MachineRecord, *, require_unchanged: bool = False
    ) -> MachineRecord:
        _verify_inventory(self, chosen.inventory_id)
        for record in self.records(errors=[]):
            if record.same_target(chosen) and (
                not require_unchanged or record == chosen
            ):
                return record
        raise SelectionChanged(
            f"Selection changed for {chosen.id}. Choose a machine again."
        )

    def require_unchanged(self, record: MachineRecord) -> MachineRecord:
        return self.recheck(record, require_unchanged=True)

    @contextmanager
    def locked_target(self, target: QualifiedMachineID, operation: str):
        """Lock an identified record even if another machine is unreadable."""
        _verify_inventory(self, target.inventory_id)
        initial = next(
            (r for r in self.records(errors=[]) if r.id == target.machine_id), None
        )
        if initial is None:
            raise MachineError("Machine record disappeared. Choose a machine again.")
        if initial.inventory_id != target.inventory_id:
            raise MachineError("Machine belongs to a different inventory.")
        with _machine_lock(initial, operation):
            yield self.recheck(initial)

    @contextmanager
    def reserve(self, name: str, make_record: Callable[[str, str], MachineRecord]):
        with ExitStack() as machine_locks:
            with _lock(self.root / ".asb" / "inventory.lock", "reserve machine name"):
                if any(record.name == name for record in self.records()):
                    raise MachineError(f"Machine name {name!r} is already recorded.")
                path = self.root / ".asb" / "inventory.json"
                if path.exists():
                    identity = _read_inventory_identity(path)
                else:
                    identity = uuid.uuid4().hex
                    _atomic_json(path, {"version": 1, "id": identity})
                record = make_record(uuid.uuid4().hex, identity)
                machine_locks.enter_context(_machine_lock(record, "create"))
                _save(record)
            yield record

    @contextmanager
    def locked_record(
        self,
        selector: str | MachineRecord,
        operation: str,
        *,
        stable_id_only: bool = False,
    ):
        if isinstance(selector, MachineRecord):
            with _machine_lock(selector, operation):
                yield self.recheck(selector, require_unchanged=True)
            return
        initial = self.resolve(selector, stable_id_only=stable_id_only)
        with _machine_lock(initial, operation):
            record = self.resolve(initial.qualified_id)
            yield record

    def matches(self, selector: str, *, stable_id_only: bool) -> list[MachineRecord]:
        if ":" in selector:
            target = QualifiedMachineID.parse(selector)
            if target is None:
                raise MachineError("Invalid inventory ID or machine ID.")
            _verify_inventory(self, target.inventory_id)
            records = [r for r in self.records() if r.id == target.machine_id]
            if any(r.inventory_id != target.inventory_id for r in records):
                raise MachineError("Machine belongs to a different inventory.")
            return records
        return [
            record
            for record in self.records()
            if selector == record.id or (not stable_id_only and selector == record.name)
        ]

    def resolve(self, selector: str, *, stable_id_only: bool = False) -> MachineRecord:
        matches = self.matches(selector, stable_id_only=stable_id_only)
        if len(matches) != 1:
            error = MachineError if matches else MachineNotFound
            raise error(f"No unique recorded machine matches {selector!r}.")
        return matches[0]

    def display_selector(self, record: MachineRecord) -> str:
        """Prefer the name for interactive labels and examples when unambiguous."""
        errors = []
        others = [
            other for other in self.records(errors=errors) if other.id != record.id
        ]
        if errors:
            return record.qualified_id
        if not any(other.id == record.name for other in others):
            return record.name
        if not any(other.name == record.id for other in others):
            return record.id
        return record.qualified_id

    def suggest_name(self) -> str:
        names = {record.name for record in self.records()}
        for number in range(1, len(names) + 2):
            name = "sandbox" if number == 1 else f"sandbox-{number}"
            if name not in names:
                return name
        raise AssertionError("unreachable")


def _valid_provider_record(record: MachineRecord) -> bool:
    if record.backend == "docker":
        return (
            record.hetzner is None
            and record.baseline in _DOCKER_BASELINES
            and record.image == IMAGE
            and all(
                isinstance(item, str) and item
                for item in (record.daemon_id, record.endpoint)
            )
            and (
                record.provider_id is None
                or bool(re.fullmatch(r"[0-9a-f]{64}", record.provider_id))
            )
        )
    allocation = record.hetzner
    return (
        record.backend == "hetzner"
        and allocation is not None
        and record.image == HETZNER_IMAGE
        and record.daemon_id is None
        and record.endpoint is None
        and all(
            isinstance(value, str) and value
            for value in (
                allocation.location,
                allocation.server_type,
                allocation.architecture,
                allocation.currency,
                allocation.server_monthly,
                allocation.ipv4_monthly,
                allocation.ipv6_monthly,
                allocation.ssh_key_fingerprint,
            )
        )
        and (
            (
                isinstance(allocation.ssh_public_key_path, str)
                and bool(allocation.ssh_public_key_path)
                and allocation.ssh_agent_public_key is None
            )
            or (
                allocation.ssh_public_key_path is None
                and isinstance(allocation.ssh_agent_public_key, str)
                and bool(allocation.ssh_agent_public_key)
            )
        )
        and type(allocation.ipv4_enabled) is bool
        and type(allocation.ipv6_enabled) is bool
        and (allocation.ipv4_enabled or allocation.ipv6_enabled)
        and allocation.purchase_state
        in ("confirmed", "applying", "rejected", "allocated")
        and all(
            value is None or isinstance(value, str)
            for value in (
                allocation.host_public_key,
                allocation.host_verified_at,
                allocation.agent_verified_at,
                allocation.last_visit_success_at,
                allocation.first_boot_detail,
            )
        )
        and allocation.setup_issue in (None, "ssh", "identity", "unknown")
        and all(
            digest is None or re.fullmatch(r"[a-f0-9]{64}", digest)
            for digest in (
                allocation.purchase_token_digest,
                allocation.project_token_digest,
            )
        )
        and _valid_deletion_progress(allocation.deletion)
        and _valid_primary_ip_ids(allocation.primary_ip_ids)
        and (
            allocation.reboot_pending is None or type(allocation.reboot_pending) is bool
        )
        and (
            allocation.reboot_boot_id is None
            or (
                allocation.reboot_pending is True
                and allocation.host_public_key
                and record.step == "packages"
                and isinstance(allocation.reboot_boot_id, str)
                and re.fullmatch(
                    r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}",
                    allocation.reboot_boot_id,
                )
            )
        )
        and all(
            native_id is None or re.fullmatch(r"[1-9][0-9]*", native_id)
            for native_id in (record.provider_id, allocation.firewall_id)
        )
        and (record.step == "intent") == (record.provider_id is None)
        and (
            record.provider_id is None
            or (
                allocation.firewall_id is not None
                and isinstance(allocation.address, str)
            )
        )
    )


def _valid_deletion_progress(progress: HetznerDeletionProgress | None) -> bool:
    return progress is None or (
        bool(re.fullmatch(r"[a-f0-9]{64}", progress.token_digest))
        and all(
            native_id is None or re.fullmatch(r"[1-9][0-9]*", native_id)
            for native_id in (progress.server_id, progress.firewall_id)
        )
        and _valid_primary_ip_ids(progress.primary_ips)
    )


def _valid_primary_ip_ids(ids: dict) -> bool:
    return (
        isinstance(ids, dict)
        and set(ids) <= {"ipv4", "ipv6"}
        and all(type(value) is int and value > 0 for value in ids.values())
        and len(set(ids.values())) == len(ids)
    )


def _docker_env() -> dict[str, str]:
    env = os.environ.copy()
    for name in (
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "DOCKER_TLS_VERIFY",
        "DOCKER_CERT_PATH",
    ):
        env.pop(name, None)
    return env


def _run(
    args: list[str], *, timeout: int = 60, output: Callable[[str], None] | None = None
) -> str:
    env = _docker_env()
    try:
        if output is None:
            result = subprocess.run(
                args,
                capture_output=True,
                text=True,
                check=False,
                env=env,
                timeout=timeout,
            )
        else:
            result = stream_command(args, output, timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MachineError(f"Command could not complete: {args[0]}: {exc}") from exc
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        raise MachineError(f"{args[0]} failed: {detail[-3000:]}")
    return result.stdout.strip()


def _endpoint(context: str) -> str:
    try:
        info = json.loads(_run(["docker", "context", "inspect", context]))
        return info[0]["Endpoints"]["docker"]["Host"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise MachineError("Docker context has no usable engine endpoint.") from exc


def docker_target() -> DockerTarget:
    if os.environ.get("DOCKER_HOST") and not os.environ.get("DOCKER_CONTEXT"):
        raise MachineError(
            "Select a Docker context instead of an unrecorded DOCKER_HOST."
        )
    context = os.environ.get("DOCKER_CONTEXT") or _run(["docker", "context", "show"])
    endpoint = _endpoint(context)
    daemon_id = _run(["docker", "--context", context, "info", "--format", "{{.ID}}"])
    if not context or not daemon_id:
        raise MachineError("Docker did not report a context and daemon identity.")
    return DockerTarget(context, daemon_id, endpoint)


def _verify_target(target: DockerTarget) -> None:
    endpoint = _endpoint(target.context)
    daemon_id = _run(
        ["docker", "--context", target.context, "info", "--format", "{{.ID}}"]
    )
    if endpoint != target.endpoint or daemon_id != target.daemon_id:
        raise MachineError(
            f"Docker context {target.context!r} no longer identifies the recorded "
            "engine. Restore its original endpoint and daemon before retrying."
        )


def _verified_docker_command(record: MachineRecord, *args: str) -> list[str]:
    _verify_target(record.target)
    return ["docker", "--context", record.context, *args]


def _docker(
    record: MachineRecord,
    *args: str,
    timeout: int = 60,
    progress: SetupProgress | None = None,
) -> str:
    command = _verified_docker_command(record, *args)
    if progress:
        return _run(command, timeout=timeout, output=progress.output)
    return _run(command, timeout=timeout)


def _inspect(record: MachineRecord, *, recover: bool = False) -> dict | None:
    reference = record.provider_id or record.native_name
    ids = _docker(record, "container", "ls", "--all", "--no-trunc", "--quiet").split()
    if record.provider_id and record.provider_id not in ids:
        return None
    if not record.provider_id:
        named = _docker(
            record,
            "container",
            "ls",
            "--all",
            "--no-trunc",
            "--quiet",
            "--filter",
            f"name=^/{record.native_name}$",
        ).split()
        matches = _docker(
            record,
            "container",
            "ls",
            "--all",
            "--no-trunc",
            "--quiet",
            "--filter",
            f"label={INVENTORY_LABEL}={record.inventory_id}",
            "--filter",
            f"label={MACHINE_LABEL}={record.id}",
        ).split()
        if len(matches) > 1:
            raise MachineError("Allocation identity is ambiguous; inspect the record.")
        if named and named != matches:
            raise MachineError("The reserved native container name is occupied.")
        if not matches:
            return None
        reference = matches[0]
    try:
        info = json.loads(_docker(record, "container", "inspect", reference))[0]
        labels = info["Config"].get("Labels") or {}
        owned = (
            labels.get(INVENTORY_LABEL) == record.inventory_id
            and labels.get(MACHINE_LABEL) == record.id
        )
        if not owned or (record.provider_id and info["Id"] != record.provider_id):
            raise MachineError("Container ownership does not match the machine record.")
        if recover and not record.provider_id:
            record.provider_id = info["Id"]
            record.step = "allocated"
            _save(record)
        return info
    except (ValueError, IndexError, KeyError, TypeError) as exc:
        raise MachineError("Docker returned an invalid container identity.") from exc


def observe_machine(record: MachineRecord) -> str:
    if record.backend == "hetzner":
        from asb.hetzner import cloud_token, get_owned_server

        server = get_owned_server(record, cloud_token())
        return server["status"] if server else "missing"
    info = _inspect(record)
    if info is None:
        return "missing"
    return info["State"]["Status"]


def status_machine(
    inventory: Inventory, selector: str, *, stable_id_only: bool = False
) -> MachineStatus:
    return observe_status(inventory.resolve(selector, stable_id_only=stable_id_only))


def recorded_status(record: MachineRecord) -> MachineStatus:
    """Read the saved checks without inferring power or contacting the provider."""
    assessment = assess(record)
    return MachineStatus(
        name=record.name,
        id=record.id,
        backend=record.backend,
        context=record.context,
        provider_id=record.provider_id,
        state="unknown",
        setup_step=record.step,
        # Docker setup_detail in JSON only describes work before the baseline.
        setup_detail=None if assessment.setup == "verification" else assessment.detail,
        readiness=assessment.readiness,
        checked_at=record.checked_at,
    )


def observe_status(record: MachineRecord) -> MachineStatus:
    if record.backend == "hetzner":
        state = observe_machine(record)
        if state == "missing" and record.step == "intent":
            state = "pending"
        return replace(recorded_status(record), state=state)
    info = _inspect(record)
    if info is None:
        raise MachineError(f"Recorded Docker container for {record.name!r} is missing.")
    return replace(
        recorded_status(record), provider_id=info["Id"], state=info["State"]["Status"]
    )


def _state(info: dict) -> str:
    status = info["State"]["Status"]
    if issue := docker_state_issue(status):
        raise MachineError(issue)
    return status


def operation_running(record: MachineRecord, operation: str) -> bool:
    """Check the current lock holder without creating or changing inventory files."""
    try:
        import fcntl

        with record.path.with_suffix(".lock").open("rb") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return stream.read().startswith(f"{operation} {record.name} (".encode())
    except (ImportError, OSError):
        pass
    return False


def _machine_lock(record: MachineRecord, operation: str):
    return _lock(record.path.with_suffix(".lock"), f"{operation} {record.name}")


def _read_inventory_identity(path: Path) -> str:
    try:
        identity = json.loads(path.read_text())["id"]
        if not ID_PATTERN.fullmatch(identity):
            raise ValueError("invalid inventory ID")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise MachineError(f"Cannot read inventory identity: {exc}") from exc
    return identity


def _verify_inventory(inventory: Inventory, inventory_id: str) -> None:
    identity = inventory.identity()
    if identity != inventory_id:
        raise MachineError("Inventory identity changed.")


def plan_deletion(
    inventory: Inventory, selector: str, *, stable_id_only: bool = False
) -> "DeletionPlan | HetznerDeletionPlan | None":
    matches = inventory.matches(selector, stable_id_only=stable_id_only)
    if len(matches) > 1:
        raise MachineError(
            f"Machine selector {selector!r} is ambiguous. It matches one machine's "
            "name and another machine's stable ASB ID. Find both in 'machine ls' "
            "and preview with an unambiguous selector. "
            "With --yes, ASB only matches stable IDs."
        )
    if not matches:
        if is_machine_id(selector):
            return None
        raise MachineError(
            f"No recorded machine matches {selector!r} in {inventory.root / '.asb'}. "
            "Use 'asb machine ls' to find an ASB name or stable ID. "
            "Unmanaged Docker names cannot be deleted with ASB."
        )
    return plan_record_deletion(inventory, matches[0])


def plan_record_deletion(
    inventory: Inventory, record: MachineRecord
) -> "DeletionPlan | HetznerDeletionPlan":
    _verify_inventory(inventory, record.inventory_id)
    if record.backend == "hetzner":
        from asb.hetzner_delete import plan_hetzner_deletion

        return plan_hetzner_deletion(record)
    info = _inspect(record)
    native_id = record.provider_id if info is None else info["Id"]
    if native_id is None:
        raise UncertainAllocationError(record)
    if not re.fullmatch(r"[0-9a-f]{64}", native_id):
        raise MachineError("Docker returned an invalid full container ID.")
    return DeletionPlan(
        root=inventory.root,
        machine_id=record.id,
        name=record.name,
        inventory_id=record.inventory_id,
        target=record.target,
        recorded_id=record.provider_id,
        native_id=native_id,
        state="missing" if info is None else info["State"]["Status"],
    )


def delete_machine(
    inventory: Inventory,
    plan: "DeletionPlan | HetznerDeletionPlan",
) -> None:
    from asb.deletion_approval import (
        approved_record,
        recheck_deletion_target,
        verify_impact,
    )

    with approved_record(inventory, plan) as record:
        if not isinstance(plan, DeletionPlan):
            from asb.hetzner_delete import delete_hetzner

            delete_hetzner(record, plan)
            return
        current = plan_record_deletion(inventory, record)
        assert isinstance(current, DeletionPlan)
        verify_impact(plan, current)
        if record.provider_id is None:
            record = recheck_deletion_target(inventory, record)
            record = replace(record, provider_id=plan.native_id, step="allocated")
            _save(record)
        if current.state != "missing":
            try:
                _remove_container(inventory, record, current.native_id, current.state)
            except MachineError:
                if _inspect(record) is not None:
                    raise
        if _inspect(record) is not None:
            raise MachineError("Container is still present; preserving its record.")
        recheck_deletion_target(inventory, record)
        try:
            record.report_path.unlink(missing_ok=True)
            record.path.unlink()
        except OSError as exc:
            from asb.machine_recovery import recovery_command

            raise MachineError(
                f"Container is absent but cannot remove record {record.path}: {exc}. "
                f"Retry deletion with stable ASB ID: {recovery_command(plan, 'delete')}"
            ) from exc


def _remove_container(
    inventory: Inventory, record: MachineRecord, native_id: str, state: str
) -> None:
    from asb.deletion_approval import recheck_deletion_target

    def mutate(*args: str, timeout: int = 60) -> None:
        command = _verified_docker_command(record, "container", *args, native_id)
        recheck_deletion_target(inventory, record)
        _run(command, timeout=timeout)

    if state == "running":
        mutate("stop", "--time", "10", timeout=30)
        info = _inspect(record)
        if info is None:
            return
        state = info["State"]["Status"]
    if state not in {"created", "exited", "dead"}:
        raise MachineError(
            f"Container state is {state}. Resolve it with Docker first. "
            "Record preserved."
        )
    mutate("rm")


def validate_name(name: str) -> None:
    if not NAME_PATTERN.fullmatch(name):
        raise MachineError(
            "Name must start with a lowercase letter and contain only lowercase "
            "letters, digits, and hyphens (48 characters maximum)."
        )


def create_machine(
    inventory: Inventory,
    name: str,
    target: DockerTarget,
    progress: SetupProgress | None = None,
) -> MachineRecord:
    validate_name(name)
    _verify_target(target)

    def make_record(machine_id: str, inventory_id: str) -> MachineRecord:
        return MachineRecord(
            id=machine_id,
            name=name,
            context=target.context,
            daemon_id=target.daemon_id,
            endpoint=target.endpoint,
            inventory_id=inventory_id,
            root=inventory.root,
        )

    with inventory.reserve(name, make_record) as record:
        return _complete_provision(record, progress)


def _docker_start(home: str) -> str:
    return f"""set -e
export HOME={home}
trap 'exit 0' TERM INT
until command -v runsvdir >/dev/null && test -w "$HOME"; do sleep 1; done
mkdir -p "$HOME/services"
shutdown() {{
    set -- "$HOME"/services/*/
    if test -d "$1"; then sv -w 8 down "$@" || true; fi
    exit 0
}}
trap shutdown TERM INT
runsvdir "$HOME/services" &
wait "$!"
"""


def _setup_commands(record: MachineRecord):
    user = record.shell_user
    group = f"asb-{user}"
    user_setup = f"""set -eu
getent group {group} >/dev/null 2>&1 || groupadd --gid 1001 {group}
if ! id {user} >/dev/null 2>&1; then
    useradd --uid 1001 --gid 1001 --create-home --shell /bin/bash \\
        --home-dir {record.shell_home} {user}
fi
test "$(id -u {user})" = 1001
test "$(id -g {user})" = 1001
chown {user}:{group} {record.shell_home}
"""
    codex_setup = f"""set -eu
npm install --global @openai/codex@{record.codex_version}
test "$(codex --version)" = 'codex-cli {record.codex_version}'
"""
    marker = f"touch /var/lib/asb/{record.baseline}"
    native_steps = []
    if record.baseline == BASELINE:
        native_setup = "\n".join(
            [
                "bin=/usr/local/bin",
                "opt=/opt/asb/tools",
                tool_install_script(CODING_TOOLS),
                marker,
            ]
        )
        native_steps.append(
            (
                "Installing Claude Code and T3 Code",
                shlex.join(["/bin/bash", "-c", native_setup]),
            )
        )
    else:
        codex_setup += marker

    return (
        (
            "packages",
            1800,
            (
                ("Refreshing Ubuntu package lists", "apt-get update"),
                ("Upgrading Ubuntu packages", "apt-get upgrade -y"),
                (
                    "Installing agent tools",
                    "apt-get install -y --no-install-recommends "
                    "ca-certificates nodejs npm vim runit curl "
                    "python3 iproute2 xz-utils "
                    "&& mkdir -p /var/lib/asb && "
                    "touch /var/lib/asb/packages-updated",
                ),
            ),
        ),
        (
            "baseline",
            900,
            (
                ("Setting up the agent account", user_setup),
                ("Installing and verifying Codex", codex_setup),
                *native_steps,
            ),
        ),
    )


def resume_machine(
    inventory: Inventory,
    selector: str | MachineRecord,
    progress: SetupProgress | None = None,
    *,
    host_key_console: Path | None = None,
    stable_id_only: bool = False,
    allow_start: bool = True,
) -> MachineRecord:
    initial = (
        selector
        if isinstance(selector, MachineRecord)
        else inventory.resolve(selector, stable_id_only=stable_id_only)
    )
    if initial.backend == "hetzner":
        from asb.hetzner import cloud_token
        from asb.hetzner_provision import resume_hetzner

        try:
            token = cloud_token()
        except MachineError as error:
            raise ProvisionError(initial, str(error)) from error
        return resume_hetzner(inventory, initial, token, progress, host_key_console)
    if host_key_console is not None:
        raise MachineError("--host-key-console applies to Hetzner machines.")
    with inventory.locked_record(initial, "resume") as record:
        return _complete_provision(record, progress, allow_start=allow_start)


_CHECK_CONTAINER = "Checking the Docker container"


def _complete_provision(
    record: MachineRecord, progress: SetupProgress | None, *, allow_start: bool = True
) -> MachineRecord:
    active_step = _CHECK_CONTAINER

    def step(label: str) -> None:
        nonlocal active_step
        if progress:
            if active_step != label:
                progress.verified(active_step)
            progress.step(label)
        active_step = label

    try:
        _provision(record, step, progress, allow_start=allow_start)
        if progress:
            progress.verified(active_step)
    except SelectionChanged:
        raise
    except KeyboardInterrupt as exc:
        raise ProvisionError(
            record, f"Interrupted during setup · {active_step}", interrupted=True
        ) from exc
    except MachineError as exc:
        message = f"{active_step}: {scrub_setup_detail(str(exc))}"
        record.error = message
        record.readiness = "failed"
        try:
            _save(record)
        except MachineError as save_error:
            message += f"; could not record failure: {save_error}"
        raise ProvisionError(record, message) from exc
    return record


def _provision(
    record: MachineRecord,
    step: Callable[[str], None],
    progress: SetupProgress | None,
    *,
    allow_start: bool,
) -> None:
    step(_CHECK_CONTAINER)
    if (
        record.baseline not in _DOCKER_BASELINES
        or record.image != IMAGE
        or record.codex_version != CODEX_VERSION
    ):
        raise MachineError(
            "Recorded baseline is unsupported; preserve it for inspection."
        )
    info = _inspect(record, recover=True)
    if info is None:
        if record.step != "intent" or record.provider_id:
            raise MachineError("Recorded container is missing; refusing to replace it.")
        step("Creating the Ubuntu container")
        output = _docker(
            record,
            "container",
            "create",
            "--name",
            record.native_name,
            "--label",
            f"{INVENTORY_LABEL}={record.inventory_id}",
            "--label",
            f"{MACHINE_LABEL}={record.id}",
            "--user",
            "1001:1001",
            "--workdir",
            "/",
            "--init",
            record.image,
            "/bin/sh",
            "-c",
            _docker_start(record.shell_home),
            timeout=600,
            progress=progress,
        )
        if not re.fullmatch(r"[0-9a-f]{64}", output):
            raise MachineError(
                "Allocation response was uncertain. Resume to reconcile it."
            )
        record.provider_id = output
        record.step = "allocated"
        _save(record)
        info = _inspect(record)
        if info is None:
            raise MachineError("Allocated container disappeared; preserve the record.")
    if _state(info) != "running":
        if not allow_start:
            raise SelectionChanged(
                "Container stopped. Resume again to authorize startup."
            )
        step("Starting the container")
        _docker(record, "container", "start", record.provider_id, progress=progress)
    for checkpoint, timeout, commands in _setup_commands(record):
        if STEPS.index(record.step) >= STEPS.index(checkpoint):
            continue
        for label, script in commands:
            step(label)
            _docker(
                record,
                "exec",
                "--user",
                "0",
                "--env",
                "DEBIAN_FRONTEND=noninteractive",
                record.provider_id,
                "/bin/sh",
                "-c",
                "exec 1>&2\n" + script,
                timeout=timeout,
                progress=progress,
            )
        record.step = checkpoint
        _save(record)
    step("Checking machine readiness")
    _, checks = _readiness(record)
    _record_checks(record, checks)
    failures = [check for check in checks if check.passed is False]
    if failures:
        raise MachineError("; ".join(f"{c.name}: {c.detail}" for c in failures))
    if record.readiness != "ready":
        raise MachineError("Machine readiness verification is incomplete.")


def _readiness(record: MachineRecord) -> tuple[str | None, list[ReadinessCheck]]:
    checks = []
    try:
        info = _inspect(record)
    except MachineError as exc:
        return None, [ReadinessCheck("identity", False, str(exc))]
    if info is None and record.step != "intent":
        return None, [
            ReadinessCheck("container", False, "Recorded container is missing.")
        ]
    setup_checks = []
    if not record.provisioned:
        setup_checks = [
            ReadinessCheck(_SETUP_STAGES[record.step], False, record.setup_detail),
            ReadinessCheck(
                "Operator shell, Codex, Vim, Claude Code, T3 Code"
                if record.baseline == BASELINE
                else "Operator shell, Codex, Vim",
                None,
                "waiting for setup",
            ),
        ]
    if info is None:
        return "pending", setup_checks
    state = info["State"]["Status"]
    if issue := docker_state_issue(state):
        return None, [ReadinessCheck("running", False, issue)]
    running = state == "running"
    checks.append(ReadinessCheck("running", running, state))
    host = info["HostConfig"]
    mounts = info.get("Mounts", [])
    isolated = (
        not host.get("Privileged")
        and not host.get("PortBindings")
        and host.get("NetworkMode") != "host"
        and host.get("PidMode") != "host"
        and not host.get("CapAdd")
        and not host.get("Devices")
        and not mounts
        and info["Config"].get("User") == "1001:1001"
    )
    checks.append(
        ReadinessCheck(
            "isolation",
            isolated,
            "No ports, host namespaces, added capabilities, devices, or mounts."
            if isolated
            else "Container isolation differs from the baseline.",
        )
    )
    image_matches = info["Config"].get("Image") == record.image
    checks.append(
        ReadinessCheck(
            "image",
            image_matches,
            "Pinned Ubuntu image matches."
            if image_matches
            else "Container image differs from the pinned baseline.",
        )
    )
    if setup_checks:
        return state, checks + setup_checks
    if not running:
        return state, checks
    shell_user = record.shell_user
    shell_home = record.shell_home
    commands = [
        ("packages", "0", "test -f /var/lib/asb/packages-updated"),
        ("baseline", "0", f"test -f /var/lib/asb/{record.baseline}"),
        (
            "Operator shell",
            shell_user,
            'test "$(id -u)" -ne 0 && '
            f'test "$(id -un)" = {shell_user} && test "$HOME" = {shell_home} && '
            f'test -w "$HOME" && test "$PWD" = {shell_home}',
        ),
        (
            "Codex",
            shell_user,
            f"test \"$(codex --version)\" = 'codex-cli {record.codex_version}'",
        ),
        ("Vim", shell_user, "vim --version >/dev/null"),
    ]
    if record.baseline == BASELINE:
        commands.extend(
            (name, shell_user, command) for name, command in coding_tool_checks()
        )
    for name, user, command in commands:
        home = "/root" if user == "0" else shell_home
        workdir = "/" if user == "0" else shell_home
        try:
            _docker(
                record,
                "exec",
                "--user",
                user,
                "--env",
                f"HOME={home}",
                "--workdir",
                workdir,
                info["Id"],
                "/bin/bash",
                "-lc",
                command,
            )
            checks.append(ReadinessCheck(name, True, "Verified in the container."))
        except MachineError as exc:
            checks.append(ReadinessCheck(name, False, str(exc)))
    return state, checks


def _record_checks(record: MachineRecord, checks: list[ReadinessCheck]) -> None:
    record.checks = [asdict(check) for check in checks if check.passed is not None]
    record.checked_at = datetime.now(UTC).isoformat()
    passed = bool(checks) and all(check.passed is True for check in checks)
    record.readiness = "ready" if passed else "failed"
    if passed and record.provisioned:
        record.step = "ready"
        record.error = None
    _save(record)


def doctor_machine(
    inventory: Inventory,
    selector: str | MachineRecord,
    *,
    stable_id_only: bool = False,
    progress=nullcontext,
) -> MachineDiagnosis:
    if isinstance(selector, MachineRecord):
        initial = inventory.recheck(selector)
    else:
        initial = inventory.resolve(selector, stable_id_only=stable_id_only)
    if initial.backend == "hetzner":
        from asb.hetzner_visit import diagnose_hetzner

        return diagnose_hetzner(initial, progress=progress)
    with _machine_lock(initial, "doctor"):
        record = (
            inventory.recheck(selector)
            if isinstance(selector, MachineRecord)
            else inventory.resolve(initial.qualified_id)
        )
        with progress("Checking Docker container readiness…"):
            state, checks = _readiness(record)
        _record_checks(record, checks)
        if record.readiness == "ready":
            from asb.openclaw import gateway_status

            with progress("Checking OpenClaw gateway…"):
                runtime = gateway_status(record, "running")
            gateway = runtime.check()
            return MachineDiagnosis(
                (*checks, gateway),
                gateway.passed is not False,
                openclaw=runtime,
            )
        needs_setup = (
            state is not None and assess(record).next_action(state) == "resume"
        )
        return MachineDiagnosis(tuple(checks), False, ("setup",) if needs_setup else ())


type CommandRunner = Callable[[list[str], dict[str, str] | None], int]


def terminal_runner(handoff: Callable[[], None] | None) -> CommandRunner:
    def run(args: list[str], env: dict[str, str] | None) -> int:
        if handoff:
            handoff()
        return subprocess.call(args, env=env)

    return run


def machine_shell(
    record: MachineRecord,
    *,
    start: bool,
    terminal: bool,
    admin: bool = False,
    handoff: Callable[[], None] | None = None,
) -> int:
    login = terminal or (admin and record.backend == "hetzner")
    argv = ("/bin/bash", "-l") if login else ("/bin/bash",)
    try:
        return run_machine_command(
            record,
            argv,
            start=start,
            terminal=terminal,
            admin=admin,
            run=terminal_runner(handoff),
        )
    except ContainerStopped as error:
        raise MachineError(f"{error} Add --start to the same shell command.") from error


def run_machine_command(
    record: MachineRecord,
    argv: tuple[str, ...],
    *,
    start: bool,
    terminal: bool,
    admin: bool = False,
    run: CommandRunner,
) -> int:
    inventory = Inventory(record.root)

    def recheck_access() -> MachineRecord:
        current = inventory.recheck(record)
        if not current.shell_allowed or (
            record.setup_complete and not current.setup_complete
        ):
            raise SelectionChanged(
                "Machine setup changed. Check machine status before connecting."
            )
        return current

    if record.backend == "hetzner":
        from asb.hetzner_provision import start_guest
        from asb.hetzner_visit import run_hetzner_command

        if start and record.shell_allowed and observe_machine(record) == "off":
            with inventory.locked_record(record, "start") as current:
                start_guest(current)
        return run_hetzner_command(
            recheck_access(), argv, terminal=terminal, admin=admin, run=run
        )
    with _machine_lock(record, "shell"):
        record = recheck_access()
        info = _inspect(record)
        if info is None:
            raise MachineError("Recorded container is missing.")
        container_id = record.provider_id
        if not record.provisioned or container_id is None:
            from asb.machine_recovery import resume_command

            raise MachineError(
                f"Setup is incomplete. Resume with: {resume_command(record)}"
            )
        if _state(info) != "running":
            if not start:
                raise ContainerStopped("Container is stopped.")
            _docker(record, "container", "start", container_id)
    _verify_target(record.target)
    user = "root" if admin else record.shell_user
    home = "/root" if admin else record.shell_home
    args = ["docker", "--context", record.context, "exec", "--interactive"]
    if not admin:
        args.extend(
            [
                "--env",
                f"PATH={home}/.local/bin:/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin:/sbin",
            ]
        )
    if terminal:
        args.append("--tty")
    args.extend(
        [
            "--user",
            user,
            "--env",
            f"HOME={home}",
            "--workdir",
            home,
            container_id,
            *argv,
        ]
    )
    env = _docker_env()
    try:
        return run(args, env)
    except OSError as exc:
        raise MachineError(f"Could not open Docker shell as {user}: {exc}") from exc
