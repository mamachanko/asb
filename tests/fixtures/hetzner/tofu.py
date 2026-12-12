"""Simulate OpenTofu against the same cloud as the read API fixture."""

import json
import os
import sys
import time
from pathlib import Path

root = Path(os.environ["ASB_HETZNER_FIXTURE"])
operation, *args = sys.argv[1:]
state = Path("terraform.tfstate")
cloud_file = root / "cloud.json"
cloud = json.loads(cloud_file.read_text())
resources = (
    json.loads(state.read_text())["values"]["root_module"]["resources"]
    if state.exists()
    else []
)


def bind(address, resource_id):
    resources.append({"address": address, "values": {"id": str(resource_id)}})
    state.write_text(json.dumps({"values": {"root_module": {"resources": resources}}}))


if operation == "plan":
    addresses = {resource["address"] for resource in resources}
    plan = {
        "resource_changes": [
            {
                "address": address,
                "change": {"actions": ["no-op" if address in addresses else "create"]},
            }
            for address in ("hcloud_firewall.ssh", "hcloud_server.machine")
        ]
    }
    Path("purchase.tfplan").write_text(json.dumps(plan))
    if cloud["mode"] == "price-after-plan":
        catalog_file = root / "catalog.json"
        catalog = json.loads(catalog_file.read_text())
        selected = catalog["/server_types?per_page=50&page=2"]["server_types"][0]
        selected["prices"][0]["price_monthly"]["gross"] = "12.20"
        catalog_file.write_text(json.dumps(catalog))

elif operation == "show":
    if len(args) == 1:
        print(state.read_text())
    else:
        print(Path(args[-1]).read_text())
elif operation == "apply":
    assert args[-1] == "purchase.tfplan"
    config_path = Path("machine.tf.json")
    config = json.loads(config_path.read_text())["resource"]
    server = config["hcloud_server"]["machine"]
    firewall = config["hcloud_firewall"]["ssh"]
    cloud["applies"] += 1
    if cloud["mode"] == "progress":
        print(
            json.dumps(
                {
                    "type": "apply_start",
                    "hook": {
                        "action": "create",
                        "resource": {"addr": "hcloud_firewall.ssh"},
                        "id_value": "fixture-token",
                    },
                    "@message": "provider may include fixture-token",
                }
            ),
            flush=True,
        )
        for _ in range(100):
            if (root / "allow-apply").is_file():
                break
            time.sleep(0.05)
    assert os.environ["HCLOUD_TOKEN"] == "fixture-token"
    assert "fixture-token" not in config_path.read_text()
    assert server["firewall_ids"] == ["${hcloud_firewall.ssh.id}"]
    assert server["image"] == "ubuntu-24.04"
    assert "#cloud-config" in server["user_data"]
    if not cloud["firewalls"]:
        cloud["firewalls"].append(
            {
                "id": 724,
                "name": firewall["name"],
                "labels": firewall["labels"],
                "rules": firewall["rule"],
            }
        )
        bind("hcloud_firewall.ssh", 724)
    if cloud["mode"] == "sellout":
        cloud["mode"] = "success"
        cloud_file.write_text(json.dumps(cloud))
        print(
            json.dumps(
                {
                    "type": "diagnostic",
                    "diagnostic": {
                        "severity": "error",
                        "summary": "placement failed (resource_unavailable, abcd)",
                        "address": "hcloud_server.machine",
                    },
                }
            )
        )
        sys.exit(1)
    cloud["servers"].append(
        {
            "id": 914,
            "name": server["name"],
            "labels": server["labels"],
            "location": {"name": server["location"]},
            "server_type": {"name": server["server_type"], "architecture": "x86"},
            "image": {"name": server["image"]},
            "public_net": {
                "ipv4": {"ip": "192.0.2.10"}
                if server["public_net"]["ipv4_enabled"]
                else None,
                "ipv6": {"ip": "2001:db8:0:1::/64"}
                if server["public_net"]["ipv6_enabled"]
                else None,
                "firewalls": [{"id": 724, "status": "applied"}],
            },
            "status": "running",
        }
    )
    cloud["rules"] = firewall["rule"]
    cloud_file.write_text(json.dumps(cloud))
    if cloud["mode"] == "lose-response":
        sys.exit(1)
    bind("hcloud_server.machine", 914)
elif operation == "import":
    address, resource_id = args[-2:]
    resource_type = "firewalls" if address == "hcloud_firewall.ssh" else "servers"
    assert int(resource_id) in {resource["id"] for resource in cloud[resource_type]}
    bind(address, resource_id)
else:
    assert operation == "init"
