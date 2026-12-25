"""Exercise the public diagnosis contract, guest boundaries and offline review."""

import json
from types import SimpleNamespace

import pytest
from simulated_guest import doctor_response
from typer.testing import CliRunner

from asb import doctor_benchmark as benchmark
from asb import machine_doctor as doctor
from asb.cli import app
from asb.doctor_host import docker_checks, firewall, host_checks, packages
from asb.doctor_openclaw import parse_native
from asb.doctor_report import check, outcome, save_report
from asb.doctor_ui import View
from asb.machine import Inventory, MachineError
from asb.terminal_ui import TypedText


def test_stopped_replaces_saved_report_and_replays_offline(status_inventory):
    asb, cloud, docker, _ = status_inventory
    report = save_report(
        docker, [check("Access", "one", "Test", "pass", "Verified")], None
    )
    args = ("--project", str(docker.root), "doctor", docker.name, "--json")
    result = CliRunner().invoke(app, ["machine", *args, "--last"])
    assert result.exit_code == 0 and json.loads(result.stdout) == report
    code, out, err = asb(*args)
    assert code == 1 and not err
    fresh = json.loads(out)
    assert not fresh["complete"] and fresh["exit_code"] == 1
    assert fresh["checks"] != report["checks"]
    assert docker.report_path.stat().st_mode & 0o077 == 0
    before = docker.report_path.stat().st_mtime_ns
    requests = cloud.parent / "provider-requests"
    calls = requests.read_text()
    assert "container start" not in calls and " exec " not in calls
    code, out, err = asb(*args, "--last")
    assert code == 1 and not err and json.loads(out) == fresh
    assert requests.read_text() == calls
    assert docker.report_path.stat().st_mtime_ns == before
    docker.report_path.write_text(json.dumps({**fresh, "id": "another"}))
    assert asb(*args, "--last")[1] == ""
    assert asb(*args, "--last", "--prepare")[0] == 2


@pytest.mark.parametrize("scanner_error", [False, True])
def test_doctor_automatically_uses_temporary_scanner(ready_hetzner, scanner_error):
    asb, cloud, guest, machine_id = ready_hetzner
    guest.write_text(
        json.dumps({**json.loads(guest.read_text()), "scanner_error": scanner_error})
    )
    code, out, err = asb("doctor", machine_id, "-j")
    assert code == int(scanner_error) and not err, out + err
    report = json.loads(out)
    gaps = [r["rule"] for r in report["checks"] if r["status"] == "unknown"]
    assert gaps == (["benchmark"] if scanner_error else []), report
    assert "--prepare" not in out
    if scanner_error:
        assert not report["complete"] and "Temporary scanner unavailable" in out
    else:
        assert report["complete"] and report["benchmark"]["scanner"] == "1.3.9"
    assert asb("doctor", machine_id, "--last", "-j")[0] == code
    assert json.loads(guest.read_text())["commands"].count("benchmark") == 1
    assert all(r["source"] for r in report["checks"])
    assert "diagnostic" in json.loads(guest.read_text())["commands"]
    assert Inventory(cloud.parent).resolve(machine_id).readiness == "ready"
    assert asb("shell", machine_id, input="exit\n")[0] == 0


def test_prepare_is_only_for_backwards_compatibility(ready_hetzner):
    asb, _, guest, machine_id = ready_hetzner
    code, help_text, err = asb("doctor", "--help")
    assert code == 0 and "--last" in help_text and "--prepare" not in help_text, err
    code, out, err = asb("doctor", machine_id, "--prepare")
    assert code == 0 and "Hardening review" in out, out + err
    assert json.loads(guest.read_text())["commands"].count("benchmark") == 1


def test_saved_summary_lists_every_recommendation_and_action(status_inventory):
    asb, _, docker, _ = status_inventory
    advice = [
        check(
            "OpenClaw",
            f"rule-{i}",
            f"Recommendation {i}",
            "advice",
            f"Observation {i}",
            f"Action {i}",
        )
        for i in range(5)
    ]
    save_report(docker, advice, None)
    code, out, err = asb("--project", str(docker.root), "doctor", docker.name, "--last")
    assert code == 0 and not err
    assert "more recommendations" not in out
    for row in advice:
        assert all(row[field] in out for field in ("title", "evidence", "action"))


def test_slow_dashboard_refresh_names_target_and_stage(ready_hetzner):
    asb, cloud, guest, _ = ready_hetzner
    asb.environment.pop("CI", None)
    cloud.write_text(json.dumps({**json.loads(cloud.read_text()), "delay": 1.5}))
    with asb.dashboard(width=90, height=22) as terminal:
        terminal.wait_for(
            "Refreshing sandbox",
            "Ctrl+C",
            "Checking Hetzner server status",
            "0:01",
            timeout=5,
        )
        terminal.wait_for("Ready for agent shell", "Run doctor", frame=True, timeout=12)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert "benchmark" not in json.loads(guest.read_text())["commands"]


def test_dashboard_runs_benchmark_automatically(ready_hetzner):
    asb, _, guest, _ = ready_hetzner
    with asb.dashboard(width=110, height=30) as terminal:
        terminal.wait_for("Run doctor", "Ready for agent shell", frame=True)
        terminal.click("Run doctor")
        terminal.wait_for("Hardening review", "[Enter] Dashboard", timeout=15)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert json.loads(guest.read_text())["commands"].count("benchmark") == 1


@pytest.mark.parametrize("installed", [False, True])
def test_guest_with_advice_and_effective_ssh(monkeypatch, installed):
    rules = {
        benchmark.PREFIX + "sshd_disable_root_login": (
            "Disable SSH Root Login",
            "5.1.20",
            None,
        )
    }
    monkeypatch.setattr(benchmark, "load_content", lambda path: (b"rules", rules))

    def evaluate(ssh, data, metadata):
        assert metadata == rules
        return dict(
            start="2026-01-02T03:04:05",
            end="2026-01-02T03:04:06",
            scanner="1.3.9",
            checks={"sshd_disable_root_login": "fail"},
        )

    monkeypatch.setattr(benchmark, "evaluate", evaluate)
    from contextlib import nullcontext

    rows = []
    facts = doctor_response("Read-only Ubuntu probes")
    facts["scanner"] = installed
    result = doctor.scan(rows, object(), facts, None, nullcontext)
    report = dict(checks=rows, benchmark=result, **outcome(rows))
    assert report["complete"] and report["benchmark"]["scanner"] == "1.3.9"
    row = report["checks"][-1]
    assert row["upstream"] == "fail" and row["assessment"] == "Effective"
    assert row["cis"] == "5.1.20"
    assert benchmark.interpret(row["rule"], {}, False)[0] != "Effective"


def test_native_partial_coverage_and_no_secret_leakage(monkeypatch):
    calls = []

    def run(user, command, *, timeout):
        assert user == "agent" and "--fix" not in command
        calls.append(command)
        if command.endswith("security audit --json"):
            raise MachineError("private-secret")
        if command.endswith("doctor --lint --json"):
            return SimpleNamespace(
                returncode=1,
                stdout=json.dumps(
                    dict(
                        ok=False,
                        findings=[
                            dict(
                                severity="warning",
                                checkId="core/doctor/security",
                                message="private-secret",
                            ),
                            dict(
                                severity="error",
                                checkId="core/doctor/browser",
                                detail="private-secret",
                            ),
                        ],
                    )
                ),
            )
        return SimpleNamespace(
            returncode=0, stdout=json.dumps(doctor_response(command))
        )

    from contextlib import nullcontext

    monkeypatch.setattr(
        doctor, "openclaw_session", lambda record: SimpleNamespace(run=run)
    )
    runtime = SimpleNamespace(installed=True, version="2026.11.12")
    labels = []

    def progress(label):
        labels.append(label)
        return nullcontext()

    rows = list(doctor.native_checks(None, runtime, progress))
    assert labels[:3] == [
        "Running openclaw security audit…",
        "Running openclaw doctor --lint…",
        "Running openclaw update status…",
    ]
    assert len(calls) == 5
    assert [r["status"] for r in rows] == [
        "unknown",
        "advice",
        "fail",
        "pass",
        "pass",
        "pass",
    ]
    assert "private-secret" not in json.dumps(rows)
    assert outcome(rows)["outcome"] == "Needs attention · Incomplete"


def test_gateway_recommendations_have_individual_next_steps():
    rows = parse_native(
        "lint",
        dict(
            ok=False,
            findings=[
                dict(
                    checkId="core/doctor/gateway-services/platform-notes",
                    severity="warning",
                    message=message,
                )
                for message in [
                    "isolation is unavailable private-secret",
                    "Gateway drain private-secret",
                ]
            ],
        ),
        None,
    )
    assert "isolates commands" in rows[0]["action"]
    assert "stop timeout" in rows[1]["action"]
    assert "private-secret" not in str(rows)


def test_security_patch_is_urgent_even_when_upstream_warns():
    data = dict(
        summary=dict(critical=0, warn=1, info=0),
        findings=[
            dict(
                checkId="runtime.node_security_patch",
                severity="warn",
                detail="Upgrade to Node 24.24.0+ or Node 26.15.1+. private-secret",
            )
        ],
    )
    [row] = parse_native("security", data, None)
    assert row["status"] == "fail" and row["upstream"] == "warn"
    assert "24.24.0" in row["evidence"]
    assert "private-secret" not in str(row)
    [config] = parse_native("config", {"local": True, "token": False}, None)
    assert config["status"] == "fail"
    data["findings"].append({"severity": "invalid"})
    patched, unknown = parse_native("security", data, None)
    assert patched["status"] == "fail" and unknown["status"] == "unknown"
    data = doctor_response("update status --json")
    data["update"]["registry"]["latestVersion"] = None
    with pytest.raises(ValueError):
        parse_native("updates", data, "2026.11.12")


def test_access_and_updates_are_independent():
    record = SimpleNamespace(
        hetzner=SimpleNamespace(ipv4_enabled=True, ipv6_enabled=False)
    )
    resource = {
        "rules": [
            dict(protocol="tcp", direction="in", port=port, source_ips=["0.0.0.0/0"])
            for port in ("22", "443")
        ]
    }
    result = firewall(record, resource)
    assert result["status"] == "fail" and "tcp/443" in result["evidence"]
    rows = list(
        docker_checks(
            dict(
                HostConfig=dict(
                    Privileged=True,
                    PortBindings={"90/tcp": [dict(HostIp="0.0.0.0", HostPort="8080")]},
                ),
                Config=dict(User="1001:1001"),
                Mounts=[dict(Source="/var/run/docker.sock")],
            )
        )
    )
    assert {r["rule"] for r in rows if r["status"] == "fail"} == {
        "docker.privileged",
        "docker.ports",
        "docker.socket",
        "docker.mounts",
    }
    assert "8080" in rows[-1]["evidence"]
    facts = doctor_response("Read-only Ubuntu probes")
    facts.update(accounts=False, listeners=[["tcp", "::", 18789]])
    assert {r["rule"] for r in host_checks(facts, True) if r["status"] == "fail"} == {
        "accounts",
        "listeners",
    }
    updates = list(packages(dict(total=20, routine=["vim"], security=["libssl3"])))
    assert outcome(updates)["exit_code"] == 1
    assert outcome(updates[1:])["exit_code"] == 0


def test_scan_rejects_malformed_results_and_never_remediates(monkeypatch):
    key = benchmark.PREFIX + "test"

    def stream(user, args, *, terminal, run):
        assert user == "admin" and args[-1] == "doctor" and not terminal
        assert "command -v oscap" in args[4]
        assert "--remediate" not in args[4]
        return run(["ssh"], None)

    data = dict(
        scanner="1.3.9",
        start="2026-01-01T10:00:00",
        end="2026-01-01T10:02:00",
        checks={key: "notchecked"},
    )
    monkeypatch.setattr(
        benchmark.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(
            stdout=json.dumps(data).encode(), returncode=0
        ),
    )
    result = benchmark.evaluate(SimpleNamespace(stream_command=stream), b"rules", {key})
    assert (
        next(iter(benchmark.findings(result, {key: ("Test", "1", None)}, {})))["status"]
        == "unknown"
    )
    with pytest.raises(MachineError):
        benchmark.parse_scan(json.dumps(data), {"another"})


def test_review_search_drilldown_and_resize(status_inventory):
    _, _, docker, _ = status_inventory
    row = check(
        "SSH access",
        "sshd_disable_root_login",
        "Disable SSH Root Login",
        "advice",
        "Effective policy. " * 60,
        "Inspect persistence.",
        cis="5.1.20",
        upstream="fail",
    )
    report = save_report(docker, [row], None)
    view = View(report)
    assert "Resize" in view.render(48, 12)[0][0].plain
    assert view.change(TypedText("root login"), {}, 0)
    assert view.rows() == [row]
    assert view.change("activate", {}, 0)
    frame, _, limit = view.render(72, 16)
    assert limit > 0 and any("5.1.20" in line.plain for line in frame)
    assert view.change("down", {}, limit) and view.offset == 1
    assert view.change("cancel", {}, 0)
    assert view.change("cancel", {}, 0)
    assert not view.change("cancel", {}, 0)


def test_dashboard_reviews_the_last_diagnosis_without_running_it(status_inventory):
    asb, cloud, docker, _ = status_inventory
    report = save_report(
        docker,
        [
            check(
                "SSH access",
                "root_login",
                "Root login",
                "fail",
                "Enabled.",
                "Disable SSH root login.",
            )
        ],
        None,
    )
    before = docker.report_path.stat().st_mtime_ns
    with asb.dashboard("-p", str(docker.root), width=100, height=26) as terminal:
        terminal.wait_for("2 machines", frame=True)
        terminal.send(b"stop")
        terminal.wait_for(
            "Review findings", "Last doctor", report["outcome"], frame=True
        )
        terminal.click("Review findings")
        terminal.wait_for("Review by topic", "Saved", frame=True)
        terminal.click("SSH access")
        terminal.wait_for("Root login", "Checks", frame=True)
        terminal.send(b"\r")
        terminal.wait_for("Observed", "Next step", frame=True)
        for label in ("Checks", "Review by topic", "Review findings"):
            start = len(terminal.output)
            terminal.send(b"\x1b")
            terminal.wait_for(label, frame=True, from_byte=start)
        terminal.send(b"\r")
        terminal.wait_for("Review by topic", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("Filter: stop", "Review findings", frame=True)
        terminal.send(b"\x1b")
        terminal.wait_for("2 machines", frame=True)
        terminal.send(b"\x1b")
        assert terminal.process.wait(timeout=5) == 0
    assert docker.report_path.stat().st_mtime_ns == before
    assert " exec " not in (cloud.parent / "provider-requests").read_text()
