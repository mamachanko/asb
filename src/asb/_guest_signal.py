"""Standalone Signal setup, run as the guest agent."""

import fcntl
import json
import os
import re
import select
import subprocess
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HOME = Path.home()
DATA = Path(os.getenv("XDG_DATA_HOME") or HOME / ".local/share") / "signal-cli/data"
RECEIPT = HOME / ".local/state/asb/signal.json"


def read_reply(process, method):
    deadline = time.monotonic() + (165 if method == "finishLink" else 40)
    readers = [process.stdout, sys.stdin]
    data = bytearray()
    while len(data) < 1024 * 1024:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        ready, _, _ = select.select(readers, [], [], remaining)
        if sys.stdin in ready:
            # Approval can race EOF. Give finishLink a bounded chance to
            # return, including when a partial reply has already arrived.
            if method != "finishLink":
                break
            readers.remove(sys.stdin)
            deadline = min(deadline, time.monotonic() + 2)
        if process.stdout in ready:
            chunk = os.read(process.stdout.fileno(), 8192)
            if not chunk:
                raise ValueError
            data.extend(chunk)
            if b"\n" in chunk:
                return json.loads(data)
    process.terminate()
    raise TimeoutError


def rpc(process, method, **params):
    request = {"jsonrpc": "2.0", "id": method, "method": method}
    if params:
        request["params"] = params
    print(json.dumps(request), file=process.stdin, flush=True)
    reply = read_reply(process, method)
    if reply.get("jsonrpc") != "2.0" or reply.get("id") != method:
        raise ValueError
    if method == "finishLink" and "error" in reply:
        error = reply["error"]
        if (
            error["code"] == -1
            and error["message"] == "Link request timed out, please try again."
        ):
            return "expired"
        if error["code"] == -3 and error["message"] == (
            "Link request error: Account has reached its "
            "linked device limit (IOException)"
        ):
            return "limit"
    return reply["result"]


def account_files():
    try:
        return json.loads((DATA / "accounts.json").read_text())["accounts"]
    except FileNotFoundError:
        return []


def account_state():
    entries = account_files()
    if len(entries) != 1:
        return None
    entry = entries[0]
    if not re.fullmatch("[0-9]+", entry["path"]):
        return None
    state = json.loads((DATA / entry["path"]).read_text())
    if (
        entry["uuid"] != state["aciAccountData"]["serviceId"]
        or type(state["deviceId"]) is not int
        or state["deviceId"] <= 1
    ):
        return None
    return state


def verified_device(process, account, link):
    # JSON listDevices omits the "this device" flag. Match the guest's own
    # device ID to the live listing without exporting any account files.
    number = account["number"]
    aci = link["account_id"]
    state = account_state()
    if not state or not number:
        return "uncertain"
    if (
        account["aci"] != aci
        or state["number"] != number
        or state["aciAccountData"]["serviceId"] != aci
    ):
        return "mismatch"
    if state["registered"] is not True:
        return "uncertain"
    for device in rpc(process, "listDevices", account=number):
        if (
            type(device["id"]) is int
            and device["id"] == state["deviceId"]
            and device["name"] == link["device_name"]
        ):
            return aci
    return "uncertain"


def save_receipt(receipt):
    RECEIPT.parent.mkdir(parents=True, exist_ok=True)
    pending = RECEIPT.with_suffix(".tmp")
    pending.write_text(json.dumps(receipt))
    pending.replace(RECEIPT)


def setup(process, link, mode):
    accounts = rpc(process, "listAccounts")
    if not isinstance(accounts, list):
        raise ValueError
    if link["account_id"]:
        if len(accounts) != 1:
            return "uncertain"
        account = accounts[0]
    else:
        if accounts or account_files():
            return "uncertain" if mode in ("retry", "reuse") else "manual"
        if mode in ("check", "reuse"):
            return "terminal"
        uri = rpc(process, "startLink")["deviceLinkUri"]
        query = parse_qs(urlsplit(uri).query)
        if (
            not uri.startswith("sgnl://linkdevice?")
            or len(uri.encode()) > 1024
            or not uri.isprintable()
            or len(query.get("uuid", [])) != 1
            or len(query.get("pub_key", [])) != 1
        ):
            raise ValueError
        save_receipt(dict(link, status="pending"))
        print(uri, flush=True)
        account = rpc(
            process, "finishLink", deviceLinkUri=uri, deviceName=link["device_name"]
        )
        if account in ("expired", "limit"):
            save_receipt(dict(link, status="expired"))
            return account
        link["account_id"] = str(uuid.UUID(account["aci"]))
        state = account_state()
        if not state:
            return "uncertain"
        save_receipt(dict(link, device_id=state["deviceId"]))
    return verified_device(process, account, link)


def main(lock, link, mode):
    os.environ["PATH"] = f"{HOME}/.local/bin:{os.environ['PATH']}"
    receipt = json.loads(RECEIPT.read_text()) if RECEIPT.exists() else None
    if mode in ("reuse", "retry"):
        if not receipt:
            return "uncertain"
        if link["account_id"] is None:
            link["account_id"] = receipt["account_id"]
        if link["account_id"]:
            state = account_state()
            if (
                not state
                or type(receipt.get("device_id")) is not int
                or receipt != dict(link, device_id=state["deviceId"])
            ):
                return "uncertain"
            if state["registered"] is False:
                return "revoked"
            if channel := sys.modules.get("_guest_signal_channel"):
                account = channel.managed_account(link)
                if account is not None:
                    return (
                        account["aci"]
                        if account["aci"] == link["account_id"]
                        else "mismatch"
                    )
        elif receipt != dict(link, status="expired"):
            return "uncertain"
    elif RECEIPT.exists():
        return "manual"
    with subprocess.Popen(
        ["signal-cli", "jsonRpc", "--receive-mode=manual"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        pass_fds=(lock.fileno(),),
        text=True,
    ) as process:
        try:
            return setup(process, link, mode)
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()


try:
    RECEIPT.parent.mkdir(parents=True, exist_ok=True)
    with RECEIPT.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("busy")
        else:
            print(main(lock, json.loads(sys.argv[-2]), sys.argv[-1]))
except (OSError, KeyError, TypeError, AttributeError, ValueError):
    sys.exit(1)
