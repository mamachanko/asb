"""Manage the optional starter model as agent on an Ubuntu ASB guest."""

import copy
import errno
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import NamedTuple

import _guest_openclaw as gateway
from _starter_model import ALIAS, PRIMARY, PROVIDER

HOME = Path.home()
GATEWAY = HOME / ".local/share/asb/openclaw"
CONFIG = HOME / ".openclaw/openclaw.json"
ROOT = GATEWAY / "local-model"


class ModelError(Exception):
    pass


def _unique(items):
    result = dict(items)
    if len(result) != len(items) or "$include" in result:
        raise ValueError
    return result


def read_config() -> dict:
    try:
        if CONFIG.is_symlink() or not CONFIG.is_file():
            raise ValueError
        return json.loads(CONFIG.read_bytes(), object_pairs_hook=_unique)
    except (OSError, ValueError) as error:
        raise ModelError(
            "OpenClaw configuration is ambiguous or unreadable."
        ) from error


def default_agent(config: dict) -> dict:
    roster = config.get("agents", {})
    if "entries" in roster:
        if "list" in roster:
            raise ValueError
        agents = []
        for name, entry in roster["entries"].items():
            if "id" in entry:
                raise ValueError
            agents.append({**entry, "id": name})
    else:
        agents = roster.get("list", [{"id": "main"}])
    if not isinstance(agents, list) or not agents:
        raise ValueError
    ids = set()
    for agent in agents:
        name = agent.get("id")
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", name)
            or name.lower() in ids
        ):
            raise ValueError
        ids.add(name.lower())
        if not isinstance(agent.get("default", False), bool):
            raise ValueError
    if len(agents) > 1:
        if "entries" in roster or roster.get("ownership") == "explicit":
            raise ValueError
        agents = [agent for agent in agents if agent.get("default")]
    if len(agents) != 1 or agents[0].get("runtime", {}).get("type") == "acp":
        raise ValueError
    return agents[0]


def config_digest(config: dict) -> str:
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


def activation_record() -> dict | None:
    if not os.path.lexists(ACTIVATION):
        return None
    conflict = ModelError("Cannot verify ownership of starter model activation.")
    if ACTIVATION.is_symlink() or not ACTIVATION.is_file() or ROOT.is_symlink():
        raise conflict
    try:
        record = json.loads(ACTIVATION.read_bytes(), object_pairs_hook=_unique)
        if not isinstance(record["agent"], str) or not record["agent"]:
            raise conflict
        if type(record["scoped"]) is not bool:
            raise conflict
        if set(record) == {"agent", "state", "scoped"} and record["state"] == "active":
            return record
        if (
            set(record) != {"agent", "state", "scoped", "before", "after", "parents"}
            or not isinstance(record["parents"], list)
            or not set(record["parents"])
            <= {"agents", "defaults", "models", "providers"}
            or record["state"] != "pending"
            or not all(
                re.fullmatch("[0-9a-f]{64}", record[key]) for key in ("before", "after")
            )
        ):
            raise conflict
        return record
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise conflict from error


def record_activation(previous: dict | None, record: dict) -> None:
    with tempfile.TemporaryDirectory(dir=ROOT) as temp:
        staged = Path(temp) / ACTIVATION.name
        staged.write_text(json.dumps(record))
        if activation_record() != previous:
            raise ModelError("Starter model activation changed. Review configuration.")
        staged.replace(ACTIVATION)


def selected_model(config: dict) -> str | None:
    agent = default_agent(config)
    defaults = config.get("agents", {}).get("defaults", {})
    for source in (agent, defaults):
        model = source.get("model")
        if isinstance(model, dict):
            model = model.get("primary")
        if model is not None:
            if not isinstance(model, str) or not model.strip():
                raise ValueError
            return model.strip()
    return None


def check_selection(config: dict) -> dict | None:
    try:
        agent = default_agent(config)
        defaults = config.get("agents", {}).get("defaults", {})
        providers = config.get("models", {}).get("providers", {})
        if not isinstance(defaults, dict) or not isinstance(providers, dict):
            raise ValueError
        names = [name for name in providers if name.strip().lower() == PROVIDER]
        if record := activation_record():
            if record["state"] == "pending":
                digest = config_digest(config)
                if digest != record["after"] and (
                    digest != record["before"]
                    or names
                    or "model" in defaults
                    or "model" in agent
                ):
                    raise ModelError(
                        "Starter model activation is uncertain. Review configuration."
                    )
            if names and (names != [PROVIDER] or providers[PROVIDER] != LOCAL_PROVIDER):
                raise ModelError(
                    "The starter model provider changed. Review configuration."
                )
            if selected_model(config) == PRIMARY and not names:
                raise ModelError(
                    "Starter model provider missing. Review configuration."
                )
            return record
        if names:
            raise ModelError("The starter model provider name is already in use.")
        if "model" in defaults or "model" in agent:
            raise ModelError(
                "The default agent already selects a model. Kept its configuration."
            )
        return None
    except (AttributeError, TypeError, ValueError) as error:
        raise ModelError("OpenClaw model selection is ambiguous.") from error


MIB = 1024**2
RUNTIME = ROOT / "llama-b13435"
SERVER = RUNTIME / "llama-server"
WEIGHTS = ROOT / "LFM2.5-1.2B-Instruct-Q4_K_M.gguf"
ARCHIVES = {
    "x86_64": (
        "x64",
        24713351,
        63080526,
        "019514439e3397a7c83686c3529132bfe75787e6fd9893214a1416b84763f045",
    ),
    "aarch64": (
        "arm64",
        20100607,
        47448918,
        "9a892f7a3741e116fcdb0ab6f1de3cf72ece97fb143572b575ca48fe7840c40a",
    ),
}


class Asset(NamedTuple):
    path: Path
    url: str
    size: int
    digest: str

    def verify(self, path: Path) -> None:
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            raise ModelError(f"Unexpected starter model file: {path.name}.")
        actual = run("/usr/bin/sha256sum", path).split()[0]
        if actual != self.digest:
            raise ModelError(f"Starter model checksum mismatch for {self.path.name}.")

    def missing(self) -> bool:
        if not os.path.lexists(self.path):
            return True
        self.verify(self.path)
        return False

    def staging_path(self) -> Path:
        part = self.path.with_name(self.path.name + ".part")
        if os.path.lexists(part) and (
            part.is_symlink() or not part.is_file() or part.stat().st_nlink != 1
        ):
            raise ModelError("Unexpected starter model staging file.")
        return part

    def download(self, lock_fd: int) -> None:
        print(f"asb:download:{self.path.name}", flush=True)
        part = self.staging_path()
        part.unlink(missing_ok=True)
        with part.open("xb") as target:
            result = subprocess.run(
                [
                    "/usr/bin/curl",
                    "--disable",
                    "--fail",
                    "--silent",
                    "--location",
                    "--proto",
                    "=https",
                    "--max-time",
                    "720",
                    "--max-filesize",
                    str(self.size),
                    self.url,
                ],
                stdout=target,
                stderr=subprocess.DEVNULL,
                pass_fds=(lock_fd,),
                timeout=735,
            )
        if result.returncode:
            raise ModelError(
                f"Download failed for {self.path.name} (curl exit {result.returncode})."
            )
        self.verify(part)
        if os.path.lexists(self.path):
            raise ModelError("Starter model destination changed during download.")
        part.rename(self.path)


MODEL = Asset(
    WEIGHTS,
    "https://huggingface.co/LiquidAI/LFM2.5-1.2B-Instruct-GGUF/resolve/"
    "8ed288026e23958ad9dfa92d53ed773a8eee7125/" + WEIGHTS.name,
    730895168,
    "b1b3de114215d9507409a662a501a631095a479a419584e8a2ded6304b19b4f5",
)


def run(*args: str | Path) -> str:
    return subprocess.run(
        args, check=True, capture_output=True, text=True, timeout=30
    ).stdout.strip()


def report_memory() -> None:
    values = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, value = line.split(":")
        if key in ("MemTotal", "SwapTotal"):
            values[key] = int(value.split()[0]) * 1024
    ram, swap = values["MemTotal"], values["SwapTotal"]
    root = Path("/sys/fs/cgroup")
    group = root
    for line in Path("/proc/self/cgroup").read_text().splitlines():
        if line.startswith("0::/") and ".." not in line:
            group = root / line[4:]
    while group.is_relative_to(root):
        for key in ("memory.max", "memory.swap.max"):
            limit = group / key
            if limit.is_file() and (raw := limit.read_text().strip()) != "max":
                if key == "memory.max":
                    ram = min(ram, int(raw))
                else:
                    swap = min(swap, int(raw))
        group = group.parent
    print(f"asb:memory:{ram}:{swap}", flush=True)


OPENMP = {
    "x86_64": Asset(
        ROOT / "libgomp1.deb",
        "https://archive.ubuntu.com/ubuntu/pool/main/g/gcc-14/"
        "libgomp1_14-20240412-0ubuntu1_amd64.deb",
        147370,
        "cc2ca1193d2c11d7383bdb03dd333cc621d128237b82dafeb8d7f2bd8302f3dd",
    ),
    "aarch64": Asset(
        ROOT / "libgomp1.deb",
        "https://ports.ubuntu.com/ubuntu-ports/pool/main/g/gcc-14/"
        "libgomp1_14-20240412-0ubuntu1_arm64.deb",
        144242,
        "3f777eac64c87e2db843675b229efd16efe2ac1ae977318d687b39b812747863",
    ),
}


def check_openmp(arch: str, package: Asset) -> Path:
    # Minimal containers can lack OpenMP. Keep the library local to llama.cpp.
    path = RUNTIME / "libgomp.so.1"
    with tempfile.TemporaryDirectory(dir=ROOT) as temp:
        run("/usr/bin/dpkg-deb", "-x", package.path, temp)
        source = Path(temp) / f"usr/lib/{arch}-linux-gnu" / path.name
        if not os.path.lexists(path):
            staged = Path(temp) / path.name
            shutil.copyfile(source, staged)
            staged.rename(path)
        if (
            path.is_symlink()
            or not path.is_file()
            or source.read_bytes() != path.read_bytes()
        ):
            raise ModelError("The starter model OpenMP library has changed.")
    return path


def check_runtime(
    archive: Path, arch: str, package: Asset | None, *, removing: bool = False
) -> None:
    with tarfile.open(archive, "r:gz") as tar:
        if not os.path.lexists(RUNTIME):
            if removing:
                return
            with tempfile.TemporaryDirectory(dir=ROOT) as temp:
                tar.extractall(temp, filter="data")
                (Path(temp) / RUNTIME.name).rename(RUNTIME)
        if RUNTIME.is_symlink() or not RUNTIME.is_dir():
            raise ModelError("Unexpected starter model runtime directory.")
        expected = set()
        missing = []
        for member in tar:
            if member.isdir():
                continue
            path = ROOT / member.name
            if not os.path.lexists(path):
                missing.append(member)
                continue
            expected.add(path)
            if member.issym():
                if path.is_symlink() and str(path.readlink()) == member.linkname:
                    continue
            elif path.is_file() and not path.is_symlink():
                with path.open("rb") as actual, tar.extractfile(member) as original:
                    if (
                        hashlib.file_digest(actual, "sha256").digest()
                        == hashlib.file_digest(original, "sha256").digest()
                    ):
                        continue
            raise ModelError(
                "The starter model runtime differs from the verified build."
            )
        if package and (not removing or os.path.lexists(RUNTIME / "libgomp.so.1")):
            expected.add(check_openmp(arch, package))
        if set(RUNTIME.iterdir()) != expected:
            raise ModelError("Unexpected files in the starter model runtime.")
        if missing and not removing:
            required = sum(member.size for member in missing)
            available = shutil.disk_usage(ROOT).free
            if required > available:
                raise ModelError(
                    f"Need {required} bytes to repair the starter model runtime. "
                    f"Only {available} bytes available."
                )
            with tempfile.TemporaryDirectory(dir=ROOT) as temp:
                tar.extractall(temp, members=missing, filter="data")
                for member in missing:
                    os.link(
                        Path(temp) / member.name,
                        ROOT / member.name,
                        follow_symlinks=False,
                    )
    if removing:
        return
    try:
        run(SERVER, "--version")
    except (OSError, subprocess.SubprocessError) as error:
        raise ModelError("Unsupported llama.cpp runtime on this machine.") from error


def check_owner(owner: dict) -> None:
    receipt = ROOT / "owner.json"
    if (
        ROOT.is_symlink()
        or receipt.is_symlink()
        or not receipt.is_file()
        or json.loads(receipt.read_bytes()) != owner
    ):
        raise ModelError("Cannot verify ownership of the local model files.")


def owner_record(digest: str) -> dict:
    return {"schema": 1, "runtime": digest, "model": MODEL.digest}


def runtime_asset(arch: str) -> Asset:
    cpu, size, _, digest = ARCHIVES[arch]
    return Asset(
        ROOT / "llama-b13435.tar.gz",
        "https://github.com/ggml-org/llama.cpp/releases/download/b13435/"
        f"llama-b13435-bin-ubuntu-{cpu}.tar.gz",
        size,
        digest,
    )


def prepare(lock_fd: int) -> None:
    arch = run("/usr/bin/uname", "-m")
    if arch not in ARCHIVES:
        raise ModelError("Unsupported architecture. Use x86_64 or aarch64 Ubuntu.")
    archive = runtime_asset(arch)
    _, size, expanded, _ = ARCHIVES[arch]
    owner = owner_record(archive.digest)
    if os.path.lexists(ROOT):
        check_owner(owner)
    else:
        with tempfile.TemporaryDirectory(dir=GATEWAY) as temp:
            staging = Path(temp)
            (staging / "owner.json").write_text(json.dumps(owner))
            staging.rename(ROOT)
    report_memory()
    package = OPENMP[arch]
    if (
        Path(f"/usr/lib/{arch}-linux-gnu/libgomp.so.1").is_file()
        and not package.path.exists()
    ):
        package = None
    need_package = package is not None and package.missing()
    need_runtime = archive.missing()
    need_weights = MODEL.missing()
    required = (size if need_runtime else 0) + (MODEL.size if need_weights else 0)
    if not os.path.lexists(RUNTIME):
        required += expanded + MIB
    if package:
        required += 2 * MIB + (package.size if need_package else 0)
    available = shutil.disk_usage(ROOT).free
    if required > available:
        raise ModelError(
            f"Need {(required + MIB - 1) // MIB} MiB for starter model files. "
            f"Only {available // MIB} MiB available."
        )
    if need_runtime:
        archive.download(lock_fd)
    if need_package:
        package.download(lock_fd)
    check_runtime(archive.path, arch, package)
    print("asb:model-runtime-ready", flush=True)
    if need_weights:
        MODEL.download(lock_fd)


RUNIT = HOME / "services/asb-local-model"
UNIT = HOME / ".config/systemd/user/asb-local-model.service"
SERVER_ARGS = [
    str(SERVER),
    "-m",
    str(WEIGHTS),
    "--alias",
    ALIAS,
    "--host",
    "127.0.0.1",
    "--port",
    "8081",
    "-c",
    "32768",
    "-np",
    "1",
    "-t",
    "2",
    "--poll",
    "0",
    "--jinja",
    "--no-ui",
]
SYSTEMD_UNIT = (
    "[Unit]\nDescription=ASB local model\n\n[Service]\n"
    f"ExecStart={shlex.join(SERVER_ARGS)}\n"
    "Restart=on-failure\nRestartSec=5\n\n[Install]\nWantedBy=default.target\n"
)
RUN_SCRIPTS = {
    "run": f"#!/bin/sh\nexec 2>&1\nexec {shlex.join(SERVER_ARGS)}\n",
    "log/run": "#!/bin/sh\nexec /usr/bin/svlogd -tt main\n",
}


RETIRED = ROOT / "runit"


class Runit:
    path = RUNIT
    workload = gateway.RunitWorkload

    def preflight(self) -> None:
        if os.path.lexists(UNIT) or RUNIT.parent.is_symlink():
            raise ModelError("An independent local model service already exists.")

    def owns_pid(self, pid: str) -> bool:
        status = run("/usr/bin/sv", "status", RUNIT)
        return (
            bool(re.match(rf"run: [^;]*: \(pid {pid}\)", status))
            and "want down" not in status
        )

    def check_owner(self, service: Path = RUNIT) -> None:
        check_service_owner()
        conflict = ModelError(
            "Cannot verify ownership of the local model runit service."
        )
        # The atomic move to RETIRED records a verified, stopped service.
        # An interrupted rmtree can leave any subset of its original entries.
        retired = service == RETIRED
        for path in (service.parent, service, service / "log", service / "log/main"):
            if retired and not os.path.lexists(path):
                continue
            if path.is_symlink() or not path.is_dir():
                raise conflict
        for name, script in RUN_SCRIPTS.items():
            path = service / name
            if retired and not os.path.lexists(path):
                continue
            if (
                path.is_symlink()
                or not path.is_file()
                or path.read_bytes() != script.encode()
                or not os.access(path, os.X_OK)
            ):
                raise conflict
        for directory, subdir in ((service, "log"), (service / "log", "main")):
            if retired and not os.path.lexists(directory):
                continue
            for path in directory.iterdir():
                if path.name not in {"run", "supervise", subdir} or path.is_symlink():
                    raise conflict
        logs = service / "log/main"
        if (logs / "current").is_symlink() or os.path.lexists(logs / "config"):
            raise conflict

    def publish(self) -> None:
        with tempfile.TemporaryDirectory(dir=RUNIT.parent, prefix=".asb-") as temp:
            staging = Path(temp) / RUNIT.name
            (staging / "log/main").mkdir(parents=True)
            for name, script in RUN_SCRIPTS.items():
                path = staging / name
                path.write_text(script)
                path.chmod(0o700)
            staging.rename(RUNIT)

    def start(self) -> None:
        if not os.path.lexists(RUNIT):
            self.publish()
        self.check_owner()
        for _ in range(15):
            if (RUNIT / "supervise/ok").exists():
                break
            time.sleep(1)
        run("/usr/bin/sv", "up", RUNIT)

    def logs(self, follow: bool):
        current = RUNIT / "log/main/current"
        first = True
        while True:
            self.check_owner()
            with os.fdopen(
                os.open(current, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK),
                errors="replace",
            ) as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ModelError("Cannot verify ownership of the local model logs.")
                yield from deque(stream, maxlen=100) if first else stream
                if not follow:
                    return
                first = False
                # svlogd rotates by renaming current. Recheck before each new file.
                while True:
                    time.sleep(0.25)
                    yield from stream
                    if not os.path.samestat(info, current.lstat()):
                        break

    def wait_for_exit(self) -> None:
        # runsvdir notices a missing directory on its next scan. Keep the
        # supervision files until runsv closes its readiness pipe.
        ok = RETIRED / "supervise/ok"
        if not ok.is_fifo():
            return
        for _ in range(60):
            try:
                fd = os.open(ok, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            except OSError as error:
                if error.errno in (errno.ENXIO, errno.ENOENT):
                    return
                raise
            os.close(fd)
            time.sleep(0.25)
        raise ModelError("The starter model supervisor is still stopping.")

    def check_removal(self) -> None:
        check_service(self)
        if os.path.lexists(RETIRED):
            if os.path.lexists(RUNIT):
                raise ModelError("Unexpected local model service files.")
            self.check_owner(RETIRED)
        service = RUNIT if RUNIT.exists() else RETIRED
        for directory, pattern in (
            (service / "log/main", r"current|lock|state|newstate|@[0-9a-f]{24}\.[sut]"),
            (service / "supervise", r"control|ok|lock|pid|stat|status"),
            (service / "log/supervise", r"control|ok|lock|pid|stat|status"),
        ):
            if directory.exists():
                for path in directory.iterdir():
                    if (
                        not re.fullmatch(pattern, path.name)
                        or path.is_symlink()
                        or not (path.is_file() or path.is_fifo())
                    ):
                        raise ModelError("Unexpected files in the local model service.")

    def stop(self) -> None:
        if RUNIT.exists():
            if (RUNIT / "supervise/ok").exists():
                run("/usr/bin/sv", "-w", "20", "down", RUNIT)
            self.check_removal()
            # Move out of runsvdir's scan path before removing supervision files.
            RUNIT.rename(RETIRED)
        if RETIRED.exists():
            self.wait_for_exit()
        self.check_removal()


class Systemd:
    path = UNIT
    workload = gateway.Workload

    def preflight(self) -> None:
        self.check_boot_link()
        if os.path.lexists(RUNIT) or os.path.lexists(RETIRED):
            raise ModelError("An independent runit service already exists.")
        if not os.path.lexists(UNIT) and run(
            *SYSTEMCTL, "show", "-p", "FragmentPath", "--value", UNIT.name
        ):
            raise ModelError("A local model service is already loaded.")

    def owns_pid(self, pid: str) -> bool:
        service = self.check_owner()
        return service.get("MainPID") == pid and service.get("ActiveState") == "active"

    def check_boot_link(self) -> None:
        if (
            UNIT.parent.resolve() != UNIT.parent
            or BOOT_LINK.parent.is_symlink()
            or (
                os.path.lexists(BOOT_LINK)
                and (
                    not BOOT_LINK.is_symlink()
                    or BOOT_LINK.resolve() != UNIT
                    or not UNIT.exists()
                )
            )
        ):
            raise ModelError("Cannot verify ownership of the local model boot link.")

    def check_owner(self) -> dict[str, str]:
        conflict = ModelError(
            "Cannot verify ownership of the local model systemd service."
        )
        if (
            UNIT.is_symlink()
            or not UNIT.is_file()
            or UNIT.resolve() != UNIT
            or UNIT.stat().st_uid != os.getuid()
            or UNIT.read_bytes() != SYSTEMD_UNIT.encode()
        ):
            raise conflict
        check_service_owner()
        state = run(
            *SYSTEMCTL,
            "show",
            "--all",
            "-p",
            "FragmentPath,DropInPaths,ActiveState,MainPID,UnitFileState",
            UNIT.name,
        )
        properties = dict(line.split("=", 1) for line in state.splitlines())
        if (
            properties.get("FragmentPath") != str(UNIT)
            or properties.get("DropInPaths") != ""
        ):
            raise conflict
        return properties

    def start(self) -> None:
        if not os.path.lexists(UNIT):
            with tempfile.TemporaryDirectory(dir=UNIT.parent) as temp:
                staged = Path(temp) / UNIT.name
                staged.write_text(SYSTEMD_UNIT)
                UNIT.hardlink_to(staged)
            run(*SYSTEMCTL, "daemon-reload")
        service = self.check_owner()
        self.check_boot_link()
        if service.get("UnitFileState") != "enabled" or not BOOT_LINK.exists():
            run(*SYSTEMCTL, "enable", UNIT.name)
            service = self.check_owner()
            self.check_boot_link()
            if service.get("UnitFileState") != "enabled" or not BOOT_LINK.exists():
                raise ModelError("Starter model service is not enabled at boot.")
        if service.get("ActiveState") != "active":
            run(*SYSTEMCTL, "start", UNIT.name)

    def logs(self, follow: bool):
        self.check_owner()
        unit = UNIT.stat()
        command = [
            "/usr/bin/journalctl",
            "--user",
            "-u",
            UNIT.name,
            "--since",
            f"@{unit.st_ctime:.6f}",
            "-n",
            "100",
            "--no-pager",
            "--quiet",
        ]
        if follow:
            command.append("--follow")
        with subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            errors="replace",
        ) as journal:
            try:
                for line in journal.stdout:
                    if follow and UNIT.lstat().st_ctime_ns != unit.st_ctime_ns:
                        raise ModelError("The local model systemd unit changed.")
                    yield line
                if journal.wait():
                    raise ModelError("Cannot read the local model service journal.")
            finally:
                if journal.poll() is None:
                    journal.kill()

    def check_removal(self) -> None:
        check_service(self)

    def stop(self) -> None:
        if UNIT.exists():
            run(*SYSTEMCTL, "stop", UNIT.name)
            self.check_boot_link()
            if self.check_owner().get("ActiveState") not in {"inactive", "failed"}:
                raise ModelError("Could not stop the local model systemd service.")
            # systemctl disable could remove other links created by the operator.
            BOOT_LINK.unlink(missing_ok=True)
            UNIT.unlink()
            run(*SYSTEMCTL, "daemon-reload")
        self.check_removal()


Supervisor = Runit | Systemd


def supervisor_for(backend: str) -> Supervisor:
    return {"docker": Runit, "hetzner": Systemd}[backend]()


def check_listener(supervisor: Supervisor) -> str | None:
    listeners = run("/usr/bin/ss", "-H", "-ltnp", "sport = :8081").splitlines()
    if not listeners:
        return None
    conflict = ModelError("Cannot verify ownership of the listener on port 8081.")
    pids = re.findall(r"\bpid=([0-9]+)", listeners[0])
    if (
        len(listeners) != 1
        or listeners[0].split()[3:4] != ["127.0.0.1:8081"]
        or len(pids) != 1
    ):
        raise conflict
    pid = pids[0]
    if not supervisor.owns_pid(pid):
        raise conflict
    process = Path("/proc") / pid
    if (
        process.stat().st_uid != os.getuid()
        or not (process / "exe").samefile(SERVER)
        or (process / "cmdline").read_bytes().split(b"\0")[:-1]
        != [os.fsencode(arg) for arg in SERVER_ARGS]
    ):
        raise conflict
    return pid


def check_service_owner() -> None:
    arch = run("/usr/bin/uname", "-m")
    if arch not in ARCHIVES:
        raise ModelError("Cannot verify ownership of the local model service.")
    check_owner(owner_record(ARCHIVES[arch][-1]))


SYSTEMCTL = ("/usr/bin/systemctl", "--user")
BOOT_LINK = UNIT.parent / "default.target.wants" / UNIT.name


def check_service(supervisor: Supervisor) -> None:
    supervisor.preflight()
    if os.path.lexists(supervisor.path):
        supervisor.check_owner()
        check_listener(supervisor)
    elif run("/usr/bin/ss", "-H", "-ltn", "sport = :8081"):
        raise ModelError("Another service is using port 8081.")


def model_request(endpoint: str, payload: dict | None = None) -> dict:
    args = [
        "/usr/bin/curl",
        "--disable",
        "--noproxy",
        "*",
        "--silent",
        "--fail",
        "--max-filesize",
        "1048576",
        "--max-time",
        "25" if payload else "3",
    ]
    if payload:
        args.extend(["--json", json.dumps(payload)])
    response = json.loads(run(*args, f"http://127.0.0.1:8081/{endpoint}"))
    if not isinstance(response, dict):
        raise ModelError("Invalid starter model response.")
    return response


def check_loaded_model() -> None:
    models = model_request("v1/models").get("data")
    if not isinstance(models, list) or [model["id"] for model in models] != [ALIAS]:
        raise ModelError("The starter model is not loaded.")


def present(path: Path) -> bool:
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def inspect_model(supervisor: Supervisor) -> dict:
    if Path("/home/agent") != HOME or run("/usr/bin/id", "-un") != "agent":
        raise ModelError("The starter model check requires the agent account.")
    if not any(map(present, (ROOT, UNIT, RUNIT, CONFIG.parent))):
        return {"installation": "absent", "service": "absent", "selected": False}
    with (GATEWAY / "install.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return model_status(supervisor)


def model_status(supervisor: Supervisor) -> dict:
    try:
        config = read_config()
        selected = selected_model(config) == PRIMARY
    except (ModelError, ValueError, TypeError, AttributeError):
        selected = None

    result = {"installation": "unknown", "service": "unknown", "selected": selected}
    if not present(ROOT):
        if not present(UNIT) and not present(RUNIT):
            result.update(installation="absent", service="absent")
        return result

    try:
        check_service_owner()
        activation = activation_record()
        if selected is not None and (activation or selected):
            try:
                check_selection(config)
            except ModelError:
                result["conflict"] = True
        complete = (
            activation
            and activation["state"] == "active"
            and not RUNTIME.is_symlink()
            and not SERVER.is_symlink()
            and SERVER.is_file()
            and not WEIGHTS.is_symlink()
            and WEIGHTS.is_file()
            and (
                not selected
                or config.get("models", {}).get("providers", {}).get(PROVIDER)
                == LOCAL_PROVIDER
            )
        )
        result["installation"] = "installed" if complete else "partial"
        if not present(supervisor.path):
            result["service"] = "absent"
            return result
        supervisor.preflight()
        supervisor.check_owner()
        pid = check_listener(supervisor)
    except ACTIVATION_ERRORS:
        return result

    result["service"] = "unhealthy"
    try:
        if pid and model_request("health").get("status") == "ok":
            check_loaded_model()
            if check_listener(supervisor) == pid:
                result["service"] = "healthy"
    except (*ACTIVATION_ERRORS, LookupError):
        pass
    return result


def verify_service(supervisor: Supervisor) -> None:
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        pid = check_listener(supervisor)
        try:
            if pid and model_request("health").get("status") == "ok":
                break
        except subprocess.SubprocessError:
            pass  # llama.cpp returns HTTP 503 while loading the model.
        time.sleep(1)
    else:
        raise ModelError("Starter model service failed to become ready on 8081.")

    check_loaded_model()
    reply = model_request(
        "v1/chat/completions",
        {
            "model": ALIAS,
            "messages": [
                {"role": "user", "content": "Reply with the single word pong."}
            ],
            "max_tokens": 16,
            "temperature": 0,
        },
    )
    content = reply["choices"][0]["message"]["content"]
    if (
        reply.get("model") != ALIAS
        or not isinstance(content, str)
        or not content.strip()
    ):
        raise ModelError("The starter model did not return text.")
    if check_listener(supervisor) != pid:
        raise ModelError("Starter model listener changed during verification.")


def log_secrets(data):
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, str) and re.sub(r"[-_.\s]", "", key.lower()).endswith(
                ("token", "apikey", "password", "secret")
            ):
                if value:
                    yield value
            else:
                yield from log_secrets(value)
    elif isinstance(data, list):
        for value in data:
            yield from log_secrets(value)


def read_logs(supervisor: Supervisor, *options: str) -> None:
    try:
        if not os.path.lexists(supervisor.path):
            raise ModelError("No ASB local model service is installed.")
        secrets = sorted(set(log_secrets(read_config())), key=len, reverse=True)
        follow = "--follow" in options
        if follow:

            def watch_disconnect():
                if not os.read(0, 1):
                    os.kill(os.getpid(), signal.SIGINT)

            threading.Thread(target=watch_disconnect, daemon=True).start()
        if "--notify-ready" in options:
            sys.stdout.buffer.write(b"\0")
            sys.stdout.buffer.flush()
        pending = ""
        for chunk in supervisor.logs(follow):
            # A credential may span writes to svlogd's current file.
            line = pending + chunk
            if follow and not line.endswith("\n"):
                pending = line
                continue
            pending = ""
            if re.search(
                r"(?i)\b(?:authorization|[\w.-]*(?:api[-_]?key|token|password|secret))"
                r"[\"']?\s*[:=]|\bbearer\s+\S+",
                line,
            ):
                print("[redacted]", flush=True)
                continue
            for secret in secrets:
                line = line.replace(secret, "[redacted]")
            print(line, end="", flush=True)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise ModelError("Cannot read verified local model service logs.") from error


ACTIVATION = ROOT / "activation.json"
LOCAL_PROVIDER = {
    "baseUrl": "http://127.0.0.1:8081/v1",
    "api": "openai-completions",
    "apiKey": "local-only",
    "models": [{"id": ALIAS, "name": "LFM2.5 1.2B Instruct", "contextWindow": 32768}],
}


def replace_config(before: dict, after: dict) -> None:
    with tempfile.TemporaryDirectory(dir=CONFIG.parent) as temp:
        staged = Path(temp) / CONFIG.name
        staged.write_text(json.dumps(after, indent=2) + "\n")
        if read_config() != before:
            raise ModelError("OpenClaw configuration changed during the update.")
        staged.replace(CONFIG)


def check_gateway(workload: gateway.Workload) -> None:
    workload.preflight()
    workload._wait_for_gateway()


def verify_route(workload: gateway.Workload, agent_id: str) -> None:
    output = gateway._run(
        workload.launcher,
        "infer",
        "model",
        "run",
        "--gateway",
        "--agent",
        agent_id,
        "--model",
        PRIMARY,
        "--prompt",
        "Reply with the single word pong.",
        "--json",
        timeout=135,
    )
    reply = json.loads(output, object_pairs_hook=_unique)
    if not (
        isinstance(reply, dict)
        and reply.get("ok") is True
        and reply.get("capability") == "model.run"
        and reply.get("transport") == "gateway"
        and reply.get("provider") == PROVIDER
        and reply.get("model") == ALIAS
        and reply.get("attempts") == []
        and isinstance(reply.get("outputs"), list)
        and any(
            isinstance(part, dict)
            and isinstance(part.get("text"), str)
            and part["text"].strip()
            for part in reply["outputs"]
        )
    ):
        raise ModelError("Could not verify starter model routing through the gateway.")


ACTIVATION_ERRORS = (
    gateway.WorkloadError,
    ModelError,
    OSError,
    subprocess.SubprocessError,
    ValueError,
    TypeError,
    AttributeError,
)


def validate_config(workload: gateway.Workload) -> None:
    gateway._run(workload.launcher, "config", "validate", timeout=30)


def existing_parents(config: dict) -> list[str]:
    parents = []
    for key, child in (("agents", "defaults"), ("models", "providers")):
        if key in config:
            parents.append(key)
            if child in config[key]:
                parents.append(child)
    return parents


def discard_added(config: dict, parents: list[str], *keys: str) -> None:
    key, *rest = keys
    if key in config:
        if rest:
            discard_added(config[key], parents, *rest)
            if config[key] or key in parents:
                return
        del config[key]


def clear_primary(config: dict, record: dict) -> None:
    agents = config.get("agents", {})
    if record["scoped"]:
        matches = [a for a in agents.get("list", []) if a.get("id") == record["agent"]]
        if len(matches) != 1:
            return
        target = matches[0]
    else:
        target = agents.get("defaults", {})
    model = target.get("model")
    if isinstance(model, dict) and model.get("primary") == PRIMARY:
        if record["scoped"]:
            discard_added(target, [], "model", "primary")
        else:
            parents = record.get("parents", ["agents", "defaults"])
            discard_added(config, parents, "agents", "defaults", "model", "primary")


def rollback(workload: gateway.Workload, pending: dict) -> str:
    try:
        if activation_record() != pending:
            raise ModelError("Activation ownership changed.")
        # Read again after the probe. Reversing just our two edits keeps later
        # changes, including an operator switching to a different primary.
        current = read_config()
        restored = copy.deepcopy(current)
        clear_primary(restored, pending)
        providers = restored.get("models", {}).get("providers", {})
        if providers.get(PROVIDER) == LOCAL_PROVIDER:
            candidate = copy.deepcopy(restored)
            discard_added(
                candidate, pending["parents"], "models", "providers", PROVIDER
            )
            if PROVIDER not in json.dumps(candidate).lower():
                restored = candidate
        if restored != current:
            replace_config(current, restored)
        if PROVIDER in restored.get("models", {}).get("providers", {}):
            outcome = "Kept the modified or referenced provider. Review configuration."
        else:
            ACTIVATION.unlink()
            outcome = "Undid activation."
        validate_config(workload)
        check_gateway(workload)
    except ACTIVATION_ERRORS:
        return "Rollback or gateway health uncertain. Inspect OpenClaw configuration."
    return f"{outcome} The gateway is healthy."


def check_activation(supervisor: Supervisor, expected: dict, pid: str) -> None:
    if read_config() != expected or check_listener(supervisor) != pid:
        raise ModelError("Starter model configuration or listener changed.")


def activate(
    supervisor: Supervisor,
    workload: gateway.Workload,
    original: dict,
    record: dict | None,
) -> None:
    print("asb:model-service-ready", flush=True)
    workload.preflight()
    if not workload.install_state().version:
        raise ModelError("Cannot verify the installed OpenClaw version.")
    workload.verify_gateway(workload.service_group())
    pid = check_listener(supervisor)
    if not pid:
        raise ModelError("Starter model listener disappeared before activation.")
    check_activation(supervisor, original, pid)
    if activation_record() != record:
        raise ModelError("Starter model activation changed. Review configuration.")

    # A pending record brackets the atomic configuration replacement. Retry
    # only a known side of that edit. Never select again after verification.
    write = record is None or record.get("before") == config_digest(original)
    if not write and selected_model(original) != PRIMARY:
        print("asb:model-inactive", flush=True)
        return
    print("asb:model-activation", flush=True)
    agent_id = default_agent(original)["id"]
    updated = original
    if write:
        updated = copy.deepcopy(original)
        providers = updated.setdefault("models", {}).setdefault("providers", {})
        providers[PROVIDER] = LOCAL_PROVIDER
        agents = updated.setdefault("agents", {})
        scoped = len(agents.get("list", [])) > 1
        target = default_agent(updated) if scoped else agents.setdefault("defaults", {})
        target["model"] = {"primary": PRIMARY}
        pending = {
            "agent": agent_id,
            "scoped": scoped,
            "state": "pending",
            "before": config_digest(original),
            "after": config_digest(updated),
            "parents": existing_parents(original),
        }
        record_activation(record, pending)
        record = pending
        try:
            replace_config(original, updated)
        except (OSError, ModelError):
            if activation_record() == record:
                ACTIVATION.unlink()
            raise
    stage = "OpenClaw configuration validation"
    try:
        validate_config(workload)
        stage = "Gateway readiness"
        check_gateway(workload)
        stage = "Gateway inference verification"
        check_activation(supervisor, updated, pid)
        verify_route(workload, agent_id)
        check_activation(supervisor, updated, pid)
        if record["state"] == "pending":
            record_activation(
                record,
                {"agent": agent_id, "state": "active", "scoped": record["scoped"]},
            )
    except ACTIVATION_ERRORS as error:
        outcome = (
            rollback(workload, record)
            if record["state"] == "pending"
            else "Kept existing configuration."
        )
        raise ModelError(
            f"{stage} failed. {outcome} Kept starter model service and files."
        ) from error


def removal_files() -> list[Path]:
    check_service_owner()
    arch = run("/usr/bin/uname", "-m")
    archive, package = runtime_asset(arch), OPENMP[arch]
    files = []
    for asset in (MODEL, archive, package):
        if not asset.missing():
            files.append(asset.path)
        part = asset.staging_path()
        if os.path.lexists(part):
            files.append(part)
    if os.path.lexists(RUNTIME):
        if archive.path not in files:
            raise ModelError("Missing archive for starter model runtime verification.")
        check_runtime(
            archive.path,
            arch,
            package if package.path in files else None,
            removing=True,
        )
    if set(ROOT.iterdir()) - {
        ROOT / "owner.json",
        ACTIVATION,
        RUNTIME,
        RETIRED,
        *files,
    }:
        raise ModelError("Unexpected files in the starter model directory.")
    return files


def without_starter(original: dict, record: dict | None) -> dict:
    updated = copy.deepcopy(original)
    providers = updated.get("models", {}).get("providers", {})
    if (
        record
        and record["state"] == "pending"
        and PROVIDER in json.dumps(original).lower()
        and record["after"] != config_digest(original)
    ):
        raise ModelError("Starter model activation is uncertain. Review configuration.")
    if record and PROVIDER in providers:
        if providers[PROVIDER] != LOCAL_PROVIDER:
            raise ModelError(
                "The starter model provider changed. Review configuration."
            )
        del providers[PROVIDER]
    if record:
        clear_primary(updated, record)
    references = json.dumps(updated).lower()
    if PROVIDER in references or re.search(
        r"(?:127\.0\.0\.1|localhost):8081\b", references
    ):
        raise ModelError(
            "The starter model provider is still referenced. Review configuration."
        )
    selected_model(updated)
    return updated


def verify_gateway_selection(workload: gateway.Workload, config: dict) -> None:
    # agents.list reads the running gateway's configuration, including a
    # primary inherited from agent defaults. A healthy listener can be stale.
    output = gateway._run(
        workload.launcher, "gateway", "call", "agents.list", "--json", timeout=30
    )
    agents = json.loads(output).get("agents", [])
    target = default_agent(config)["id"].lower()
    expected = selected_model(config)
    matches = [a for a in agents if a.get("id") == target]
    if (
        len(matches) != 1
        or any(PROVIDER in json.dumps(a.get("model")).lower() for a in agents)
        or not isinstance(matches[0].get("model"), dict)
        or (expected and matches[0]["model"].get("primary") != expected)
    ):
        raise ModelError(
            "Cannot verify the running gateway's model selection. "
            "Check gateway reload before retrying removal."
        )


def remove(supervisor: Supervisor, workload: gateway.Workload) -> None:
    supervisor.check_removal()
    if not os.path.lexists(ROOT):
        print("asb:model-absent")
        return
    removal_files()
    workload.preflight()
    record = activation_record()
    original = read_config()
    if record and original.get("gateway", {}).get("reload", {}).get("mode") == "off":
        raise ModelError("Enable gateway reload before removing the starter model.")
    updated = without_starter(original, record)

    def recheck(expected: dict) -> None:
        supervisor.check_removal()
        if activation_record() != record or read_config() != expected:
            raise ModelError("OpenClaw configuration changed during removal.")

    if updated != original:
        validate_config(workload)
        check_gateway(workload)
        recheck(original)
        replace_config(original, updated)
    validate_config(workload)
    check_gateway(workload)
    if record:
        verify_gateway_selection(workload, updated)
    recheck(updated)
    supervisor.stop()
    files = removal_files()
    recheck(updated)
    if RETIRED.exists():
        shutil.rmtree(RETIRED)
    if RUNTIME.exists():
        shutil.rmtree(RUNTIME)
    for path in files:
        path.unlink()
    ACTIVATION.unlink(missing_ok=True)
    (ROOT / "owner.json").unlink()
    ROOT.rmdir()
    print("asb:model-removed")


def manage(supervisor: Supervisor, action: str = "install") -> None:
    if Path("/home/agent") != HOME or run("/usr/bin/id", "-un") != "agent":
        raise ModelError("Local model setup requires the agent account.")
    if GATEWAY.resolve() != GATEWAY or (GATEWAY / "install.lock").is_symlink():
        raise ModelError("Cannot verify ownership of the OpenClaw directory.")
    if action == "remove" and not GATEWAY.exists():
        supervisor.check_removal()
        print("asb:model-absent")
        return
    with (GATEWAY / "install.lock").open("rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ModelError("OpenClaw is busy. Wait and retry.") from error
        workload = supervisor.workload()
        if action == "remove":
            try:
                return remove(supervisor, workload)
            except ModelError:
                raise
            except ACTIVATION_ERRORS as error:
                raise ModelError(
                    "Could not verify gateway or service state. Removal is incomplete."
                ) from error
        original = read_config()
        installed = check_selection(original)
        try:
            workload.preflight()
            validate_config(workload)
        except ACTIVATION_ERRORS as error:
            raise ModelError("Cannot validate the OpenClaw configuration.") from error
        check_service(supervisor)
        prepare(lock.fileno())
        print("asb:model-service", flush=True)
        try:
            check_service(supervisor)
            supervisor.start()
            verify_service(supervisor)
        except (
            OSError,
            ValueError,
            LookupError,
            TypeError,
            subprocess.SubprocessError,
        ) as error:
            raise ModelError(
                "Could not start or verify the starter model service."
            ) from error
        activate(supervisor, workload, original, installed)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        if sys.argv[1] == "logs":
            read_logs(supervisor_for(sys.argv[2]), *sys.argv[3:])
        elif sys.argv[1] == "model-status":
            print(json.dumps(inspect_model(supervisor_for(sys.argv[2]))))
        else:
            manage(supervisor_for(sys.argv[1]), *sys.argv[2:])
    except KeyboardInterrupt:
        sys.exit(130)
    except ModelError as error:
        print(error, file=sys.stderr)
        sys.exit(1)
    except (*ACTIVATION_ERRORS, tarfile.TarError):
        print("Could not verify local model setup on this machine.", file=sys.stderr)
        sys.exit(1)
