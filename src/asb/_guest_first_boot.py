"""Standalone program for the Ubuntu guest. Uses only Ubuntu's system Python."""

import fcntl
import json
import os
import subprocess
import sys
import tempfile
from collections import deque
from pathlib import Path

APT_POLICY = """
#clear Unattended-Upgrade::Allowed-Origins;
#clear Unattended-Upgrade::Origins-Pattern;
Unattended-Upgrade::Allowed-Origins {
    "Ubuntu:${distro_codename}-security";
    "UbuntuESMApps:${distro_codename}-apps-security";
    "UbuntuESM:${distro_codename}-infra-security";
};
Unattended-Upgrade::Automatic-Reboot "false";
"""

REBOOT_MARKER = Path("/run/reboot-required")


def run_command(*args, env=None):
    return subprocess.run(args, env=env, capture_output=True, text=True, check=False)


def command_error(command, result):
    output = (result.stdout + "\n" + result.stderr).splitlines()
    diagnostics = dict.fromkeys(
        line.strip()
        for line in output
        if line.lstrip().startswith(("E:", "dpkg:", "OSError:"))
    )
    lines = list(diagnostics) or (result.stderr or result.stdout).strip().splitlines()
    detail = "\n".join(lines[-4:])
    return f"{command} exited {result.returncode}" + (f": {detail}" if detail else "")


def outcome(state, detail, reboot_pending=None):
    return {"state": state, "detail": detail, "reboot_pending": reboot_pending}


def record_result(path, state, detail):
    print(detail, flush=True)
    reboot_pending = REBOOT_MARKER.exists() if state != "active" else None
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as stream:
        json.dump(outcome(state, detail, reboot_pending), stream)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def run_logged(args, env, log):
    tail = deque(maxlen=4)
    diagnostics = deque(maxlen=4)
    with subprocess.Popen(
        args,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    ) as process:
        for line in process.stdout:
            log.write(line)
            line = line.rstrip()
            tail.append(line)
            if line.lstrip().startswith(("E:", "dpkg:", "OSError:")):
                diagnostics.append(line)
        return subprocess.CompletedProcess(
            args, process.wait(), "\n".join(diagnostics or tail), ""
        )


def upgrade_security_packages(log):
    with tempfile.TemporaryDirectory(prefix="asb-first-boot-") as directory:
        config = Path(directory) / "apt.conf"
        main = Path(directory) / "main.conf"
        config.write_text(f'Dir::Etc::main "{main}";\n')
        existing_main = Path("/etc/apt/apt.conf")
        inherited = '#include "/etc/apt/apt.conf";\n' if existing_main.exists() else ""
        main.write_text(inherited + APT_POLICY)
        env = {
            **os.environ,
            "APT_CONFIG": str(config),
            "DEBIAN_FRONTEND": "noninteractive",
        }
        for args in (
            ("apt-get", "--error-on=any", "update"),
            ("unattended-upgrade", "--verbose"),
        ):
            result = run_logged(args, env, log)
            if result.returncode:
                return command_error(" ".join(args), result)
    return None


def audit_packages():
    audit = run_command("dpkg", "--audit")
    if audit.returncode:
        return command_error("dpkg --audit", audit)
    if audit.stdout.strip() or audit.stderr.strip():
        return f"dpkg --audit: {(audit.stdout or audit.stderr).strip()}"
    dependencies = run_command("apt-get", "--simulate", "check")
    if dependencies.returncode:
        return command_error("apt-get --simulate check", dependencies)
    return None


def configure_swap(root):
    if (root / "proc/swaps").read_text().splitlines()[1:]:
        return
    fstab = root / "etc/fstab"
    entries = fstab.read_text()
    for line in entries.splitlines():
        fields = line.partition("#")[0].split()
        if len(fields) >= 3 and fields[2] == "swap":
            return

    swap = root / "asb.swap"
    swap.touch(mode=0o600, exist_ok=False)
    for args in (("fallocate", "-l", "2G", swap), ("mkswap", swap), ("swapon", swap)):
        result = run_command(*args)
        if result.returncode:
            return command_error(args[0], result)

    with fstab.open("a") as stream:
        if entries and not entries.endswith("\n"):
            stream.write("\n")
        stream.write("/asb.swap none swap sw 0 0\n")
    policy = root / "etc/sysctl.d/99-asb-swap.conf"
    with policy.open("x") as stream:
        stream.write("vm.swappiness=10\n")
    result = run_command("sysctl", "-p", policy)
    if result.returncode:
        return command_error("sysctl -p", result)


def update(state_dir, root=Path("/")):
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    record = state_dir / "result.json"
    with (state_dir / "update.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if record.exists():
            return 0 if json.loads(record.read_text())["state"] == "completed" else 1
        record_result(record, "active", "Configuring swap")
        try:
            error = configure_swap(root)
            if error:
                record_result(record, "failed", error)
                return 1
            record_result(record, "active", "Applying initial Ubuntu security updates")
            with (state_dir / "packages.log").open("w", buffering=1) as log:
                error = upgrade_security_packages(log) or audit_packages()
        except OSError as exc:
            error = str(exc)
        if error:
            record_result(record, "failed", error)
            return 1
        record_result(record, "completed", "Initial Ubuntu security updates completed")
        return 0


def observe(state_dir):
    status = run_command("cloud-init", "status", "--format", "json")
    try:
        boot = json.loads(status.stdout)
        phase = boot["status"]
    except (ValueError, KeyError, TypeError):
        detail = status.stderr.strip() or "Invalid cloud-init status"
        return outcome("unverified", detail)
    record = state_dir / "result.json"
    try:
        package_result = json.loads(record.read_text())
    except FileNotFoundError:
        package_result = None
    except (OSError, ValueError):
        return outcome("unverified", "Could not read the initial update record")
    reboot_pending = REBOOT_MARKER.exists() if package_result else None
    errors = boot.get("errors")
    recoverable = boot.get("recoverable_errors")
    # cloud-init can exit 2 solely for deprecated configuration syntax.
    # Continue to check the phase, update record and package audit in that case.
    deprecations_only = (
        isinstance(recoverable, dict)
        and recoverable.keys() == {"DEPRECATED"}
        and isinstance(recoverable["DEPRECATED"], list)
        and bool(recoverable["DEPRECATED"])
    )
    reported_errors = errors or (None if deprecations_only else recoverable)
    bad_exit = status.returncode != 0 and not (
        status.returncode == 2 and deprecations_only
    )
    extended_status = boot.get("extended_status", phase)
    if bad_exit or phase == "error" or reported_errors:
        cloud_detail = reported_errors or extended_status
        detail = f"cloud-init: {cloud_detail}"
        if package_result and package_result["state"] == "failed":
            detail += f". First boot: {package_result['detail']}"
        return outcome("failed", detail, reboot_pending)
    if package_result and package_result["state"] == "failed":
        return outcome("failed", package_result["detail"], reboot_pending)
    if phase == "running":
        if package_result and package_result["state"] == "active":
            return {**outcome("active", package_result["detail"]), "updating": True}
        return outcome("active", "Waiting for cloud-init")
    if phase != "done" or not package_result:
        return outcome("unverified", f"cloud-init: {phase}; no verified update result")
    if package_result["state"] != "completed":
        return outcome(
            "failed", "Initial security updates were interrupted", reboot_pending
        )
    error = audit_packages()
    if error:
        return outcome("failed", error, reboot_pending)
    return outcome("completed", package_result["detail"], reboot_pending)


def recent_package_output(state_dir):
    try:
        with (state_dir / "packages.log").open("rb") as log:
            size = log.seek(0, os.SEEK_END)
            log.seek(max(0, size - 4096))
            lines = log.read(4096).decode(errors="replace").splitlines()
        return lines[1 if size > 4096 else 0 :][-12:]
    except OSError:
        return []


if __name__ == "__main__":
    state_dir = Path(sys.argv[2])
    if sys.argv[1] == "update":
        sys.exit(update(state_dir))
    observation = observe(state_dir)
    observation["recent_output"] = recent_package_output(state_dir)
    print(json.dumps(observation))
