# Supervise the gateway with runit on Docker and systemd on Hetzner

The gateway must return after a machine restart and run as `agent` on both backends. In the [Docker Desktop experiment](../../experiments/docker-systemd.md), both systemd managers needed to create a control group on a read-only mount. We chose to preserve Docker isolation and accept a different supervisor on each backend.

On Docker, runit supervises `openclaw gateway run` as `agent`. On container shutdown, stop the gateway gracefully before exiting. Otherwise OpenClaw can record an ordinary stop as a crash even when the container exits successfully.

On Hetzner, use OpenClaw's native systemd user service and enable lingering so the gateway starts at boot without an interactive login.
