"""Connect the machine's native ChatGPT login to its managed OpenClaw agent."""

import copy
import fcntl
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import _guest_openclaw as gateway
from _guest_model_config import (
    ModelError,
    default_agent,
    read_config,
    replace_config,
    selected_model,
)


def signed_in() -> bool:
    executable = Path.home() / ".local/bin/codex"
    try:
        result = subprocess.run(
            (executable if executable.exists() else "codex", "login", "status"),
            capture_output=True,
            text=True,
            timeout=15,
        )
    except FileNotFoundError:
        return False
    return (
        result.returncode == 0
        and "Logged in using ChatGPT" in (result.stdout + result.stderr).splitlines()
    )


def has_api_credentials(workload: gateway.Workload, agent: str) -> bool:
    status = json.loads(
        gateway._run(
            workload.launcher,
            "models",
            "status",
            "--agent",
            agent,
            "--json",
            timeout=60,
        )
    )
    return any(
        p.get("provider") == "openai"
        and (p["profiles"]["apiKey"] or p.get("env") or p.get("modelsJson"))
        for p in status["auth"]["providers"]
    )


def available_models(
    workload: gateway.Workload, agent: str
) -> Iterator[tuple[str, bool]]:
    output = gateway._run(
        workload.launcher,
        "gateway",
        "call",
        "models.list",
        "--json",
        "--params",
        json.dumps({"agentId": agent}),
        "--timeout",
        "40000",
        timeout=60,
    )
    for row in json.loads(output)["models"]:
        if (
            row.get("provider") == "openai"
            and row.get("available") is True
            and row.get("manualSelectionAllowed", True) is True
            and (row.get("agentRuntime") or {}).get("id") == "codex"
            and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", row["id"])
        ):
            yield "openai/" + row["id"], row.get("recommended") is True


def enable_plugin(workload: gateway.Workload, config: dict) -> None:
    launcher = workload.launcher
    plugins = json.loads(
        gateway._run(launcher, "plugins", "list", "--json", timeout=60)
    )
    matches = [p for p in plugins["plugins"] if p["id"] == "codex"]
    if read_config() != config:
        raise ModelError
    if not matches:
        node_bin = workload.runtime / "tools/node/bin"
        gateway._run(
            launcher,
            "plugins",
            "install",
            "@openclaw/codex",
            "--accept-capabilities",
            env={
                **os.environ,
                "PATH": f"{node_bin}:/usr/local/bin:/usr/bin:/bin",
            },
            stdin=subprocess.DEVNULL,
            timeout=600,
        )
    else:
        (plugin,) = matches
        if (
            plugin.get("origin") != "bundled"
            and plugin.get("trustedOfficialInstall") is not True
        ):
            raise ModelError
        if not plugin["enabled"]:
            gateway._run(launcher, "plugins", "enable", "codex", timeout=90)


def select_model(
    workload: gateway.Workload, config: dict, agent: str, model: str
) -> None:
    updated = copy.deepcopy(config)
    agents = updated.setdefault("agents", {})
    target = (
        default_agent(updated)
        if len(agents.get("list", [])) > 1
        else agents.setdefault("defaults", {})
    )
    target.setdefault("model", {})["primary"] = model
    replace_config(config, updated)
    try:
        gateway._run(workload.launcher, "config", "validate", timeout=45)
        roster = gateway._run(
            workload.launcher, "gateway", "call", "agents.list", "--json", timeout=45
        )
        (current,) = (
            a for a in json.loads(roster)["agents"] if a["id"] == agent.lower()
        )
        if current["model"]["primary"] != model or model not in dict(
            available_models(workload, agent)
        ):
            raise ModelError
    except Exception:
        # Only undo the primary selection if nobody edited the configuration.
        replace_config(updated, config)
        raise


def connect(workload: gateway.Workload) -> str:
    if not workload.marker.is_file() or not signed_in():
        return "skip"
    lock_path = workload.directory / "install.lock"
    if lock_path.resolve() != lock_path:
        raise ModelError
    with lock_path.open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        workload.preflight()
        if not workload.install_state().version:
            return "skip"
        workload.verify_gateway(workload.service_group())
        config = read_config()
        # Older releases report a built-in fallback in models status even on
        # fresh installations. Only an authored primary blocks initial setup.
        if selected_model(config):
            return "existing"
        agent = default_agent(config)["id"]
        providers = config.get("models", {}).get("providers", {})
        if providers.get("openai") or has_api_credentials(workload, agent):
            return "custom"
        print("plugin", flush=True)
        enable_plugin(workload, config)
        config = read_config()
        if selected_model(config):
            return "existing"
        if not signed_in():
            return "signed-out"
        print("sharing", flush=True)
        gateway._run(
            workload.launcher,
            "config",
            "set",
            "plugins.entries.codex.config.appServer.homeScope",
            "user",
            timeout=90,
        )
        print("discovery", flush=True)
        config = read_config()
        if selected_model(config):
            return "existing"
        if default_agent(config)["id"] != agent:
            raise ModelError
        model = next(
            (
                name
                for name, recommended in available_models(workload, agent)
                if recommended
            ),
            None,
        )
        if not model:
            return "unavailable"
        if not signed_in():
            return "signed-out"
        print("selection", flush=True)
        select_model(workload, config, agent, model)
        return model


if __name__ == "__main__":
    os.umask(0o077)
    try:
        workload = (
            gateway.RunitWorkload() if sys.argv[2] == "docker" else gateway.Workload()
        )
        print(connect(workload))
    except (
        OSError,
        ValueError,
        LookupError,
        TypeError,
        AttributeError,
        subprocess.SubprocessError,
        ModelError,
        gateway.WorkloadError,
    ):
        sys.exit(1)
