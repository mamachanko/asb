"""Read the default agent and update a verified guest configuration."""

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import _guest_openclaw as gateway

CONFIG = Path.home() / ".openclaw/openclaw.json"


class ModelError(Exception):
    pass


def _unique(items):
    result = dict(items)
    if len(result) != len(items) or "$include" in result:
        raise ValueError
    return result


def read_config() -> dict:
    try:
        if CONFIG.is_symlink() or not CONFIG.is_file():
            raise ValueError
        return json.loads(CONFIG.read_bytes(), object_pairs_hook=_unique)
    except (OSError, ValueError) as error:
        raise ModelError(
            "OpenClaw configuration is ambiguous or unreadable."
        ) from error


def default_agent(config: dict) -> dict:
    roster = config.get("agents", {})
    if "entries" in roster:
        if "list" in roster:
            raise ValueError
        agents = []
        for name, entry in roster["entries"].items():
            if "id" in entry:
                raise ValueError
            agents.append({**entry, "id": name})
    else:
        agents = roster.get("list", [{"id": "main"}])
    if not isinstance(agents, list) or not agents:
        raise ValueError
    ids = set()
    for agent in agents:
        name = agent.get("id")
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", name)
            or name.lower() in ids
        ):
            raise ValueError
        ids.add(name.lower())
        if not isinstance(agent.get("default", False), bool):
            raise ValueError
    if len(agents) > 1:
        if "entries" in roster or roster.get("ownership") == "explicit":
            raise ValueError
        agents = [agent for agent in agents if agent.get("default")]
    if len(agents) != 1 or agents[0].get("runtime", {}).get("type") == "acp":
        raise ValueError
    return agents[0]


def selected_model(config: dict) -> str | None:
    agent = default_agent(config)
    defaults = config.get("agents", {}).get("defaults", {})
    for source in (agent, defaults):
        model = source.get("model")
        if isinstance(model, dict):
            model = model.get("primary")
        if model is not None:
            if not isinstance(model, str) or not model.strip():
                raise ValueError
            return model.strip()
    return None


def replace_config(before: dict, after: dict) -> None:
    with tempfile.TemporaryDirectory(dir=CONFIG.parent) as temp:
        staged = Path(temp) / CONFIG.name
        staged.write_text(json.dumps(after, indent=2) + "\n")
        if read_config() != before:
            raise ModelError("OpenClaw configuration changed during the update.")
        staged.replace(CONFIG)


def enable_plugin(workload: gateway.Workload, config: dict, name: str) -> None:
    launcher = workload.launcher
    plugins = json.loads(
        gateway._run(launcher, "plugins", "list", "--json", timeout=60)
    )
    matches = [p for p in plugins["plugins"] if p["id"] == name]
    if read_config() != config:
        raise ModelError
    if not matches:
        node_bin = workload.runtime / "tools/node/bin"
        gateway._run(
            launcher,
            "plugins",
            "install",
            f"@openclaw/{name}",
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
            gateway._run(launcher, "plugins", "enable", name, timeout=90)
