# What OpenClaw shows in a Docker terminal

25 December 2026 · [ASB 055a800](https://github.com/mamachanko/asb/commit/055a80051ae2e2b488c729996c1afbd877cb73ea) · OpenClaw 2026.12.15 → 2026.12.20

**The command mattered.** On the same running gateway, `openclaw update` refused and `openclaw update --tag 2026.12.20` upgraded without a confirmation prompt. OpenClaw printed its own progress and restarted the gateway. ASB still considered the installation unverifiable.

I opened `asb machine shell upgrade-tty` on a fresh ASB Docker machine. Both input and output were terminals. I ran the commands as `agent` in a 106-column, 36-row terminal with no JSON, automatic confirmation or restart flags. The CLI and live loopback gateway started on 2026.12.15. The shell had no `OPENCLAW_SUPERVISOR_MODE` override. The gateway ran under runit.

The blocks below are terminal snapshots with color codes and empty trailing rows removed. Line wrapping, repeated messages and truncated words are as captured. Times are approximate, sampled every third of a second. I checked exit codes in the shell after each command.

## What worked

The stable release reported by OpenClaw was 2026.12.20. I supplied it as an exact target after checking that the original gateway was still running. This was an independent test on a disposable machine. ASB should never silently retry a refusal with different arguments.

At 1.7 seconds, OpenClaw displayed a run ID.

```text
agent@7171099d6360:~$ openclaw update --tag 2026.12.20
│
◇
Update run: 6ff9a2bb-689b-4f5d-8555-4e91c8c94a4d
```

The next visible change was `activating: activating` at 48.4 seconds. At 50.4 seconds, the shell prompt returned with exit 0. I supplied no input during this command.

```text
agent@7171099d6360:~$ openclaw update --tag 2026.12.20
│
◇
Update run: 6ff9a2bb-689b-4f5d-8555-4e91c8c94a4d
activating: activating
finished: restarting
✅ OpenClaw updated to 2026.12.20.
For details, open Settings → Updates in the OpenClaw app or run `openclaw update status` in your terminal.
agent@7171099d6360:~$
```

## What happened before that command

### 1. Check for an update

Exit 0. OpenClaw identified the saved channel and suggested the unqualified command. It also warned that it could not inspect the service manager.

```text
agent@7171099d6360:~$ openclaw update status
│
◇
OpenClaw update status

┌──────────┬─────────────────────────────────────────────────────────────────────────────────────────────┐
│ Item     │ Value                                                                                       │
├──────────┼─────────────────────────────────────────────────────────────────────────────────────────────┤
│ Install  │ npm                                                                                         │
│ Channel  │ stable (default)                                                                            │
│ Update   │ available · npm · npm update 2026.12.20 · deps unknown                                      │
└──────────┴─────────────────────────────────────────────────────────────────────────────────────────────┘

service command unavailable: busctl --user machine Manager.Version: error; Command failed during launch or
 output capture (ENOENT)\nNo supported service manager detected. Manage the Gateway through the supervisor
 or terminal that started it.
Update available (npm 2026.12.20). Run: openclaw update
agent@7171099d6360:~$
```

### 2. Try a preview

Exit 1. The native dry run already prints phase names. The error concerns service inspection. No package was replaced.

```text
agent@7171099d6360:~$ openclaw update --dry-run
│
◇
Phase: requested
Phase: staging
Phase: validating
Phase: finished

⚠️ OpenClaw couldn't finish updating.
Update failed while validating the update (gateway-stop-unverified). Exit code: 1; Gateway service inspect
ion is unavailable; package replacement cannot proceed safely. Stop the Gateway through its syste Failing
check target-metadata-preflight (gateway-stop-unverified): Gateway service inspection is unavailable; pack
age replacement cannot proceed safely. Stop the Gateway through its systemd user/system unit, its original
 terminal, or openclaw gateway stop, then rerun Failing check managed-service (service-manager-unavailable
): No supported service manager detected. Manage the Gateway through the supervisor or terminal that start
ed it. Failed step: gateway-stop-unverified.
Next: Gateway service inspection is unavailable; package replacement cannot proceed safely. Stop the Gatew
ay through its systemd user/system unit, its original terminal, or openclaw gateway stop, then rerun openc
law update. Run openclaw gateway status --deep --json to inspect the service failure. No package replaceme
nt was attempted. No supported service manager detected. Manage the Gateway through the supervisor or term
inal that started it. Gateway service inspection is unavailable; automatic service restart was skipped. An
y recorded service definition was left unchanged; inspect it with `openclaw gateway status --deep`. A Gate
way (pid 6418, state owner since 2026-12-25T11:45:33.196Z) holds the state. Stop the Gateway through its o
wner (`openclaw gateway stop --force` for the managed service), then run `openclaw update repair`.
agent@7171099d6360:~$
```

### 3. Follow the suggestion from status

Exit 1. This was the entire interaction. There was no prompt.

```text
agent@7171099d6360:~$ openclaw update
│
◇
Use the external supervisor's update workflow to stop, update, and restart the Gateway.
agent@7171099d6360:~$
```

The same runit process (PID 6418) and CLI version remained in place.

### 4. Inspect the wizard

I pressed Enter to keep the current channel.

```text
agent@7171099d6360:~$ openclaw update wizard
│
◇
│
◆  Update channel
│  ● Keep current (stable) (stable (default))
│  ○ Stable
│  ○ Extended Stable
│  ○ Beta
│  ○ Dev
│  ↑/↓ to navigate • Enter: confirm
└
```

I pressed Ctrl+C at the restart question.

```text
agent@7171099d6360:~$ openclaw update wizard
│
◇
│
◇  Update channel
│  Keep current (stable)
│
◆  Restart the gateway service after update?
│  ● Yes / ○ No
└
```

Cancellation returned exit 0. The final screen included the highlighted default even though I cancelled.

```text
agent@7171099d6360:~$ openclaw update wizard
│
◇
│
◇  Update channel
│  Keep current (stable)
│
■  Restart the gateway service after update?
│  Yes
│
Update cancelled.
agent@7171099d6360:~$
```

### 5. Preview the exact target

`openclaw update --tag 2026.12.20 --dry-run` also exited 1 with `gateway-stop-unverified`. The output after the command line was identical to the earlier preview. I then ran the [exact release command](#what-worked).

## What was running afterward

`openclaw update status` exited 0. It showed the CLI, selected release and observed gateway together. It also printed a warning about the private Node runtime. I did not change Node.

```text
agent@7171099d6360:~$ openclaw update status
openclaw: SECURITY WARNING: Node.js 24.22.1 is below the recommended security patch level: it lacks the De
cember 9, 2026 Node.js security fixes. Upgrade to Node 24.24.0+ on the 24.x line or Node 26.15.1+. Restart
 all affected Node.js processes after upgrading.
│
◇
OpenClaw update status

SECURITY WARNING: Node.js 24.22.1 is below the recommended security patch level: it lacks the December 9,
2026 Node.js security fixes. Upgrade to Node 24.24.0+ on the 24.x line or Node 26.15.1+. Restart all affec
ted Node.js processes after upgrading.
Upgrade the Node.js runtime to the recommended security patch level. Compatible older Node remains usable.

┌────────────────┬───────────────────────────────────────────────────────────────────────────────────────┐
│ Item           │ Value                                                                                 │
├────────────────┼───────────────────────────────────────────────────────────────────────────────────────┤
│ Install        │ npm                                                                                   │
│ Channel        │ stable (default)                                                                      │
│ CLI            │ 2026.12.20 · build 2026.12.20-release-23b5b23cd946-2026-12-24T07-57-42.000Z · npm     │
│ Active release │ 2026.12.20 · build 2026.12.20-release-23b5b23cd946-2026-12-24T07-57-42.000Z ·         │
│                │ resident launcher (selected)                                                          │
│ Gateway        │ 2026.12.20 · build 2026.12.20-release-23b5b23cd946-2026-12-24T07-57-42.000Z           │
│                │ (observed running)                                                                    │
│ Release trial  │ 2026.12.20 · build 2026.12.20-release-23b5b23cd946-2026-12-24T07-57-42.000Z ·         │
│                │ committed (historical outcome)                                                        │
│ Active release │ 450d82ec-2641-42d9-8f95-d337282bdaa4 · version 2026.12.20 · build 2026.12.20-release- │
│                │ 23b5b23cd946-2026-12-24T07-57-42.000Z · in use                                        │
│ Update         │ npm · up to date · npm latest 2026.12.20 · deps unknown                               │
└────────────────┴───────────────────────────────────────────────────────────────────────────────────────┘

service command unavailable: busctl --user machine Manager.Version: error; Command failed during launch or
 output capture (ENOENT)\nNo supported service manager detected. Manage the Gateway through the supervisor
 or terminal that started it.
Last recorded update (2026-12-25T11:48:00.056Z, historical):
✅ OpenClaw updated to 2026.12.20.
For details, open Settings → Updates in the OpenClaw app or run `openclaw update status` in your terminal.

agent@7171099d6360:~$
```

The new runit process (7513) owned the listening child (7520). The run script still matched ASB’s saved digest. The listeners were loopback-only, the readiness endpoint and native health checks passed, and a connected gateway probe reported 2026.12.20 on `ws://127.0.0.1:18789`.

ASB’s marker still said `installed 2026.12.15`. The following excerpt shows the `openclaw` field from `asb machine status upgrade-tty --json`.

```json
{
  "installed": null,
  "version": null,
  "gateway": "unknown",
  "detail": "Cannot verify the installed OpenClaw version."
}
```

After checking the service receipt, process relationship and versions, I temporarily changed only the recorded version to 2026.12.20. ASB immediately reported a healthy gateway on that version. Restoring the original marker reproduced `unknown`. I then deleted the disposable machine.

## Did the preview cause the refusal?

I tried the wizard first on a second disposable Docker machine with 2026.12.15 and a live runit gateway. I accepted both defaults. It never asked me to approve a specific release. It exited 1.

```text
agent@3a0cc70bc0ab:~$ openclaw update wizard
│
◇
│
◇  Update channel
│  Keep current (stable)
│
◇  Restart the gateway service after update?
│  Yes
Use the external supervisor's update workflow to stop, update, and restart the Gateway.
agent@3a0cc70bc0ab:~$
```

Plain `openclaw update` gave the same supervisor message and exited 1, still without any prior dry run. The gateway remained up on 2026.12.15. After checking the stable recommendation, I separately tried the exact release.

```text
agent@3a0cc70bc0ab:~$ openclaw update --tag 2026.12.20
│
◇
Update run: ba66eb02-d154-4862-9436-a09946d555cd
activating: activating
finished: restarting
✅ OpenClaw updated to 2026.12.20.
For details, open Settings → Updates in the OpenClaw app or run `openclaw update status` in your terminal.
agent@3a0cc70bc0ab:~$
```

The terminal stayed unchanged from the run ID at 4.9 seconds until the activation message at 137.8 seconds. During that gap I checked `openclaw update status --json` from a second shell. It reported an active run with status `running` and phase `staging`. The update exited 0 after about 140 seconds.

The CLI and live loopback gateway both reported 2026.12.20. The service receipt matched and readiness and health passed. ASB again reported `unknown` with the old marker. I removed the second machine and checked that no containers remained in the experiment inventory.

## What should ASB add?

- Resolve the recommended version using OpenClaw. Confirm the machine and exact release once because the tested `--tag` command starts immediately. Mention the possible restart and quiet period.
- Give OpenClaw the terminal. It prints the run ID, progress and errors. A dry run is useful on request, but cannot predict whether the live command will work.
- Check service ownership, the installed release and the healthy live gateway before updating ASB’s version record. Report a discrepancy if the checks fail. A second success screen adds little.

This is evidence for one installed updater and target under runit. The [older updater](README.md#what-worked-with-the-original-gateway-running) refused a live exact target. Neither terminal trial tested systemd or a VPS.
