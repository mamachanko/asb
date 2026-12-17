"""Filter command output intended for the setup display."""

import os
import re

_APT_INDEX = re.compile(r"^Get:([0-9]{1,6})\s")
_APT_PACKAGE = re.compile(
    r"^(Setting up|Unpacking|Processing triggers for) ([a-z0-9+.-]{1,60})"
    r"(?::[a-z0-9-]+)? \("
)
_SENSITIVE = re.compile(
    r"authorization|bearer|private[ -]key|"
    r"""(?:password|token|secret|credentials?|api[-_ ]?key)["']?\s*[:=]|"""
    r"[-_](?:token|secret|credentials?|password|api[-_]?key)\b",
    re.IGNORECASE,
)
_OPAQUE_VALUE = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{40,}={0,2}")
_URL = re.compile(r"(?:[a-zA-Z][a-zA-Z0-9+.-]*://|www\.)\S+")


def ssh_identity_conflict(detail: str) -> bool:
    message = detail.lower()
    return any(
        reason in message
        for reason in (
            "host key verification failed",
            "host key fingerprint mismatch",
            "remote host identification has changed",
            "permission denied (publickey",
        )
    )


def package_progress(line: str) -> str | None:
    if match := _APT_INDEX.match(line):
        item = (
            "package index"
            if re.search(r" (?:InRelease|Packages)(?: |$)", line)
            else "package"
        )
        return f"Downloading Ubuntu {item} {match[1]}."
    if match := _APT_PACKAGE.match(line):
        package = match[2]
        if package == scrub_setup_detail(package):
            return f"{match[1]} {package}."
    if line.startswith("Packages that will be upgraded:"):
        return "Ubuntu identified packages for security upgrades."
    if line.startswith("Writing dpkg log to "):
        return "Applying Ubuntu package updates."
    return None


def scrub_setup_detail(detail: str) -> str:
    token = os.environ.get("HCLOUD_TOKEN", "").strip()
    if token:
        detail = detail.replace(token, "[redacted]")
    # A credential and its value can be on different lines in a diagnostic.
    detail = "".join(char for char in detail if char.isprintable() or char.isspace())
    if _SENSITIVE.search(detail):
        return "[Credential detail redacted.]"
    lines = []
    for line in detail.splitlines():
        line = "".join(char for char in line if char.isprintable()).strip()
        line = _OPAQUE_VALUE.sub("[redacted]", _URL.sub("[URL]", line))
        if line:
            lines.append(line[:500])
    return "\n".join(lines[-4:])
