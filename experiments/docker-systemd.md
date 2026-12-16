# Can ASB run OpenClaw under systemd in Docker?

On 2026-12-16, both the system manager and the user manager failed before they could start a service. Docker Desktop mounted cgroup v2 read-only. Creating a private cgroup namespace did not make that mount writable.

## Setup

Docker Desktop 29.10.1 on arm64, Linux containers, cgroup v2. The disposable test image used ASB's Ubuntu 24.04.5 digest. The image included systemd 255.4-1ubuntu8.19 and D-Bus. No host paths, extra capabilities, privileged mode or published ports were used.

Build the test image in an empty directory with this Dockerfile.

```dockerfile
FROM ubuntu@sha256:9c7f200c07e3d4a03e7249d2c16bf66a51120fb876aa2242cf31451412543289
ENV container=docker
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends systemd systemd-sysv dbus-user-session ca-certificates curl && useradd -m -u 1001 -s /bin/bash agent && mkdir -p /run/user/1001 /run/systemd/system /var/lib/systemd/linger && touch /var/lib/systemd/linger/agent && chown agent:agent /run/user/1001 && chmod 700 /run/user/1001
```

## Probes

The user manager had an agent-owned runtime directory and the systemd boot marker so it could get as far as setting up its control group. The root boot was a diagnostic comparison. ASB normally uses UID and GID 1001. The last probe adds temporary filesystems inside the container to isolate the next failure.

```sh
docker build -t asb-sd-probe:dec16 .
docker run --rm -t --network none --user 1001:1001 \
  -e XDG_RUNTIME_DIR=/run/user/1001 asb-sd-probe:dec16 \
  sh -c 'timeout 4 /lib/systemd/systemd --user --log-target=console --log-level=debug'
docker run --rm -t --network none asb-sd-probe:dec16 \
  /lib/systemd/systemd --log-target=console
docker run --rm -t --network none --cgroupns=private \
  --tmpfs /run --tmpfs /run/lock --tmpfs /tmp asb-sd-probe:dec16 \
  /lib/systemd/systemd --log-target=console
```

| Probe | Observed result |
| --- | --- |
| Agent user manager | Failed to create `/init.scope` on a read-only filesystem. No user bus was available. |
| PID 1 with default mounts, both agent and root | Mounting tmpfs at `/run` and `/run/lock` failed with operation not permitted. |
| PID 1 as root with tmpfs and private cgroup namespace | Failed to create `/init.scope` on the read-only cgroup mount. |

This rules out a package-only change on the tested engine. A systemd design would need a way to delegate a writable cgroup subtree while preserving isolation. Native Linux Docker remains untested.

## Control experiment with runit

The first control used the test image above with Docker's `--init`, the default bridge network and UID/GID 1001. During setup, root installed the Ubuntu `runit` package. The container command waited for the package, then ran `runsvdir /home/agent/services` as the agent. Docker inspection confirmed no added capabilities, privilege, host mounts or published ports.

As `agent`, the checksum-verified OpenClaw installer at revision `d8f98b6c6bcc6296fef81a2347bf6121138738d6` installed OpenClaw 2026.11.12 and selected Node 24.22.1. The following commands summarize the working setup with the launcher on PATH.

```sh
bash install-cli.sh --runtime-only --no-onboard --install-method npm --version 2026.11.12 --prefix "$HOME/runtime"
export PATH="$HOME/runtime/bin:$PATH"
openclaw config set gateway.mode local
openclaw config set gateway.bind loopback
openclaw doctor --generate-gateway-token --non-interactive
```

The executable `~/services/gateway/run` used OpenClaw's [external supervision mode](https://docs.openclaw.ai/cli/gateway/restart-and-supervision).

```sh
#!/bin/sh
cd "$HOME"
export OPENCLAW_SUPERVISOR_MODE=external
exec "$HOME/runtime/bin/openclaw" gateway run --bind loopback --port 18789
```

The first launch omitted token generation. The readiness endpoint returned true and `openclaw gateway health` passed, but `openclaw logs` refused access. Generating a guest-local token and restarting fixed log access. This required no model or provider credentials.

After two stop/start cycles, the gateway answered on loopback only (IPv4 and IPv6), native health and logs worked and the configuration checksum was unchanged. The first plain Docker stop exited zero but OpenClaw reported the previous process as a crash. Running `sv down` before the second stop avoided another crash report.

## Clean Ubuntu restart test

The second control started directly from the pinned Ubuntu image with `--init --user 1001:1001`. It had no systemd executable. Setup provisioned the agent account, runit 2.1.2-59ubuntu1, curl and CA certificates. It reused only the installed runtime and service script from the first control, then created fresh configuration and a fresh token before enabling the service.

This container command waits for provisioning and handles Docker stop. The test used a ten-second stop timeout.

```sh
export HOME=/home/agent
until test -d "$HOME/services" && command -v runsvdir >/dev/null; do sleep 1; done
trap 'if test -x "$HOME/services/gateway/run"; then sv -w 8 down "$HOME/services/gateway"; fi; exit 0' TERM INT
runsvdir "$HOME/services" &
wait "$!"
```

Docker stop exited zero. After Docker start, the fifth once-per-second probe of `http://127.0.0.1:18789/readyz` returned ready. The only listeners on port 18789 were `127.0.0.1` and `::1`. The initial CPU warning cleared by the next check at 12 seconds of gateway uptime. There was no recent crash entry. The configuration checksum matched, `openclaw gateway health` passed and `openclaw logs --limit 3 --plain` returned log output.

This proves the startup and shutdown path on Docker Desktop. The test used a disposable container with a new startup command. Existing ASB containers still start with `sleep infinity`. Migration, native Linux testing and ASB integration remain open.
