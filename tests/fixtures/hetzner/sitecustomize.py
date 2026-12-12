"""Simulate the provider's read API in separate ASB CLI processes."""

import io
import json
import os
from pathlib import Path
from urllib import request
from urllib.parse import parse_qs, urlsplit

root = Path(os.environ["ASB_HETZNER_FIXTURE"])


def simulate_provider(req, *, timeout):
    assert timeout > 0
    assert req.get_method() == "GET"
    bearer = req.get_header("Authorization")
    assert bearer in {
        "Bearer fixture-token",
        "Bearer rotated-token",
        "Bearer other-project-token",
    }
    url = urlsplit(req.full_url)
    assert (url.scheme, url.netloc) == ("https", "api.hetzner.cloud")
    path = url.path.removeprefix("/v1/")
    if path in {"servers", "firewalls"}:
        data = json.loads((root / "cloud.json").read_text())
        query = parse_qs(url.query)
        resources = [] if bearer == "Bearer other-project-token" else data[path]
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
        response = {path: resources, "meta": {"pagination": {"next_page": None}}}
    else:
        response = json.loads((root / "catalog.json").read_text())[
            req.full_url.removeprefix("https://api.hetzner.cloud/v1")
        ]
    return io.BytesIO(json.dumps(response).encode())


request.urlopen = simulate_provider
