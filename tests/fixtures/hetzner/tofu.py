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
server_address = "hcloud_server.machine"
firewall_address = "hcloud_firewall.ssh"
resource_types = {server_address: "servers", firewall_address: "firewalls"}


def save_state():
    state.write_text(json.dumps({"values": {"root_module": {"resources": resources}}}))


def bind(address, resource_id):
    values = {"id": str(resource_id)}
    if address == server_address:
        (server,) = cloud["servers"]
        values["public_net"] = [
            {"ipv4_enabled": True, "ipv6_enabled": True, "ipv4": None, "ipv6": None}
        ]
        values["ipv4_address"] = (server["public_net"]["ipv4"] or {}).get("ip")
        values["ipv6_network"] = (server["public_net"]["ipv6"] or {}).get("ip")
    resources.append({"address": address, "values": values})
    save_state()


if cloud["mode"] == f"{operation}-diagnostic":
    if operation == "init":
        print("Error: Failed to install provider", file=sys.stderr)
        print("password=private-value", file=sys.stderr)
        sys.exit(1)
    print("malformed ignore-me")
    print(
        json.dumps(
            {
                "type": "diagnostic",
                "diagnostic": {"severity": "warning", "summary": "ignore-me"},
            }
        )
    )
    print(
        json.dumps(
            {"type": "diagnostic", "diagnostic": {"severity": "error", "summary": None}}
        )
    )
    diagnostic = {
        "severity": "error",
        "address": server_address,
        "summary": "Server creation failed"
        if operation == "apply"
        else "Request failed (rate_limit_exceeded, 123)",
        "detail": (
            "connection reset by peer fixture-token https://secret.example"
            + " more" * 150
            + "\npassword=private-value"
        )
        if operation == "apply"
        else "Authorization: Bearer private-value",
        "snippet": {"code": "ignore-me"},
    }
    print(
        json.dumps({"type": "diagnostic", "diagnostic": diagnostic}),
        file=sys.stderr if operation == "plan" else sys.stdout,
    )
    sys.exit(1)

if operation == "plan" and "-destroy" in args:
    changes = []
    for resource in resources:
        address = resource["address"]
        values = resource["values"]
        targets = cloud[resource_types.get(address, "servers")]
        if address in resource_types and not any(
            str(target["id"]) == values["id"] for target in targets
        ):
            continue
        changes.append(
            {
                "address": address,
                "mode": "managed",
                "provider_name": "registry.opentofu.org/hetznercloud/hcloud",
                "change": {"actions": ["delete"], "before": values, "after": None},
            }
        )
    if cloud["mode"] == "wrong-destroy-id":
        changes[0]["change"]["before"]["id"] = "999999"
    if cloud["mode"] == "extra-destroy-action":
        changes[0]["change"]["actions"] = ["delete", "create"]
    plan_path = next(
        arg.removeprefix("-out=") for arg in args if arg.startswith("-out=")
    )
    Path(plan_path).write_text(json.dumps({"resource_changes": changes}))
    if cloud["mode"] == "replace-inventory-during-destroy-plan":
        (root / ".asb/inventory.json").write_text(json.dumps({"id": "e" * 32}))
    if cloud["mode"] == "start-during-destroy-plan":
        cloud["servers"][0]["status"] = "running"
        cloud_file.write_text(json.dumps(cloud))
elif operation == "plan":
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
elif operation == "apply" and args[-1] != "purchase.tfplan":
    commands = json.loads(Path(args[-1]).read_text())["resource_changes"]
    cloud["destroyed"] = cloud.get("destroyed", [])
    for change in sorted(
        commands, key=lambda change: change["address"] != server_address
    ):
        address = change["address"]
        if (
            cloud["mode"] in {"partial-destroy", "timeout-destroy"}
            and address == firewall_address
        ):
            break
        before = change["change"]["before"]
        cloud["destroyed"].append([address, before["id"]])
        target_type = resource_types[address]
        cloud[target_type] = [
            target for target in cloud[target_type] if str(target["id"]) != before["id"]
        ]
        resources = [
            resource for resource in resources if resource["address"] != address
        ]
        if address == server_address:
            for firewall in cloud["firewalls"]:
                firewall["applied_to"] = []
            cloud["primary_ips"] = [
                ip for ip in cloud["primary_ips"] if not ip["auto_delete"]
            ]
            for ip in cloud["primary_ips"]:
                ip["assignee_id"] = None
    if cloud["mode"] != "lost-destroy-state":
        save_state()
    if cloud["mode"] == "replace-inventory-during-apply":
        (root / ".asb/inventory.json").write_text(json.dumps({"id": "e" * 32}))
    cloud_file.write_text(json.dumps(cloud))
    if cloud["mode"] in {"partial-destroy", "lost-destroy-state"}:
        sys.exit(1)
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
                "applied_to": [],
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
                "ipv4": {"id": 110, "ip": "192.0.2.10"}
                if server["public_net"]["ipv4_enabled"]
                else None,
                "ipv6": {"id": 112, "ip": "2001:db8:0:1::/64"}
                if server["public_net"]["ipv6_enabled"]
                else None,
                "firewalls": [{"id": 724, "status": "applied"}],
            },
            "status": "running",
            "protection": {"delete": False},
        }
    )
    cloud["firewalls"][0]["applied_to"] = [{"type": "server", "server": {"id": 914}}]
    cloud["primary_ips"] = [
        {
            "id": entry["id"],
            "ip": entry["ip"],
            "type": family,
            "assignee_type": "server",
            "assignee_id": 914,
            "auto_delete": True,
        }
        for family in ("ipv4", "ipv6")
        if (entry := cloud["servers"][0]["public_net"][family]) is not None
    ]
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
