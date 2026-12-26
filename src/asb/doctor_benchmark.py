"""Evaluate the pinned, unmodified Ubuntu Server profile without remediation."""

import gzip
import hashlib
import json
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZipFile

from asb.doctor_report import CIS, check
from asb.machine import MachineError

VERSION = "0.1.83"
NAME = f"scap-security-guide-{VERSION}"
URL = f"https://github.com/ComplianceAsCode/content/releases/download/v{VERSION}/{NAME}.zip"
ARCHIVE_HASH = "9537dee6d6a8e64d4869a5d6b3acb2ed0a2748230ac671c9800bc9304621fd03"
DATA_HASH = "a194696d464e7a8c3249e1e16c27245a2a5b91a8922e1190c787aed59cfff346"
PROFILE = "xccdf_org.ssgproject.content_profile_cis_level1_server"
PREFIX = "xccdf_org.ssgproject.content_rule_"
KNOWN = {
    "pass",
    "fail",
    "notapplicable",
    "unknown",
    "error",
    "notchecked",
    "informational",
}


def extract(archive):
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != ARCHIVE_HASH:
            raise MachineError("The benchmark archive checksum differs. Stopping.")
        with ZipFile(stream) as z:
            xml = z.read(f"{NAME}/ssg-ubuntu2404-ds.xml")
    return content(xml)


def content(xml):
    if hashlib.sha256(xml).hexdigest() != DATA_HASH:
        raise MachineError("The Ubuntu rules checksum differs. Stopping.")
    root = ET.fromstring(xml)
    profile = root.find(f".//{{*}}Profile[@id='{PROFILE}']")
    if profile is None:
        raise MachineError("Missing Level 1 Server profile.")
    rules = {
        x.get("idref")
        for x in profile.findall("{*}select")
        if x.get("selected") == "true"
    }
    if len(rules) != 408:
        raise MachineError("Unexpected selection of benchmark rules.")
    selectors = {
        x.get("idref"): x.get("selector") for x in profile.findall("{*}refine-value")
    }
    values = {
        x.get("id"): y.text
        for x in root.findall(".//{*}Value")
        for y in x.findall("{*}value")
        if y.get("selector") == selectors.get(x.get("id"))
    }
    metadata = {}
    for rule in root.findall(".//{*}Rule"):
        key = rule.get("id")
        if key in rules:
            refs = [
                x.text
                for x in rule.findall("{*}reference")
                if "cisecurity.org/benchmark/ubuntu_linux" in x.get("href", "")
            ]
            title = " ".join("".join(rule.find("{*}title").itertext()).split())
            exports = list(
                {
                    values.get(x.get("value-id"))
                    for x in rule.findall(".//{*}check-export")
                }
            )
            expected = None
            if len(exports) == 1 and exports[0] and exports[0].isdecimal():
                expected = int(exports[0])
            metadata[key] = (title, ", ".join(refs), expected)
    if set(metadata) != rules:
        raise MachineError("Missing selected rule metadata.")
    return gzip.compress(xml, compresslevel=5, mtime=0), metadata


def cache_path():
    return Path.home() / ".cache" / "asb" / (DATA_HASH + ".xml.gz")


def load_content(archive):
    if archive:
        return extract(archive)
    cache = cache_path()
    if cache.is_file():
        with gzip.open(cache) as stream:
            return content(stream.read(64 * 1024 * 1024))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "benchmark.zip"
        subprocess.run(
            [
                "curl",
                "-q",
                "--fail",
                "--silent",
                "--show-error",
                "--location",
                "--proto",
                "=https",
                "--max-time",
                "300",
                "--output",
                str(path),
                URL,
            ],
            check=True,
        )
        data, rules = extract(path)
        cache.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=cache.parent, delete=False) as out:
            out.write(data)
        Path(out.name).replace(cache)
        return data, rules


def parse_scan(payload, rules):
    try:
        obj = json.loads(payload)
        checks = obj["checks"]
        if not isinstance(checks, dict) or set(checks) != set(rules):
            raise ValueError
        if not set(checks.values()) <= KNOWN:
            raise ValueError
        if not all(
            re.fullmatch(r"[0-9T:+.Z-]{16,35}", obj[k]) for k in ("start", "end")
        ):
            raise ValueError
        if not re.fullmatch(r"[0-9.]{3,30}", obj["scanner"]):
            raise ValueError
    except (ValueError, TypeError, KeyError) as exc:
        raise MachineError("Incomplete or unexpected scanner output.") from exc
    return dict(
        start=obj["start"],
        end=obj["end"],
        scanner=obj["scanner"],
        checks={k.removeprefix(PREFIX): v for k, v in checks.items()},
    )


class ScannerUnavailable(MachineError):
    """The guest could not prepare a temporary scanner."""


def evaluate(ssh, data, rules):
    script = Path(__file__).with_name("_guest_benchmark.sh").read_text()
    response = b""

    def run(argv, env):
        nonlocal response
        result = subprocess.run(
            argv, env=env, input=data, capture_output=True, timeout=450
        )
        response = result.stdout
        return result.returncode

    args = (
        "sudo",
        "-n",
        "/bin/bash",
        "-c",
        script,
        "doctor",
    )
    code = ssh.stream_command("admin", args, terminal=False, run=run)
    if code == 42:
        raise ScannerUnavailable("Temporary OpenSCAP preparation failed.")
    if code == 43:
        raise MachineError("The profile requires Ubuntu 24.04.")
    if code == 44:
        raise MachineError("The guest needs Python 3 with XML support.")
    if code:
        raise MachineError(f"Guest evaluation failed (exit {code}). No verdict.")
    return parse_scan(response, rules)


SSH_FACTS = {
    "sshd_disable_root_login": "permitrootlogin",
    "sshd_disable_empty_passwords": "permitemptypasswords",
    "sshd_disable_rhosts": "ignorerhosts",
    "disable_host_auth": "hostbasedauthentication",
    "sshd_do_not_permit_user_env": "permituserenvironment",
    "sshd_disable_agent_forwarding": "allowagentforwarding",
}


def topic_for(rule):
    for topic, parts in (
        ("SSH access", ("sshd", "host_auth")),
        ("Host firewall", ("ufw", "nftables", "iptables")),
        ("Kernel networking", ("sysctl_net",)),
        ("Local accounts and sudo", ("sudo", "account", "pam_", "password")),
        ("Files and shell defaults", ("file_", "mount_", "partition_")),
        ("Kernel and confinement", ("kernel", "sysctl", "apparmor", "coredump")),
        ("Boot and login notices", ("banner", "grub")),
    ):
        if any(part in rule for part in parts):
            return topic
    return "Logging and services"


def interpret(rule, facts, overlap, expected=None):
    policy = facts.get("ssh")
    key = SSH_FACTS.get(rule)
    if key and isinstance(policy, dict) and policy.get(key) is True:
        return (
            "Effective",
            f"Effective SSH policy enforces {key} for the current connection.",
            "Check the persistent SSH configuration and other connection contexts.",
        )
    values = facts.get("sysctls")
    if (
        rule.startswith("sysctl_")
        and isinstance(values, dict)
        and type(values.get(rule)) is int
    ):
        value = values[rule]
        # These checks use fixed values without a profile variable.
        if expected is None:
            expected = {
                "sysctl_net_ipv4_ip_forward": 0,
                "sysctl_net_ipv4_conf_all_send_redirects": 0,
                "sysctl_net_ipv4_conf_default_send_redirects": 0,
                "sysctl_fs_suid_dumpable": 0,
                "sysctl_kernel_randomize_va_space": 2,
            }.get(rule)
        if expected is not None:
            return (
                "Effective" if value == expected else "Gap",
                f"Active value {value}. Recommended value {expected}.",
                "Compare active and persistent sysctl values.",
            )
    if "sudo" in rule:
        return (
            "Policy",
            "ASB requires passwordless sudo for admin only.",
            "Review this specific sudo control separately from admin access.",
        )
    if overlap:
        return (
            "Overlap",
            "Another failed rule cites this recommendation.",
            "Review the related controls together before changing the guest.",
        )
    if rule.startswith(("accounts_", "grub", "partition_", "mount_")):
        return (
            "Policy",
            "This setting can affect access or recovery.",
            "Test the policy on a disposable machine before adopting it.",
        )
    if rule.startswith("file_permissions_"):
        return (
            "Gap",
            "The scanner found a file permission mismatch.",
            "Review file modes and ownership against the recommendation.",
        )
    return (
        "Review",
        "The scanner found a difference from the server profile.",
        "Compare the configuration and active behavior with this recommendation.",
    )


def findings(scan, metadata, facts):
    seen = set()
    for rule, raw in scan["checks"].items():
        title, cis, expected = metadata[PREFIX + rule]
        status = {"pass": "pass", "fail": "advice", "notapplicable": "na"}.get(
            raw, "unknown"
        )
        label = None
        action = ""
        evidence = f"OpenSCAP returned {raw}."
        if raw == "fail":
            label, detail, action = interpret(
                rule, facts, bool(cis and cis in seen), expected
            )
            seen.add(cis)
            evidence += " " + detail
        elif status == "unknown":
            action = "Check the scanner logs and verify this control independently."
        yield check(
            topic_for(rule),
            rule,
            title,
            status,
            evidence,
            action,
            source=CIS + "#" + PREFIX + rule,
            assessment=label,
            cis=cis,
            upstream=raw,
        )
