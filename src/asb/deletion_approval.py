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
    SelectionChanged,
    _lock,
    _verify_inventory,
)

if TYPE_CHECKING:
    from asb.hetzner_delete import HetznerDeletionPlan


def recheck_deletion_target(
    inventory: Inventory, chosen: MachineRecord
) -> MachineRecord:
    """Keep the identity and name shown when the operator selected the machine."""
    current = inventory.recheck(chosen)
    if current.name != chosen.name:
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
    path = inventory.record_path(plan.machine_id)
    with _lock(path.with_suffix(".lock"), f"delete {plan.name}"):
        _verify_inventory(inventory, plan.inventory_id)
        record = next(
            (r for r in inventory.records(errors=[]) if r.id == plan.machine_id), None
        )
        if record is None:
            raise MachineError(
                "Machine record disappeared. Preview and confirm deletion again."
            )
        if (
            record.inventory_id != plan.inventory_id
            or record.name != plan.name
            or not _matches_provider(record, plan)
        ):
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
    raise MachineError(f"{resource} changed. Preview and confirm deletion again.")
