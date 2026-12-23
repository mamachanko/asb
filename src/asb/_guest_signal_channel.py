"""Connect a verified Signal device to the managed OpenClaw gateway."""

import copy
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib import request

import _guest_openclaw as gateway
from _guest_model_config import ModelError, enable_plugin, read_config, replace_config

HOME = Path.home()
DATA = Path(os.getenv("XDG_DATA_HOME") or HOME / ".local/share") / "signal-cli/data"
RECEIPT = HOME / ".local/state/asb/signal.json"


def device_state(link):
    receipt = json.loads(RECEIPT.read_text())
    (account,) = json.loads((DATA / "accounts.json").read_text())["accounts"]
    if account["uuid"] != link["account_id"] or not account["path"].isdigit():
        raise ValueError
    state = json.loads((DATA / account["path"]).read_text())
    if (
        not link["account_id"]
        or type(state["deviceId"]) is not int
        or type(receipt.get("device_id")) is not int
        or receipt != dict(link, device_id=state["deviceId"])
        or state["registered"] is not True
        or state["deviceId"] <= 1
        or state["aciAccountData"]["serviceId"] != link["account_id"]
        or state["number"] != account["number"]
    ):
        raise ValueError
    return {"number": state["number"], "deviceId": state["deviceId"]}


def channel_settings(number):
    binary = shutil.which("signal-cli", path=f"{HOME}/.local/bin:{os.environ['PATH']}")
    if not binary:
        raise ValueError
    return dict(
        enabled=True,
        account=number,
        transport=dict(
            kind="managed-native",
            cliPath=binary,
            httpHost="127.0.0.1",
            httpPort=8080,
        ),
    )


def mismatch(channel, settings, aci):
    return (
        channel.get("account", settings["account"]) != settings["account"]
        or channel.get("accountUuid", aci) != aci
    )


def compatible(config, settings, aci):
    channel = config.get("channels", {}).get("signal", {})
    plugins = config.get("plugins", {})
    if (
        plugins.get("enabled") is False
        or "signal" in plugins.get("deny", [])
        or (plugins.get("allow") and "signal" not in plugins["allow"])
        or channel.get("enabled", True) is not True
        or mismatch(channel, settings, aci)
        or channel.get("accounts")
        or channel.get("defaultAccount", "default") != "default"
        or channel.keys()
        & {
            "apiMode",
            "configPath",
            "httpUrl",
            "httpHost",
            "httpPort",
            "cliPath",
            "autoStart",
            "startupTimeoutMs",
            "receiveMode",
            "ignoreStories",
        }
    ):
        return False
    transport = channel.get("transport", {})
    return all(
        key in ("startupTimeoutMs", "ignoreStories", "receiveMode")
        or (key == "cliPath" and value == "signal-cli")
        or (key in settings["transport"] and value == settings["transport"][key])
        for key, value in transport.items()
    )


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def daemon_running(workload, number):
    listeners = gateway._run("/usr/bin/ss", "-H", "-ltnp", "sport = :8080", timeout=5)
    if not listeners:
        return False
    (listener,) = listeners.splitlines()
    (pid,) = re.findall(r"\bpid=([0-9]+)", listener)
    process = Path("/proc") / pid
    if (
        listener.split()[3] != "127.0.0.1:8080"
        or process.stat().st_uid != os.getuid()
        or not workload.owns_process(process, workload.service_group())
    ):
        raise ValueError
    argv = (process / "cmdline").read_text().split("\0")
    expected = [
        "-a",
        number,
        "daemon",
        "--http",
        "127.0.0.1:8080",
        "--no-receive-stdout",
    ]
    if argv[1:7] != expected:
        raise ValueError
    return True


def managed_account(link):
    # A running managed daemon holds the account lock. Never start another
    # signal-cli or query a listener without checking its service and identity.
    if not (HOME / ".openclaw/.asb-managed").is_file():
        return None
    workload = (
        gateway.RunitWorkload() if sys.argv[2] == "docker" else gateway.Workload()
    )
    config = read_config()
    channel = config.get("channels", {}).get("signal", {})
    if not channel.get("account") or not channel.get("transport"):
        return None
    state = device_state(link)
    number = state["number"]
    if not compatible(config, channel_settings(number), link["account_id"]):
        return None
    workload.preflight()
    if not daemon_running(workload, number):
        return None
    body = {"jsonrpc": "2.0", "id": "listDevices", "method": "listDevices"}
    query = request.Request(
        "http://127.0.0.1:8080/api/v1/rpc",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    opener = request.build_opener(request.ProxyHandler({}), NoRedirect())
    with opener.open(query, timeout=15) as response:
        reply = json.load(response)
    if (
        reply["id"] != body["id"]
        or reply["jsonrpc"] != "2.0"
        or not any(
            device["id"] == state["deviceId"] and device["name"] == link["device_name"]
            for device in reply["result"]
        )
    ):
        raise ValueError
    return {"number": number, "aci": link["account_id"]}


def connected(workload):
    report = json.loads(
        gateway._run(
            workload.launcher, "channels", "status", "--probe", "--json", timeout=45
        )
    )
    rows = report.get("channelAccounts", {}).get("signal", [])
    if len(rows) != 1:
        return False
    row = rows[0]
    return (
        row["accountId"] == "default"
        and row["baseUrl"] == "http://127.0.0.1:8080"
        and all(
            row.get(field) is True
            for field in ("configured", "enabled", "running", "connected")
        )
        and row["probe"]["ok"] is True
    )


def connect(workload, link):
    if link is None:
        index = DATA / "accounts.json"
        if RECEIPT.exists() or (
            index.exists() and json.loads(index.read_text())["accounts"]
        ):
            return "manual"
        return "skip"
    if not workload.marker.is_file():
        return "absent"
    lock_path = workload.directory / "install.lock"
    if lock_path.resolve() != lock_path:
        raise ValueError
    with lock_path.open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        workload.preflight()
        if not workload.install_state().version:
            return "absent"
        workload.verify_gateway(workload.service_group())
        device = device_state(link)
        settings = channel_settings(device["number"])
        original = read_config()
        if mismatch(
            original.get("channels", {}).get("signal", {}), settings, link["account_id"]
        ):
            return "mismatch"
        if not compatible(original, settings, link["account_id"]):
            return "custom"
        try:
            daemon_running(workload, device["number"])
        except (OSError, ValueError):
            return "occupied"
        try:
            enable_plugin(workload, original, "signal")
        except (OSError, ModelError, gateway.WorkloadError, subprocess.SubprocessError):
            return "plugin"
        try:
            if device_state(link) != device:
                return "changed"
        except (OSError, ValueError, LookupError, TypeError):
            return "changed"
        before = read_config()
        if not compatible(before, settings, link["account_id"]):
            return "custom"
        after = copy.deepcopy(before)
        channel = after.setdefault("channels", {}).setdefault("signal", {})
        channel.setdefault("enabled", True)
        channel.setdefault("account", settings["account"])
        transport = channel.setdefault("transport", {})
        for key, value in settings["transport"].items():
            transport.setdefault(key, value)
        if after != before:
            replace_config(before, after)
            try:
                gateway._run(workload.launcher, "config", "validate", timeout=45)
            except (OSError, gateway.WorkloadError, subprocess.SubprocessError):
                replace_config(after, before)
                raise
        # OpenClaw reloads the file asynchronously. A daemon probe can pass
        # while the channel is still waiting for its event stream.
        deadline = time.monotonic() + 35
        while True:
            if connected(workload) and daemon_running(workload, settings["account"]):
                return "connected"
            if time.monotonic() >= deadline:
                return "failed"
            time.sleep(1)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        workload = (
            gateway.RunitWorkload() if sys.argv[2] == "docker" else gateway.Workload()
        )
        print(connect(workload, json.loads(sys.argv[3])))
    except (
        OSError,
        TypeError,
        LookupError,
        AttributeError,
        ValueError,
        ModelError,
        gateway.WorkloadError,
        subprocess.SubprocessError,
    ):
        sys.exit(1)
