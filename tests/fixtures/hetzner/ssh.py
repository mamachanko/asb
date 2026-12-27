"""Simulate SSH and the guest's first-boot record in separate CLI processes."""

import atexit
import json
import os
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path

from simulated_guest import (
    benchmark_response,
    doctor_response,
    exec_guest,
    guest_command,
    run_tui,
)

HOST_KEY = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHpj4ghnVu6aNHGpnGO2WFo7SCEM2p0kVUVV7ZuuirII"
)
fixture = Path(os.environ["ASB_HETZNER_FIXTURE"])
binary = Path(sys.argv[0]).name
if binary == "ssh-add":
    assert sys.argv[1:] == ["-L"]
    agent = Path(os.environ["SSH_AUTH_SOCK"])
    with (fixture / "agent-queries").open("a") as queries:
        queries.write(f"{agent}\n")
    if not agent.is_file():
        sys.exit(2)
    print(agent.read_text(), end="")
    sys.exit(0)

if binary == "ssh" and sys.argv[1] == "-G":
    ssh = os.environ["ASB_REAL_SSH"]
    config = fixture / "ssh_config"
    os.execv(
        ssh,
        [ssh, "-F", str(config) if config.is_file() else "/dev/null", *sys.argv[1:]],
    )

state_file = fixture / "guest.json"
state = json.loads(state_file.read_text())
commands = state["commands"]


def simulate_raw_exit():
    if os.getenv("ASB_TEST_RAW_EXIT"):
        import tty

        atexit.register(tty.setraw, sys.stdin.fileno(), tty.TCSANOW)


def record(command):
    commands.append(command)
    temporary = state_file.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(state))
    temporary.replace(state_file)
    if error := state.get("ssh_errors", {}).get(command):
        print(error, file=sys.stderr)
        sys.exit(255)


if binary == "ssh-keyscan":
    assert "ed25519" in sys.argv
    if "address" in state:
        assert sys.argv[-1] == state["address"]
    record("keyscan")
    if state["mode"] == "scan-timeout" or commands.count("keyscan") <= state.get(
        "unavailable_scans", 0
    ):
        sys.exit(1)
    print(f"{sys.argv[-1]} {state.get('scan_key', HOST_KEY)}")
else:
    assert sys.argv[1:3] == ["-F", "/dev/null"]
    assert "StrictHostKeyChecking=yes" in sys.argv
    assert "ForwardAgent=no" in sys.argv
    assert "GlobalKnownHostsFile=none" in sys.argv
    expected_identity = state.get("identity")
    if expected_identity:
        assert "IdentityAgent=SSH_AUTH_SOCK" in sys.argv
        assert "IdentitiesOnly=yes" in sys.argv
        assert os.environ["SSH_AUTH_SOCK"] == state["socket"]
        identity = Path(sys.argv[sys.argv.index("-i") + 1])
        assert identity.name == "identity.pub"
        assert identity.read_text() == f"{expected_identity}\n"
    else:
        assert "IdentityAgent=SSH_AUTH_SOCK" not in sys.argv
        if "identity_path" in state:
            assert sys.argv[sys.argv.index("-i") + 1] == state["identity_path"]
    direct = "-W" in sys.argv
    address = sys.argv[-1 if direct or "-N" in sys.argv else -2]
    if "address" in state:
        assert address == state["address"]
    host_alias = next(
        arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("HostKeyAlias=")
    )
    known_hosts = next(
        arg.split('"')[1] for arg in sys.argv if arg.startswith("UserKnownHostsFile=")
    )
    machine_id = host_alias.removeprefix("asb-")
    record_path = fixture / ".asb" / "machines" / f"{machine_id}.json"
    saved_key = json.loads(record_path.read_text())["hetzner"]["host_public_key"]
    assert Path(known_hosts).read_text() == f"{host_alias} {saved_key}\n"
    if saved_key != state.get("host_key", HOST_KEY):
        record("host-key-rejected")
        print("Host key verification failed.", file=sys.stderr)
        sys.exit(255)
    role = sys.argv[sys.argv.index("-l") + 1]
    command = "" if direct or "-N" in sys.argv else sys.argv[-1]
    if state["mode"] == "timeout":
        record("ssh-timeout")
        print(
            f"ssh: connect to host {sys.argv[-2]} port 22: Operation timed out",
            file=sys.stderr,
        )
        sys.exit(255)
    if "-S" in sys.argv and "-M" not in sys.argv:
        assert "ProxyCommand=false" in sys.argv
        control = Path(sys.argv[sys.argv.index("-S") + 1])
        assert control.is_socket()
        assert str(control) == (fixture / "ssh-control-path").read_text()
        os.kill(int((fixture / "active-master").read_text()), 0)
        if state.get("max_sessions") == 1 and (fixture / "active-session").exists():
            print("Session open refused", file=sys.stderr)
            sys.exit(255)
    if "-S" in sys.argv and "Unexpected SSH login user" in command:
        assert role == "agent" and "-T" in sys.argv
        assert "Unexpected SSH login user" in command
        assert "Agent has unexpected group memberships" in command
        assert "An SSH agent was forwarded" in command
        program, action = shlex.split(command.split("\n/usr/bin/python3 -c ", 1)[1])
        assert action in {"web-watch", "tui"}
        record("agent-policy")
        if state.get("gateway") in {"absent", "failed", "inaccessible"}:
            sys.exit(1)
        if action == "tui" and state.get("fresh_openclaw"):
            result = subprocess.run(
                guest_command(fixture, program, action),
                env={**os.environ, "HOME": str(fixture)},
                capture_output=True,
                timeout=10,
            )
            if result.returncode:
                sys.exit(result.returncode)
            assert result.stdout == b"asb-tui-ready\n"
        if "-M" not in sys.argv:
            assert action == "tui"
            print("asb-tui-ready")
            sys.exit(0)
    if "-M" in sys.argv:
        assert role == "agent" and "-T" in sys.argv
        assert "ControlPersist=no" in sys.argv
        with (fixture / "ssh-relays").open("a") as log:
            log.write("master\n")
        if state.get("mux") == "unsupported":
            sys.exit(255)
        control = Path(sys.argv[sys.argv.index("-S") + 1])
        assert control.parent.stat().st_mode & 0o777 == 0o700
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(control))
            if "-N" not in sys.argv:
                (fixture / "active-session").touch()
            (fixture / "active-master").write_text(str(os.getpid()))
            (fixture / "ssh-control-path").write_text(str(control))
            if "-N" not in sys.argv:
                assert action == "web-watch"
                exec_guest(fixture, program, action)
            sys.stdin.buffer.read()
        sys.exit(0)
    if direct:
        from asb._guest_openclaw import relay

        assert "-S" in sys.argv and role == "agent" and "-T" in sys.argv
        assert sys.argv[sys.argv.index("-W") + 1] == "127.0.0.1:18789"
        with (fixture / "ssh-relays").open("a") as log:
            log.write("direct\n")
        if state.get("mux") == "forwarding-denied":
            sys.exit(255)
        (fixture / "active-ssh").write_text(str(os.getpid()))
        relay(state["gateway_port"])
        sys.exit(0)
    if "xccdf eval --profile" in command:
        assert role == "admin" and "--remediate" not in command
        assert sys.stdin.buffer.read() == b"pinned test data"
        record("benchmark")
        if state.get("scanner_error"):
            sys.exit(42)
        print(json.dumps(benchmark_response()))
    elif (response := doctor_response(command)) is not None:
        record("diagnostic")
        print(json.dumps(response))
    elif "systemctl reboot" in command:
        assert role == "admin"
        allocated = json.loads(record_path.read_text())["hetzner"]
        assert allocated["reboot_pending"] is True
        assert allocated["reboot_boot_id"] == state["boot_id"]
        assert state["boot_id"] in command
        if not state.get("stuck"):
            state["boot_id"] = "11111111-2222-4333-8444-555555555555"
            state["reboot_pending"] = state.get("persistent", False)
        if state.get("swap_key"):
            state["host_key"] = "changed"
        record("reboot")
    elif command == "cat /proc/sys/kernel/random/boot_id":
        assert role == "admin"
        record("boot-id")
        print(state["boot_id"])
    elif "/var/lib/asb/first-boot" in command:
        assert role == "admin"
        assert command.endswith("observe /var/lib/asb/first-boot")
        record("observe")
        attempt = commands.count("observe")
        observe_errors = state.get("observe_errors", [])
        if attempt <= len(observe_errors):
            print(observe_errors[attempt - 1], file=sys.stderr)
            sys.exit(255)
        if state["mode"] == "disconnect" and attempt > 1:
            print("Connection closed during package verification", file=sys.stderr)
            sys.exit(255)
        if state["mode"] == "failed":
            print(
                json.dumps(
                    {
                        "state": "failed",
                        "detail": "Unable to refresh the Ubuntu security package index",
                        "reboot_pending": False,
                    }
                )
            )
            sys.exit(0)
        active = state["mode"] in {"boot-active", "disconnect"}
        print(
            json.dumps(
                {
                    "state": "active" if active else "completed",
                    "updating": active,
                    "detail": "Applying Ubuntu security updates"
                    if active
                    else "Updates verified",
                    "reboot_pending": None
                    if active
                    else state.get("reboot_pending", False),
                }
            )
        )
    elif "Unexpected SSH login user" in command:
        assert role in {"admin", "agent"}
        record(f"{role}-policy")
    elif "Worktrunk Bash function is missing" in command:
        assert role == "agent"
        assert "--login -ic" in command
        record("agent-readiness")
        if not state.get("agent_ready", True):
            print("Worktrunk Bash function is missing.", file=sys.stderr)
            sys.exit(1)
        if shlex.split(command)[-1] and not state.get("signal_cli_ready", True):
            print("signal-cli pin differs.", file=sys.stderr)
            sys.exit(1)
        if "t3 --version" in command and not state.get("coding_tools_ready", True):
            print("T3 Code pin differs.", file=sys.stderr)
            sys.exit(1)
    elif "asb-agent-dependencies-" in command:
        assert role == "admin"
        if state.get("reboot_after_dependencies"):
            state["reboot_pending"] = True
        record("agent-dependencies")
    elif "Install" in command and "install_tool" in command:
        assert role == "agent"
        record("agent-install")
        if state.get("progress"):
            print("Installing nvim 0.12.6.", flush=True)
            print("nvim 0.12.6 installed.", flush=True)
            print("Installing yq 4.52.2.", flush=True)
            print("Log record with guest-private-secret", file=sys.stderr, flush=True)
            for _ in range(100):
                if (state_file.parent / "allow-furnish").is_file():
                    break
                time.sleep(0.05)
        if state.get("furnish_error"):
            time.sleep(1)
            print(state["furnish_error"], file=sys.stderr)
            sys.exit(1)
        state["agent_ready"] = True
        if "install_tool signal-cli " in command:
            state["signal_cli_ready"] = True
        if "install_tool claude " in command and "install_tool t3 " in command:
            state["coding_tools_ready"] = True
        state_file.write_text(json.dumps(state))
        print("yq 4.52.2 installed.")
    elif command.endswith("signal-cli --version"):
        assert role == "agent" and "-T" in sys.argv
        os.environ.update(HOME=str(fixture), PATH="/usr/bin:/bin")
        os.execv("/bin/sh", ["sh", "-c", command])
    elif "signal-setup" in command:
        assert role == "agent" and "-T" in sys.argv
        _, _, program, *args = shlex.split(command.removeprefix("exec "))
        os.environ.update(HOME=str(fixture), PATH="/usr/bin:/bin", XDG_DATA_HOME="")
        if state.get("fresh_openclaw"):
            exec_guest(fixture, program, *args)
        os.execv(sys.executable, [sys.executable, "-c", program, *args])
    elif (
        state.get("fresh_openclaw")
        and role == "agent"
        and command.startswith(("/usr/bin/python3 -c ", "exec python3 -c "))
    ):
        _, _, program, *args = shlex.split(command.removeprefix("exec "))
        exec_guest(fixture, program, *args)
    elif " signal-channel hetzner " in command:
        assert role == "agent"
        print("skip" if command.endswith(" null") else "absent")
    elif command.endswith(" codex-setup hetzner"):
        assert role == "agent"
        print("skip")
    elif command.endswith(" model-status hetzner"):
        if delay := state.get("model_delay"):
            time.sleep(delay)
        print(json.dumps(dict(installation="absent", service="absent", selected=False)))
    elif command.endswith(" dashboard"):
        assert role == "agent"
        _, _, program, *args = shlex.split(command)
        exec_guest(fixture, program, *args)
    elif "gateway_port" in state and command.startswith("exec python3 "):
        assert role == "agent"
        if state.get("mux") == "forwarding-denied":
            assert "-S" in sys.argv
        _, _, _, program, *args = shlex.split(command)
        assert args == ["relay", "hetzner", "18789"]
        with (fixture / "ssh-relays").open("a") as log:
            log.write("exec\n")
        (fixture / "active-ssh").write_text(str(os.getpid()))
        exec_guest(fixture, program, "relay", "hetzner", str(state["gateway_port"]))
    elif command.endswith(" preflight"):
        assert role == "agent"
        print(json.dumps({"version": "2026.11.12"}))
    elif command.endswith("loginctl enable-linger agent"):
        assert role == "admin"
        (fixture / "linger").touch()
        if state.get("fail_linger"):
            for _ in range(200):
                if not (fixture / "hold-linger").exists():
                    break
                time.sleep(0.05)
            print("token=private-credential", file=sys.stderr)
            sys.exit(1)
    elif command.endswith((" observe", " status")):
        assert role == "agent"
        record("gateway")
        gateway = state.get("gateway")
        if gateway == "inaccessible":
            sys.exit(1)
        passed = None if gateway == "absent" else gateway != "failed"
        print(
            json.dumps(
                {
                    "installed": passed is not None,
                    "version": "2026.11.12" if passed is not None else None,
                    "passed": passed,
                    "detail": {
                        True: "OpenClaw 2026.11.12 · agent · loopback port 18789"
                        " · enabled at boot",
                        False: "Gateway failed",
                        None: "OpenClaw has not been installed.",
                    }[passed],
                }
            )
        )
    elif command == "true":
        assert role == "agent"
        record("startup")
    elif command == "exec /home/agent/.local/bin/openclaw tui":
        assert role == "agent" and "-tt" in sys.argv
        with (fixture / "ssh-relays").open("a") as log:
            log.write("tui\n" if "-S" in sys.argv else "tui-exec\n")
        run_tui()
    elif command == "exec /home/agent/.local/bin/codex login --device-auth":
        assert role == "agent"
        simulate_raw_exit()
        print("Follow the device sign-in instructions")
        if state.get("fresh_openclaw") and not state.get("login_exit"):
            (fixture / "codex-login").write_text("Logged in using ChatGPT\n")
        sys.exit(state.get("login_exit", 0))
    elif command in {"exec /bin/bash", "exec /bin/bash -l"}:
        assert role in {"admin", "agent"}
        if role == "admin":
            assert command == "exec /bin/bash -l"
            tty = "-tt" if sys.stdin.isatty() and sys.stdout.isatty() else "-T"
            assert tty in sys.argv
        else:
            assert ("-tt" in sys.argv) == command.endswith("-l")
        simulate_raw_exit()
        record(f"{role}-shell")
        print(f"{role} /home/{role} sandbox", flush=True)
        for line in sys.stdin:
            if line.startswith("exit"):
                sys.exit(int(line.removeprefix("exit").strip() or "0"))
    else:
        raise AssertionError(f"Unexpected guest command for {role}")
