"""ASB access policy and guest evidence. No environment changes."""

import ipaddress
import re
from datetime import UTC, datetime

from asb._guest_doctor import SSH_VALUES
from asb.doctor_report import DOCKER, SSH, UBUNTU, check, missing
from asb.hetzner_provision import _ingress

REACH = "Public reachability was not tested."


def address(value):
    return str(ipaddress.ip_address(value)) if value not in ("*", "") else "*"


def docker_checks(info):
    host = info["HostConfig"]
    mounts = info.get("Mounts", [])
    for key, title, bad in (
        ("privileged", "Privileged mode", host.get("Privileged")),
        ("capabilities", "Added capabilities", host.get("CapAdd")),
        (
            "namespaces",
            "Shared host namespaces",
            any(
                host.get(k) == "host"
                for k in ("NetworkMode", "PidMode", "IpcMode", "UTSMode")
            ),
        ),
        ("devices", "Host devices", host.get("Devices")),
        ("mounts", "Host mounts", mounts or host.get("Binds")),
        (
            "socket",
            "Docker socket access",
            any(
                "docker.sock" in (m.get(k) or "")
                for m in mounts
                for k in ("Source", "Destination")
            ),
        ),
        ("user", "Default account", info["Config"].get("User") != "1001:1001"),
    ):
        yield check(
            "Docker isolation",
            "docker." + key,
            title,
            "fail" if bad else "pass",
            "Differs from ASB isolation policy."
            if bad
            else "Matches ASB isolation policy.",
            "Review the container configuration and restore isolation." if bad else "",
            source=DOCKER,
        )
    bindings = set()
    for ports in (
        host.get("PortBindings"),
        (info.get("NetworkSettings") or {}).get("Ports"),
    ):
        for target, items in (ports or {}).items():
            if not re.fullmatch(r"\d{1,5}/(tcp|udp|sctp)", target):
                raise ValueError
            for binding in items or []:
                ip = address(binding["HostIp"])
                port = binding["HostPort"] or "automatic"
                if port != "automatic" and not re.fullmatch(r"\d{1,5}", port):
                    raise ValueError
                bindings.add(f"[{ip}]:{port} → {target}")
    published = bool(
        bindings or host.get("PortBindings") or host.get("PublishAllPorts")
    )
    yield check(
        "Docker isolation",
        "docker.ports",
        "Published Docker ports",
        "fail" if published else "pass",
        (", ".join(sorted(bindings)) or "Port publishing enabled.") + " " + REACH
        if published
        else "No published ports.",
        "Remove port publishing from the container configuration." if published else "",
        source="https://docs.docker.com/engine/network/port-publishing/",
    )


def firewall(record, resource):
    rules = resource["rules"] if resource else []
    descriptions = []
    allowed = False
    for rule in rules:
        direction = rule["direction"]
        protocol = rule["protocol"]
        if direction not in ("in", "out") or protocol not in (
            "tcp",
            "udp",
            "icmp",
            "esp",
            "gre",
        ):
            raise ValueError
        port = rule.get("port") or "any"
        if not re.fullmatch(r"any|\d{1,5}(-\d{1,5})?", port):
            raise ValueError
        ranges = rule["source_ips" if direction == "in" else "destination_ips"]
        sources = [str(ipaddress.ip_network(x, strict=False)) for x in ranges]
        descriptions.append(f"{direction} {protocol}/{port} · {', '.join(sources)}")
        allowed = (
            len(rules) == 1
            and direction == "in"
            and protocol == "tcp"
            and port == "22"
            and set(sources) == set(_ingress(record.hetzner))
            and not rule.get("destination_ips")
        )
    return check(
        "Access",
        "firewall",
        "Hetzner SSH ingress",
        "pass" if allowed else "fail",
        (" | ".join(descriptions) or "No recorded firewall rules.") + " " + REACH,
        "" if allowed else "Restore the reviewed SSH-only ingress policy.",
        source=SSH,
    )


def packages(data):
    total = data["total"]
    if type(total) is not int or total < 1:
        raise ValueError
    for key, title, status, action in (
        (
            "security",
            "Apply Ubuntu security updates",
            "fail",
            "Review the listed security fixes and plan an update.",
        ),
        (
            "routine",
            "Routine Ubuntu updates",
            "advice",
            "Review these during regular maintenance.",
        ),
    ):
        names = data[key]
        if not isinstance(names, list) or not all(
            re.fullmatch(r"[a-z0-9][a-z0-9+.:-]{0,100}", n) for n in names
        ):
            raise ValueError
        yield check(
            "Ubuntu",
            "apt." + key,
            title if names else f"No {key} updates",
            status if names else "pass",
            f"{len(names)} of {total} packages. " + ", ".join(names),
            action if names else "",
            source=UBUNTU,
            assessment="Update" if names and key == "security" else None,
        )


def listener_check(values, server):
    if not isinstance(values, list):
        raise ValueError
    details = []
    exposed = []
    for protocol, host, port in values:
        if (
            protocol not in ("tcp", "udp")
            or type(port) is not int
            or not 1 <= port <= 65535
        ):
            raise ValueError
        addr = address(host)
        binding = f"{protocol} [{addr}]:{port}"
        details.append(binding)
        if addr != "*" and ipaddress.ip_address(addr).is_loopback:
            continue
        if server and (protocol, port) in (("tcp", 22), ("udp", 68), ("udp", 546)):
            continue
        exposed.append(binding)
    return check(
        "Access",
        "listeners",
        "Unexpected listening services" if exposed else "Listening services",
        "fail" if exposed else "pass",
        (", ".join(exposed or details) or "No listening sockets.") + " " + REACH,
        "Check the service and restrict its bind address." if exposed else "",
        source=SSH if server else DOCKER,
        bindings=details,
    )


def host_checks(facts, server):
    os_info = facts.get("ubuntu")
    ubuntu = None
    if isinstance(os_info, dict) and {"ID", "VERSION_ID"} <= os_info.keys():
        ubuntu = (
            os_info["ID"] == "ubuntu"
            and os_info["VERSION_ID"] in ('"24.04"', "24.04")
            and datetime.now(UTC).date().isoformat() < "2029-06-01"
        )
    checks = [
        (
            "ubuntu",
            "Supported Ubuntu 24.04",
            ubuntu,
            "Verify the Ubuntu release and support window.",
            "https://ubuntu.com/about/release-cycle",
        ),
        (
            "accounts",
            "Agent privilege separation",
            facts.get("accounts"),
            "Check the agent UID, groups and sudo policy.",
            SSH,
        ),
        (
            "permissions",
            "Credential permissions",
            facts.get("permissions"),
            "Verify owner-only access to SSH, Codex and OpenClaw credentials.",
            SSH,
        ),
    ]
    if server:
        ssh = facts.get("ssh")
        keys = (*SSH_VALUES, "allowusers")
        verified = None
        if isinstance(ssh, dict) and all(type(ssh.get(key)) is bool for key in keys):
            verified = all(ssh[key] for key in keys)
        checks.extend(
            [
                (
                    "ssh",
                    "Effective SSH policy",
                    verified,
                    "Check sshd settings for admin, agent and root.",
                    SSH,
                ),
                (
                    "automatic",
                    "Automatic Ubuntu updates",
                    facts.get("automatic"),
                    "Check unattended upgrades and APT timers.",
                    UBUNTU,
                ),
                (
                    "reboot",
                    "Pending reboot",
                    None
                    if type(facts.get("reboot")) is not bool
                    else not facts["reboot"],
                    "Verify the reboot marker and plan maintenance.",
                    UBUNTU,
                ),
            ]
        )
    for key, title, value, action, source in checks:
        if type(value) is not bool:
            yield missing("Ubuntu", key, title, action, source)
            continue
        evidence = (
            "Matches the expected configuration."
            if value
            else "Outside the expected configuration."
        )
        if key == "ubuntu" and value:
            evidence = "Ubuntu 24.04 LTS · Standard maintenance through May 2029."
        if key == "accounts":
            evidence = (
                "Agent has no administrative group or sudo grant."
                if value
                else "Agent has administrative privileges."
            )
        if key == "reboot":
            evidence = "No reboot marker." if value else "Ubuntu requests a restart."
        if key == "automatic":
            evidence = (
                "Daily upgrades enabled."
                if value
                else "Daily upgrades are not enabled."
            )
        if key == "ssh":
            evidence = (
                "Keys only for admin and agent. Root login disabled."
                if value
                else "Review " + ", ".join(k for k in keys if not ssh[k])
            )
        yield check(
            "Ubuntu",
            key,
            title,
            "pass" if value else "advice" if key in ("automatic", "reboot") else "fail",
            evidence,
            "" if value else action,
            source=source,
        )
    try:
        yield listener_check(facts.get("listeners"), server)
    except (ValueError, TypeError):
        yield missing(
            "Access", "listeners", "Listening services", "Verify ss and guest access."
        )
