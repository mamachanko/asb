"""The redacted, offline representation shared by the CLI and dashboard."""

import hashlib
import json
from collections import Counter
from datetime import UTC, datetime

from asb.machine import MachineError, MachineRecord, _atomic_json

ASB = "https://github.com/mamachanko/asb#readme"
UBUNTU = "https://documentation.ubuntu.com/security/security-updates/"
DOCKER = "https://docs.docker.com/engine/security/"
SSH = "https://github.com/mamachanko/asb/blob/main/docs/hetzner-guest.md"
CLAW = "https://docs.openclaw.ai/cli/"
CIS = (
    "https://complianceascode.github.io/content-pages/guides/"
    "ssg-ubuntu2404-guide-cis_level1_server.html"
)

LABELS = {
    "pass": "Pass",
    "fail": "Gap",
    "unknown": "Verify",
    "advice": "Review",
    "na": "Skip",
}
ASSESSMENTS = {
    "Context": "Background information.",
    "Gap": "Evidence supports a change.",
    "Effective": "Protection observed. Check persistence and scope.",
    "Policy": "Review the trade-off. No waiver assumed.",
    "Overlap": "Another finding covers the same recommendation.",
    "Verify": "More evidence is needed.",
    "Review": "Compare the recommendation with the guest configuration.",
    "Update": "A security fix is needed.",
    "Pass": "Verified during this diagnosis.",
    "Skip": "Not applicable to this machine.",
}


def check(
    topic,
    rule,
    title,
    status,
    evidence,
    action="",
    *,
    source=ASB,
    assessment=None,
    **extra,
):
    return dict(
        topic=topic,
        rule=rule,
        title=title,
        status=status,
        assessment=assessment or LABELS[status],
        evidence=evidence,
        action=action,
        source=source,
        **extra,
    )


def missing(topic, rule, title, action, source=ASB):
    return check(
        topic,
        rule,
        title,
        "unknown",
        "Unable to verify this check.",
        action,
        source=source,
    )


def outcome(checks):
    counts = Counter(row["status"] for row in checks)
    complete = not counts["unknown"]
    result = (
        "Needs attention"
        if counts["fail"]
        else "Advice"
        if counts["advice"]
        else "Passed"
    )
    if not complete:
        result = "Needs attention · Incomplete" if counts["fail"] else "Incomplete"
    return dict(
        outcome=result,
        complete=complete,
        counts=dict(counts),
        exit_code=int(not complete or bool(counts["fail"])),
    )


def _target(record):
    # A replaced provider resource must not inherit its predecessor's report.
    identity = [
        record.qualified_id,
        record.backend,
        record.provider_id,
        record.daemon_id,
        record.hetzner.host_public_key if record.hetzner else None,
    ]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def save_report(record: MachineRecord, checks, benchmark):
    report = dict(
        version=1,
        machine=record.name,
        id=record.qualified_id,
        target=_target(record),
        backend=record.backend,
        checked_at=datetime.now(UTC).isoformat(timespec="seconds"),
        location=record.hetzner.location if record.hetzner else record.context,
        checks=checks,
        benchmark=benchmark,
        **outcome(checks),
    )
    _atomic_json(record.report_path, report)
    return report


def last_report(record: MachineRecord):
    try:
        report = json.loads(record.report_path.read_text())
        if (
            report["version"] != 1
            or report["id"] != record.qualified_id
            or report["backend"] != record.backend
            or report["target"] != _target(record)
            or not report["checks"]
        ):
            raise ValueError
        stamp = datetime.fromisoformat(report["checked_at"])
        if stamp.tzinfo is None:
            raise ValueError
        for key in ("machine", "location"):
            if not isinstance(report[key], str):
                raise ValueError
        for row in report["checks"]:
            if (
                row["status"] not in LABELS
                or row["assessment"] not in ASSESSMENTS
                or ("cis" in row and not isinstance(row.get("upstream"), str))
                or not isinstance(row.get("cis", ""), str)
                or any(
                    not isinstance(row[k], str)
                    for k in ("topic", "rule", "title", "action", "source", "evidence")
                )
            ):
                raise ValueError
        if any(report[k] != v for k, v in outcome(report["checks"]).items()):
            raise ValueError
        return report
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise MachineError(
            "Cannot read the saved diagnosis. Run doctor again."
        ) from exc
