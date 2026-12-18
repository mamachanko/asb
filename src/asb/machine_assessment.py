"""Interpret saved Machine progress without probing or changing the guest."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from asb.machine import MachineRecord


type Setup = Literal["pending", "verification", "complete"]


def docker_state_issue(state: str) -> str | None:
    if state not in ("running", "created", "exited"):
        return f"Container state is {state}; resolve it with Docker first."
    return None


@dataclass(frozen=True)
class MachineAssessment:
    setup: Setup
    readiness: str
    checked_at: str | None
    reboot_pending: bool
    detail: str | None

    @property
    def complete(self) -> bool:
        return self.setup == "complete"

    @property
    def last_check(self) -> str:
        if not self.checked_at:
            return "Not checked"
        return {"unknown": "Pending", "ready": "Passed", "failed": "Failed"}[
            self.readiness
        ]

    @property
    def setup_label(self) -> str:
        if self.complete:
            return "Completed"
        if self.setup == "verification":
            return "Verify baseline"
        return "Incomplete"

    @property
    def saved_setup(self) -> str:
        if self.complete or not self.detail:
            return self.setup_label
        return self.detail

    def next_action(
        self, state: str
    ) -> Literal["doctor", "resume", "start", "power_on"] | None:
        if self.setup == "verification" and state == "running":
            return "doctor"
        if not self.complete:
            return "resume"
        if self.reboot_pending:
            return "doctor"
        if state == "off":
            return "power_on"
        if state in ("exited", "created"):
            return "start"
        if self.detail:
            return "resume" if self.readiness == "failed" else "doctor"
        if self.readiness == "failed":
            return "doctor"
        return None


def assess(record: "MachineRecord") -> MachineAssessment:
    readiness = record.readiness
    if record.reboot_pending:
        readiness = "unknown"
    elif record.backend == "docker":
        # A later provisioning error can leave the saved check results intact.
        if record.checked_at is None:
            readiness = "unknown"
        elif record.checks:
            passed = all(check.get("passed") is True for check in record.checks)
            readiness = "ready" if passed else "failed"

    setup: Setup
    if record.setup_complete:
        setup = "complete"
        detail = None
        if record.hetzner and (record.error or record.reboot_pending):
            detail = record.setup_detail
    elif record.backend == "docker" and record.step == "baseline":
        setup = "verification"
        detail = (
            record.setup_detail
            if record.error
            else "Baseline installed. Verification pending."
        )
    else:
        setup = "pending"
        detail = record.setup_detail
    return MachineAssessment(
        setup, readiness, record.checked_at, record.reboot_pending, detail
    )
