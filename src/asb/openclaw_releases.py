"""Look up OpenClaw releases in the public npm registry."""

import json
from http.client import HTTPException
from urllib import request

from asb._guest_openclaw import exact_release
from asb.machine import MachineError

TAGS = ("latest", "beta")


def fetch_catalogue() -> tuple[dict, dict]:
    req = request.Request(
        "https://registry.npmjs.org/openclaw",
        headers={"Accept": "application/vnd.npm.install-v1+json"},
    )
    try:
        with request.urlopen(req, timeout=10) as response:
            data = json.load(response)
    except (OSError, HTTPException) as error:
        raise MachineError("Could not fetch OpenClaw releases from npm.") from error
    except (ValueError, RecursionError) as error:
        raise MachineError("npm returned invalid OpenClaw metadata.") from error
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("dist-tags"), dict)
        or not isinstance(data.get("versions"), dict)
    ):
        raise MachineError("npm returned invalid OpenClaw metadata.")
    return data["dist-tags"], data["versions"]


def resolve_tag(tag: str) -> str:
    return _tag_release(tag, *fetch_catalogue())


def _tag_release(tag: str, tags: dict, versions: dict) -> str:
    if tag not in tags:
        raise MachineError(f"npm has no OpenClaw {tag} tag.")
    version = tags[tag]
    if (
        not isinstance(version, str)
        or not exact_release(version)
        or not isinstance(versions.get(version), dict)
    ):
        raise MachineError(f"npm returned an invalid OpenClaw {tag} release.")
    if tag == "latest" and "-" in version:
        raise MachineError(f"npm points OpenClaw latest at prerelease {version}.")
    return version


def suggested_releases() -> tuple[list[str], str | None]:
    """Return up to five stable releases (npm latest first) and the beta."""
    tags, versions = fetch_catalogue()
    latest = _tag_release("latest", tags, versions)
    others = sorted(
        (
            version
            for version, metadata in versions.items()
            if isinstance(metadata, dict)
            and version != latest
            and "-" not in version
            and exact_release(version)
        ),
        key=lambda version: tuple(map(int, version.split("."))),
        reverse=True,
    )
    beta = tags.get("beta")
    if not (
        isinstance(beta, str)
        and "-" in beta
        and exact_release(beta)
        and isinstance(versions.get(beta), dict)
    ):
        beta = None
    return [latest, *others[:4]], beta
