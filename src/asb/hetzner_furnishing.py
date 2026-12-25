"""Install and observe the agent's login environment on a verified Ubuntu guest."""

import hashlib
import json
import shlex
import subprocess
from collections.abc import Callable
from importlib.resources import files

from asb.hetzner_first_boot import AdminSSH
from asb.hetzner_guest import GuestSSHError
from asb.machine import HETZNER_BASELINE, ReadinessCheck, SetupProgress
from asb.setup_output import package_progress, scrub_setup_detail

_NAME = "Agent environment"
ReleaseAsset = tuple[str, str, str, tuple[str, str], tuple[str, str]]
_ASSETS = {
    "nvim": (
        # renovate: datasource=github-releases depName=neovim/neovim
        "0.12.6",
        "neovim/neovim/releases/download/v0.12.6/nvim-linux-{arch}.tar.gz",
        "bin/nvim",
        ("x86_64", "arm64"),
        (
            "474430d53e6264f6d6dd18db42d6dc9df3a1b56ca9e88a325bbf860e1a811d87",
            "8f1f64a0bdb97247034038c3823c6cbad5bdf9ecd5751b85494b71c3ee04c815",
        ),
    ),
    "tree-sitter": (
        # renovate: datasource=github-releases depName=tree-sitter/tree-sitter
        "0.26.9",
        "tree-sitter/tree-sitter/releases/download/v0.26.9/tree-sitter-linux-{arch}.gz",
        "tree-sitter",
        ("x64", "arm64"),
        (
            "9ce82137caa65864e7ca8b869fd391cef88c9bd2a01c4371b9c4dd26c2585efb",
            "c8feeb32115958cb44442ca4d68f6d66cf7605dbd65681e62342181ebdd6db3b",
        ),
    ),
    "yq": (
        # renovate: datasource=github-releases depName=mikefarah/yq
        "4.55.1",
        "mikefarah/yq/releases/download/v4.55.1/yq_linux_{arch}",
        "yq",
        ("amd64", "arm64"),
        (
            "6e92be74575f4a03255b0aff9f7fcba37071a26c955387d4f62ca21ed4e190e9",
            "69d0349df0e6b6bcedc7261d4672c09169505fbbbce277e4a20dcec8ee7580e9",
        ),
    ),
    "wt": (
        # renovate: datasource=github-releases depName=max-sixty/worktrunk
        "0.83.0",
        "max-sixty/worktrunk/releases/download/v0.83.0/worktrunk-{arch}"
        "-unknown-linux-musl.tar.xz",
        "wt",
        ("x86_64", "aarch64"),
        (
            "e0dd5e5eb365890ddc7b255183c227e441fbb7da04cab5b72e54fa80fd21818b",
            "92c68827a18b037c608b7728bcf7ce1d594771ac814bec7412a35129f276d4ae",
        ),
    ),
    "codex": (
        # renovate: datasource=github-releases depName=openai/codex
        "0.172.0",
        "openai/codex/releases/download/rust-v0.172.0/codex-package-{arch}"
        "-unknown-linux-musl.tar.gz",
        "bin/codex",
        ("x86_64", "aarch64"),
        (
            "63e3b00065ed7f62166d0522e17f663cb866a31d80d03e63365482ed34a1d991",
            "faf17b8071927f33346a805dc8cb45de4e08c0d75cf0e5e68cecddca28b8861e",
        ),
    ),
}
_SIGNAL_CLI_ASSET: ReleaseAsset = (
    "0.14.11+2",
    "https://media.projektzentrisch.de/temp/signal-cli/signal-cli01411+2_ubuntu2004_{arch}.gz",
    "signal-cli",
    ("amd64", "arm64"),
    (
        "ccd40a8439c4ec636d990d07872f7b8c01e3a5a420cf9d0edbb375af94b4b4e6",
        "4f9f96e2181f1d7404231c310dd6037aba2bba9b2abff9814dbbf654fea5bc2e",
    ),
)

_CONFIG = {
    "bashrc": ".config/asb/bashrc",
    "tmux.conf": ".tmux.conf",
    "nvim/init.lua": ".config/nvim/init.lua",
    "nvim/lazy-lock.json": ".config/nvim/lazy-lock.json",
    "nvim/LICENSE": ".config/nvim/ASB-LICENSE",
}
_ADMIN_INSTALL = r"""
set -eu
cd /
set -- bash-completion build-essential ca-certificates curl direnv fd-find gh \
    git git-delta jq kitty-terminfo ripgrep tmux unzip xz-utils
for package in "$@"; do
    if [ "$(/usr/bin/dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null)" \
         != installed ]; then
        export DEBIAN_FRONTEND=noninteractive
        /usr/bin/apt-get -o Acquire::Retries=3 -o APT::Update::Error-Mode=any update
        /usr/bin/apt-get -o Acquire::Retries=3 -o DPkg::Lock::Timeout=300 \
            install -y --no-install-recommends "$@"
        break
    fi
done
"""


def _resource(name: str) -> str:
    return files("asb").joinpath("furnishing", name).read_text(encoding="utf-8")


def _admin_command() -> str:
    # The transient service keeps APT running after SSH disconnects. The APT daily
    # lock serializes reconnects and scheduled updates before checking package state.
    command = shlex.join(
        [
            "/usr/bin/flock",
            "-w",
            "300",
            "/var/lib/apt/daily_lock",
            "/bin/sh",
            "-c",
            _ADMIN_INSTALL,
        ]
    )
    return (
        'unit="asb-agent-dependencies-$(cat /proc/sys/kernel/random/uuid)"\n'
        "sudo -n /usr/bin/journalctl --no-pager --follow --lines=0 "
        '--output=cat --unit="$unit" &\n'
        "journal=$!\n"
        """trap 'kill "$journal" 2>/dev/null || true' EXIT\n"""
        'sudo -n /usr/bin/systemd-run --wait --quiet --collect --unit="$unit" '
        f"{command} || {{\n"
        '    sudo -n /usr/bin/journalctl --no-pager -u "$unit" -n 8 >&2\n'
        "    exit 1\n"
        "}"
    )


def _agent_command(assets: dict[str, ReleaseAsset]) -> str:
    lines = [_resource("install.sh"), 'case "$(uname -m)" in']
    for index, machine in enumerate(("x86_64", "aarch64")):
        lines.append(f"{machine})")
        for tool, (version, template, entrypoint, arches, digests) in assets.items():
            url = template.format(arch=arches[index])
            if not url.startswith("https://"):
                url = "https://github.com/" + url
            arguments = [tool, version, url, digests[index], entrypoint]
            lines.append(shlex.join(["install_tool", *arguments]))
        lines.append(";;")
    lines.extend(['*) echo "Unsupported guest architecture." >&2; exit 1 ;;', "esac"])
    for source, target in _CONFIG.items():
        lines.append(f"write_config \"$HOME/{target}\" <<'ASB_CONFIG_EOF'")
        lines.extend([_resource(source).rstrip("\n"), "ASB_CONFIG_EOF"])
    plugins = json.loads(_resource("nvim/plugins.json"))
    lock = json.loads(_resource("nvim/lazy-lock.json"))
    for name, plugin in plugins.items():
        lines.append(
            shlex.join(
                ["install_plugin", name, plugin["repository"], lock[name]["commit"]]
            )
        )
    lines.append("enable_config")
    return shlex.join(["/bin/bash", "-c", "\n".join(lines)])


def _detail(result: subprocess.CompletedProcess[str]) -> str:
    login_noise = (
        "bash: cannot set terminal process group",
        "bash: no job control in this shell",
        "logout",
    )
    lines = [
        line for line in result.stderr.splitlines() if not line.startswith(login_noise)
    ]
    detail = scrub_setup_detail("\n".join(lines))
    return " ".join(detail.splitlines())[:500] or f"Exit status {result.returncode}."


def observe_agent(run: AdminSSH, *, baseline: str) -> ReadinessCheck:
    """Check the current environment through a fresh interactive Bash login."""
    lock_digest = hashlib.sha256(_resource("nvim/lazy-lock.json").encode()).hexdigest()
    signal_cli_version = (
        _SIGNAL_CLI_ASSET[0].partition("+")[0] if baseline == HETZNER_BASELINE else ""
    )
    command = shlex.join(
        [
            "/bin/bash",
            "--login",
            "-ic",
            _resource("verify.sh"),
            "asb",
            lock_digest,
            signal_cli_version,
        ]
    )
    result = run("agent", command, timeout=30)
    if result.returncode:
        return ReadinessCheck(_NAME, False, _detail(result))
    return ReadinessCheck(_NAME, True, "Verified in a fresh agent login.")


def _agent_progress_messages(assets: dict[str, ReleaseAsset]) -> set[str]:
    tools = {f"{tool} {pin[0]}" for tool, pin in assets.items()}
    messages = {f"Installing {tool}." for tool in tools}
    messages.update(f"{tool} installed." for tool in tools)
    plugins = json.loads(_resource("nvim/plugins.json"))
    messages.update(f"Restoring locked plugin {name}." for name in plugins)
    return messages


def _observe_furnishing(run: AdminSSH, baseline: str) -> ReadinessCheck:
    try:
        return observe_agent(run, baseline=baseline)
    except GuestSSHError as error:
        return ReadinessCheck(_NAME, None, str(error))


def furnish_agent(
    run: AdminSSH,
    progress: SetupProgress | None = None,
    *,
    baseline: str,
    after_dependencies: Callable[[], None] | None = None,
) -> ReadinessCheck:
    """Furnish an independently verified host. Completed steps can be reused."""
    if progress is not None:
        progress.step("Checking agent login")
    current = _observe_furnishing(run, baseline)
    if current.passed is not False:
        return current

    assets = (
        _ASSETS | {"signal-cli": _SIGNAL_CLI_ASSET}
        if baseline == HETZNER_BASELINE
        else _ASSETS
    )
    messages = _agent_progress_messages(assets) if progress is not None else set()

    def report(line: str) -> None:
        assert progress is not None
        line = line.strip()
        detail = line if line in messages else package_progress(line)
        if detail is not None:
            progress.output(detail)

    for label, user, command, timeout in (
        ("system dependencies", "admin", _admin_command(), 900),
        ("agent tools and configuration", "agent", _agent_command(assets), 1200),
    ):
        step = f"Installing {label}"
        if progress is not None:
            progress.step(step)
        options = {"output": report} if progress is not None else {}
        try:
            result = run(user, command, timeout=timeout, **options)
        except GuestSSHError as error:
            return ReadinessCheck(_NAME, None, f"{step}: {error}")
        if result.returncode:
            return ReadinessCheck(_NAME, False, f"{step}: {_detail(result)}")
        if progress is not None:
            progress.verified(f"{label.capitalize()} installed")
        if user == "admin" and after_dependencies is not None:
            after_dependencies()

    if progress is not None:
        progress.step("Verifying a fresh agent login")
    return _observe_furnishing(run, baseline)
