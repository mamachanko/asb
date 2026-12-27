"""Read-only Ubuntu probes sent as source to an isolated guest Python."""

import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def run(*argv, timeout=12, env=None):
    return subprocess.run(
        argv, env=env, text=True, capture_output=True, timeout=timeout, check=True
    ).stdout.strip()


def updates():
    # Keep apt's indexes, writable caches, hooks and logs out of the system state.
    with tempfile.TemporaryDirectory(dir="/var/tmp") as tmp:
        base = Path(tmp)
        for directory in ("lists/partial", "cache", "log"):
            (base / directory).mkdir(parents=True)
        shutil.chown(base / "lists/partial", user="_apt")
        base.chmod(0o711)
        config = base / "apt.conf"
        config.write_text(f'''Dir::Etc::parts "-";
Dir::Etc::main "-";
Dir::State::lists "{base}/lists";
Dir::Cache "{base}/cache";
Dir::Log "{base}/log";
Acquire::Languages "none";
Acquire::Retries "1";
Acquire::http::Timeout "20";
''')
        env = dict(os.environ, APT_CONFIG=str(config))
        run(
            "apt-get",
            "-o",
            "APT::Update::Error-Mode=any",
            "-qq",
            "update",
            timeout=120,
            env=env,
        )
        sources = run("apt-cache", "policy", env=env)
        if (
            "o=Ubuntu,a=noble-security," not in sources
            or "o=Ubuntu,a=noble-updates," not in sources
        ):
            return None
        # Include held packages and fixes superseded in the updates pocket.
        installed = run(
            "dpkg-query", "-W", "-f=${db:Status-Status} ${binary:Package}\n"
        )
        names = [
            line.split()[1]
            for line in installed.splitlines()
            if line.startswith("installed ")
        ]
        security = []
        routine = []
        for i in range(0, len(names), 500):
            output = run(
                "apt-cache", "policy", *names[i : i + 500], env=env, timeout=30
            )
            blocks = re.split(r"(?m)^(?=\S)", output.strip())[1:]
            if len(blocks) != len(names[i : i + 500]):
                return None
            for block in blocks:
                name = block.splitlines()[0][:-1]
                current = re.search(r"Installed: (\S+)", block)[1]
                candidate = re.search(r"Candidate: (\S+)", block)[1]
                if " *** " not in block or candidate == "(none)":
                    return None
                if " noble-security/" in block.partition(" *** ")[0]:
                    security.append(name)
                elif current != candidate:
                    routine.append(name)
        return dict(security=security, routine=routine, total=len(names))


def accounts(user):
    account = pwd.getpwnam(user)
    groups = run("id", "-Gn", user).split()
    if account.pw_uid == 0 or set(groups).intersection(
        {"sudo", "root", "admin", "docker", "lxd"}
    ):
        return False
    if shutil.which("sudo"):
        listing = subprocess.run(
            ["sudo", "-n", "-l", "-U", user], text=True, capture_output=True, timeout=8
        )
        if listing.returncode == 0:
            return False
        if not (listing.stdout + listing.stderr).startswith(
            f"User {user} is not allowed to run sudo on "
        ):
            return None
    return True


def permissions(user, server):
    for login in [user, "admin"] if server else [user]:
        account = pwd.getpwnam(login)
        home = Path(account.pw_dir)
        for item in (
            ".codex/auth.json",
            ".openclaw/openclaw.json",
            ".ssh",
            ".ssh/authorized_keys",
        ):
            path = home / item
            if not os.path.lexists(path):
                if server and item.startswith(".ssh"):
                    return False
                continue
            stat = path.lstat()
            if stat.st_uid != account.pw_uid or stat.st_mode & 0o077:
                return False
    return True


def listeners():
    result = []
    for line in run("ss", "-H", "-lntu").splitlines():
        fields = line.split()
        host, port = fields[4].rsplit(":", 1)
        result.append([fields[0], host.strip("[]").split("%")[0], int(port)])
    return result


SSH_VALUES = {
    "permitrootlogin": "no",
    "passwordauthentication": "no",
    "kbdinteractiveauthentication": "no",
    "allowagentforwarding": "no",
    "authenticationmethods": "publickey",
    "pubkeyauthentication": "yes",
    "hostbasedauthentication": "no",
    "permitemptypasswords": "no",
    "ignorerhosts": "yes",
    "permituserenvironment": "no",
}


def ssh_policy(connection):
    remote, _, local, port = connection.split()
    matches = {key: True for key in (*SSH_VALUES, "allowusers")}
    for role in ("admin", "agent", "root"):
        policy = run(
            "/usr/sbin/sshd",
            "-T",
            "-C",
            f"user={role},host={remote},addr={remote},laddr={local},lport={port}",
        )
        lines = policy.splitlines()
        for key, value in SSH_VALUES.items():
            matches[key] &= f"{key} {value}" in lines
        matches["allowusers"] &= {
            line for line in lines if line.startswith("allowusers ")
        } == {"allowusers admin", "allowusers agent"}
    return matches


def automatic():
    policy = run("apt-config", "dump")
    return all(
        f'APT::Periodic::{item} "1";' in policy
        for item in ("Update-Package-Lists", "Unattended-Upgrade")
    ) and all(
        run("systemctl", "is-enabled", name) == "enabled"
        for name in (
            "apt-daily.timer",
            "apt-daily-upgrade.timer",
            "unattended-upgrades.service",
        )
    )


def sysctls():
    values = {}
    for group in ("net/ipv4", "net/ipv6", "fs", "kernel"):
        base = Path("/proc/sys") / group
        for directory in (base, base / "conf/all", base / "conf/default"):
            for path in directory.glob("*"):
                if path.is_file() and (
                    group.startswith("net/")
                    or path.name in ("suid_dumpable", "randomize_va_space")
                ):
                    try:
                        value = path.read_text().strip()
                    except OSError:
                        continue
                    if value.isdecimal():
                        key = str(path.relative_to("/proc/sys")).replace("/", "_")
                        values["sysctl_" + key] = int(value)
    return values


def gateway_config():
    gateway = json.loads((Path.home() / ".openclaw/openclaw.json").read_text())[
        "gateway"
    ]
    auth = gateway.get("auth", {})
    token = auth.get("token")
    return dict(
        local=gateway.get("mode") == "local"
        and gateway.get("bind") == "loopback"
        and gateway.get("port") == 18789,
        token=auth.get("mode") == "token" and bool(token),
    )


def runtime():
    prefix = Path.home() / ".openclaw/tools/node/bin/node"
    results = {}
    for line in run("ss", "-H", "-lntp", "sport = :18789").splitlines():
        match = re.search(r"pid=(\d+)", line)
        if match:
            exe = Path("/proc") / match[1] / "exe"
            if not exe.samefile(prefix):
                return {"private": False}
            results["private"] = True
    results["cli"] = run(str(prefix), "--version")
    if results.get("private"):
        results["gateway"] = results["cli"]
    return results


def main(mode, user, connection=""):
    os.environ.update(LC_ALL="C", PATH="/usr/sbin:/usr/bin:/sbin:/bin")
    if mode == "updates":
        print(json.dumps(updates()))
        return
    if mode in ("runtime", "config"):
        print(json.dumps(runtime() if mode == "runtime" else gateway_config()))
        return
    server = mode == "hetzner"
    probes = {
        "ubuntu": lambda: dict(
            line.split("=", 1)
            for line in Path("/etc/os-release").read_text().splitlines()
            if "=" in line
        ),
        "accounts": lambda: accounts(user),
        "permissions": lambda: permissions(user, server),
        "listeners": listeners,
    }
    if server:
        probes.update(
            ssh=lambda: ssh_policy(connection),
            automatic=automatic,
            reboot=lambda: Path("/run/reboot-required").exists(),
            scanner=lambda: bool(shutil.which("oscap")),
            sysctls=sysctls,
        )
    result = {}
    for name, probe in probes.items():
        try:
            result[name] = probe()
        except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError):
            result[name] = None
    print(json.dumps(result))


if __name__ == "__main__":
    main(*sys.argv[1:])
