"""Public status and doctor journey shared by Docker and Hetzner simulations."""

import copy
import json
import shlex

from typer.testing import CliRunner

from asb.cli import app


def check_model_diagnostics(record, install):
    home = record.root
    project = shlex.quote(str(home))
    target = record.qualified_id

    def inspect(installation, service, selected, outcome):
        args = ["machine", "--project", str(home)]
        runner = CliRunner()
        doctor = runner.invoke(app, [*args, "doctor", target])
        assert doctor.exit_code == int(outcome == "FAIL"), doctor.output
        assert f"{outcome}  Local model" in doctor.stdout, doctor.output
        assert "PASS  OpenClaw gateway" in doctor.stdout
        result = runner.invoke(app, [*args, "status", target, "--json"])
        assert result.exit_code == 0 and not result.stderr
        assert "guest-local-secret" not in result.stdout + doctor.output
        status = json.loads(result.stdout)
        assert status["setup_step"] == "ready" and status["readiness"] == "ready"
        assert status["openclaw"]["gateway"] == "healthy"
        model = status["local_model"]
        assert model["installation"] == installation
        assert model["service"] == service
        assert model["selected"] is selected
        if outcome == "WARN":
            assert "local-model install" not in doctor.stderr
            assert (
                f"openclaw --project {project} local-model remove {target}"
                in doctor.stderr
            )
        else:
            assert "remove" not in doctor.stderr
        return doctor

    inspect("absent", "absent", False, "SKIP")
    config = home / ".openclaw/openclaw.json"
    baseline = config.read_bytes()
    missing = json.loads(baseline)
    missing["agents"] = {"defaults": {"model": "asb-local/lfm1200"}}
    config.write_text(json.dumps(missing))
    conflict = inspect("absent", "absent", True, "FAIL")
    assert "Review" in conflict.stderr and "local-model install" not in conflict.stderr
    config.write_bytes(baseline)
    partial = home / "interrupted"
    partial.touch()
    assert install().exit_code == 1
    inspect("partial", "absent", False, "WARN")
    partial.unlink()
    assert install().exit_code == 0
    inspect("installed", "healthy", True, "PASS")
    original = json.loads(config.read_text())
    changed = json.loads(config.read_text())
    changed["models"]["providers"]["asb-local"]["apiKey"] = "guest-local-secret"
    config.write_text(json.dumps(changed))
    conflict = inspect("partial", "healthy", True, "FAIL")
    assert "Review" in conflict.stderr and "local-model install" not in conflict.stderr
    changed = copy.deepcopy(original)
    changed["agents"]["entries"] = {"main": {"model": "other/choice"}}
    config.write_text(json.dumps(changed))
    inspect("installed", "healthy", False, "PASS")
    (home / "model-running").unlink()
    inspect("installed", "unhealthy", False, "WARN")
    config.write_text(json.dumps(original))
    failure = inspect("installed", "unhealthy", True, "FAIL")
    assert (
        f"openclaw --project {project} local-model install {target}" in failure.stderr
    )
    assert not (home / "model-running").exists()
    next(home.rglob("*.gguf")).unlink()
    inspect("partial", "unhealthy", True, "FAIL")
    changed["agents"]["entries"]["second"] = {}
    config.write_text(json.dumps(changed))
    unknown = inspect("partial", "unhealthy", None, "FAIL")
    assert "selection unknown" in unknown.stdout
    assert "Review" in unknown.stderr
    assert "local-model remove" not in unknown.output

    (home / "unhealthy").touch()
    args = ["machine", "--project", str(home)]
    for action in ("status", "doctor"):
        result = CliRunner().invoke(app, [*args, action, target])
        assert result.exit_code == int(action == "doctor")
        assert f"logs {target}" in result.output
        assert "local-model install" not in result.output
        assert "local-model remove" not in result.output
