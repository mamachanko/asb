"""Ubuntu first-boot accounts and SSH access to the intended guest."""

import base64
import binascii
import hashlib
import ipaddress
import json
import os
import re
import shlex
import subprocess
import tempfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, sleep

from asb.command_stream import stream_command
from asb.machine import ID_PATTERN, NAME_PATTERN, CommandRunner, MachineError
from asb.setup_output import scrub_setup_detail, ssh_identity_conflict
from asb.ssh_identity import OPERATOR_KEY_TYPES, AgentIdentity

_LOGIN_USERS = ("admin", "agent")
_HOST_KEY_WAIT_SECONDS = 60
_SSH_POLICY = """\
AllowUsers admin agent
AuthenticationMethods publickey
PubkeyAuthentication yes
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
AllowAgentForwarding no
"""
_SSH_POLICY_PATH = "/etc/ssh/sshd_config.d/00-asb.conf"
_CONSOLE_SCRIPT_PATH = "/usr/local/sbin/asb-guest-identity"
_CONSOLE_PIN = re.compile(
    r"ASB machine ([0-9a-f]{32})\s*\nASB host key (SHA256:[a-zA-Z0-9+/]{43})"
)


def _public_key(value: str, key_types: set[str]) -> tuple[str, bytes]:
    fields = value.strip().split(maxsplit=2)
    if len(fields) >= 2 and fields[0] in key_types and "\n" not in value.strip():
        key_type, encoded = fields[:2]
        try:
            data = base64.b64decode(encoded, validate=True)
            algorithm = key_type.encode("ascii")
            header = len(algorithm).to_bytes(4, "big") + algorithm
            if data.startswith(header) and len(data) > len(header):
                return f"{key_type} {encoded}", data
        except (ValueError, binascii.Error):
            pass
    raise MachineError("Expected an OpenSSH public key.")


@dataclass(frozen=True)
class GuestIdentity:
    name: str
    operator_public_key: str
    machine_id: str

    def __post_init__(self) -> None:
        if not NAME_PATTERN.fullmatch(self.name):
            raise MachineError("Invalid guest hostname.")
        if not ID_PATTERN.fullmatch(self.machine_id):
            raise MachineError("Invalid guest machine ID.")
        public_key, _ = _public_key(self.operator_public_key, OPERATOR_KEY_TYPES)
        object.__setattr__(self, "operator_public_key", public_key)


def render_guest_cloud_config(
    identity: GuestIdentity, *, first_boot: Mapping[str, object] | None = None
) -> str:
    first_boot = first_boot or {}
    if first_boot.keys() - {"write_files", "runcmd"}:
        raise MachineError("First-boot additions cannot override guest identity.")
    files = first_boot.get("write_files", [])
    commands = first_boot.get("runcmd", [])
    if not isinstance(files, list) or not isinstance(commands, list):
        raise MachineError("Expected first-boot files and commands as lists.")
    if any(
        not isinstance(file, dict)
        or file.get("path") in (_SSH_POLICY_PATH, _CONSOLE_SCRIPT_PATH)
        for file in files
    ):
        raise MachineError("First-boot files cannot override guest identity.")
    users = [
        {
            "name": name,
            "primary_group": f"asb-{name}",
            "shell": "/bin/bash",
            "lock_passwd": True,
            "sudo": "ALL=(ALL:ALL) NOPASSWD:ALL" if name == "admin" else None,
            "ssh_authorized_keys": [identity.operator_public_key],
        }
        for name in _LOGIN_USERS
    ]
    config = {
        "hostname": identity.name,
        "preserve_hostname": False,
        "manage_etc_hosts": True,
        "allow_public_ssh_keys": False,
        "disable_root": True,
        "ssh_pwauth": False,
        "ssh_deletekeys": True,
        "ssh_genkeytypes": ["ed25519"],
        "groups": [f"asb-{name}" for name in _LOGIN_USERS],
        "users": users,
        "write_files": [
            {
                "path": _SSH_POLICY_PATH,
                "permissions": "0644",
                "content": _SSH_POLICY,
            },
            {
                "path": _CONSOLE_SCRIPT_PATH,
                "permissions": "0700",
                "content": _console_script(identity.machine_id),
            },
            *files,
        ],
        "runcmd": ["set -e", [_CONSOLE_SCRIPT_PATH], *commands],
    }
    return "#cloud-config\n" + json.dumps(config, indent=2) + "\n"


def _console_script(machine_id: str) -> str:
    return f"""\
#!/bin/sh
set -eu
umask 022
systemctl reload-or-restart ssh.service
host_key=$(ssh-keygen -l -E sha256 -f /etc/ssh/ssh_host_ed25519_key.pub)
fingerprint=$(printf '%s\\n' "$host_key" | cut -d ' ' -f 2)
install -d /etc/issue.d
printf '\\nASB machine {machine_id}\\nASB host key %s\\n\\n' "$fingerprint" \\
    >/etc/issue.d/50-asb.issue
cat /etc/issue.d/50-asb.issue >/dev/console
agetty --reload
"""


def _ssh_endpoint(address: str, port: int) -> str:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError as exc:
        raise MachineError("Expected the SSH address of the recorded guest.") from exc
    if "%" in str(ip) or not 1 <= port <= 65535:
        raise MachineError("Invalid guest SSH endpoint.")
    return str(ip)


def _host_key(value: str) -> tuple[str, str]:
    public_key, data = _public_key(value, {"ssh-ed25519"})
    if len(data) != 51 or data[15:19] != b"\x00\x00\x00\x20":
        raise MachineError("Expected an Ed25519 host public key.")
    digest = base64.b64encode(hashlib.sha256(data).digest()).decode("ascii")
    return public_key, f"SHA256:{digest.rstrip('=')}"


def _console_fingerprint(machine_id: str, banner: str) -> str:
    pin = _CONSOLE_PIN.fullmatch(banner.strip())
    if pin is None:
        raise GuestSSHIdentityError(
            "Expected the ASB machine and host key console lines."
        )
    if pin[1] != machine_id:
        raise GuestSSHIdentityError("The console machine ID differs from the record.")
    return pin[2]


def _require_fingerprint(public_key: str, expected: str) -> None:
    _, fingerprint = _host_key(public_key)
    if fingerprint != expected:
        raise GuestSSHIdentityError(
            "Guest SSH host key fingerprint mismatch. Check the recorded guest "
            "and its console before connecting."
        )


class GuestSSHError(MachineError):
    """The SSH transport could not authenticate or reach a guest."""


SSH_IDENTITY_RECOVERY = (
    "Check the selected SSH login key and the host key in Hetzner Console."
)


class GuestSSHIdentityError(GuestSSHError):
    """The host or login key could not be authenticated."""


def guest_ssh_failure(detail: str) -> GuestSSHError:
    if ssh_identity_conflict(detail):
        return GuestSSHIdentityError(detail)
    return GuestSSHError(detail)


class GuestSSHTransientConnectError(GuestSSHError):
    """SSH was refused or reset before authentication."""


def _scan_host_key(address: str, port: int, timeout: float) -> str | None:
    try:
        result = _ssh_process(
            ["ssh-keyscan", "-T", "5", "-p", str(port), "-t", "ed25519", address],
            address,
            timeout=timeout,
        )
    except GuestSSHError as error:
        if isinstance(error.__cause__, subprocess.TimeoutExpired):
            return None
        if isinstance(error.__cause__, FileNotFoundError):
            raise MachineError(
                "Install the OpenSSH client and put ssh-keyscan on PATH."
            ) from error
        raise
    if result.returncode == 0:
        for line in result.stdout.splitlines():
            fields = line.split(maxsplit=1)
            if len(fields) == 2 and not line.startswith("#"):
                try:
                    public_key, _ = _host_key(fields[1])
                except MachineError:
                    continue
                return public_key
    return None


_SSH_PREFIX = ("ssh", "-F", "/dev/null")


class SSHMultiplexer:
    """Derive a private master and its channels from a pinned GuestSSH stream."""

    def __init__(self, stream: list[str], control: Path):
        self.control = control
        self.command = stream[-1]
        self.tty = stream[len(_SSH_PREFIX)]
        self.options = [
            "-S",
            str(control),
            "-o",
            "ControlPersist=no",
            *stream[len(_SSH_PREFIX) + 1 : -1],
        ]

    def master(self, command: str | None = None) -> list[str]:
        if command is None:
            return self._argv("-M", "-N", "-T")
        return [*self._argv("-M", "-T"), command]

    def _argv(self, *options: str) -> list[str]:
        return [*_SSH_PREFIX, *options, *self.options]

    def channel(self, *options: str) -> list[str]:
        # Never reconnect independently if the control socket disappears.
        return self._argv("-o", "ProxyCommand=false", *options)

    def stream(self) -> list[str]:
        return [*self.channel(self.tty), self.command]


@dataclass(frozen=True)
class GuestSSH:
    """The endpoint and previously verified key of a recorded guest."""

    machine_id: str
    address: str
    identity: Path | AgentIdentity
    host_public_key: str
    port: int = 22

    def __post_init__(self) -> None:
        if not ID_PATTERN.fullmatch(self.machine_id):
            raise MachineError("Invalid guest machine ID.")
        object.__setattr__(self, "address", _ssh_endpoint(self.address, self.port))
        public_key, _ = _host_key(self.host_public_key)
        object.__setattr__(self, "host_public_key", public_key)

    @classmethod
    def discover(
        cls,
        machine_id: str,
        address: str,
        identity: Path | AgentIdentity,
        *,
        port: int = 22,
    ) -> "GuestSSH":
        """Find the first Ed25519 key on an independently checked endpoint."""
        if not ID_PATTERN.fullmatch(machine_id):
            raise MachineError("Invalid guest machine ID.")
        address = _ssh_endpoint(address, port)
        deadline = monotonic() + _HOST_KEY_WAIT_SECONDS
        while (remaining := deadline - monotonic()) > 0:
            if public_key := _scan_host_key(address, port, min(remaining, 7)):
                return cls(machine_id, address, identity, public_key, port)
            if (remaining := deadline - monotonic()) > 0:
                sleep(min(1, remaining))
        raise GuestSSHError(
            f"Timed out waiting for an Ed25519 guest SSH host key at {address}."
        )

    @classmethod
    def from_console(
        cls,
        machine_id: str,
        address: str,
        identity: Path | AgentIdentity,
        console_banner: str,
        *,
        port: int = 22,
    ) -> "GuestSSH":
        """Verify a network key using two lines from the intended guest console."""
        fingerprint = _console_fingerprint(machine_id, console_banner)
        ssh = cls.discover(machine_id, address, identity, port=port)
        _require_fingerprint(ssh.host_public_key, fingerprint)
        return ssh

    def verify_console(self, console_banner: str) -> None:
        _require_fingerprint(
            self.host_public_key, _console_fingerprint(self.machine_id, console_banner)
        )

    @contextmanager
    def _command(
        self, user: str, tty: str, command: str
    ) -> Iterator[tuple[list[str], dict[str, str] | None]]:
        if user not in _LOGIN_USERS:
            raise MachineError("Guest SSH requires the admin or agent login.")
        alias = f"asb-{self.machine_id}"
        with tempfile.TemporaryDirectory(prefix="asb-ssh-") as temporary:
            known_hosts = Path(temporary) / "known_hosts"
            known_hosts.write_text(f"{alias} {self.host_public_key}\n")
            identity = self.identity
            env = None
            options = (
                "BatchMode=yes",
                "IdentitiesOnly=yes",
                "IdentityFile=none",
                "CertificateFile=none",
                "PreferredAuthentications=publickey",
                "ForwardAgent=no",
                "ClearAllForwardings=yes",
                "ControlMaster=no",
                "StrictHostKeyChecking=yes",
                "CheckHostIP=no",
                "HostKeyAlgorithms=ssh-ed25519",
                "GlobalKnownHostsFile=none",
                f'UserKnownHostsFile="{known_hosts}"',
                f"HostKeyAlias={alias}",
                "UpdateHostKeys=no",
                "VerifyHostKeyDNS=no",
                "ConnectTimeout=10",
            )
            if isinstance(identity, AgentIdentity):
                identity_file = Path(temporary) / "identity.pub"
                identity_file.write_text(f"{identity.public_key}\n")
                options += ("IdentityAgent=SSH_AUTH_SOCK",)
                env = identity.environment()
            else:
                identity_file = identity.expanduser().absolute()
            argv = [
                *_SSH_PREFIX,
                tty,
                "-p",
                str(self.port),
                "-i",
                str(identity_file),
            ]
            for option in options:
                argv.extend(("-o", option))
            argv.extend(("-l", user, self.address, command))
            yield argv, env

    def run(
        self,
        user: str,
        command: str,
        *,
        timeout: float = 30,
        output: Callable[[str], None] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        with self._command(user, "-T", command) as (argv, env):
            # Keep the connection diagnostics used below independent of locale.
            env = dict(os.environ if env is None else env, LC_ALL="C")
            result = _ssh_process(
                argv, self.address, timeout=timeout, output=output, env=env
            )
        if result.returncode == 255:
            endpoint = f"{self.address} port {self.port}"
            transient = not result.stdout and result.stderr.strip() in (
                f"ssh: connect to host {endpoint}: Connection refused",
                "kex_exchange_identification: read: Connection reset by peer\n"
                f"Connection reset by {endpoint}",
            )
            detail = scrub_setup_detail(result.stderr).splitlines()
            message = (
                f"Guest SSH failed for {user}@{self.address}: "
                f"{detail[-1] if detail else 'connection failed'}"
            )
            if transient:
                raise GuestSSHTransientConnectError(message)
            raise guest_ssh_failure(message)
        return result

    def stream_command(
        self,
        user: str,
        argv: tuple[str, ...],
        *,
        terminal: bool,
        run: CommandRunner,
    ) -> int:
        """Stream a command as the selected user on the pinned endpoint."""
        command = "exec " + shlex.join(argv)
        with self._command(user, "-tt" if terminal else "-T", command) as (
            ssh_argv,
            env,
        ):
            try:
                return run(ssh_argv, env)
            except OSError as exc:
                raise GuestSSHError(f"Could not open {user} shell: {exc}") from exc


def _ssh_process(
    argv: list[str],
    address: str,
    *,
    timeout: float,
    output: Callable[[str], None] | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        if output is not None:
            return stream_command(
                argv, output, timeout=timeout, stdin=subprocess.DEVNULL, env=env
            )
        return subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise GuestSSHError(f"Guest SSH timed out at {address}.") from exc
    except OSError as exc:
        raise GuestSSHError(f"Could not run {argv[0]}: {exc}") from exc


def verify_guest_access(ssh: GuestSSH, identity: GuestIdentity) -> None:
    """Verify host policy with admin, then check a separate agent login."""
    if ssh.machine_id != identity.machine_id:
        raise MachineError("The SSH pin does not belong to the recorded machine ID.")
    _verify_login(ssh, identity.name, "admin", _ADMIN_CHECKS)
    verify_agent_login(ssh, identity.name)


def verify_admin_login(ssh: GuestSSH, hostname: str) -> None:
    """Verify the admin login identity and passwordless sudo."""
    _verify_login(ssh, hostname, "admin", _ADMIN_SUDO_CHECK)


def verify_agent_login(ssh: GuestSSH, hostname: str) -> None:
    """Verify the agent user's identity and privilege boundary through fresh SSH."""
    _verify_login(ssh, hostname, "agent", _AGENT_CHECKS)


def agent_login_command(hostname: str) -> str:
    """Perform the same identity checks on a long-lived agent connection."""
    return _login_command(hostname, "agent", _AGENT_CHECKS)


def _login_command(hostname: str, user: str, checks: str) -> str:
    if not NAME_PATTERN.fullmatch(hostname):
        raise MachineError("Invalid guest hostname.")
    return f"""\
set -eu
fail() {{ printf '%s\\n' "$1" >&2; exit 1; }}
test "$(hostname)" = '{hostname}' || fail 'Unexpected hostname.'
test "$(id -un)" = '{user}' || fail 'Unexpected SSH login user.'
test "$HOME" = '/home/{user}' && test "$PWD" = "$HOME" || fail 'Unexpected home.'
{checks}
"""


def _verify_login(ssh: GuestSSH, hostname: str, user: str, checks: str) -> None:
    result = ssh.run(user, _login_command(hostname, user, checks))
    if result.returncode:
        detail = (
            scrub_setup_detail(result.stderr) or f"Exit status {result.returncode}."
        )
        raise MachineError(f"Guest {user} access verification failed: {detail}")


_ADMIN_SUDO_CHECK = """\
test "$(sudo -n id -u)" = 0 || fail 'Passwordless admin sudo failed.'
"""
_ADMIN_CHECKS = (
    _ADMIN_SUDO_CHECK
    + """\
for role in admin agent; do
    password_state=$(sudo -n passwd -S "$role" | awk '{print $2}')
    test "$password_state" = L || fail "Password for $role is unlocked."
done
sudo_policy=$(LC_ALL=C sudo -n -l -U agent 2>&1) || :
case "$sudo_policy" in
    'User agent is not allowed to run sudo on '*) ;;
    *) fail "Unexpected agent sudo policy: $sudo_policy" ;;
esac
set -- $SSH_CONNECTION
for role in admin agent root; do
    policy=$(sudo -n /usr/sbin/sshd -T \
        -C "user=$role,host=$1,addr=$1,laddr=$3,lport=$4")
    for expected in 'authenticationmethods publickey' 'pubkeyauthentication yes' \
        'passwordauthentication no' 'kbdinteractiveauthentication no' \
        'permitrootlogin no' 'allowagentforwarding no'; do
        printf '%s\\n' "$policy" | grep -Fxq "$expected" \
            || fail "Effective SSH policy for $role is missing '$expected'."
    done
done
"""
)
_AGENT_CHECKS = """\
test "$(id -Gn)" = asb-agent || fail 'Agent has unexpected group memberships.'
test ! -w /var/run/docker.sock || fail 'Agent can access the Docker socket.'
test -z "${SSH_AUTH_SOCK:-}" || fail 'An SSH agent was forwarded.'
"""
