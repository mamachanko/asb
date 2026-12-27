"""Collect an explicit diagnosis after the normal readiness visit."""

import contextlib
import json
import shlex
import subprocess
from pathlib import Path
from zipfile import BadZipFile

from asb import doctor_benchmark as benchmark
from asb.doctor_host import docker_checks, firewall, host_checks, packages
from asb.doctor_openclaw import NATIVE, parse_native
from asb.doctor_report import (
    CIS,
    CLAW,
    DOCKER,
    SSH,
    UBUNTU,
    check,
    missing,
    save_report,
)
from asb.hetzner import cloud_token, get_owned_firewall
from asb.hetzner_guest import verify_admin_login
from asb.hetzner_provision import running_guest_session
from asb.local_model import model_status
from asb.machine import MachineError, _docker, _inspect, _state
from asb.openclaw import gateway_status, openclaw_session

PROBE = Path(__file__).with_name("_guest_doctor.py").read_text()
UNAVAILABLE = (
    MachineError,
    OSError,
    subprocess.SubprocessError,
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    EOFError,
)


def guest_data(record, ssh, mode):
    argv = ("/usr/bin/python3", "-I", "-c", PROBE, mode, record.shell_user)
    if ssh:
        command = "sudo -n " + shlex.join(argv) + ' "$SSH_CONNECTION"'
        result = ssh.run("admin", command, timeout=185)
        if result.returncode:
            raise ValueError
        output = result.stdout
    else:
        output = _docker(
            record,
            "exec",
            "--user",
            "0",
            "--workdir",
            "/",
            record.provider_id,
            *argv,
            timeout=185,
        )
    data = json.loads(output)
    if not isinstance(data, dict):
        raise ValueError
    return data


def native_checks(record, runtime, progress):
    for kind, (title, command, page) in NATIVE.items():
        if runtime is not None and runtime.installed is False:
            yield check(
                "OpenClaw", kind, title, "na", "OpenClaw is absent.", source=CLAW + page
            )
            continue
        if runtime is None or runtime.installed is not True:
            yield missing(
                "OpenClaw",
                kind,
                title,
                "Verify the OpenClaw installation.",
                CLAW + page,
            )
            continue
        try:
            label = (
                f"Running openclaw {command}…"
                if command
                else f"Checking OpenClaw · {title}…"
            )
            with progress(label):
                session = openclaw_session(record)
                if session is None:
                    raise ValueError
                if command:
                    script = (
                        "test ~/.local/bin/openclaw -ef ~/.openclaw/bin/openclaw "
                        '&& "$HOME/.local/bin/openclaw" ' + command + " --json"
                    )
                else:
                    script = shlex.join(
                        ("/usr/bin/python3", "-I", "-c", PROBE, kind, "agent")
                    )
                result = session.run("agent", script, timeout=150)
                data = json.loads(result.stdout)
                if result.returncode and not (
                    result.returncode == 1
                    and kind in ("lint", "security")
                    and isinstance(data, dict)
                    and data.get("findings")
                ):
                    raise ValueError
                rows = parse_native(kind, data, runtime.version)
            yield from rows
        except UNAVAILABLE:
            yield missing(
                "OpenClaw",
                kind,
                title,
                "Check command support, gateway access and release metadata.",
                CLAW + page,
            )


def scan(rows, ssh, facts, archive, progress):
    action = "Verify guest access and retry the Ubuntu benchmark."
    if ssh:
        try:
            action = "Check access to the pinned Ubuntu benchmark archive."
            local = archive or benchmark.cache_path().is_file()
            with progress(
                "Verifying Ubuntu benchmark content…"
                if local
                else "Downloading Ubuntu rules from GitHub (203 MiB)…"
            ):
                data, metadata = benchmark.load_content(archive)
            action = "Check guest access and OpenSCAP compatibility."
            label = (
                "Evaluating 408 Ubuntu hardening rules…"
                if facts.get("scanner")
                else "Running 408 rules with temporary OpenSCAP…"
            )
            with progress(label):
                result = benchmark.evaluate(ssh, data, metadata)
            rows.extend(benchmark.findings(result, metadata, facts))
            if not any(
                value in ("pass", "fail") for value in result["checks"].values()
            ):
                rows.append(
                    missing("Ubuntu", "coverage", "Benchmark coverage", action, CIS)
                )
            return dict(
                profile=benchmark.PROFILE,
                content=benchmark.VERSION,
                data_sha256=benchmark.DATA_HASH,
                benchmark="Ubuntu 24.04 CIS Level 1 Server v1.0.0",
                **{k: result[k] for k in ("start", "end", "scanner")},
            )
        except benchmark.ScannerUnavailable:
            action = (
                "Temporary scanner unavailable. Check Ubuntu repositories and /var/tmp."
            )
        except (*UNAVAILABLE, BadZipFile):
            pass
    rows.append(
        missing("Ubuntu", "benchmark", "Ubuntu Level 1 Server benchmark", action, CIS)
    )
    return None


def inspect_provider(record, rows, diagnosis, progress):
    if record.backend == "docker":
        try:
            with progress("Inspecting Docker isolation and ports…"):
                info = _inspect(record)
            if info is None:
                raise ValueError
            rows.extend(docker_checks(info))
            return bool(
                record.provider_id
                and record.shell_allowed
                and _state(info) == "running"
            ), None
        except UNAVAILABLE:
            rows.append(
                missing(
                    "Docker isolation",
                    "docker",
                    "Container inspection",
                    "Verify the recorded container and engine.",
                    DOCKER,
                )
            )
            return False, None
    try:
        with progress("Checking Hetzner firewall rules…"):
            rows.append(firewall(record, get_owned_firewall(record, cloud_token())))
    except UNAVAILABLE:
        rows.append(
            missing(
                "Access", "firewall", "Hetzner ingress", "Verify provider access.", SSH
            )
        )
    if (
        record.shell_allowed
        and diagnosis
        and not {"ssh", "identity"}.intersection(diagnosis.recovery)
    ):
        try:
            with progress("Verifying Hetzner server identity…"):
                ssh = running_guest_session(record)
            with progress("Connecting over SSH as admin…"):
                verify_admin_login(ssh, record.name)
            return True, ssh
        except UNAVAILABLE:
            pass
    return False, None


def readiness_rows(chosen, diagnosis, runtime):
    rows = []
    if diagnosis:
        for item in diagnosis.checks:
            absent = (
                item.name == "OpenClaw gateway"
                and runtime
                and runtime.installed is False
            )
            status = (
                "na"
                if absent
                else "unknown"
                if item.passed is None
                else "pass"
                if item.passed
                else "fail"
            )
            evidence = {
                "pass": "Verified.",
                "unknown": "Could not verify.",
                "na": "Not installed.",
                "fail": "Readiness check failed.",
            }[status]
            if item.name in ("running", "Hetzner") and item.detail.lower() in (
                "running",
                "stopped",
                "exited",
                "created",
                "off",
                "pending allocation",
                "missing",
            ):
                evidence = item.detail
            if item.name == "OpenClaw gateway" and runtime and runtime.version:
                evidence = f"OpenClaw {runtime.version} · {runtime.gateway}"
            if item.name == "SSH as agent" and "identity" in diagnosis.recovery:
                evidence = "Host identity conflict. Guest inspection blocked."
            if item.name == "SSH as agent" and "ssh" in diagnosis.recovery:
                evidence = "SSH unreachable. Guest inspection blocked."
            if item.name == "Codex" and item.passed:
                evidence = f"Matches ASB pin {chosen.codex_version}."
            rows.append(
                check(
                    "Readiness",
                    "readiness." + item.name.lower().replace(" ", "_").replace(",", ""),
                    item.name,
                    status,
                    evidence,
                    "Inspect machine status and setup."
                    if status in ("fail", "unknown")
                    else "",
                )
            )
        if not diagnosis.passed and all(r["status"] in ("pass", "na") for r in rows):
            rows.append(
                missing("Readiness", "setup", "Setup", "Check setup and reboot status.")
            )
    else:
        rows.append(
            missing(
                "Readiness", "readiness", "Machine readiness", "Verify provider access."
            )
        )
    return rows


def model_row(model):
    if model:
        status = {"PASS": "pass", "SKIP": "na", "FAIL": "fail", "WARN": "advice"}[
            model.outcome
        ]
        if (
            model.installation == "unknown"
            or model.service == "unknown"
            or model.selected is None
        ):
            status = "unknown"
        return check(
            "Readiness",
            "model",
            "Local model",
            status,
            f"{model.installation} · {model.service}",
            "Check local model status." if status not in ("pass", "na") else "",
        )
    return missing("Readiness", "model", "Local model", "Verify guest access.")


def collect(inventory, chosen, diagnosis, model, progress, archive):
    rows = []
    runtime = diagnosis.openclaw if diagnosis else None
    with inventory.locked_record(chosen, "doctor") as record:
        safe, ssh = inspect_provider(record, rows, diagnosis, progress)
        facts = {}
        if safe:
            with (
                progress("Checking accounts, services and ports…"),
                contextlib.suppress(UNAVAILABLE),
            ):
                facts = guest_data(record, ssh, record.backend)
        rows.extend(host_checks(facts, record.backend == "hetzner"))
        with progress("Checking updates from Ubuntu repositories…"):
            try:
                if not safe:
                    raise ValueError
                rows.extend(packages(guest_data(record, ssh, "updates")))
            except UNAVAILABLE:
                rows.append(
                    missing(
                        "Ubuntu",
                        "apt",
                        "Ubuntu updates",
                        "Verify access to fresh security and update indexes.",
                        UBUNTU,
                    )
                )
        # A failed tool or baseline check need not prevent an independent
        # workload inspection. Require a verified agent session on Hetzner.
        if (
            safe
            and runtime is None
            and record.setup_complete
            and diagnosis
            and not diagnosis.recovery
            and (
                record.backend == "docker"
                or any(
                    item.name == "SSH as agent" and item.passed
                    for item in diagnosis.checks
                )
            )
        ):
            with progress("Checking the gateway and local model…"):
                runtime = gateway_status(record, "running")
                model = model_status(record, runtime)
            if not any(item.name == "OpenClaw gateway" for item in diagnosis.checks):
                gateway = runtime.check()
                rows.append(
                    check(
                        "OpenClaw",
                        "gateway",
                        gateway.name,
                        "na"
                        if runtime.installed is False
                        else "pass"
                        if gateway.passed
                        else "fail",
                        "Gateway " + runtime.gateway,
                        "" if gateway.passed is not False else "Check gateway health.",
                    )
                )
        rows.extend(readiness_rows(record, diagnosis, runtime))
        rows.append(model_row(model))
        rows.extend(native_checks(record, runtime, progress))
        result = None
        if record.backend == "hetzner":
            result = scan(rows, ssh, facts, archive, progress)
        inventory.require_unchanged(record)
        return save_report(record, rows, result)
