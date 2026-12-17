# OpenClaw on an existing machine

[Implementation spec · Issue #61](https://github.com/mamachanko/asb/issues/61)

Installation is an explicit step after machine creation on both Docker and Hetzner. The [ownership decision](adr/0002-openclaw-lifecycle.md) applies to both.

## First milestone

The gateway runs as `agent`, listens only on loopback and answers a live readiness check. It survives shell exit and returns after a machine restart. Operators can inspect logs. Installation may initialize the state required to start the gateway without asking for provider credentials or a model.

## Commands and ownership

Each machine can have one ASB-managed OpenClaw installation with one gateway and multiple agents. The machine name or ID identifies the installation.

- `asb openclaw install [machine] [--start]` installs and starts a missing gateway, verifies a healthy one without restarting it, or attempts to repair a stopped or incomplete installation. Preserve existing configuration.
- `asb openclaw logs [machine] [--follow]` shows recent gateway logs or streams them live. Use native OpenClaw logs. If gateway startup fails, label and show supervisor output so the operator can diagnose the failure.

Both commands accept a name or stable ID. In a terminal, omitting the selector uses the sole eligible machine or opens a picker. Require an explicit selector outside a terminal. Show the selected target before making changes.

For a stopped machine, installation requires confirmation to start it or an explicit `--start`. Status and logs never start a machine.

Use OpenClaw's conventional per-user installation and configuration locations. Put `openclaw` on the agent's shell PATH so `openclaw --version`, `openclaw gateway health` and `openclaw logs` work directly after `asb machine shell`.

## Installation and recovery

Show progress as each step completes, following the machine creation experience. Before reporting success, verify that the agent can invoke OpenClaw, the supervisor will start it at boot, and the expected gateway runs as the agent and owns the loopback-only listener. Check live readiness, native gateway health and authenticated log access.

Allow only one installation at a time per machine. On failure, preserve progress, identify the failed step and show the commands to inspect logs and retry installation. If ASB finds an independently installed OpenClaw, describe it and stop before changing its service, configuration or credentials.

## Versions

ASB pins the OpenClaw release on both backends. On Linux, use the [OpenClaw CLI installer](https://docs.openclaw.ai/install/installer) in npm mode with an explicit OpenClaw version. Let the installer select and provision its private Node.js runtime. ASB omits `--node-version` and uses the installed launcher so it need not know the versioned Node.js path.

The pin governs fresh installations. If a healthy installation differs from the pin, report its installed version and leave it running unchanged.

## Service supervision

Use [runit on Docker and systemd on Hetzner](adr/0003-gateway-supervision.md). Both supervise the gateway as `agent` and start it when the machine boots. On Docker, handle SIGTERM by stopping the gateway before the container exits.

Start runit on every new Docker machine, even before a runtime is installed. On older containers started with `sleep infinity`, explain that persistent services require a newer machine before attempting installation. Never recreate the container automatically.

The [Docker Desktop experiment](../experiments/docker-systemd.md) showed that a gateway can pass health checks while denying log access. Provision a guest-local credential for native logs and verify that the agent can read them.

## Status

`asb machine status` is the primary view of the machine and its runtimes. It shows provider state, the last machine readiness result and a separate OpenClaw section. On a running machine, check the gateway live through Docker exec or SSH. A gateway failure leaves machine readiness unchanged.

- If OpenClaw is absent, show “Not installed” and suggest the install command.
- If the gateway is unhealthy, show the reason and suggest inspecting logs.
- If the guest is unreachable or stopped, keep the provider result visible and show gateway health as unknown with the reason. Never infer absence from an access failure.

Keep `machine ls` lightweight and omit a dedicated OpenClaw status command from the first milestone.

`machine status --json` preserves all existing fields and adds an `openclaw` object with `installed`, `version` and `gateway`. Reflect the same live result as the terminal report. Reserve `installed: false` for confirmed absence.

## Diagnostics

`asb machine doctor` checks the machine and installed runtimes on both backends. Skip an absent runtime. A failed gateway check fails the overall diagnosis while preserving successful machine checks. Running OpenClaw's own doctor is a separate follow-up.

## Acceptance testing

Exercise the installed CLI against real Docker and Hetzner machines before declaring the milestone complete. Use the same lifecycle on each backend.

1. Create a disposable machine and install OpenClaw.
2. Verify status, logs and the agent's shell commands.
3. Repeat installation and verify that the healthy gateway stays running with unchanged configuration.
4. Restart the machine and verify automatic gateway recovery.
5. Interrupt the gateway and verify recovery.
6. Delete the test machine. Attempt cleanup even after failures and identify any resources that remain.

Parameterize one set of installed CLI scenarios over both backends. Fixtures own provisioning, restart, fault injection and cleanup. Use unique names and isolated temporary inventories. Always attempt cleanup, including on failure. Report leaked resource IDs and the exact recovery command.

| Verification command | Coverage |
| --- | --- |
| `./scripts/verify` | Existing full checks plus real Docker integration. Fail clearly if Docker is unavailable. |
| `./scripts/verify unit` | Fast tests without live infrastructure |
| `./scripts/verify integration` | Real Docker lifecycle |
| `./scripts/verify integration --hetzner` | Real Docker and Hetzner lifecycles, local only |

CI calls the same local commands and requires Docker on every full verification. Continue running simulated Hetzner tests in CI. Reject live Hetzner in CI, including manual runs. Locally require both an explicit `--hetzner` flag and a valid `HCLOUD_TOKEN` without a further prompt. An exported token alone must never trigger provisioning.

## Follow-ups

- Add explicit gateway start, stop and restart commands, plus intentional OpenClaw upgrade and uninstall operations.
- Explore migration for older Docker machines.
- Define a minimal configuration for a newly installed OpenClaw runtime.
- Collect `openclaw doctor` reports on both backends and bring a fresh installation to zero outstanding findings. A clean report is a separate milestone from gateway readiness.
- Add doctrine, agent setup and provider authentication.
