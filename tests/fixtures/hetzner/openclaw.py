"""Simulate guest system commands for the program sent over SSH."""

import subprocess
import time
from io import BytesIO
from pathlib import Path
from urllib import request

home = Path.home()
unit = home / ".config/systemd/user/openclaw-gateway.service"


def start_signal():
    process = home / "proc/678"
    process.mkdir(exist_ok=True)
    (process / "cgroup").write_text("0::/gateway")
    (process / "cmdline").write_bytes(
        b"signal-cli\0-a\0+12025550123\0daemon\0--http\x00127.0.0.1:8080\0--no-receive-stdout\0"
    )


def signal_setup(args):
    import json

    plugin = home / "signal-plugin"
    if args == ["plugins", "list", "--json"]:
        return json.dumps(
            {
                "plugins": [
                    dict(
                        id="signal",
                        enabled=plugin.read_text() == "enabled",
                        trustedOfficialInstall=plugin.read_text() != "untrusted",
                    )
                ]
                if plugin.exists()
                else []
            }
        )
    if args == ["plugins", "install", "@openclaw/signal", "--accept-capabilities"]:
        assert not plugin.exists()
        if (home / "failed-signal-install").exists():
            plugin.write_text("disabled")
            raise subprocess.TimeoutExpired(args, 1, stderr=b"guest-local-secret")
        plugin.write_text("enabled")
        if (home / "replace-device").exists():
            path = home / ".local/share/signal-cli/data/100001"
            path.write_text(json.dumps({**json.loads(path.read_text()), "deviceId": 3}))
        return "guest-local-secret"
    if args == ["plugins", "enable", "signal"]:
        assert plugin.read_text() == "disabled"
        plugin.write_text("enabled")
        return ""
    if args[:4] == ["gateway", "call", "channels.start", "--params"]:
        assert json.loads(args[4]) == {"channel": "signal", "accountId": "default"}
        assert not (home / "proc/678").exists()
        assert not (home / "failed-signal-start").exists()
        start_signal()
        return '{"started":true}'
    if args == ["channels", "status", "--channel", "signal", "--probe", "--json"]:
        assert plugin.read_text() == "enabled"
        if (home / "signal-starting").exists():
            (home / "signal-starting").unlink()
            return '{"channelAccounts": {}}'
        if (home / "disconnected-signal").exists():
            time.monotonic = lambda: 10**12
        running = (home / "proc/678").exists()
        if not running:
            time.monotonic = lambda: 10**12
        row = dict(
            accountId="default",
            enabled=True,
            configured=True,
            running=running,
            restartPending=False,
            lastError=None if running else "failed startup",
            connected=running and not (home / "disconnected-signal").exists(),
            baseUrl="http://127.0.0.1:8080",
            probe={"ok": running},
        )
        return json.dumps({"channelAccounts": {"signal": [row]}})
    raise AssertionError(args)


def codex_setup(args, options):
    import json

    path = home / ".openclaw/openclaw.json"
    config = json.loads(path.read_text())
    with (home / "codex-operations").open("a") as log:
        print(*args, file=log)
    if args[:2] == ["models", "status"]:
        providers = []
        if (home / "saved-api-key").exists():
            providers.append({"provider": "openai", "profiles": {"apiKey": 1}})
        return json.dumps(
            {
                "defaultModel": "openai/builtin-fallback",
                "resolvedDefault": "openai/builtin-fallback",
                "auth": {"providers": providers},
            }
        )
    if args == ["plugins", "list", "--json"]:
        installed = home / "codex-plugin"
        return json.dumps(
            {
                "plugins": [
                    dict(
                        id="codex",
                        origin="global",
                        trustedOfficialInstall=installed.read_text() != "untrusted",
                        enabled=installed.read_text() == "enabled",
                    )
                ]
                if installed.exists()
                else []
            }
        )
    if args[:2] == ["plugins", "install"]:
        assert args[2:] == ["@openclaw/codex", "--accept-capabilities"]
        assert options["env"]["PATH"].startswith(str(home / ".openclaw/tools/node/bin"))
        if (home / "plugin-failure").exists():
            raise subprocess.TimeoutExpired(args, 1, stderr=b"guest-local-secret")
        (home / "codex-plugin").write_text("enabled")
        return "guest-local-secret"
    if args == ["plugins", "enable", "codex"]:
        (home / "codex-plugin").write_text("enabled")
        return ""
    if args == [
        "config",
        "set",
        "plugins.entries.codex.config.appServer.homeScope",
        "user",
    ]:
        assert (home / "codex-plugin").read_text() == "enabled"
        config["plugins"] = {
            "entries": {
                "codex": {
                    "enabled": True,
                    "config": {"appServer": {"homeScope": "user"}},
                }
            }
        }
        path.write_text(json.dumps(config))
        return ""
    if args[:3] == ["gateway", "call", "models.list"]:
        if (home / "choose-during-discovery").exists():
            config["agents"] = {"defaults": {"model": "other/choice"}}
            path.write_text(json.dumps(config))
        if (home / "disappear").exists() and "agents" in config:
            return '{"models":[]}'
        return (home / "codex-catalog").read_text()
    raise AssertionError(args)


def start_model(command):
    import shlex

    (home / "model-running").touch()
    process = home / "proc/456"
    if not process.exists():
        process.mkdir()
        argv = shlex.split(command)
        (process / "cmdline").write_bytes(("\0".join(argv) + "\0").encode())
        (process / "exe").symlink_to(next(home.rglob("llama-server")))


def stop_model():
    import os

    (home / "model-running").unlink(missing_ok=True)
    if (home / "interrupt-stop").exists():
        os._exit(9)
    return ""


def simulate(args, **options):
    command, *args = map(str, args)
    if command == "/usr/bin/id":
        return "agent"
    if command == "/usr/bin/dpkg-deb":
        library = Path(args[-1]) / "usr/lib/x86_64-linux-gnu/libgomp.so.1"
        library.parent.mkdir(parents=True)
        library.write_bytes(b"OpenMP")
        return ""
    if command == "/usr/bin/uname":
        return "mips" if (home / "unsupported").exists() else "x86_64"
    if Path(command).name == "llama-server":
        return "version: 13435"
    if command == "/usr/bin/curl" and "127.0.0.1:8081" in args[-1]:
        (home / "model-request").touch()
        if args[-1].endswith("/health"):
            if (home / "load-failure").exists():
                time.monotonic = lambda: 10**12
                return '{"error": "guest-local-secret"}'
            return '{"status":"ok"}'
        if args[-1].endswith("/v1/models"):
            if (home / "wrong-model").exists():
                return '{"data":[{"id":"guest-local-secret"}]}'
            return '{"data":[{"id":"lfm1200"}]}'
        if (home / "empty-text").exists():
            return '{"model":"lfm1200","choices":[{"message":{"content":" "}}]}'
        return '{"model":"lfm1200","choices":[{"message":{"content":"ok"}}]}'
    if command == "/usr/bin/curl" and "stdout" in options:
        import os
        import tarfile

        with (home / "downloads").open("a") as log:
            print(args[-1], file=log)
        output = options["stdout"]
        if args[-1].endswith(".deb"):
            output.write(b"package")
        elif args[-1].endswith(".gguf"):
            if (home / "interrupted").exists():
                os._exit(9)
            if (home / "replace-gateway").exists():
                (home / ".openclaw/.asb-managed").write_text("installed 2026.1.1")
            if (home / "select-model").exists():
                import json

                config = home / ".openclaw/openclaw.json"
                state = json.loads(config.read_text())
                state["agents"] = {"defaults": {"model": "other/choice"}}
                config.write_text(json.dumps(state))
            output.write(b"bad" if (home / "bad").exists() else b"weights")
        else:
            with tarfile.open(fileobj=output, mode="w:gz") as archive:
                entry = tarfile.TarInfo("llama-b13435/llama-server")
                entry.mode = 0o755
                archive.addfile(entry)
        return ""
    if command == "/usr/bin/sha256sum" and "local-model" in str(args[0]):
        data = Path(args[0]).read_bytes()
        if data.startswith(b"\x1f\x8b"):
            return "019514439e3397a7c83686c3529132bfe75787e6fd9893214a1416b84763f045"
        if data == b"package":
            return "cc2ca1193d2c11d7383bdb03dd333cc621d128237b82dafeb8d7f2bd8302f3dd"
        if data == b"weights":
            return "b1b3de114215d9507409a662a501a631095a479a419584e8a2ded6304b19b4f5"
        return "0" * 64

    if command == "/usr/bin/curl":
        return ""
    if command == "/usr/bin/sha256sum":
        return globals()["_INSTALLER_CHECKSUMS"][args[0]]
    if args[-1:] == ["command -v openclaw"]:
        return str(home / ".local/bin/openclaw")
    if args[:1] == ["./install-cli.sh"]:
        if (home / "hold-runtime").exists():
            print('{"token":"private-credential"}', flush=True)
            print("asb:npm private-credential", flush=True)
            for _ in range(160):
                if not (home / "hold-runtime").exists():
                    break
                time.sleep(0.05)
        assert "--node-version" not in args
        assert args[args.index("--install-method") + 1] == "npm"
        assert "--no-onboard" in args
        runtime = Path(args[args.index("--prefix") + 1])
        (runtime / "bin").mkdir(parents=True, exist_ok=True)
        (runtime / "bin/openclaw").write_text(args[args.index("--version") + 1])
        if (home / "interrupt-runtime").exists():
            import os

            os._exit(9)
        return ""
    if Path(command).name == "openclaw":
        import sys

        if sys.argv[1] == "signal-channel":
            if args[0] in ("plugins", "channels") or args[:3] == [
                "gateway",
                "call",
                "channels.start",
            ]:
                return signal_setup(args)
            if (
                args == ["config", "validate"]
                and not (home / "failed-signal-start").exists()
            ):
                start_signal()
        if (
            args[:2] in (["models", "status"], ["config", "set"])
            or args[0] == "plugins"
            or args[:3] == ["gateway", "call", "models.list"]
        ):
            return codex_setup(args, options)
        if (home / "trace-cli").exists():
            with (home / "trace-cli").open("a") as trace:
                print(args[0], file=trace)
        if args[:3] == ["gateway", "call", "agents.list"]:
            import json

            config = json.loads((home / ".openclaw/openclaw.json").read_text())
            roster = config.get("agents", {})
            defaults = roster.get("defaults", {}).get("model", "default/model")
            rows = []
            for agent in roster.get("list", [{"id": "main"}]):
                model = agent.get("model", defaults)
                if (home / "stale-gateway").exists():
                    model = "asb-local/lfm1200"
                if isinstance(model, str):
                    model = {"primary": model}
                rows.append({"id": agent["id"], "model": model})
            return json.dumps({"agents": rows})
        if args == ["config", "validate"]:
            if (home / "late-reference").exists():
                import json

                config = home / ".openclaw/openclaw.json"
                state = json.loads(config.read_text())
                if "asb-local" not in state["models"]["providers"]:
                    state["agents"]["entries"] = {
                        "main": {"model": "asb-local/lfm1200"}
                    }
                    config.write_text(json.dumps(state))
            return ""
        if args[:3] == ["infer", "model", "run"] and "--gateway" in args:
            for _ in range(160):
                if not (home / "hold-inference").exists():
                    break
                time.sleep(0.05)
            (home / "routed-agent").write_text(args[args.index("--agent") + 1])
            if (home / "edit").is_file():
                import json

                config = home / ".openclaw/openclaw.json"
                state = json.loads(config.read_text())
                state["tools"] = {"profile": "full"}
                edit = (home / "edit").read_text()
                if edit == "provider":
                    state["models"]["providers"]["asb-local"]["apiKey"] = "operator-key"
                elif edit == "primary":
                    state["agents"]["defaults"]["model"]["primary"] = "other/model"
                elif edit == "reference":
                    state["agents"]["entries"] = {
                        "main": {"model": "asb-local/lfm1200"}
                    }
                config.write_text(json.dumps(state))
            if (home / "infer").is_file():
                return (home / "infer").read_text()
            return (
                '{"ok":true,"capability":"model.run","transport":"gateway",'
                '"provider":"asb-local","model":"lfm1200","attempts":[],'
                '"outputs":[{"text":"guest-local-secret"}]}'
            )
        if args == ["--version"]:
            if (home / "version").exists():
                return "OpenClaw " + (home / "version").read_text()
            return "OpenClaw " + Path(command).read_text()
        if args[:2] == ["gateway", "install"]:
            for _ in range(160):
                if not (home / "hold-start").exists():
                    break
                time.sleep(0.05)
            assert (home / "linger").exists()
            assert (home / ".openclaw/openclaw.json").is_file()
            unit.parent.mkdir(parents=True)
            prefix = home / ".openclaw/tools/node-v24.22.1"
            prefix.mkdir(parents=True)
            (prefix.parent / "node").symlink_to(prefix)
            unit.write_text(
                f"[Service]\nExecStart={prefix}/bin/node "
                "--max-old-space-size=2048 "
                f"{prefix}/lib/node_modules/openclaw/dist/index.js "
                "gateway --port 18789\n"
            )
            (home / "proc/123").mkdir(parents=True)
            (home / "proc/123/cgroup").write_text("0::/gateway")
            if (home / "auto-start").exists():
                (home / "starts").touch()
            if (home / "interrupt").exists():
                import os

                os._exit(9)
            return ""
        if args[:2] == ["gateway", "start"]:
            (home / "starts").touch()
            return ""
        if args[:2] == ["gateway", "health"] or args[0] == "logs":
            (home / args[-1 if args[0] == "gateway" else 0]).touch()
            return "guest-local-secret"
    if (
        command == "/usr/bin/systemctl" and args == ["--user", "restart", unit.name]
    ) or (
        command == "/usr/bin/sv"
        and args == ["restart", str(home / "services/openclaw")]
    ):
        (home / "unhealthy").unlink()
        (home / "starts").touch()
        return ""
    if command == "/usr/bin/loginctl":
        return "yes"
    if command == "/usr/bin/systemctl" and args == ["--user", "daemon-reload"]:
        return ""
    if command == "/usr/bin/systemctl" and "asb-local-model.service" in args:
        model = unit.with_name("asb-local-model.service")
        if "show" in args:
            if not model.exists():
                return ""
            enabled = "enabled" if (home / "model-enabled").exists() else "disabled"
            override = model.with_name(model.name + ".d") / "other.conf"
            drop_ins = str(override) if override.exists() else ""
            active = "active" if (home / "model-running").exists() else "inactive"
            return (
                f"FragmentPath={model}\nDropInPaths={drop_ins}\nActiveState={active}\n"
                f"UnitFileState={enabled}\nMainPID=456"
            )
        if "stop" in args:
            return stop_model()
        if "enable" in args:
            if (home / "model-enable-failed").exists():
                return ""
            link = model.parent / "default.target.wants" / model.name
            link.parent.mkdir(exist_ok=True)
            link.symlink_to(model)
            (home / "model-enabled").touch()
            return ""
        if "start" in args:
            line = next(
                s for s in model.read_text().splitlines() if s.startswith("ExecStart=")
            )
            start_model(line.removeprefix("ExecStart="))
            return ""
    if command == "/usr/bin/systemctl" and "show" in args:
        if (home / "vendor-unit").exists():
            return "FragmentPath=/usr/lib/systemd/user/openclaw-gateway.service"
        if (home / "oom").exists():
            return (
                f"FragmentPath={unit}\nUnitFileState=enabled\nActiveState=failed\n"
                "Result=oom-kill\nNRestarts=3\nEnvironment=guest-local-secret"
            )
        active = "active" if (home / "starts").exists() else "inactive"
        return (
            f"FragmentPath={unit}\nUnitFileState=enabled\n"
            f"ActiveState={active}\nControlGroup=/gateway"
        )
    if command == "/usr/bin/sv" and args[-1].endswith("/asb-local-model"):
        if "down" in args:
            return stop_model()
        if args[0] == "up":
            script = (Path(args[-1]) / "run").read_text()
            start_model(script.splitlines()[-1].removeprefix("exec "))
            return ""
        return "run: asb-local-model: (pid 456) 30s"
    if command == "/usr/bin/sv" and args[0] == "status":
        return "run: openclaw: (pid 123) 30s"
    if command == "/usr/bin/ss":
        if args[-1] == "sport = :8080":
            if (home / "signal-port-in-use").exists():
                return "LISTEN 0 128 127.0.0.1:8080 0.0.0.0:*"
            if (home / "proc/678").exists():
                return (
                    "LISTEN 0 128 127.0.0.1:8080 0.0.0.0:* "
                    'users:(("signal-cli",pid=678,fd=8))'
                )
            return ""
        if args[-1] == "sport = :8081":
            if (home / "model-running").exists():
                pid = 789 if (home / "foreign-listener").exists() else 456
                return (
                    "LISTEN 0 128 127.0.0.1:8081 0.0.0.0:* "
                    f'users:(("llama-server",pid={pid},fd=3))'
                )
            return "LISTEN 0 128 127.0.0.1:8081" if (home / "occupied").exists() else ""
        if not (home / "starts").exists():
            return ""
        if (home / "public-gateway").exists():
            return 'LISTEN 0 128 0.0.0.0:18789 0.0.0.0:* users:(("node",pid=123,fd=8))'
        if (home / "shared").exists():
            other = home / "proc/321"
            other.mkdir(exist_ok=True)
            (other / "cgroup").write_text("0::/other")
            return (
                "LISTEN 0 128 127.0.0.1:18789 0.0.0.0:* "
                'users:(("node",pid=123,fd=8),("other",pid=321,fd=3))'
            )
        return 'LISTEN 0 128 127.0.0.1:18789 0.0.0.0:* users:(("node",pid=123,fd=8))'
    raise AssertionError((command, args))


_run_command = subprocess.run


def run(args, **options):
    if Path(args[0]).name == "codex" and args[1:] == ("login", "status"):
        login = home / "codex-login"
        if login.exists():
            return subprocess.CompletedProcess(args, 0, "", login.read_text())
        return subprocess.CompletedProcess(args, 1, "", "Not logged in")
    if args[1:] == ("config", "validate"):
        config = (home / ".openclaw/openclaw.json").read_text()
        if (home / "invalid-original").exists() or (
            (home / "invalid-config").exists() and "asb-local" in config
        ):
            return subprocess.CompletedProcess(args, 1, "", "guest-local-secret")
    if args[1:4] == ("infer", "model", "run") and (home / "infer-timeout").exists():
        raise subprocess.TimeoutExpired(
            args, options["timeout"], stderr=b"guest-local-secret"
        )
    if (
        args[0] == "/usr/bin/curl"
        and "stdout" in options
        and (home / "http-failure").exists()
    ):
        return subprocess.CompletedProcess(args, 22, "", "guest-local-secret")
    if args[1] == "dashboard":
        return _run_command(args, **options)
    if args[1] == "./install-cli.sh" and (home / "fail-installer").exists():
        partial = home / ".openclaw/bin/openclaw"
        partial.parent.mkdir(exist_ok=True)
        partial.touch()
        return subprocess.CompletedProcess(args, 8, "", "")
    if args[1:] == ("gateway", "start") and (home / "timeout-start").exists():
        if not (home / "oom").exists():
            (home / "starts").touch()
        raise subprocess.TimeoutExpired(
            args, options["timeout"], stderr=b"guest-local-secret"
        )
    if args[1:] == ("gateway", "start") and (home / "fail-start").exists():
        return subprocess.CompletedProcess(args, 7, "", "")
    return subprocess.CompletedProcess(args, 0, simulate(args, **options), "")


class Ready(BytesIO):
    status = 200

    def open(self, url, timeout):
        if isinstance(url, request.Request):
            import json

            assert url.full_url == "http://127.0.0.1:8080/api/v1/rpc"
            assert url.get_method() == "POST"
            body = json.loads(url.data)
            assert body == {
                "jsonrpc": "2.0",
                "id": "listDevices",
                "method": "listDevices",
            }
            device_id = 2.0 if (home / "malformed-id").exists() else 2
            devices = [{"id": device_id, "name": (home / "phone-device").read_text()}]
            return Ready(json.dumps({**body, "result": devices}).encode())
        with (home / "readiness-checks").open("a") as trace:
            print(url, file=trace)
        if (home / "unhealthy").exists():
            return Ready(b'{"ready":false}')
        return Ready(b'{"ready":true}')


subprocess.run = run
request.build_opener = lambda *args: Ready()

if (home / "shared").exists() or (home / "oom").exists():
    time.monotonic = iter([0, 1000]).__next__

if (home / "services").exists():
    import os

    replace = Path.replace

    def interrupt_activation(path, target):
        if target == home / ".openclaw/openclaw.json":
            if (home / "before-activation").exists():
                os._exit(9)
            replace(path, target)
            if (home / "after-activation").exists():
                os._exit(9)
        else:
            replace(path, target)

    Path.replace = interrupt_activation
    rename = Path.rename

    def interrupt_after_publication(path, target):
        rename(path, target)
        if target == home / "services/asb-local-model":
            (target / "supervise").mkdir()
            (target / "supervise/ok").touch()
        if target == home / "services/openclaw" and (home / "interrupt-runit").exists():
            os._exit(9)

    Path.rename = interrupt_after_publication


if (home / "space").exists():
    import shutil
    from types import SimpleNamespace

    shutil.disk_usage = lambda path: SimpleNamespace(
        free=int((home / "space").read_text()) * 1024**2
    )
