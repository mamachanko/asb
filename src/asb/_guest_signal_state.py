"""Shared account and receipt checks for Signal setup and managed channels."""

import json
import os
import re
from pathlib import Path

HOME = Path.home()
DATA = Path(os.getenv("XDG_DATA_HOME") or HOME / ".local/share") / "signal-cli/data"
RECEIPT = HOME / ".local/state/asb/signal.json"


def account_entries():
    try:
        return json.loads((DATA / "accounts.json").read_text())["accounts"]
    except FileNotFoundError:
        return None


def has_account_data():
    entries = account_entries()
    if entries is not None:
        return entries != []
    # Without an index signal-cli imports legacy phone-number files on startup.
    # Treat any unindexed file as ambiguous rather than guessing its format.
    try:
        return any(path.is_file() for path in DATA.iterdir())
    except FileNotFoundError:
        return False


def account_state():
    entries = account_entries()
    if not entries or len(entries) != 1:
        return None
    entry = entries[0]
    if not re.fullmatch("[0-9]+", entry["path"]):
        return None
    state = json.loads((DATA / entry["path"]).read_text())
    if (
        entry["uuid"] != state["aciAccountData"]["serviceId"]
        or entry["number"] != state["number"]
        or type(state["deviceId"]) is not int
        or state["deviceId"] <= 1
    ):
        return None
    return state


def device_state(link, *, allow_revoked=False):
    receipt = json.loads(RECEIPT.read_text())
    state = account_state()
    if (
        not state
        or not link["account_id"]
        or not state["number"]
        or type(receipt.get("device_id")) is not int
        or receipt != dict(link, device_id=state["deviceId"])
        or state["aciAccountData"]["serviceId"] != link["account_id"]
        or type(state["registered"]) is not bool
        or (not allow_revoked and not state["registered"])
    ):
        raise ValueError
    return {key: state[key] for key in ("number", "deviceId", "registered")}


def live_device(devices, state, link):
    # JSON listDevices omits the "this device" flag. Match the guest's own
    # device ID to the live listing without exporting any account files.
    return any(
        type(device["id"]) is int
        and device["id"] == state["deviceId"]
        and device["name"] == link["device_name"]
        for device in devices
    )
