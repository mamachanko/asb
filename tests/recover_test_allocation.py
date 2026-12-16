"""Reconcile an interrupted test purchase without starting guest setup."""

import sys
from pathlib import Path

from asb.hetzner import cloud_token
from asb.hetzner_delete import _workspace
from asb.hetzner_provision import _OpenTofu, _reconcile, _verify_purchase_token
from asb.machine import Inventory, MachineError


def recover(project, machine_id):
    inventory = Inventory.discover(project)
    with inventory.locked_record(machine_id, "resume", stable_id_only=True) as record:
        allocation = record.hetzner
        if (
            allocation is None
            or allocation.purchase_state != "applying"
            or allocation.deletion is not None
            or record.provider_id is not None
        ):
            raise MachineError("Expected an interrupted Hetzner test purchase.")
        token = cloud_token()
        _verify_purchase_token(record, token)
        tofu = _OpenTofu(record, token, None)
        _workspace(tofu)
        _reconcile(record, token, tofu, resuming=True)


if __name__ == "__main__":
    try:
        recover(Path(sys.argv[1]), sys.argv[2])
    except MachineError as error:
        sys.exit(str(error))
