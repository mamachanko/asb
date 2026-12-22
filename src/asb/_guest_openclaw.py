"""Install and inspect the OpenClaw workload on an Ubuntu ASB guest."""

import hashlib
import json
import os
import re
import secrets
import select
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import NamedTuple
from urllib import request
from urllib.parse import parse_qs, urlencode, urlsplit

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
_UNIT = "openclaw-gateway.service"
_PORT = 18789
_READY_URL = f"http://127.0.0.1:{_PORT}/readyz"
_SYSTEMCTL = ("/usr/bin/systemctl", "--user")


def exact_release(version: str) -> bool:
    # npm versions are three numbers with optional prerelease identifiers.
    number = r"(?:0|[1-9][0-9]*)"
    part = rf"(?:{number}|[0-9]*[A-Za-z-][A-Za-z0-9-]*)"
    pattern = rf"{number}\.{number}\.{number}(?:-{part}(?:\.{part})*)?"
    return len(version) <= 256 and re.fullmatch(pattern, version) is not None


class InstallState(NamedTuple):
    version: str | None = None
    requested: str | None = None

    @staticmethod
    def requested_release(marker: str) -> str | None:
        if not marker.startswith("requested "):
            return None
        version = marker.removeprefix("requested ")
        if not exact_release(version):
            raise WorkloadError("Cannot verify the requested OpenClaw version.")
        return version

    def running_detail(self) -> str:
        release = f" (requested {self.requested})" if self.requested else ""
        return (
            f"OpenClaw installation is still running{release}. Wait for it to finish."
        )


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


class Workload:
    def __init__(self) -> None:
        home = Path.home()
        if home != Path("/home/agent") or _run("/usr/bin/id", "-un") != "agent":
            raise WorkloadError("OpenClaw workload commands must run as agent.")
        self.directory = home / _WORKLOAD
        self.runtime = home / ".openclaw"
        self.wrapper = self.runtime / "bin/openclaw"
        self.launcher = home / ".local/bin/openclaw"
        self.marker = self.runtime / ".asb-managed"
        self.receipt = self.directory / "service.sha256"
        self.pending = self.directory / "native-install.pending"
        self.config = self.runtime / "openclaw.json"
        self.unit = home / ".config/systemd/user" / _UNIT

    def _version(self) -> str:
        path = _run("/bin/bash", "--login", "-ic", "command -v openclaw", timeout=15)
        if path != str(self.launcher) or not self.launcher.samefile(self.wrapper):
            raise WorkloadError("Unexpected OpenClaw launcher.")
        return self._reported_version(self.launcher)

    def _reported_version(self, executable: Path) -> str:
        version = _run(executable, "--version", timeout=15).split()
        if (
            len(version) < 2
            or version[0] != "OpenClaw"
            or not exact_release(version[1])
        ):
            raise WorkloadError("Invalid OpenClaw version.")
        return version[1]

    def _record_service(self, path: Path) -> None:
        with tempfile.NamedTemporaryFile(dir=self.directory, delete=False) as receipt:
            receipt.write(hashlib.sha256(path.read_bytes()).hexdigest().encode())
        os.replace(receipt.name, self.receipt)

    def _owned_service(self) -> bool:
        if self.unit.is_symlink() or not self.unit.is_file():
            return False
        if self.receipt.is_file() and not self.receipt.is_symlink():
            return (
                self.receipt.read_text()
                == hashlib.sha256(self.unit.read_bytes()).hexdigest()
            )
        if not self.pending.is_file() or self.pending.is_symlink():
            return False
        # A native install can be interrupted before its receipt is published.
        commands = [
            line
            for line in self.unit.read_text().splitlines()
            if line.strip().startswith("Exec")
        ]
        if len(commands) != 1 or not commands[0].startswith("ExecStart="):
            return False
        try:
            args = shlex.split(commands[0].split("=", 1)[1])
        except ValueError:
            return False
        if len(args) == 6 and re.fullmatch(
            r"--max-old-space-size=[1-9][0-9]*", args[1]
        ):
            del args[1]
        prefix = (self.runtime / "tools/node").resolve()
        return (
            len(args) == 5
            and args[2:] == ["gateway", "--port", str(_PORT)]
            and prefix.is_relative_to(self.runtime)
            and Path(args[0]).resolve() == prefix / "bin/node"
            and Path(args[1]).resolve()
            == prefix / "lib/node_modules/openclaw/dist/index.js"
        )

    def _check_native_unit(self) -> None:
        fragment = self._native_service().get("FragmentPath")
        if fragment and fragment != str(self.unit):
            raise WorkloadError(f"Found independent OpenClaw service at {fragment}.")

    def preflight(self) -> None:
        home = Path.home()
        managed = (
            self.marker.is_file()
            and not self.marker.is_symlink()
            and not self.runtime.is_symlink()
        )
        conflicts = [
            home / ".config/systemd/user/asb-openclaw.service",
            Path("/etc/systemd/user/openclaw-gateway.service"),
            Path("/etc/systemd/system/openclaw-gateway.service"),
        ]
        if not managed:
            conflicts.extend([self.runtime, self.launcher, self.unit])
        else:
            if (
                not self.launcher.is_symlink()
                or self.launcher.readlink() != self.wrapper
            ):
                conflicts.append(self.launcher)
            if not self._owned_service():
                conflicts.append(self.unit)
            conflicts.extend(
                path
                for path in (
                    self.wrapper.parent,
                    self.wrapper,
                    self.runtime / "tools",
                    self.config,
                )
                if path.is_symlink()
            )
        for path in conflicts:
            if os.path.lexists(path):
                raise WorkloadError(
                    f"Found independent OpenClaw installation at {path}."
                )
        self._check_native_unit()
        launcher = shutil.which("openclaw")
        if launcher and Path(launcher) != self.launcher:
            raise WorkloadError(f"Found independent OpenClaw launcher at {launcher}.")

    def _gateway_listening(self) -> bool:
        listening = _run("/usr/bin/ss", "-H", "-ltnp", f"sport = :{_PORT}")
        if listening and not self.unit.exists():
            raise WorkloadError(f"An independent service is using port {_PORT}.")
        return bool(listening)

    def install(
        self, action: str, version: str | None = None, previous: str = ""
    ) -> InstallState:
        import fcntl

        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.directory / "install.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise WorkloadError(
                    "An OpenClaw installation is still running. Wait for it to exit."
                ) from error
            self.preflight()
            listening = self._gateway_listening()
            state = self.install_state()
            if action == "preflight":
                return state
            installed = state.version
            if version is None or not exact_release(version):
                raise WorkloadError("Provide --version for a fresh installation.")
            if installed and installed != version:
                raise WorkloadError(
                    f"OpenClaw {installed} is installed. Cannot change to {version}."
                )
            if action == "restore" and not installed:
                raise WorkloadError("The OpenClaw installation changed. Retry.")
            if action in ("prepare", "correct"):
                if action == "correct" and (installed or not self.marker.is_file()):
                    raise WorkloadError("The OpenClaw installation changed. Retry.")
                if installed:
                    return state
                if state.requested != (previous or None):
                    raise WorkloadError("The requested release changed. Retry.")
                if action == "correct":
                    self._write_marker(self.runtime, f"requested {version}")
                else:
                    self._record_install(f"requested {version}")
                return InstallState(requested=version)
            if not installed and state.requested != version:
                raise WorkloadError("The requested release changed. Retry.")
            if self.pending.exists() and self.unit.is_file():
                self._record_service(self.unit)
                self.pending.unlink()
            if listening:
                print("asb:check-service", flush=True)
                print("asb:listener", flush=True)
                group = self.service_group()
                self._verify_listener(group)
                self._link_launcher()
                print("asb:health", flush=True)
                try:
                    self._check_health()
                except (WorkloadError, OSError, subprocess.TimeoutExpired):
                    # Only restart a service whose listener we still own.
                    self.preflight()
                    self._verify_listener(self.service_group())
                    print("asb:restart", flush=True)
                    self.restart_service()
                    self._wait_for_gateway()
                else:
                    self._check_logs()
                return state
            if installed is None:
                self._install_runtime(lock.fileno(), version)
            self._link_launcher()
            reported = self._version()
            if reported != version:
                raise WorkloadError(f"Expected OpenClaw {version}, got {reported}.")
            if installed is None:
                self._record_install(f"installed {reported}")
            print("asb:start-service", flush=True)
            self._configure()
            self.activate()
            return InstallState(version=reported)

    def _record_install(self, value: str) -> None:
        if not self.runtime.exists():
            # Publish the directory and its ownership marker together.
            with tempfile.TemporaryDirectory(dir=self.runtime.parent) as temp:
                staging = Path(temp)
                self._write_marker(staging, value)
                staging.rename(self.runtime)
            self._sync_directory(self.runtime.parent)
        else:
            self._write_marker(self.runtime, value)

    def _write_marker(self, directory: Path, value: str) -> None:
        with tempfile.NamedTemporaryFile(
            mode="w", dir=directory, delete=False
        ) as marker:
            marker.write(value)
            marker.flush()
            os.fsync(marker.fileno())
        os.replace(marker.name, directory / self.marker.name)
        self._sync_directory(directory)

    @staticmethod
    def _sync_directory(path: Path) -> None:
        fd = os.open(path, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def install_state(self) -> InstallState:
        marker = self.marker.read_text() if self.marker.exists() else ""
        service = self.unit.exists() or self.receipt.exists() or self.pending.exists()
        requested = InstallState.requested_release(marker)
        if not marker or requested:
            if service or self.config.exists():
                raise WorkloadError("Cannot verify OpenClaw installation state.")
            return InstallState(requested=requested)
        if not self.wrapper.is_file():
            raise WorkloadError("Cannot verify the installed OpenClaw executable.")
        if service and not self.config.is_file():
            raise WorkloadError("Cannot verify the existing OpenClaw configuration.")
        version = (
            self._version()
            if self.launcher.exists()
            else self._reported_version(self.wrapper)
        )
        # Legacy ASB recorded completion without recording the release.
        if marker not in ("installed", f"installed {version}"):
            raise WorkloadError("Cannot verify the installed OpenClaw version.")
        return InstallState(version=version)

    def _link_launcher(self) -> None:
        self.launcher.parent.mkdir(parents=True, exist_ok=True)
        if not self.launcher.is_symlink():
            self.launcher.symlink_to(self.wrapper)

    def _configure(self) -> None:
        if self.config.is_file():
            return
        config = {
            "gateway": {
                "mode": "local",
                "bind": "loopback",
                "port": _PORT,
                "auth": {"mode": "token", "token": secrets.token_hex(32)},
            },
        }
        with tempfile.NamedTemporaryFile(mode="w", dir=self.runtime) as file:
            json.dump(config, file)
            file.flush()
            os.link(file.name, self.config)

    def _install_runtime(self, lock_fd: int, version: str) -> None:
        # Keep the official versioned installer and its shared policy together.
        with tempfile.TemporaryDirectory(prefix="asb-openclaw-") as directory:
            for filename, expected in _INSTALLER_CHECKSUMS.items():
                print(f"asb:download:{filename}", flush=True)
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
                print(f"asb:verified:{filename}", flush=True)
            print("asb:npm", flush=True)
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
                    version,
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

    def _native_service(self) -> dict[str, str]:
        properties = _run(
            *_SYSTEMCTL,
            "show",
            _UNIT,
            "--property",
            "FragmentPath,UnitFileState,ActiveState,ControlGroup,Result,NRestarts",
            timeout=10,
        )
        return dict(line.split("=", 1) for line in properties.splitlines())

    def start_service(self) -> str | None:
        if not self.unit.exists():
            self.receipt.unlink(missing_ok=True)
            print("asb:systemd-install", flush=True)
            self.pending.touch()
            _run(self.launcher, "gateway", "install", timeout=90)
            if self.unit.is_symlink() or not self.unit.is_file():
                raise WorkloadError("Native gateway service was not installed.")
            self._record_service(self.unit)
            self.pending.unlink()
        service = self._native_service()
        if service.get("FragmentPath") != str(self.unit):
            raise WorkloadError("Gateway service unit path differs.")
        if service.get("ActiveState") == "active":
            return None
        try:
            print("asb:systemd-start", flush=True)
            _run(self.launcher, "gateway", "start", timeout=90)
        except subprocess.TimeoutExpired:
            # The systemd job can outlive the client that submitted it.
            return "OpenClaw gateway start timed out after 90 seconds."
        return None

    def restart_service(self) -> None:
        _run(*_SYSTEMCTL, "restart", _UNIT, timeout=90)

    def activate(self) -> None:
        self._wait_for_gateway(self.start_service())

    def _wait_for_gateway(self, start_warning: str | None = None) -> None:
        print("asb:health", flush=True)
        deadline = time.monotonic() + 90
        while True:
            try:
                self.verify_gateway(self.service_group())
                return
            except (WorkloadError, OSError, subprocess.TimeoutExpired) as error:
                if time.monotonic() >= deadline:
                    if start_warning:
                        raise WorkloadError(f"{start_warning} {error}") from error
                    raise
                time.sleep(2)

    def _installing(self) -> bool:
        import fcntl

        # Probe the guest lock without creating it or holding it during health checks.
        try:
            with (self.directory / "install.lock").open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except FileNotFoundError:
            return False
        except BlockingIOError:
            return True
        return False

    def check_managed_listener(self) -> None:
        """Check the running service without launching a second OpenClaw process."""
        self.preflight()
        if self._installing() or not self.marker.is_file():
            raise WorkloadError("OpenClaw installation is incomplete.")
        marker = self.marker.read_text()
        if marker != "installed" and not (
            marker.startswith("installed ")
            and exact_release(marker.removeprefix("installed "))
        ):
            raise WorkloadError("OpenClaw installation is incomplete.")
        if not (
            self.wrapper.is_file()
            and self.launcher.exists()
            and self.config.is_file()
            and self.unit.is_file()
        ):
            raise WorkloadError("Cannot verify the managed OpenClaw service.")
        self._verify_listener(self.service_group())

    def status(self) -> dict:
        unknown = {"installed": None, "version": None, "passed": None}
        try:
            self.preflight()
            if self._installing():
                marker = self.marker.read_text() if self.marker.is_file() else ""
                state = InstallState(requested=InstallState.requested_release(marker))
                return {**unknown, "busy": True, "detail": state.running_detail()}
            version, requested = self.install_state()
            if version is None:
                self._gateway_listening()
        except (OSError, subprocess.TimeoutExpired, WorkloadError) as error:
            return {**unknown, "detail": str(error)}
        if version is None:
            try:
                self.runtime.lstat()
            except FileNotFoundError:
                return {**unknown, "installed": False, "detail": "Not installed"}
            detail = "OpenClaw installation was interrupted"
            if requested:
                detail += f" (requested {requested})."
            else:
                detail += ". Choose a release to resume."
            return {
                **unknown,
                "interrupted": {"requested": requested},
                "detail": detail,
            }
        try:
            if not self.launcher.exists():
                raise WorkloadError("OpenClaw launcher is missing.")
            if not self.unit.is_file():
                raise WorkloadError("Gateway service is missing.")
            self.verify_gateway(self.service_group())
        except (OSError, subprocess.TimeoutExpired, WorkloadError) as error:
            return {
                "installed": True,
                "version": version,
                "passed": False,
                "detail": str(error),
            }
        return {
            "installed": True,
            "version": version,
            "passed": True,
            "detail": f"OpenClaw {version} · agent · loopback port {_PORT}"
            " · enabled at boot",
        }

    def service_group(self) -> str:
        if (
            _run("/usr/bin/loginctl", "show-user", "agent", "-p", "Linger", "--value")
            != "yes"
        ):
            raise WorkloadError("The agent user manager is not enabled at boot.")
        service = self._native_service()
        if service.get("UnitFileState") != "enabled":
            raise WorkloadError("Gateway service is not enabled.")
        if service.get("FragmentPath") != str(self.unit):
            raise WorkloadError("Gateway service unit path differs.")
        if service.get("ActiveState") != "active":
            state = " ".join(
                f"{key}={service[key]}"
                for key in ("ActiveState", "Result", "NRestarts")
                if key in service
            )
            raise WorkloadError(f"Gateway service is inactive. {state}".strip())
        return service.get("ControlGroup", "")

    def verify_gateway(self, cgroup: str) -> None:
        self._verify_listener(cgroup)
        self._check_health()
        self._check_logs()

    def _check_health(self) -> None:
        self.check_readiness()
        _run(self.launcher, "gateway", "health", timeout=25)

    def check_readiness(self) -> None:
        opener = request.build_opener(request.ProxyHandler({}))
        with opener.open(_READY_URL, timeout=3) as response:
            try:
                status = json.load(response)
            except ValueError as error:
                raise WorkloadError("Invalid gateway readiness response.") from error
            if (
                response.status != 200
                or not isinstance(status, dict)
                or status.get("ready") is not True
            ):
                raise WorkloadError("The OpenClaw readiness endpoint is unhealthy.")

    def _check_logs(self) -> None:
        if not _run(self.launcher, "logs", "--limit", "1", "--plain", timeout=25):
            raise WorkloadError("No OpenClaw logs returned.")

    def _verify_listener(self, cgroup: str) -> None:
        listeners = _run("/usr/bin/ss", "-H", "-ltnp", f"sport = :{_PORT}").splitlines()
        if not listeners:
            raise WorkloadError("Gateway is not listening.")
        for listener in listeners:
            address = listener.split()[3]
            pids = re.findall(r"\bpid=([0-9]+)", listener)
            if address not in (f"127.0.0.1:{_PORT}", f"[::1]:{_PORT}") or not pids:
                raise WorkloadError(
                    "Expected the agent gateway to listen on loopback only."
                )
            for pid in pids:
                process = Path("/proc") / pid
                if process.stat().st_uid != os.getuid() or not self.owns_process(
                    process, cgroup
                ):
                    raise WorkloadError(
                        "Gateway listener is outside the expected service runtime."
                    )

    def owns_process(self, process: Path, cgroup: str) -> bool:
        if not cgroup or cgroup == "/":
            return False
        # DelegateSubgroup=gateway moves the listener below the unit's control group.
        allowed = {f"0::{cgroup}", f"0::{cgroup}/gateway"}
        return not allowed.isdisjoint((process / "cgroup").read_text().splitlines())


class RunitWorkload(Workload):
    def __init__(self) -> None:
        super().__init__()
        self.unit = Path.home() / "services/openclaw/run"

    def _check_native_unit(self) -> None:
        unit = Path.home() / ".config/systemd/user" / _UNIT
        if os.path.lexists(unit):
            raise WorkloadError(f"Found independent OpenClaw service at {unit}.")

    def _owned_service(self) -> bool:
        return self.receipt.is_file() and super()._owned_service()

    def preflight(self) -> None:
        super().preflight()
        service = self.unit.parent
        if (
            service.parent.is_symlink()
            or service.is_symlink()
            or (os.path.lexists(service) and not self.unit.is_file())
        ):
            raise WorkloadError(f"Found independent runit service at {service}.")

    def _create_service(self, service: Path) -> None:
        with tempfile.TemporaryDirectory(dir=service.parent, prefix=".asb-") as temp:
            staging = Path(temp) / "openclaw"
            log = staging / "log"
            (log / "main").mkdir(parents=True, exist_ok=True)
            (log / "run").write_text("#!/bin/sh\nexec /usr/bin/svlogd -tt main\n")
            (log / "run").chmod(0o700)
            (staging / "run").write_text(
                "#!/bin/sh\n"
                "exec 2>&1\n"
                'cd "$HOME"\n'
                "export OPENCLAW_SUPERVISOR_MODE=external\n"
                'export PATH="$HOME/.local/bin:$PATH"\n'
                f'exec "{self.launcher}" gateway run --bind loopback --port {_PORT}\n'
            )
            (staging / "run").chmod(0o700)
            self._record_service(staging / "run")
            staging.rename(service)

    def restart_service(self) -> None:
        _run("/usr/bin/sv", "restart", self.unit.parent, timeout=90)

    def start_service(self) -> None:
        service = self.unit.parent
        if not self.unit.exists():
            print("asb:runit-install", flush=True)
            self._create_service(service)
        for _ in range(15):
            if (service / "supervise/ok").exists():
                break
            time.sleep(1)
        print("asb:runit-start", flush=True)
        _run("/usr/bin/sv", "up", service, timeout=15)

    def service_group(self) -> str:
        status = _run("/usr/bin/sv", "status", self.unit.parent, timeout=5)
        match = re.match(r"run: [^;]*: \(pid (\d+)\)", status)
        if not match or "want down" in status or (self.unit.parent / "down").exists():
            raise WorkloadError("The runit gateway service is not running or enabled.")
        return match[1]

    def owns_process(self, process: Path, supervisor_pid: str) -> bool:
        while process.name not in ("0", "1"):
            if process.name == supervisor_pid:
                return True
            status = (process / "status").read_text()
            parent = re.search(r"^PPid:\s+(\d+)", status, re.MULTILINE)
            if not parent:
                return False
            process = Path("/proc") / parent[1]
        return False


def read_logs(workload: Workload, *options: str) -> int:
    notify = options[:1] == ("--notify-ready",)
    if notify:
        options = options[1:]
    supervisor = "runit" if isinstance(workload, RunitWorkload) else "systemd"
    home = Path.home()
    try:
        config = json.loads((home / ".openclaw/openclaw.json").read_text())
        token = config["gateway"]["auth"]["token"]
        if not isinstance(token, str) or not token:
            raise ValueError
    except (OSError, KeyError, TypeError, ValueError):
        token = None

    def show(command, destination):
        try:
            with subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                errors="replace",
            ) as process:
                try:
                    if notify and destination is sys.stdout:
                        # A healthy follow stream can stay quiet indefinitely.
                        sys.stdout.buffer.write(b"\0")
                        sys.stdout.buffer.flush()
                    for line in process.stdout:
                        print(
                            line.replace(token, "[redacted]") if token else line,
                            end="",
                            file=destination,
                            flush=True,
                        )
                    if process.wait() in (-signal.SIGINT, 130):
                        raise KeyboardInterrupt
                    return process.returncode == 0
                finally:
                    if process.poll() is None:
                        process.kill()
        except OSError:
            return False

    if options:
        # The host holds stdin open only while the SSH or Docker client is alive.
        def watch_disconnect():
            if not os.read(0, 1):
                os.kill(os.getpid(), signal.SIGINT)

        threading.Thread(target=watch_disconnect, daemon=True).start()

    if token:
        try:
            workload.preflight()
            if workload.unit.is_file() and workload.launcher.is_symlink():
                workload.service_group()
                _run(workload.launcher, "gateway", "health", timeout=25)
                if show([workload.launcher, "logs", "--plain", *options], sys.stdout):
                    return 0
        except (OSError, WorkloadError, subprocess.TimeoutExpired):
            pass
    print(f"Gateway logs unavailable. {supervisor} startup output:", file=sys.stderr)
    journal = [
        "journalctl",
        "--user",
        "-u",
        "openclaw-gateway.service",
        "-n",
        "100",
        "--no-pager",
    ]
    if supervisor == "runit":
        journal = ["tail", "-n", "100", home / "services/openclaw/log/main/current"]
    if not show(journal, sys.stderr):
        print("Startup output unavailable.", file=sys.stderr)
    return 1


def dashboard_path(path: str) -> str:
    if (
        not isinstance(path, str)
        or not re.fullmatch(r"/[a-zA-Z0-9._~/-]*", path)
        or "//" in path
    ):
        raise ValueError
    if any(segment in (".", "..") for segment in path.split("/")):
        raise ValueError
    return path


def browser_pairing(link: str) -> tuple[str, dict[str, str]]:
    if not isinstance(link, str):
        raise ValueError
    parsed = urlsplit(link)
    path = dashboard_path(parsed.path or "/")
    fields = parse_qs(parsed.fragment)
    if len(fields["bootstrapToken"]) != 1:
        raise ValueError
    pairing = {"bootstrapToken": fields["bootstrapToken"][0]}
    if fields.get("bootstrapProfile") == ["owner"]:
        pairing["bootstrapProfile"] = "owner"
    return path, pairing


def relay(port: int) -> None:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as gateway:
        gateway.settimeout(None)
        while True:
            readable, _, _ = select.select([sys.stdin, gateway], [], [])
            if sys.stdin in readable:
                try:
                    data = os.read(sys.stdin.fileno(), 65536)
                except ConnectionResetError:
                    return
                if not data:
                    return
                gateway.sendall(data)
            if gateway in readable:
                data = gateway.recv(65536)
                if not data:
                    return
                # A browser can abort an in-flight response when it closes a
                # tab. Avoid a second buffered flush at interpreter shutdown.
                try:
                    while data:
                        data = data[os.write(sys.stdout.fileno(), data) :]
                except (BrokenPipeError, ConnectionResetError):
                    return


def main(action: str) -> int:
    try:
        os.umask(0o077)
        workload = RunitWorkload() if sys.argv[2:3] == ["docker"] else Workload()
        if action == "logs":
            try:
                return read_logs(workload, *sys.argv[3:])
            except KeyboardInterrupt:
                return 130
        if action == "relay":
            workload.check_managed_listener()
            relay(int(sys.argv[3]))
            return 0
        if action == "web-watch":
            while True:
                workload.check_managed_listener()
                print("asb-web-ready", flush=True)
                if not sys.stdin.readline():
                    return 0
        if action in ("web", "tui"):
            workload.check_managed_listener()
            if action == "tui":
                workload.check_readiness()
            print(f"asb-{action}-ready")
            return 0
        if action == "dashboard":
            command = [workload.launcher, "dashboard", "--json"]
            result = subprocess.run(
                [*command, "--browser-only"], capture_output=True, timeout=30
            )
            # Older releases include shared credentials in JSON. Only the
            # one-time browser link may leave the guest.
            if result.returncode and b"--browser-only" in result.stderr + result.stdout:
                result = subprocess.run(command, capture_output=True, timeout=30)
            if result.returncode:
                return 1
            try:
                path, fields = browser_pairing(json.loads(result.stdout)["browserUrl"])
                print(path + "#" + urlencode(fields))
            except (ValueError, KeyError, TypeError):
                return 1
            return 0
        if action == "status":
            print(json.dumps(workload.status()))
        elif action in ("preflight", "prepare", "correct", "install", "restore"):
            args = sys.argv[3:] if isinstance(workload, RunitWorkload) else sys.argv[2:]
            state = workload.install(action, *args)
            if action == "preflight":
                print(json.dumps(state._asdict()))
        else:
            raise WorkloadError("Unknown workload action.")
    except (OSError, subprocess.TimeoutExpired, WorkloadError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
