#!/usr/bin/env python3
"""Refresh files that must change with a Renovate guest dependency update."""

import argparse
import ast
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src/asb"
FURNISHING = PACKAGE / "furnishing"
INSTALLER = PACKAGE / "_guest_openclaw.py"
ASSETS = PACKAGE / "hetzner_furnishing.py"


def assignment(source, name):
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name
            for target in node.targets
        ):
            return ast.literal_eval(node.value)
    raise ValueError(f"{name} assignment is missing")


def download(url):
    request = Request(url, headers={"User-Agent": "asb-renovate"})
    with urlopen(request, timeout=30) as response:
        return response.read()


def release_digests(repository, tag, names):
    release = json.loads(
        download(
            f"https://api.github.com/repos/{repository}/releases/tags/{quote(tag)}"
        )
    )
    assets_url = (
        f"https://api.github.com/repos/{repository}/releases/{release['id']}/assets"
    )
    digests = {}
    for page in range(1, 21):
        assets = json.loads(download(f"{assets_url}?per_page=100&page={page}"))
        for asset in assets:
            digest = asset.get("digest") or ""
            if (
                asset["name"] in names
                and asset["state"] == "uploaded"
                and re.fullmatch(r"sha256:[a-f0-9]{64}", digest)
            ):
                digests[asset["name"]] = digest.removeprefix("sha256:")
        if digests.keys() >= set(names):
            return [digests[name] for name in names]
        if len(assets) < 100:
            break
    missing = ", ".join(sorted(set(names) - digests.keys()))
    raise ValueError(f"{repository} {tag} is missing SHA-256 metadata for {missing}")


def refresh_assets(check):
    source = ASSETS.read_text()
    files = {ASSETS: source}

    def replace_in(path, old, new):
        previous = files.get(path)
        if previous is None:
            previous = path.read_text()
        if old not in previous:
            raise ValueError(f"{path.relative_to(ROOT)} is missing {old!r}")
        files[path] = previous.replace(old, new)

    for tool, (version, url, _, arches, digests) in assignment(
        source, "_ASSETS"
    ).items():
        repository, release_path = url.split("/releases/download/")
        old_tag, filename = release_path.split("/", 1)
        match = re.fullmatch(r"(.*?)(\d+\.\d+\.\d+)", old_tag)
        if not match:
            raise ValueError(f"Unexpected {tool} release tag {old_tag}")
        prefix, old_version = match.groups()
        if version == old_version:
            continue
        tag = prefix + version
        if check:
            raise ValueError(
                f"{tool} {version} needs its release URLs and checksums refreshed"
            )
        new_digests = release_digests(
            repository, tag, [filename.format(arch=arch) for arch in arches]
        )
        base = f"{repository}/releases"
        replace_in(ASSETS, f"{base}/download/{old_tag}/", f"{base}/download/{tag}/")
        for old, new in zip(digests, new_digests, strict=True):
            replace_in(ASSETS, old, new)
        replace_in(
            FURNISHING / "verify.sh",
            f"{'v' if tool in ('nvim', 'wt', 'yq') else ' '}{old_version}'",
            f"{'v' if tool in ('nvim', 'wt', 'yq') else ' '}{version}'",
        )
        replace_in(
            ROOT / "docs/hetzner-agent-environment.md",
            f"{base}/tag/{old_tag}) | {old_version} |",
            f"{base}/tag/{tag}) | {version} |",
        )
        if tool == "codex":
            replace_in(
                PACKAGE / "machine.py",
                f'CODEX_VERSION = "{old_version}"',
                f'CODEX_VERSION = "{version}"',
            )
        if tool == "yq":
            for path in ("tests/fixtures/hetzner/ssh.py", "tests/test_hetzner_cli.py"):
                replace_in(ROOT / path, f"yq {old_version}", f"yq {version}")
    for path, content in files.items():
        if not check and path.read_text() != content:
            path.write_text(content)


def refresh_installer():
    source = INSTALLER.read_text()
    revision = assignment(source, "_INSTALLER_REVISION")
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError(f"Unexpected OpenClaw installer revision {revision}")
    for name, old in assignment(source, "_INSTALLER_CHECKSUMS").items():
        url = f"https://raw.githubusercontent.com/openclaw/openclaw/{revision}/scripts/{name}"
        digest = hashlib.sha256(download(url)).hexdigest()
        source = source.replace(old, digest)
    INSTALLER.write_text(source)


def refresh_plugins(check):
    directory = FURNISHING / "nvim"
    plugins = json.loads((directory / "plugins.json").read_text())
    entries = [
        f"  {json.dumps(name)}: "
        + json.dumps({key: plugin[key] for key in ("branch", "commit")})
        for name, plugin in plugins.items()
    ]
    content = "{\n" + ",\n".join(entries) + "\n}\n"
    lock = directory / "lazy-lock.json"
    if lock.read_text() != content:
        if check:
            raise ValueError("lazy-lock.json needs to be refreshed from plugins.json")
        lock.write_text(content)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=("assets", "installer", "plugins", "check"))
    target = parser.parse_args().target
    if target in {"assets", "check"}:
        refresh_assets(check=target == "check")
    if target == "installer":
        refresh_installer()
    if target in {"plugins", "check"}:
        refresh_plugins(check=target == "check")


if __name__ == "__main__":
    main()
