"""Interpret native OpenClaw reports without retaining free-form guest text."""

import re
from collections import Counter

from asb.doctor_report import CLAW, check, missing

NATIVE = {
    "security": ("Security audit", "security audit", "security"),
    "lint": ("Doctor lint", "doctor --lint", "doctor/lint"),
    "updates": ("Release channel", "update status", "update"),
    "runtime": ("Private Node.js runtime", None, "security"),
    "config": ("Gateway access policy", None, "security"),
}
TITLES = {
    "runtime.node_security_patch": "Update OpenClaw's Node.js runtime",
    "summary.attack_surface": "Tool and channel access",
    "gateway.trusted_proxies_missing": "Reverse proxy trust",
    "core/doctor/browser": "Browser relay settings",
    "core/doctor/security": "Configuration secrets",
    "core/doctor/gateway-services/platform-notes": "Gateway service limits",
    "core/doctor/node-runtime": "Node.js runtime",
}
PATCH = "Update OpenClaw's Node.js runtime"
PATCH_ACTION = "Patch private Node.js, restart the gateway and verify its version."


def release(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}\.\d{1,2}\.\d{1,2}(?:[-.](?:beta|alpha|rc|dev)?[.-]?\d{1,5})?", value
    ):
        raise ValueError
    return value


def channel(data, version):
    installed = release(version)
    name = data["channel"]["value"]
    available = data["availability"]
    registry = data["update"]["registry"]
    latest = release(registry["latestVersion"])
    if (
        name not in ("stable", "beta", "dev")
        or type(available["available"]) is not bool
        or registry.get("error")
        or data.get("inspectionErrors")
    ):
        raise ValueError
    newer = available["available"]
    if not newer and latest != installed:
        raise ValueError
    return check(
        "OpenClaw",
        "updates",
        "OpenClaw release",
        "advice" if newer else "pass",
        f"Installed {installed} · {name} channel · latest {latest}",
        "Review the available release." if newer else "",
        source=CLAW + "update",
    )


def runtime(data):
    if data.get("private") is False:
        return check(
            "OpenClaw",
            "runtime",
            "Running Node.js runtime",
            "unknown",
            "Gateway uses a different executable from the private CLI runtime.",
            "Verify the gateway executable and security patch level.",
            source=CLAW + "security",
        )
    versions = {}
    for role in ("cli", "gateway"):
        value = data[role]
        if not re.fullmatch(r"v\d{1,3}\.\d{1,4}\.\d{1,4}", value):
            raise ValueError
        versions[role] = value[1:]
    if type(data["private"]) is not bool:
        raise ValueError
    same = data["private"] and versions["cli"] == versions["gateway"]
    return check(
        "OpenClaw",
        "runtime",
        "Running Node.js runtime",
        "pass" if same else "advice",
        f"CLI {versions['cli']} · Gateway {versions['gateway']} · "
        + ("Private runtime" if data["private"] else "Different executable"),
        "" if same else "Check the service executable and compare both patch levels.",
        source=CLAW + "security",
        versions=versions,
    )


def finding(item, kind):
    severity = item["severity"]
    if severity not in ("critical", "error", "warn", "warning", "info", "notice"):
        raise ValueError
    key = item["checkId"]
    if not re.fullmatch(r"[a-z][a-z0-9._/-]{1,95}", key):
        key = "unrecognized"
    title = TITLES.get(key, "OpenClaw " + kind + " finding")
    evidence = f"OpenClaw reported {severity}."
    action = "Review the original finding with openclaw " + NATIVE[kind][1] + "."
    status = "fail" if severity in ("critical", "error") else "advice"
    label = None
    message = item.get("message", "")
    if key == "runtime.node_security_patch" or (
        key == "core/doctor/node-runtime" and "security patch level" in message
    ):
        title = PATCH
        status = "fail"
        label = "Update"
        action = PATCH_ACTION
        evidence += " The runtime lacks recommended security fixes."
        versions = re.findall(
            r"\bNode(?:\.js)? (\d{1,3}\.\d{1,4}\.\d{1,4})\+",
            item.get("detail", message),
        )
        if versions:
            evidence += " Recommended minimums " + " or ".join(versions[:3]) + "."
    elif key == "gateway.trusted_proxies_missing":
        action = "Keep the UI local or explicitly configure trusted reverse proxies."
    elif key == "core/doctor/security" and "plaintext" in message:
        evidence += " OpenClaw reports plaintext configuration fields."
        action = "Check access to openclaw.json and the storage of gateway credentials."
    elif key == "core/doctor/browser" and "allowLegacyAuth=true" in message:
        evidence += " Legacy relay authentication is enabled."
        action = "Review whether the browser relay still needs legacy authentication."
    elif key == "core/doctor/gateway-services/platform-notes":
        if "isolation is unavailable" in message:
            title = "Agent command isolation"
            evidence += " Command isolation is unavailable."
            action = "Check how the gateway isolates commands run by the agent."
        elif "Gateway drain" in message:
            title = "Gateway shutdown timeout"
            action = "Compare the service stop timeout with the gateway drain time."
    elif severity in ("info", "notice"):
        label = "Context"
        status = "pass"
    return check(
        "OpenClaw",
        key,
        title,
        status,
        evidence,
        action,
        assessment=label,
        source=CLAW + NATIVE[kind][2],
        upstream=severity,
        origin=kind,
    )


def parse_native(kind, data, version):
    if not isinstance(data, dict):
        raise ValueError
    if kind == "updates":
        return [channel(data, version)]
    if kind == "runtime":
        return [runtime(data)]
    if kind == "config":
        if type(data["local"]) is not bool or type(data["token"]) is not bool:
            raise ValueError
        ok = data["local"] and data["token"]
        return [
            check(
                "OpenClaw",
                "config",
                "Gateway access policy",
                "pass" if ok else "fail",
                (
                    "Local loopback on port 18789."
                    if data["local"]
                    else "Gateway configuration differs from the local loopback policy."
                )
                + (" Token configured." if data["token"] else " Token mode missing."),
                "" if ok else "Review gateway.bind, gateway.port and gateway.auth.",
                source=CLAW + "security",
            )
        ]
    findings = data["findings"]
    if not isinstance(findings, list):
        raise ValueError
    incomplete = bool(
        data.get("skipped")
        or data.get("complete") is False
        or data.get("inspectionErrors")
        or data.get("secretDiagnostics")
    )
    rows = []
    for item in findings:
        try:
            rows.append(finding(item, kind))
        except (ValueError, TypeError, KeyError):
            incomplete = True
    if kind == "security":
        actual = Counter(row["upstream"] for row in rows)
        summary = data.get("summary")
        incomplete |= not isinstance(summary, dict) or any(
            type(summary.get(level)) is not int or summary[level] != actual[level]
            for level in ("critical", "warn", "info")
        )
    elif type(data.get("ok")) is not bool or (not data["ok"] and not findings):
        incomplete = True
    if incomplete:
        rows.append(
            missing(
                "OpenClaw",
                kind,
                NATIVE[kind][0],
                "Verify incomplete native output with openclaw "
                + NATIVE[kind][1]
                + ".",
                CLAW + NATIVE[kind][2],
            )
        )
    return rows or [
        check(
            "OpenClaw",
            kind,
            NATIVE[kind][0],
            "pass",
            "No findings reported.",
            source=CLAW + NATIVE[kind][2],
        )
    ]
