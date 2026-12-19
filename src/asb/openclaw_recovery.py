"""Host policy for choosing an OpenClaw release from verified guest evidence."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from asb._guest_openclaw import InstallState
from asb.openclaw_releases import TAGS

if TYPE_CHECKING:
    from asb.openclaw import OpenClawStatus


type RuntimeCondition = Literal[
    "busy", "interrupted", "absent", "healthy", "unhealthy", "unknown"
]


@dataclass(frozen=True)
class RecoveryAssessment:
    """Only evidence that affects the next action, excluding diagnostic prose."""

    condition: RuntimeCondition
    installation: InstallState = field(default_factory=InstallState)

    @property
    def recoverable(self) -> bool:
        return self.action in ("resume", "restore")

    @property
    def can_change_release(self) -> bool:
        return self.condition == "interrupted" and bool(self.installation.requested)

    @property
    def action(self) -> Literal["resume", "restore", "install"] | None:
        if self.condition == "interrupted":
            return "resume"
        if self.condition == "unhealthy":
            return "restore"
        if self.condition == "absent":
            return "install"
        return None


def assess_recovery(runtime: "OpenClawStatus") -> RecoveryAssessment:
    if runtime.busy:
        return RecoveryAssessment("busy")
    if runtime.interrupted:
        return RecoveryAssessment("interrupted", runtime.interrupted)
    if runtime.installed is False:
        return RecoveryAssessment("absent")
    if runtime.version and runtime.gateway in ("healthy", "unhealthy"):
        return RecoveryAssessment(
            runtime.gateway, InstallState(version=runtime.version)
        )
    return RecoveryAssessment("unknown")


@dataclass(frozen=True)
class ReleaseChoice:
    version: str | None
    resolved_tag: bool = False
    conflicts_with: str | None = None


def select_release(
    state: InstallState, supplied: str | None, lookup: Callable[[str], str]
) -> ReleaseChoice:
    """Only an unfinished installation can accept a corrected release."""
    if supplied in TAGS:
        if state.requested:
            return ReleaseChoice(state.requested)
        version = lookup(supplied)
    else:
        version = supplied or state.version or state.requested
    return ReleaseChoice(
        version,
        resolved_tag=supplied in TAGS,
        conflicts_with=state.version if state.version != version else None,
    )
