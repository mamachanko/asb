"""Simulate the provider API in separate ASB CLI processes."""

import io
import json
import os
import subprocess
import sys
import time
from itertools import count
from pathlib import Path
from urllib import request
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

root = Path(os.environ["ASB_HETZNER_FIXTURE"])


def simulate_provider(req, *, timeout):
    assert timeout > 0
    if req.full_url == "https://registry.npmjs.org/openclaw":
        with (root / "npm-requests").open("a") as stream:
            print(req.full_url, file=stream)
        for _ in range(160):
            if not (root / "hold-npm").exists():
                break
            time.sleep(0.05)
        catalogue = root / "npm.json"
        if not catalogue.exists():
            raise OSError("offline")
        time.sleep(0.4)
        return io.BytesIO(catalogue.read_bytes())
    bearer = req.get_header("Authorization")
    assert bearer in {
        "Bearer fixture-token",
        "Bearer rotated-token",
        "Bearer other-project-token",
    }
    url = urlsplit(req.full_url)
    assert (url.scheme, url.netloc) == ("https", "api.hetzner.cloud")
    trace = root / "provider-requests"
    if trace.exists():
        with trace.open("a") as stream:
            print(req.full_url, file=stream)
    path = url.path.removeprefix("/v1/")
    if req.get_method() == "POST":
        cloud = root / "cloud.json"
        data = json.loads(cloud.read_text())
        [server] = data["servers"]
        assert path == f"servers/{server['id']}/actions/poweron"
        assert server["status"] == "off"
        server["status"] = "running"
        cloud.write_text(json.dumps(data))
        return io.BytesIO(b'{"action":{"id":12,"status":"running"}}')
    assert req.get_method() == "GET"
    resources_path, _, native_id = path.partition("/")
    if resources_path in {"servers", "firewalls", "primary_ips"}:
        data = json.loads((root / "cloud.json").read_text())
        if delay := data.get("delay"):
            time.sleep(delay)
        query = parse_qs(url.query)
        resources = (
            []
            if bearer == "Bearer other-project-token"
            else data.get(resources_path, [])
        )
        if native_id:
            for resource in resources:
                if str(resource["id"]) == native_id:
                    return io.BytesIO(
                        json.dumps({resources_path[:-1]: resource}).encode()
                    )
            raise HTTPError(req.full_url, 404, "Not found", None, None)
        if "name" in query:
            resources = [
                resource
                for resource in resources
                if resource["name"] == query["name"][0]
            ]
        if "label_selector" in query:
            labels = dict(
                label.split("=", 1) for label in query["label_selector"][0].split(",")
            )
            resources = [
                resource
                for resource in resources
                if all(
                    resource["labels"].get(key) == value
                    for key, value in labels.items()
                )
            ]
        if "ip" in query:
            resources = [
                resource for resource in resources if resource["ip"] == query["ip"][0]
            ]
        response = {
            resources_path: resources,
            "meta": {"pagination": {"next_page": None}},
        }
    else:
        response = json.loads((root / "catalog.json").read_text())[
            req.full_url.removeprefix("https://api.hetzner.cloud/v1")
        ]
    return io.BytesIO(json.dumps(response).encode())


request.urlopen = simulate_provider

run = subprocess.run


def simulate_lost_destroy_response(command, *args, **kwargs):
    result = run(command, *args, **kwargs)
    if (
        isinstance(command, list)
        and command[:2] == ["tofu", "apply"]
        and command[-1].endswith("destroy.tfplan")
        and json.loads((root / "cloud.json").read_text())["mode"] == "timeout-destroy"
    ):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])
    return result


subprocess.run = simulate_lost_destroy_response


if sys.argv[0] == "-m" or Path(sys.argv[0]).name == "asb":
    from simulated_guest import benchmark_content

    from asb import doctor_benchmark

    doctor_benchmark.load_content = benchmark_content


guest = root / "guest.json"
if guest.is_file() and json.loads(guest.read_text())["mode"] == "scan-timeout":
    from asb import hetzner_guest

    ticks = count(step=8)
    hetzner_guest.monotonic = lambda: next(ticks)
    hetzner_guest.sleep = lambda seconds: None


if guest.is_file() and json.loads(guest.read_text()).get("stuck"):
    from asb import hetzner_setup

    hetzner_setup._REBOOT_TIMEOUT = 0.1
