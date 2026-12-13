"""Install and inspect the OpenClaw workload on an Ubuntu ASB guest."""

import fcntl
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib import request

# renovate: datasource=npm depName=openclaw
OPENCLAW_VERSION = "2026.11.12"
# renovate: datasource=node-version depName=node
NODE_VERSION = "24.22.1"
_INSTALLER_REVISION = "d8f98b6c6bcc6296fef81a2347bf6121138738d6"
_INSTALLER_CHECKSUMS = {
    "install-cli.sh": (
        "46d092a1925ac8aa80fbad985e4ee3ff871e1cf022d0bd752b4c2c0261885e0f"
    ),
    "install-policy.sh": (
        "e6be4c6896be0efc52cf9ceffa1e024ac89ce191723d89da56ccf8b95ee3fc00"
    ),
}
_WORKLOAD = Path(".local/share/asb/openclaw")
_UNIT = "asb-openclaw.service"
_PORT = 18789
_READY_URL = f"http://127.0.0.1:{_PORT}/readyz"
_SYSTEMCTL = ("/usr/bin/systemctl", "--user")


class WorkloadError(Exception):
    pass


def _run(*arguments: str | Path, **options) -> str:
    result = subprocess.run(
        arguments,
        capture_output=True,
        text=True,
        check=False,
        **options,
    )
    if result.returncode:
        raise WorkloadError(
            f"{Path(arguments[0]).name} exited with {result.returncode}."
        )
    return result.stdout.strip()


def _write_private(path: Path, content: str) -> None:
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as temporary:
        temporary.write(content)
    pending = Path(temporary.name)
    try:
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


class Workload:
    def __init__(self) -> None:
        home = Path.home()
        if home != Path("/home/agent") or _run("/usr/bin/id", "-un") != "agent":
            raise WorkloadError("OpenClaw workload commands must run as agent.")
        self.directory = home / _WORKLOAD
        self.runtime = self.directory / "runtime"
        self.node = self.runtime / "tools" / f"node-v{NODE_VERSION}" / "bin" / "node"
        self.wrapper = self.runtime / "bin" / "openclaw"
        self.state = self.directory / "state"
        self.config = self.state / "openclaw.json"
        self.unit = home / ".config/systemd/user" / _UNIT

    def _runtime_versions(self) -> None:
        if _run(self.node, "--version", timeout=10) != f"v{NODE_VERSION}":
            raise WorkloadError(f"Expected private Node v{NODE_VERSION}.")
        cli_version = _run(self.wrapper, "--version", timeout=15)
        if cli_version.split()[:2] != ["OpenClaw", OPENCLAW_VERSION]:
            raise WorkloadError(f"Expected OpenClaw {OPENCLAW_VERSION}.")
        npm = self.node.with_name("npm").resolve(strict=True)
        if not npm.is_relative_to(self.node.parent.parent):
            raise WorkloadError("Expected npm within the private Node runtime.")

    def install(self) -> None:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.directory / "install.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise WorkloadError(
                    "An OpenClaw installation is still running. Retry after it exits."
                ) from error
            self._install(lock.fileno())

    def _install(self, lock_fd: int) -> None:
        try:
            self._runtime_versions()
        except (OSError, WorkloadError, subprocess.TimeoutExpired):
            self._install_runtime(lock_fd)
            self._runtime_versions()

        self.state.mkdir(mode=0o700, exist_ok=True)
        if not self.config.exists():
            config = {
                "agents": {"defaults": {"workspace": str(self.state / "workspace")}},
                "gateway": {
                    "mode": "local",
                    "bind": "loopback",
                    "auth": {"mode": "token", "token": secrets.token_hex(32)},
                },
            }
            _write_private(self.config, json.dumps(config, indent=2) + "\n")

        self.unit.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _write_private(self.unit, self._unit_content())

    def _install_runtime(self, lock_fd: int) -> None:
        # Keep the official versioned installer and its shared policy together.
        with tempfile.TemporaryDirectory(prefix="asb-openclaw-") as directory:
            for filename, expected in _INSTALLER_CHECKSUMS.items():
                source = (
                    "https://raw.githubusercontent.com/openclaw/openclaw/"
                    f"{_INSTALLER_REVISION}/scripts/{filename}"
                )
                _run(
                    "/usr/bin/curl",
                    "--fail",
                    "--silent",
                    "--show-error",
                    "--location",
                    "--proto",
                    "=https",
                    "--tlsv1.2",
                    "--retry",
                    "2",
                    "--max-time",
                    "25",
                    "--output",
                    filename,
                    source,
                    cwd=directory,
                    timeout=90,
                )
                checksum = _run("/usr/bin/sha256sum", filename, cwd=directory).split()[
                    0
                ]
                if checksum != expected:
                    raise WorkloadError(
                        f"OpenClaw installer checksum mismatch ({filename})."
                    )
            result = subprocess.run(
                [
                    "/bin/bash",
                    "./install-cli.sh",
                    "--runtime-only",
                    "--no-onboard",
                    "--install-method",
                    "npm",
                    "--prefix",
                    self.runtime,
                    "--version",
                    OPENCLAW_VERSION,
                    "--node-version",
                    NODE_VERSION,
                ],
                cwd=directory,
                env={
                    "HOME": str(Path.home()),
                    "PATH": "/usr/bin:/bin",
                    "LANG": "C.UTF-8",
                    "NPM_CONFIG_USERCONFIG": "/dev/null",
                },
                capture_output=True,
                text=True,
                check=False,
                timeout=840,
                pass_fds=(lock_fd,),
            )
            if result.returncode:
                raise WorkloadError(
                    f"OpenClaw installer exited with {result.returncode}."
                )

    def _unit_content(self) -> str:
        # All runtime, configuration, and probe paths are resolved by the service.
        prefix = f"%h/{_WORKLOAD}"
        runtime = f"{prefix}/runtime"
        wrapper = f"{runtime}/bin/openclaw"
        node = f"{runtime}/tools/node-v{NODE_VERSION}/bin/node"
        version = OPENCLAW_VERSION.replace(".", "[.]")
        check_version = (
            f'test "$$({node} --version)" = v{NODE_VERSION} && '
            f'{wrapper} --version | /usr/bin/grep -Eq "^OpenClaw {version}( |$$)"'
        )
        check_ready = (
            "/usr/bin/curl --noproxy '*' --silent --fail --retry 30 "
            "--retry-connrefused --retry-delay 2 --retry-max-time 75 "
            f"--max-time 2 --output /dev/null {_READY_URL}"
        )
        return f"""\
[Unit]
Description=ASB OpenClaw gateway
After=network.target

[Service]
Type=exec
Environment=OPENCLAW_STATE_DIR={prefix}/state
Environment=OPENCLAW_CONFIG_PATH={prefix}/state/openclaw.json
Environment=PATH={runtime}/tools/node-v{NODE_VERSION}/bin:/usr/bin:/bin
WorkingDirectory={prefix}/state
UMask=0077
ExecStartPre=/bin/bash -o pipefail -c '{check_version}'
ExecStart={wrapper} gateway run --bind loopback --port {_PORT}
ExecStartPost={check_ready}
Restart=on-failure
RestartSec=5s
TimeoutStartSec=90s

[Install]
WantedBy=default.target
"""

    def activate(self) -> None:
        try:
            _run(*_SYSTEMCTL, "daemon-reload", timeout=15)
            _run(*_SYSTEMCTL, "enable", _UNIT, timeout=15)
            _run(*_SYSTEMCTL, "restart", _UNIT, timeout=100)
        except (WorkloadError, subprocess.TimeoutExpired) as error:
            raise WorkloadError(
                "Gateway service failed to start. On the guest run "
                "'journalctl --user -u asb-openclaw.service' as agent."
            ) from error

    def observe(self) -> str | None:
        if not self.unit.exists():
            return None
        if (
            _run("/usr/bin/loginctl", "show-user", "agent", "-p", "Linger", "--value")
            != "yes"
        ):
            raise WorkloadError("The agent user manager is not enabled at boot.")
        properties = _run(
            *_SYSTEMCTL,
            "show",
            _UNIT,
            "--property",
            "FragmentPath,UnitFileState,ActiveState,ControlGroup",
        )
        service = dict(line.split("=", 1) for line in properties.splitlines())
        if service.get("UnitFileState") != "enabled":
            raise WorkloadError("Gateway service is not enabled.")
        if (
            service.get("FragmentPath") != str(self.unit)
            or service.get("ActiveState") != "active"
        ):
            raise WorkloadError("Gateway service is inactive or its unit path differs.")
        self._runtime_versions()
        self._verify_listener(service["ControlGroup"])
        opener = request.build_opener(request.ProxyHandler({}))
        with opener.open(_READY_URL, timeout=3) as response:
            if response.status != 200:
                raise WorkloadError("The OpenClaw readiness endpoint is unhealthy.")
        return (
            f"OpenClaw {OPENCLAW_VERSION} · Node v{NODE_VERSION} · agent · "
            f"loopback port {_PORT} · enabled at boot"
        )

    def _verify_listener(self, cgroup: str) -> None:
        listeners = _run("/usr/bin/ss", "-H", "-ltnp", f"sport = :{_PORT}").splitlines()
        if not listeners:
            raise WorkloadError("Gateway is not listening.")
        for listener in listeners:
            address = listener.split()[3]
            pid = re.search(r"\bpid=([0-9]+)", listener)
            if address not in (f"127.0.0.1:{_PORT}", f"[::1]:{_PORT}") or pid is None:
                raise WorkloadError(
                    "Expected the agent gateway to listen on loopback only."
                )
            process = Path("/proc") / pid[1]
            environment = set((process / "environ").read_bytes().split(b"\0"))
            if (
                process.stat().st_uid != os.getuid()
                or (process / "exe").resolve(strict=True)
                != self.node.resolve(strict=True)
                or not cgroup
                or f"0::{cgroup}" not in (process / "cgroup").read_text().splitlines()
                or os.fsencode(f"OPENCLAW_STATE_DIR={self.state}") not in environment
                or os.fsencode(f"OPENCLAW_CONFIG_PATH={self.config}") not in environment
            ):
                raise WorkloadError(
                    "Gateway listener is outside the expected service runtime."
                )


def main(action: str) -> int:
    try:
        workload = Workload()
        if action == "install":
            workload.install()
        elif action == "activate":
            workload.activate()
        else:
            detail = workload.observe()
            print(
                json.dumps(
                    {
                        "passed": True if detail is not None else None,
                        "detail": detail or "OpenClaw has not been installed.",
                    }
                )
            )
    except (OSError, subprocess.TimeoutExpired, WorkloadError) as error:
        if action == "observe":
            print(json.dumps({"passed": False, "detail": str(error)}))
            return 0
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
