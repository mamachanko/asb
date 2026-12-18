"""Manage the optional starter model as agent on an Ubuntu ASB guest."""

import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import NamedTuple

PROVIDER = "asb-local"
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


def check_selection(config: dict) -> None:
    try:
        agent = default_agent(config)
        defaults = config.get("agents", {}).get("defaults", {})
        providers = config.get("models", {}).get("providers", {})
        if not isinstance(defaults, dict) or not isinstance(providers, dict):
            raise ValueError
        if any(name.strip().lower() == PROVIDER for name in providers):
            raise ModelError("The starter model provider name is already in use.")
        if "model" in defaults or "model" in agent:
            raise ModelError(
                "The default agent already selects a model. Kept its configuration."
            )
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

    def download(self, lock_fd: int) -> None:
        print(f"asb:download:{self.path.name}", flush=True)
        part = self.path.with_suffix(self.path.suffix + ".part")
        if os.path.lexists(part):
            if part.is_symlink() or not part.is_file() or part.stat().st_nlink != 1:
                raise ModelError("Unexpected starter model staging file.")
            part.unlink()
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
            raise ModelError(f"Download failed for {self.path.name}.")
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


def check_runtime(archive: Path, arch: str, package: Asset | None) -> None:
    with tarfile.open(archive, "r:gz") as tar:
        if not os.path.lexists(RUNTIME):
            with tempfile.TemporaryDirectory(dir=ROOT) as temp:
                tar.extractall(temp, filter="data")
                (Path(temp) / RUNTIME.name).rename(RUNTIME)
        if RUNTIME.is_symlink() or not RUNTIME.is_dir():
            raise ModelError("Unexpected starter model runtime directory.")
        expected = set()
        for member in tar:
            if member.isdir():
                continue
            path = ROOT / member.name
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
        if package:
            expected.add(check_openmp(arch, package))
        if set(RUNTIME.iterdir()) != expected:
            raise ModelError("Unexpected files in the starter model runtime.")
    try:
        run(SERVER, "--version")
    except (OSError, subprocess.SubprocessError) as error:
        raise ModelError("Unsupported llama.cpp runtime on this machine.") from error


def prepare(lock_fd: int) -> None:
    arch = run("/usr/bin/uname", "-m")
    if arch not in ARCHIVES:
        raise ModelError("Unsupported architecture. Use x86_64 or aarch64 Ubuntu.")
    cpu, size, expanded, digest = ARCHIVES[arch]
    archive = Asset(
        ROOT / "llama-b13435.tar.gz",
        "https://github.com/ggml-org/llama.cpp/releases/download/b13435/"
        f"llama-b13435-bin-ubuntu-{cpu}.tar.gz",
        size,
        digest,
    )
    receipt = ROOT / "owner.json"
    owner = {"schema": 1, "runtime": archive.digest, "model": MODEL.digest}
    if os.path.lexists(ROOT):
        if (
            ROOT.is_symlink()
            or receipt.is_symlink()
            or not receipt.is_file()
            or json.loads(receipt.read_bytes()) != owner
        ):
            raise ModelError("Cannot verify ownership of the local model files.")
    else:
        with tempfile.TemporaryDirectory(dir=GATEWAY) as temp:
            staging = Path(temp)
            (staging / receipt.name).write_text(json.dumps(owner))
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
    if need_weights:
        MODEL.download(lock_fd)


def check_service(backend: str) -> None:
    service = HOME / "services/asb-local-model"
    unit = HOME / ".config/systemd/user/asb-local-model.service"
    if os.path.lexists(service) or os.path.lexists(unit):
        raise ModelError("An independent local model service already exists.")
    if backend == "hetzner" and run(
        "/usr/bin/systemctl",
        "--user",
        "show",
        "-p",
        "FragmentPath",
        "--value",
        unit.name,
    ):
        raise ModelError("A local model service is already loaded.")
    if run("/usr/bin/ss", "-H", "-ltn", "sport = :8081"):
        raise ModelError("Another service is using port 8081.")


def install(backend: str) -> None:
    if Path("/home/agent") != HOME or run("/usr/bin/id", "-un") != "agent":
        raise ModelError("Local model setup requires the agent account.")
    with (GATEWAY / "install.lock").open("rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ModelError("OpenClaw is busy. Wait and retry.") from error
        check_selection(read_config())
        check_service(backend)
        prepare(lock.fileno())


if __name__ == "__main__":
    os.umask(0o077)
    try:
        install(sys.argv[1])
    except ModelError as error:
        print(error, file=sys.stderr)
        sys.exit(1)
    except (OSError, subprocess.SubprocessError, ValueError, tarfile.TarError):
        print("Could not verify local model setup on this machine.", file=sys.stderr)
        sys.exit(1)
