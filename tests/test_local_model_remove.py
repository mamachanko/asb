"""Remove the starter model on the chosen guest while keeping OpenClaw."""

import json

import pytest
from test_openclaw_cli import model_target as model_target
from test_openclaw_cli import simulated_agent as simulated_agent
from test_openclaw_cli import verified_machine as verified_machine
from test_openclaw_docker import container as container
from test_openclaw_docker import docker_model as docker_model
from test_openclaw_docker import guest_commands as guest_commands
from typer.testing import CliRunner

from asb.cli import app


@pytest.fixture(params=["docker_model", "model_target"], ids=["docker", "hetzner"])
def model(request, tmp_path):
    request.getfixturevalue(request.param)

    def invoke(action, *options):
        return CliRunner().invoke(
            app,
            ["oc", "-p", str(tmp_path), "local-model", action, "sandbox", *options],
        )

    return invoke


def test_starter_model_is_scoped_to_the_default_agent(tmp_path, model):
    config = tmp_path / ".openclaw/openclaw.json"
    baseline = json.loads(config.read_text())
    baseline["agents"] = {
        "list": [{"id": "other"}, {"id": "personal", "default": True}]
    }
    config.write_text(json.dumps(baseline))
    assert model("install").exit_code == 0
    roster = json.loads(config.read_text())["agents"]
    assert roster["list"][1]["model"] == {"primary": "asb-local/lfm1200"}
    assert "model" not in roster.get("defaults", {})
    assert "model" not in roster["list"][0]
    assert model("remove").exit_code == 0
    assert json.loads(config.read_text())["agents"] == baseline["agents"]


def test_removal_requires_gateway_reload(tmp_path, model):
    assert model("install").exit_code == 0
    config = tmp_path / ".openclaw/openclaw.json"
    changed = json.loads(config.read_text())
    changed["gateway"]["reload"] = {"mode": "off"}
    config.write_text(json.dumps(changed))
    result = model("remove")
    assert result.exit_code == 1
    assert "reload" in result.stderr
    assert (tmp_path / "model-running").exists()
    assert json.loads(config.read_text()) == changed


def test_removal_keeps_service_until_gateway_releases_model(tmp_path, model):
    assert model("install").exit_code == 0
    stale = tmp_path / "stale-gateway"
    stale.touch()
    refused = model("remove")
    assert refused.exit_code == 1
    assert "gateway" in refused.stderr
    assert (tmp_path / "model-running").exists()
    stale.unlink()
    assert model("remove").exit_code == 0


def test_remove_active_model_leaves_a_healthy_gateway(tmp_path, model):
    config = tmp_path / ".openclaw/openclaw.json"
    initial = json.loads(config.read_text())
    setup = model("install")
    assert setup.exit_code == 0, setup.output
    assert (tmp_path / "model-running").exists()
    session = tmp_path / ".openclaw/agents/main/sessions/example.jsonl"
    session.parent.mkdir(parents=True)
    session.write_text("conversation")

    result = model("remove")

    assert result.exit_code == 0, result.output
    assert "removed" in result.stdout and "healthy" in result.stdout
    assert session.read_text() == "conversation"
    assert (tmp_path / "starts").exists()
    assert not (tmp_path / "model-running").exists()
    assert not (tmp_path / "services/asb-local-model").exists()
    assert not list(tmp_path.rglob("asb-local-model.service"))
    assert not (tmp_path / ".local/share/asb/openclaw/local-model").exists()
    state = json.loads(config.read_text())
    assert state["gateway"] == initial["gateway"]
    assert "model" not in state.get("agents", {}).get("defaults", {})
    assert "asb-local" not in state.get("models", {}).get("providers", {})
    assert model("remove").exit_code == 0


@pytest.mark.parametrize(
    "conflict",
    [
        "service",
        "provider",
        "agent",
        "listener",
        "runtime",
        "asset",
        "foreign",
        "owner",
    ],
)
def test_remove_refuses_conflicts_before_any_changes(tmp_path, model, conflict):
    assert model("install").exit_code == 0
    root = tmp_path / ".local/share/asb/openclaw/local-model"
    config = tmp_path / ".openclaw/openclaw.json"
    if conflict == "service":
        service = tmp_path / "services/asb-local-model/run"
        if not service.exists():
            service = tmp_path / ".config/systemd/user/asb-local-model.service"
        service.write_text("operator file")
    elif conflict == "provider":
        state = json.loads(config.read_text())
        state["models"]["providers"]["asb-local"]["apiKey"] = "operator-key"
        config.write_text(json.dumps(state))
    elif conflict == "agent":
        state = json.loads(config.read_text())
        state["agents"]["entries"] = {"other": {"model": "asb-local/lfm1200"}}
        config.write_text(json.dumps(state))
    elif conflict == "listener":
        (tmp_path / "foreign-listener").touch()
    elif conflict == "runtime":
        next(root.rglob("llama-server")).write_text("replacement")
    elif conflict == "asset":
        next(root.glob("*.gguf")).write_text("replacement")
    elif conflict == "owner":
        (root / "owner.json").unlink()
    else:
        (root / "notes").write_text("operator file")
    before = config.read_bytes()

    result = model("remove")

    assert result.exit_code == 1, result.output
    assert not result.stdout
    assert "operator-key" not in result.stderr
    assert "local-model remove" in result.stderr
    assert (tmp_path / "model-running").exists()
    assert config.read_bytes() == before
    assert next(root.rglob("llama-server")).exists()
    if conflict == "foreign":
        assert (root / "notes").read_text() == "operator file"


@pytest.mark.parametrize("stage", ["download", "stopped", "interrupted-stop"])
def test_remove_recovers_partial_work_with_a_replacement(tmp_path, model, stage):
    if stage == "download":
        (tmp_path / "interrupted").touch()
        assert model("install").exit_code == 1
        assert next(tmp_path.rglob("*.gguf.part")).exists()
    else:
        assert model("install").exit_code == 0
    config = tmp_path / ".openclaw/openclaw.json"
    changed = json.loads(config.read_text())
    changed.setdefault("agents", {}).setdefault("defaults", {})["model"] = (
        "other/choice"
    )
    changed["tools"] = {"profile": "full"}
    config.write_text(json.dumps(changed))
    if stage == "stopped":
        (tmp_path / "model-running").unlink()
    if stage == "interrupted-stop":
        fault = tmp_path / "interrupt-stop"
        fault.touch()
        interrupted = model("remove")
        assert interrupted.exit_code == 1, interrupted.output
        assert not interrupted.stdout
        assert "Retry" in interrupted.stderr
        assert next(tmp_path.rglob("*.gguf")).exists()
        fault.unlink()

    result = model("remove")

    assert result.exit_code == 0, result.output
    assert not (tmp_path / "model-running").exists()
    assert not (tmp_path / ".local/share/asb/openclaw/local-model").exists()
    changed.get("models", {}).get("providers", {}).pop("asb-local", None)
    assert json.loads(config.read_text()) == changed


@pytest.mark.parametrize(
    "path",
    [
        "services/asb-local-model/log/main/notes",
        ".local/share/asb/openclaw/local-model/runit/notes",
    ],
)
def test_remove_preserves_foreign_service_files(tmp_path, docker_model, path):
    assert docker_model().exit_code == 0
    extra = tmp_path / path
    extra.parent.mkdir(exist_ok=True)
    extra.write_text("operator file")
    result = CliRunner().invoke(
        app, ["oc", "-p", str(tmp_path), "local-model", "remove", "sandbox"]
    )
    assert result.exit_code == 1
    assert extra.read_text() == "operator file"
    assert (tmp_path / "model-running").exists()


def test_retry_removes_partly_deleted_retired_service(tmp_path, docker_model):
    assert docker_model().exit_code == 0
    (tmp_path / "model-running").unlink()
    retired = tmp_path / ".local/share/asb/openclaw/local-model/runit"
    (tmp_path / "services/asb-local-model").rename(retired)
    (retired / "log/run").unlink()
    args = ["oc", "-p", str(tmp_path), "local-model", "remove", "sandbox"]
    extra = retired / "notes"
    extra.touch()
    assert CliRunner().invoke(app, args).exit_code == 1
    extra.unlink()
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert not retired.exists()


def test_remove_waits_for_exclusive_access(tmp_path, model):
    import fcntl

    assert model("install").exit_code == 0
    with (tmp_path / ".local/share/asb/openclaw/install.lock").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = model("remove")
        assert result.exit_code == 1
        assert "busy" in result.stderr
        assert not result.stdout
        assert (tmp_path / "model-running").exists()
    assert model("remove").exit_code == 0


def test_remove_rechecks_references_after_gateway_verification(tmp_path, model):
    assert model("install").exit_code == 0
    (tmp_path / "late-reference").touch()

    result = model("remove")

    assert result.exit_code == 1
    assert "changed" in result.stderr
    assert (tmp_path / "model-running").exists()
    config = json.loads((tmp_path / ".openclaw/openclaw.json").read_text())
    assert config["agents"]["entries"]["main"]["model"] == "asb-local/lfm1200"


def test_remove_needs_explicit_start_in_scripts(tmp_path, docker_model, container):
    from asb.machine import Inventory

    assert docker_model().exit_code == 0
    info, _ = container
    info["State"]["Status"] = "exited"
    [record] = Inventory(tmp_path).records()
    args = ["oc", "-p", str(tmp_path), "local-model", "remove"]
    assert CliRunner().invoke(app, args).exit_code == 2
    refused = CliRunner().invoke(app, [*args, record.name])
    assert refused.exit_code == 1
    assert f"local-model remove {record.qualified_id} --start" in refused.stderr
    assert info["State"]["Status"] == "exited"
    assert (tmp_path / "model-running").exists()

    result = CliRunner().invoke(app, [*args, record.qualified_id, "--start"])

    assert result.exit_code == 0, result.output
    assert not (tmp_path / "model-running").exists()
