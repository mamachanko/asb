# Native OpenClaw upgrades under Docker and runit

19 December 2026 · ASB [e6db5a5](https://github.com/mamachanko/asb/commit/e6db5a5a9c7c2b4ab3b4238c73f23778ac2064de)

**Both upgrades worked in place. The dry run failed on both running gateways, but only the first upgrade needed a manual stop and start.** Neither upgrade required an uninstall, a new machine or a second install script.

| Installed → target | Native preview while running | Native upgrade while running | Verified result |
| --- | --- | --- | --- |
| 2026.11.12 → 2026.12.15 | Refused | Refused | Stopped through runit, previewed and upgraded, then started through runit. Healthy on 2026.12.15. |
| 2026.12.15 → 2026.12.16 | Refused | Succeeded | OpenClaw restarted the gateway. Healthy on 2026.12.16, including after a container restart. |

[Recorded observations](results.json) include selected JSON fields, exit codes, wall times and gateway checks. The experiment used one disposable Docker machine and synthetic data. I deliberately tried each stable upgrade after the corresponding preview refused. On a working machine, investigate a refusal before proceeding.

See the [interactive terminal captures](terminal.md) for a later upgrade to 2026.12.20. On Docker the wizard and plain update both refused. Supplying the exact release worked.

## What worked with the original gateway running?

I created a disposable Ubuntu 24.04 ARM64 container with ASB, installed OpenClaw 2026.11.12 and ran its own updater as `agent`. OpenClaw detected npm and the private Node 24.22.1 prefix. It recommended 2026.12.16 on the default stable channel. I chose 2026.12.15 for the first upgrade so I could also test the newer updater on a subsequent release.

| Native command on 2026.11.12 | Exit | Observation |
| --- | ---: | --- |
| `openclaw update status --json` | 0 | Reported availability and a service inspection error. OpenClaw could not find a supported service manager. |
| `openclaw update --dry-run --json` | 1 | Refused with `gateway-stop-unverified`. |
| `openclaw update --tag 2026.12.15 --dry-run --json` | 1 | Same refusal for an exact release. |
| `openclaw update --tag 2026.12.15 --no-restart --dry-run --json` | 1 | Same refusal with automatic restart disabled. |
| `openclaw update --tag 2026.12.15 --json` | 1 | Same refusal after 75.6 seconds. No package replacement. |

The gateway kept the same process ID, served 2026.11.12 on loopback and passed both native health and ASB status checks. Each refused preview produced a failed run in OpenClaw’s history. A preview can therefore affect the next status report even when no release changes.

## What changed when runit stopped the gateway?

I checked the runit script against ASB’s saved service digest, stopped it with `sv -w 90 down "$HOME/services/openclaw"` and checked that port 18789 had no listener. The same exact preview then succeeded in 6.7 seconds. It reported the expected source and target versions, `downgradeRisk: false`, `restart: true` and no notes. The plan included a service restart.

I repeated the upgrade without any restart flags. A second agent shell could see `activeRun.phase` reach `validating` through `openclaw update status --json` while the gateway was down.

The update took 207.8 seconds and exited 0. Its JSON reported `status: "ok"` and `run.status: "succeeded"`. The CLI reported 2026.12.15. **The service was still down and nothing was listening on port 18789.** The updater explained on stderr that it had skipped the restart.

I ran `sv up "$HOME/services/openclaw"`. Within 23 seconds the local readiness endpoint returned true. A connected `openclaw gateway probe --json` reported 2026.12.15 at `ws://127.0.0.1:18789`, and `openclaw gateway health --json` returned `ok: true`.

## Could the newer updater handle a running gateway?

Yes. Both the default preview and `openclaw update --tag 2026.12.16 --dry-run --json` returned `gateway-stop-unverified` again. The same gateway process continued serving 2026.12.15.

I left it running and tried `openclaw update --tag 2026.12.16 --json`. A second shell observed `activeRun.phase` at `staging`. After 104.7 seconds the command exited 0 and returned the run directly, with `status: "succeeded"`, `verification.runningVersion: "2026.12.16"` and `verification.versionMatch: true`. The process changed. The new listener was a child of the process supervised by runit. The connected probe, health check and readiness endpoint agreed.

The [2026.12.15 command dispatcher](https://github.com/openclaw/openclaw/blob/v2026.12.15/src/cli/update-cli/update-command-admission-report.ts#L116-L146) explicitly skips the release updater for dry runs. A real package update can [enter that updater](https://github.com/openclaw/openclaw/blob/v2026.12.15/src/cli/update-cli/update-command-admission-report.ts#L180-L220) and [request a restart through the live gateway](https://github.com/openclaw/openclaw/blob/v2026.12.15/src/update/cli.ts#L391-L428). That explains how the two commands could disagree on the same machine.

I stopped the container and started the same machine again through ASB. OpenClaw reported a committed trial and the gateway served 2026.12.16. Native status still identified an npm package but now reported its root as `~/.openclaw/git-install/openclaw`. The runit script had not changed.

Three preview checks on 2026.12.16 distinguished different cases.

| Target | Result |
| --- | --- |
| Current stable | Exit 0. Planned plugin checks and a possible restart if plugins changed. I did not apply it. |
| Published 2026.12.18-beta.2 | Exit 1, `gateway-stop-unverified`. I did not install the beta. |
| Unpublished 9999.1.1 | Exit 1, `target-metadata-preflight`, with npm `E404`. |

The last preview appeared in update history as a failure while the gateway remained healthy. The 2026.12.16 CLI also warned on stderr that the installed Node 24.22.1 was below its recommended patch level. I left Node unchanged.

## What did ASB see?

Before the upgrade, `asb machine status upgrade-docker --json` reported a healthy 2026.11.12 gateway. Both before and after the manual start, the same command exited 0 with this `openclaw` object.

```json
{
  "installed": null,
  "version": null,
  "gateway": "unknown",
  "detail": "Cannot verify the installed OpenClaw version."
}
```

Both upgrades left `~/.openclaw/.asb-managed` at `installed 2026.11.12`. The [ASB ownership check](https://github.com/mamachanko/asb/blob/e6db5a5a9c7c2b4ab3b4238c73f23778ac2064de/src/asb/_guest_openclaw.py#L314-L334) rejects a mismatch between this marker and the CLI. The runit script still matched its original receipt.

I isolated the cause after the restart. Once I had independently verified the selected build, live version, health and service receipt, I temporarily changed only the recorded version in the disposable container. ASB immediately reported a healthy 2026.12.16 gateway. Restoring the original marker returned ASB to `unknown`. The gateway kept running throughout.

The workspace note, `Europe/Berlin` timezone and gateway token survived both upgrades and the container restart. I compared the token by digest. The configuration file’s digest changed on the first upgrade and stayed the same on the second. I did not test a model, provider login, conversation history or a real VPS.

## Implications for ASB

- Start discovery with `openclaw update status --json`. Show the recommendation separately from any preview refusal. Never stop a gateway just to answer an availability check or a dry run.
- Preserve the native reason and explain when the preview could not assess a live runit gateway. One successful live update after a refused preview is too little evidence for a blanket override.
- Ask for permission before interrupting service. When OpenClaw reports success, check what is actually listening before starting a stopped service or claiming completion.
- Record the approved transition so a retry can distinguish it from an unrelated external change. Verify the service identity and live version before updating ASB’s record.

## Reproducing the setup

Use an empty inventory and synthetic data. These commands create the baseline used above.

```sh
asb machine create --backend docker --name upgrade-docker
asb openclaw install upgrade-docker --version 2026.11.12
asb machine shell upgrade-docker <<'GUEST'
mkdir -p "$HOME/.openclaw/workspace"
echo 'ASB native upgrade trial' > "$HOME/.openclaw/workspace/asb-upgrade-check.txt"
openclaw config set agents.defaults.userTimezone Europe/Berlin
openclaw update status --json
GUEST
```

Run native commands as `agent` in the guest and ASB status on the host. Wall times include shell startup and host checks. The default stable suggestion can change. I removed the experiment container after checking ASB’s ownership labels and verified that its inventory had no containers left.
