import io
import json
from urllib import request

from typer.testing import CliRunner

from asb import machine_cli
from asb.cli import app

runner = CliRunner()


def test_hetzner_offer_is_priced_and_cancellable_without_docker(monkeypatch, tmp_path):
    monkeypatch.setattr(machine_cli, "_terminal", lambda: True)
    monkeypatch.setenv("HCLOUD_TOKEN", "simulated-token")
    monkeypatch.setenv("HCLOUD_PROJECT", "team-workbench")
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    monkeypatch.setenv("DOCKER_HOST", "unix:///unreachable-docker.sock")
    catalog = {
        "/pricing": {
            "pricing": {
                "currency": "USD",
                "primary_ips": [
                    {
                        "type": "ipv4",
                        "prices": [
                            {
                                "location": "fsn1",
                                "price_monthly": {"net": "0.50", "gross": "0.60"},
                            }
                        ],
                    }
                ],
            }
        },
        "/server_types?per_page=50&page=1": {
            "server_types": [
                {
                    "name": "cx23",
                    "architecture": "x86",
                    "cores": 2,
                    "memory": 4,
                    "disk": 40,
                    "locations": [{"name": "fsn1", "available": False}],
                    "prices": [
                        {"location": "fsn1", "price_monthly": {"gross": "5.20"}}
                    ],
                }
            ],
            "meta": {"pagination": {"next_page": 2}},
        },
        "/server_types?per_page=50&page=2": {
            "server_types": [
                {
                    "name": "cx33",
                    "architecture": "x86",
                    "cores": 4,
                    "memory": 8,
                    "disk": 80,
                    "locations": [{"name": "fsn1", "available": True}],
                    "prices": [
                        {"location": "fsn1", "price_monthly": {"gross": "11.20"}}
                    ],
                }
            ],
            "meta": {"pagination": {"next_page": None}},
        },
    }
    paths = []

    def simulate_provider(req, *, timeout):
        path = req.full_url.removeprefix("https://api.hetzner.cloud/v1")
        assert req.get_method() == "GET"
        assert req.get_header("Authorization") == "Bearer simulated-token"
        assert timeout > 0
        paths.append(path)
        return io.BytesIO(json.dumps(catalog[path]).encode())

    monkeypatch.setattr(request, "urlopen", simulate_provider)

    result = runner.invoke(
        app,
        ["machine", "--project", str(tmp_path), "create", "--name", "sandbox"],
        input="hetzner\n\n\n",
    )

    assert result.exit_code == 0, repr(result.exception)
    assert result.stderr == ""
    for expected in (
        "team-workbench",
        "HCLOUD_PROJECT",
        "sandbox",
        "Falkenstein (fsn1)",
        "cx33",
        "11.20 USD",
        "Public IPv4",
        "0.60 USD",
        "Public IPv6",
        "Estimated monthly total",
        "11.80 USD",
        "Cancelled.",
    ):
        assert expected in result.stdout
    assert "cx23" not in result.stdout
    assert "simulated-token" not in result.output
    assert str(tmp_path / ".asb") in result.stdout
    assert paths == list(catalog)
    assert not (tmp_path / ".asb").exists()
