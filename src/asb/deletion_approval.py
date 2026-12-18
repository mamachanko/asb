"""Recheck the resources and impact the operator approved for deletion."""

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from typing import TYPE_CHECKING

from asb.machine import (
    DeletionPlan,
    Inventory,
    MachineError,
    MachineRecord,
    QualifiedMachineID,
    SelectionChanged,
)

if TYPE_CHECKING:
    from asb.hetzner_delete import HetznerDeletionPlan


def recheck_deletion_target(
    inventory: Inventory, chosen: MachineRecord
) -> MachineRecord:
    """Keep the identity and name shown when the operator selected the machine."""
    current = inventory.recheck(chosen)
    if current.name != chosen.name or (
        current.hetzner is not None
        and chosen.hetzner is not None
        and (
            current.hetzner.primary_ip_ids != chosen.hetzner.primary_ip_ids
            or current.hetzner.deletion != chosen.hetzner.deletion
        )
    ):
        raise SelectionChanged("Selection changed. Choose a machine again.")
    return current


@contextmanager
def approved_record(
    inventory: Inventory, plan: "DeletionPlan | HetznerDeletionPlan"
) -> Generator[MachineRecord]:
    """Lock the approved ID and read fresh state, including any later checks."""
    if inventory.root != plan.root:
        raise MachineError(
            "Deletion project changed. Preview and confirm deletion again."
        )
    target = QualifiedMachineID(plan.inventory_id, plan.machine_id)
    with inventory.locked_target(target, "delete") as record:
        if record.name != plan.name or not _matches_provider(record, plan):
            raise MachineError(
                "Machine record changed. Preview and confirm deletion again."
            )
        yield record


def _matches_provider(
    record: MachineRecord, plan: "DeletionPlan | HetznerDeletionPlan"
) -> bool:
    if isinstance(plan, DeletionPlan):
        return (
            record.backend == "docker"
            and record.target == plan.target
            and record.provider_id == plan.recorded_id
        )
    return record.backend == "hetzner"


class DeletionImpactChanged(MachineError):
    """The picker can offer a new choice because no deletion has begun."""


def verify_impact(
    approved: "DeletionPlan | HetznerDeletionPlan",
    current: "DeletionPlan | HetznerDeletionPlan",
) -> None:
    """Only an external stop can reduce the work without changing the target."""
    if approved == current:
        return
    if isinstance(approved, DeletionPlan):
        if approved.state == "running" and replace(approved, state="exited") == current:
            return
        resource = "Docker container"
    else:
        if (
            approved.server_state == "running"
            and replace(approved, server_state="off") == current
        ):
            return
        resource = "Hetzner machine"
    raise DeletionImpactChanged(
        f"{resource} changed. Record preserved. Preview and confirm deletion again."
    )
