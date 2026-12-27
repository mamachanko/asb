"""Run ASB's interactive CLI against disposable demo machines. See scripts/demo."""

import argparse
import os
import sys
import time
from contextlib import chdir
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from asb import machine, theme
from asb.hetzner import Offer, PublicNetwork
from asb.machine import Inventory, MachineRecord, ReadinessCheck
from asb.openclaw import OpenClawStatus
from asb.ssh_identity import OperatorKey

DOCKER = machine.DockerTarget("demo", "demo-engine", "unix:///demo.sock")
KEY = OperatorKey(None, "demo-key", "SHA256:simulated", "Demo laptop")
OFFERS = [
    Offer(
        city,
        plan,
        arch,
        cores,
        ram,
        disk,
        available,
        "EUR",
        Decimal(price),
        Decimal("0.60"),
        Decimal(0),
    )
    for city, plan, arch, cores, ram, disk, price, available in (
        ("nbg1", "cx23", "x86", 2, 4, 40, "4.20", False),
        ("fsn1", "cx33", "x86", 4, 8, 80, "7.40", True),
        ("hel1", "cax21", "arm", 4, 8, 80, "8.90", True),
        ("nbg1", "cx43", "x86", 8, 16, 160, "14.50", True),
        ("ash", "cpx31", "x86", 4, 8, 160, "18.00", True),
    )
]


def offline(event, args):
    # Reject unexpected provider calls even when a new CLI path bypasses a fake.
    if event.startswith("socket.") or event in {
        "subprocess.Popen",
        "os.system",
        "os.exec",
        "os.posix_spawn",
        "os.fork",
        "os.forkpty",
        "webbrowser.open",
        "urllib.Request",
    }:
        raise PermissionError(f"Disabled in the offline demo ({event})")


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def demo_heading(title):
    if title == "Review machine":
        title += " · Simulation only · No charges"
    return theme.Text.assemble(
        ("demo", f"bold {theme.WARN}"),
        ("  /  ", theme.MUTED),
        (title, f"bold {theme.INK}"),
    )


class Demo:
    def __init__(self, root):
        self.inventory = Inventory(root)
        self.gateways = {}
        self.stopped = set()

        lab = self.create("lab", offer=OFFERS[1], network=PublicNetwork())
        self.gateways[lab.id] = OpenClawStatus(
            True, "2026.11.12", "unhealthy", "Gateway stopped"
        )
        self.create("workbench")
        self.stopped.add(self.create("sleepy").id)
        self.create("unfinished", ready=False)

    def create(self, name, progress=None, *, offer=None, network=None, ready=True):
        def make_record(uid, inventory_id):
            record = MachineRecord(
                uid,
                name,
                DOCKER.context,
                DOCKER.daemon_id,
                DOCKER.endpoint,
                inventory_id,
                self.inventory.root,
                provider_id=uid * 2,
                step="allocated",
            )
            if offer:
                number = int(uid[:7], 16) + 1
                record.backend = record.context = "hetzner"
                record.image = machine.HETZNER_IMAGE
                record.baseline = machine.HETZNER_BASELINE
                record.daemon_id = record.endpoint = None
                record.provider_id = str(number)
                record.hetzner = machine.HetznerAllocation(
                    offer.location,
                    offer.server_type,
                    offer.architecture,
                    offer.currency,
                    str(offer.server_monthly),
                    str(offer.ipv4_monthly),
                    str(offer.ipv6_monthly),
                    network.ipv4,
                    network.ipv6,
                    None,
                    KEY.fingerprint,
                    ssh_agent_public_key=KEY.public_key,
                    firewall_id=str(number + 1),
                    address=f"192.0.2.{1 + number % 253}",
                    purchase_state="allocated",
                    host_public_key="demo-host",
                )
            return record

        with self.inventory.reserve(name, make_record) as record:
            return self.setup(record, progress) if ready else record

    def setup(self, record, progress):
        steps = (
            [
                ("Checking the creation plan", "Creation plan checked"),
                ("Waiting for the server", "Server verified on Hetzner"),
                ("Checking the server's SSH identity", "SSH identity verified"),
                (
                    "Applying Ubuntu security updates",
                    "Ubuntu security updates verified",
                ),
                ("Checking accounts and fresh logins", "Host ready"),
            ]
            if record.hetzner
            else [
                ("Checking the Docker container", "Container verified"),
                ("Refreshing Ubuntu package lists", "Ubuntu packages updated"),
            ]
        )
        steps += [
            ("Installing agent tools", "Agent tools installed"),
            (
                "Verifying a fresh agent login",
                "Agent environment ready" if record.hetzner else "Agent login verified",
            ),
        ]
        if progress:
            try:
                for label, result in steps:
                    progress.step(label)
                    time.sleep(0.35)
                    progress.verified(result)
            except KeyboardInterrupt as exc:
                raise machine.ProvisionError(
                    record, "Setup paused in the demo.", interrupted=True
                ) from exc
        record.step = record.readiness = "ready"
        record.checked_at = now()
        if record.hetzner:
            record.hetzner.host_verified_at = record.checked_at
            record.hetzner.agent_verified_at = record.checked_at
        machine._save(record)
        return record

    def power(self, record):
        return "exited" if record.id in self.stopped else "running"

    def start(self, record):
        self.stopped.discard(record.id)

    def require_running(self, record, start):
        if start:
            self.start(record)
        elif record.id in self.stopped:
            raise machine.ContainerStopped(record.name)

    def shell(self, record, *, admin, handoff, start, **kwargs):
        self.require_running(record, start)
        if handoff:
            handoff()
        user = "admin" if admin else "agent"
        print("Simulated shell · Try whoami, pwd, hostname or exit.")
        replies = {"whoami": user, "pwd": f"/home/{user}", "hostname": record.name}
        while True:
            try:
                command = input(f"{user}@{record.name}:~$ ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return 0
            if command in ("exit", "logout"):
                return 0
            if command:
                print(
                    replies.get(
                        command, "Demo only. Try whoami, pwd, hostname or exit."
                    )
                )

    def gateway(self, record, state="running"):
        if state != "running" or not record.setup_complete:
            return OpenClawStatus(None, None, "unknown", "Guest unavailable.")
        return self.gateways.get(
            record.id, OpenClawStatus(False, None, "absent", "Not installed")
        )

    def visit(self, record, *, progress):
        from asb.hetzner_visit import HetznerVisit

        runtime = self.gateway(record)
        return HetznerVisit(
            ReadinessCheck("Hetzner", True, "Running"),
            ReadinessCheck("SSH as agent", record.shell_allowed, ""),
            ReadinessCheck("Host", record.provisioned, ""),
            ReadinessCheck("Agent environment", record.setup_complete, ""),
            runtime.check(),
            now(),
            record.checked_at,
            "running",
            openclaw=runtime,
        )

    def diagnose(self, _inventory, record, **kwargs):
        power = self.power(record)
        ready = record.setup_complete and power == "running"
        detail = power if record.setup_complete else "Setup unfinished"
        check = ReadinessCheck("Agent environment", ready, detail)
        if not ready:
            return machine.MachineDiagnosis((check,), False)
        runtime = self.gateway(record)
        gateway = runtime.check()
        return machine.MachineDiagnosis(
            (check, gateway), gateway.passed is not False, openclaw=runtime
        )

    def collect(self, inventory, record, diagnosis, model, progress, archive):
        from asb.doctor_report import check, save_report
        from asb.machine_doctor import model_row, readiness_rows

        rows = readiness_rows(record, diagnosis, diagnosis.openclaw)
        if model:
            rows.append(model_row(model))
        if record.setup_complete and self.power(record) == "running":
            rows.append(
                check(
                    "Ubuntu",
                    "apt.routine",
                    "Ubuntu updates",
                    "advice",
                    "Demo package update available.",
                    "Review the package before updating.",
                )
            )
        return save_report(record, rows, None)

    def install(self, record, state, version, progress, **kwargs):
        for stage in (
            "Checking the OpenClaw runtime"
            if state.version
            else "Installing the OpenClaw runtime",
            "Starting the OpenClaw gateway",
            "Verifying the OpenClaw gateway",
        ):
            progress.step(stage)
            time.sleep(0.35)
            progress.complete(stage)
        detail = f"OpenClaw {version} · agent · loopback port 18789 · enabled at boot"
        self.gateways[record.id] = OpenClawStatus(True, version, "healthy", detail)
        return self.gateways[record.id].check()

    def logs(self, record, *, connected, start, **kwargs):
        self.require_running(record, start)
        if connected:
            connected()
        status = self.gateway(record, self.power(record))
        print(f"Demo logs · {record.name}")
        print(status.detail)
        if status.gateway == "healthy":
            print("Gateway listening on 127.0.0.1:18789\nHealth check passed")
        return 0

    def plan(self, inventory, record):
        from asb.hetzner_delete import HetznerDeletionPlan

        args = (inventory.root, record.id, record.name, record.inventory_id)
        if record.hetzner:
            return HetznerDeletionPlan(
                *args,
                inventory.root / ".asb" / "hetzner" / record.id,
                record.provider_id,
                record.hetzner.firewall_id,
                "running",
                True,
                (),
            )
        return machine.DeletionPlan(
            *args, DOCKER, record.provider_id, record.provider_id, self.power(record)
        )

    def delete(self, _inventory, plan):
        from asb.deletion_approval import approved_record, verify_impact

        with approved_record(self.inventory, plan) as record:
            verify_impact(plan, self.plan(self.inventory, record))
            record.report_path.unlink(missing_ok=True)
            record.path.unlink()
            self.gateways.pop(record.id, None)
            self.stopped.discard(record.id)

    def bind(self):
        # Only the standalone demo process imports the CLI with these providers.
        theme.heading = demo_heading
        from asb import (
            hetzner_cli,
            hetzner_picker,
            machine_cli,
            machine_dashboard,
            openclaw_cli,
            openclaw_picker,
            status_report,
        )
        from asb.create_runtime import HetznerPreparation
        from asb.ip_location import IpLocation
        from asb.local_model import LocalModelStatus

        machine_cli.preflight_hetzner = lambda **kw: HetznerPreparation("demo", OFFERS)
        hetzner_cli._BILLING_NOTICE = "Offline simulation · No charges"
        hetzner_cli.load_catalog = lambda token: OFFERS
        hetzner_cli._operator_keys = lambda name, path: [KEY]
        hetzner_picker.lookup_ip_location = lambda: IpLocation(
            "Demo Berlin", (13.4, 52.5)
        )
        hetzner_cli.purchase_hetzner = (
            lambda inv, name, token, offer, key, net, progress: self.create(
                name, progress, offer=offer, network=net
            )
        )
        machine_cli.docker_target = lambda: DOCKER
        machine_cli.create_machine = lambda inv, name, target, progress: self.create(
            name, progress
        )
        machine_cli.resume_machine = lambda inv, record, progress, **kw: self.setup(
            record, progress
        )
        machine_cli.verify_hetzner_login = lambda *a, **kw: None
        machine_cli.machine_shell = self.shell
        machine_cli.plan_record_deletion = self.plan
        machine_cli.plan_deletion = lambda inv, uid, **kw: self.plan(
            inv, inv.resolve(uid, **kw)
        )
        machine_cli.delete_machine = self.delete
        machine_dashboard.observe_hetzner_visit = self.visit
        for module in (machine_dashboard, machine_cli, openclaw_cli, openclaw_picker):
            module.observe_machine = self.power
        for module in (machine_dashboard, status_report, openclaw_picker):
            module.gateway_status = self.gateway

        status_report.observe_status = lambda r: replace(
            machine.recorded_status(r), state=self.power(r)
        )
        machine_cli.model_status = status_report.model_status = lambda *a: (
            LocalModelStatus("absent", "absent", False)
        )
        machine_cli.doctor_machine = self.diagnose
        machine_cli.collect = self.collect

        openclaw_cli.start_for_install = self.start
        openclaw_cli.openclaw_session = lambda record: record
        openclaw_cli.inspect_release = lambda record, **kw: (
            self.gateway(record).recovery
        )
        openclaw_cli.recheck_installation = lambda inv, record, expected: (
            inv.require_unchanged(record)
        )
        openclaw_picker.suggested_releases = lambda: (["2026.11.12", "2026.11.8"], None)
        openclaw_cli.install_openclaw = self.install
        openclaw_cli.read_logs = self.logs
        openclaw_cli.connect_codex = lambda *a: (
            "Codex sign-in is disabled in this demo."
        )
        openclaw_cli.connect_saved_signal = lambda record, session, *, retry: ""
        openclaw_cli.show_ui = openclaw_cli.open_tui = unavailable
        openclaw_cli.guided_local_model = unavailable
        machine_cli.run_machine_command = unavailable
        machine_cli._signal_link = unavailable


def unavailable(*args, **kwargs):
    raise machine.MachineError(
        "External apps, downloads and sign-in are disabled in this demo."
    )


def main():
    parser = argparse.ArgumentParser(prog="scripts/demo", description=__doc__)
    parser.add_argument(
        "start", choices=("home", "create", "resume", "m"), nargs="?", default="home"
    )
    args = parser.parse_args()
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.error("Open this demo in a terminal.")
    sys.addaudithook(offline)
    with TemporaryDirectory(prefix="asb-demo-") as directory, chdir(directory):
        root = Path.cwd()
        env = {
            k: os.environ[k]
            for k in ("TERM", "COLORTERM", "NO_COLOR", "LANG", "ASB_MOUSE")
            if k in os.environ
        }
        os.environ.clear()
        os.environ.update(env, HOME=str(root), PATH="", TMPDIR=str(root))
        # Inventory discovery walks up to the nearest machines directory.
        (root / ".asb" / "machines").mkdir(parents=True)
        demo = Demo(root)
        demo.bind()
        from asb.cli import app

        print("ASB demo · Offline simulation · No provisioning or charges.")
        print("Choices last until exit. Command shortcuts are examples only.\n")
        app(args=[] if args.start == "home" else [args.start], prog_name="demo")


if __name__ == "__main__":
    main()
