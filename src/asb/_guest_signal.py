"""Standalone Signal setup, run as the guest agent."""

import json
import os
import re
import select
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HOME = Path.home()
DATA = Path(os.getenv("XDG_DATA_HOME") or HOME / ".local/share") / "signal-cli/data"
RECEIPT = HOME / ".local/state/asb/signal.json"


def rpc(process, method, **params):
    request = {"jsonrpc": "2.0", "id": method, "method": method}
    if params:
        request["params"] = params
    print(json.dumps(request), file=process.stdin, flush=True)
    timeout = 165 if method == "finishLink" else 40
    ready, _, _ = select.select([process.stdout, sys.stdin], [], [], timeout)
    if not ready or sys.stdin in ready:
        process.terminate()
        raise TimeoutError
    reply = json.loads(process.stdout.readline())
    if reply.get("jsonrpc") != "2.0" or reply.get("id") != method:
        raise ValueError
    return reply["result"]


def account_files():
    try:
        return json.loads((DATA / "accounts.json").read_text())["accounts"]
    except FileNotFoundError:
        return []


def verified_device(process, account, link):
    # JSON listDevices omits the "this device" flag. Match the guest's own
    # device ID to the live listing without exporting any account files.
    number = account["number"]
    aci = link["account_id"]
    if account["aci"] != aci or not number:
        return False
    entries = account_files()
    if len(entries) != 1:
        return False
    entry = entries[0]
    if entry["uuid"] != aci or not re.fullmatch("[0-9]+", entry["path"]):
        return False
    state = json.loads((DATA / entry["path"]).read_text())
    return (
        state["registered"] is True
        and state["number"] == number
        and state["aciAccountData"]["serviceId"] == aci
        and state["deviceId"] > 1
        and any(
            device["id"] == state["deviceId"] and device["name"] == link["device_name"]
            for device in rpc(process, "listDevices", account=number)
        )
    )


def setup(process, link, mode):
    accounts = rpc(process, "listAccounts")
    if not isinstance(accounts, list):
        raise ValueError
    if mode == "reuse":
        if len(accounts) != 1 or not RECEIPT.is_file():
            return "manual"
        account = accounts[0]
        if link["account_id"] is None:
            link["account_id"] = account["aci"]
        if json.loads(RECEIPT.read_text()) != link:
            return "manual"
    else:
        if accounts or account_files() or RECEIPT.exists():
            return "manual"
        if mode == "check":
            return "terminal"
        uri = rpc(process, "startLink")["deviceLinkUri"]
        query = parse_qs(urlsplit(uri).query)
        if (
            not uri.startswith("sgnl://linkdevice?")
            or len(uri) > 1024
            or not uri.isprintable()
            or len(query.get("uuid", [])) != 1
            or len(query.get("pub_key", [])) != 1
        ):
            raise ValueError
        print(uri, flush=True)
        account = rpc(
            process, "finishLink", deviceLinkUri=uri, deviceName=link["device_name"]
        )
        link["account_id"] = str(uuid.UUID(account["aci"]))
    if not verified_device(process, account, link):
        return "manual"
    if mode == "link":
        RECEIPT.parent.mkdir(parents=True, exist_ok=True)
        pending = RECEIPT.with_suffix(".tmp")
        pending.write_text(json.dumps(link))
        pending.replace(RECEIPT)
    return link["account_id"]


def main():
    os.environ["PATH"] = f"{HOME}/.local/bin:{os.environ['PATH']}"
    with subprocess.Popen(
        ["signal-cli", "jsonRpc", "--receive-mode=manual"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    ) as process:
        try:
            print(setup(process, json.loads(sys.argv[-2]), sys.argv[-1]))
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()


try:
    main()
except (OSError, KeyError, TypeError, AttributeError, ValueError):
    sys.exit(1)
