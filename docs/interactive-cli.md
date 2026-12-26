# Interactive CLI

Run `asb` in a terminal to choose a task. Run `asb -h` to see commands and flags. The [README](../README.md) covers setup and scripting, and [issue #96](https://github.com/mamachanko/asb/issues/96) records the design decisions.

## Starting a task

| Command | What opens |
| --- | --- |
| `asb` | Home, with shortcuts beside each task where space permits |
| `asb machine` or `asb m` | The dashboard, with actions for the selected machine |
| `asb openclaw` or `asb oc` | Installation, recovery, [terminal and browser access](#openclaw-access), gateway logs and [optional starter model setup](#optional-starter-model) |

After an inline result, press Enter to return or Esc to exit. Direct commands return to the calling terminal.

## Choosing a machine

Pickers and shell completion use the local inventory. By default ASB searches the current directory and its parents for the nearest inventory. Keep `-p PATH` and `--project PATH` at the existing group option position, as in `asb m -p ~/work/demo ls`. Carry that inventory through the entire task. `HCLOUD_TOKEN` determines access to Hetzner resources independently. There is no project picker or token manager.

A matching name or ID skips machine selection. For a mistyped name in a terminal, suggest close matches and require a deliberate choice even for a single suggestion. Correcting a deletion target discards `-y` and requires the normal review. Scripts never guess a replacement.

When the target is omitted, use the only eligible machine for ordinary tasks, including `machine codex-login` and `machine signal-link`, once every candidate has been checked. If some checks fail, keep verified choices available and require explicit selection. Require a deliberate selection even for one candidate when resuming work or [deleting with --yes](adr/0003-deletion-by-picked-machine-id.md). Ordinary deletion still includes a review.

Show the machine name, backend, location or Docker context and the information needed for the action. Show eligible choices by default. Keep the selection tied to its machine ID as results arrive. Before acting, check that the machine, eligibility and relevant state still match the selection. If they changed, refresh and explain why. Authorization never transfers to another machine.

If no machine qualifies, offer relevant alternatives. If checks failed, identify the affected machines and offer Retry. Preserve existing behavior for scripts and JSON output.

Remember selections only during the interactive session. Destructive pickers always start with no selection.

## Navigation

Follow the [terminal conventions](terminal-style.md) for arrows, Enter, Tab and optional mouse selection (`ASB_MOUSE=1`). In machine pickers, typing lowercase text filters immediately. Backspace edits the filter. Uppercase **A** toggles all machines, including unavailable ones with a reason. Uppercase **R** refreshes.

Esc clears an active filter first. Otherwise, go back one choice, preserving previous selections and filters. Skip choices supplied by flags. Esc at the entry point exits. At a ready screen, Ctrl+C finishes and keeps the verified result. During an operation Ctrl+C cancels it, preserving the existing interruption and recovery behavior during setup and installation.

In text-only terminals, offer numbered choices with explicit cancellation. Keep redirected input and output compatible with existing scripts.

## Link Signal

After guided creation or resume, press **L** for [**Link Signal**](signal-linking.md), **Enter** for the agent shell or **Esc** to finish. Linking is optional. Press **Ctrl+C** during a scan to return to the ready screen. Text-only setup prints the commands and exits.

On the dashboard, choose **Link Signal** for the selected machine. Press **Enter** after the result to refresh the dashboard with the same machine and filter, or **Esc** to exit.

Run `asb m signal-link` to choose from this project. ASB checks the guest agent’s `signal-cli` on running machines. Stopped machines are checked only after you select one and authorize startup. Scripts must supply a name or ID. A new scan needs an interactive terminal.

## Resuming work

| Entry point | Choices |
| --- | --- |
| `machine create --resume` | Unfinished machine setups with the last verified step |
| `openclaw install --resume` | Interrupted installations with the requested release when known, and unhealthy gateways with the installed release |

Open the OpenClaw picker immediately and check running machines in parallel. Update the results as checks finish. Allow the operator to start a stopped machine explicitly for inspection. Discovery alone must never start it. Healthy gateways, absent installations and installations still running are ineligible for recovery.

Distinguish **Resume installation** from **Restore gateway** and follow the [release selection decision](adr/0002-openclaw-release-selection.md). Enter retries the displayed saved release directly. Offer **Change release** separately while the runtime is unverified. Recovery must never silently begin a fresh installation.

During guided OpenClaw setup, **› Target** identifies the machine and **› Release** shows the exact version, including the release selected by a tag. Back removes the choice you’re editing. A **✓** marks a completed check or step. The gateway result is separate from machine readiness and the Codex sign-in check.

After installation, scroll back to compare the requested release with the verified gateway. If setup stops, use the displayed retry command to target the same inventory and machine. Wait for any remote work to finish first. Requested logs remain in scrollback with credentials redacted.

Both commands accept a bare `-r` or `--resume` in a terminal. Scripts must specify a target for resume. For machine setup, keep `--resume NAME_OR_ID` and `--resume-id ID`. Use `-r -v` for verbose guided resume and reject ambiguous `-rv`. For OpenClaw, `install -r sandbox` and `install sandbox -r` both request recovery on the named machine.

An explicit machine resume can recheck a completed setup. Reject creation-only options such as name, backend, SSH key and public networking flags during resume. Keep verbose output and Hetzner host key evidence available.

Explicit OpenClaw recovery on a healthy gateway reports success without changing it. An exact release can correct a pending request before runtime verification.

## Shorthands

Show aliases in help and shell completion. Complete machine names and IDs from local records across commands, aliases, shortcuts and resume arguments without contacting providers. Keep full commands in documentation, errors and recovery instructions. Use `m` for `machine` and `oc` for `openclaw`.

| Canonical command | Group shorthand | Top-level shortcut |
| --- | --- | --- |
| `machine shell` | `m sh` | `sh` |
| `machine ls` | `m ls` | `ls` |
| `machine status` | `m st` | `st` |
| `machine delete` | `m rm` | `rm` |
| `machine create` | `m create` | `create` |
| `machine create --resume` | `m create -r` | `resume` |
| `machine codex-login` | `m login` | — |
| `machine signal-link` | `m signal-link` | — |

| Short | Long | Short | Long |
| --- | --- | --- | --- |
| `-p` | `--project` | `-n` | `--name` |
| `-b` | `--backend` | `-r` | `--resume` |
| `-y` | `--yes` | `-v` | `--verbose` |
| `-V` | `--version` | `-f` | `--follow` |
| `-j` | `--json` | `-d` | `--details` |
| `-i` | `--ids` | `-s` | `--start` |
| `-a` | `--admin` | `-h` | `--help` |

Only deletion accepts `-y`. For shell access, Codex login, Signal linking, OpenClaw installation, terminal and browser access, gateway logs and local model commands, ask before starting a stopped machine unless the operator supplied `--start`. Inventory and diagnostic commands never start machines. A billable Hetzner purchase always requires fresh confirmation.

## OpenClaw upgrades (proposed)

Run `asb openclaw upgrade [NAME_OR_ID]` (alias `asb oc upgrade`) or choose **Upgrade OpenClaw** in the OpenClaw menu or machine dashboard. Select one managed Docker or Hetzner machine. Opening the dashboard does not trigger a release check.

ASB identifies the machine, checks the installed version and asks OpenClaw for the recommended release on its saved channel. An exact version applies once. If the machine is current, say so and stop. Decline downgrades. If the gateway reports a different version, show both and resolve the discrepancy first. If it cannot answer, warn the operator and allow an upgrade when ASB can verify ownership.

Ask once before handing over the terminal. The [tested updater](../experiments/openclaw-upgrade/terminal.md) started an exact release immediately without asking. A confirmation could look like this.

```text
The gateway may restart. OpenClaw can go quiet for a few minutes.
Upgrade sandbox from OpenClaw 2026.12.15 to 2026.12.20? [y/N]
```

Run `openclaw update --tag <approved-version>` as the machine’s `agent` where supported. Leave the saved channel unchanged. If this updater cannot target that release, explain the limitation. Let OpenClaw display its own progress, prompts, restart messages and errors. Leave backups to the operator.

Use `--dry-run` only when requested. Show OpenClaw’s result and stop. In the [Docker experiment](../experiments/openclaw-upgrade/README.md), a preview refused an upgrade that the native updater could perform. An explicit refusal during the upgrade stops the attempt. Never silently reinstall or interrupt a running gateway to get around a refusal.

After OpenClaw returns, verify the service identity and compare the installed release with the healthy local gateway’s version before updating ASB’s record. If the approved release still needs a start, ASB may start the verified, stopped service once it confirms no restart is underway. If all checks pass, return without a second success screen. If ASB cannot verify or record the result, say what remains unresolved. If the connection drops, inspect the existing attempt before offering a retry. See the [proposed decision](adr/0007-native-openclaw-upgrades.md) and [updater research](openclaw-upgrades.md).

### Programmatic use (proposed)

```sh
asb oc upgrade sandbox --dry-run --json
asb oc upgrade sandbox --version 2026.12.15 --apply --json
```

The two commands are independent. Require a machine, an exact version and `--apply` for unattended changes. Return warnings and the native outcome as structured data. Selecting `--json` alone never authorizes an upgrade.

## OpenClaw access

Run either command in an interactive terminal on your computer. Both work with Docker and Hetzner machines.

| Command | What opens |
| --- | --- |
| `asb openclaw tui [NAME_OR_ID]` | OpenClaw’s native terminal chat as the machine’s `agent` account |
| `asb openclaw ui [NAME_OR_ID]` | The full OpenClaw Control UI in your default browser |

Both commands select a sole verified machine from local inventory. Otherwise, they follow the [machine selection rules](#choosing-a-machine) for gateway logs. You can also choose **Open terminal UI** or **Open web UI** in the OpenClaw menu or on the machine dashboard. The dashboard uses the selected machine without another picker. Exit chat or press Ctrl+C to stop forwarding and return to the originating view. ASB refreshes the dashboard and keeps the selected machine when available.

After a guided installation, wait for the gateway success screen. Press Enter to **Open terminal UI** or choose **Open web UI**, **Open agent shell**, **View logs**, **Set up a local model** or **Finish**. Press Esc to finish. Wait for chat, the shell or the browser controls before typing. ASB discards pending input during the handoff. Scripted installs and text-only terminals end with a summary.

Before connecting, ASB verifies the managed installation, service, loopback listener and gateway readiness endpoint. A healthy connection skips the separate OpenClaw health and log commands. Installation, recovery, machine status and failed gateway checks still use full diagnostics.

For a named or sole verified Hetzner machine, ASB uses the recorded IP and verifies the pinned SSH host key and the agent account. Connecting to a healthy gateway with saved access needs no Hetzner API token. This path cannot detect a change of cloud ownership or firewall rules. Use `asb machine status NAME` to check the live allocation. Browser pairing, machine startup and diagnostics still require `HCLOUD_TOKEN`.

The terminal opens a new OpenClaw process over the same SSH connection used for the checks. Exiting the TUI closes that connection. The gateway keeps running.

Pass `-v` or `--verbose` to `tui` or `ui` to print each connection stage’s duration in seconds on stderr. Timing starts after machine selection. Terminal timings end at handoff, before OpenClaw starts. Browser timings include the tunnel checks, browser launch and the pairing link when requested. They exclude page rendering and authenticated WebSocket setup. Pressing `r` or `o` starts a fresh set of browser timings.

| Machine state | Next step |
| --- | --- |
| Stopped | Confirm startup or pass `--start`. ASB checks the gateway after startup. |
| OpenClaw absent | Choose **Install and connect** and select a release. |
| Installation interrupted | [Resume installation](#resuming-work) at the requested release. |
| Gateway unhealthy | View gateway logs or restore the installed release with its existing configuration and credentials. |
| Busy or unverifiable | Check the reason and retry when the machine is ready. |

After installation or recovery, ASB checks the same machine again and opens the requested interface directly. Cancelling leaves the interface closed. Opening either interface never downloads a model.

A healthy gateway is enough to open either interface. For a reply, the agent needs a primary model and access to it. OpenClaw handles agent and conversation selection.

### Browser access

ASB starts a private tunnel in the foreground, checks the gateway’s readiness through it and opens the Control UI. It tries `http://127.0.0.1:18789/` first and uses another loopback port if that port is busy. The same browser profile can reuse its pairing with that gateway at the same address. The terminal shows the machine, local address and keyboard controls.

On the first open for each machine, ASB sends a one-time pairing link to your default browser. After the browser launcher reports success, ASB saves only the validated dashboard path under `$XDG_STATE_HOME/asb/openclaw` (default `~/.local/state/asb/openclaw`), keyed by inventory and machine IDs. Later runs go straight to that path. ASB cannot tell whether the browser finished pairing.

On Hetzner, ASB checks live ownership and firewall rules before requesting a pairing link and rechecks access before releasing it. If `HCLOUD_TOKEN` is missing on first use, ASB tries saved browser access and leaves automatic pairing pending. Set the token and run the same command again to pair. Use `--no-pair` to skip automatic pairing on launch.

ASB rechecks the local machine record before forwarding each connection.

- Press lowercase `r` to reopen the last dashboard address or retry a failed browser launch. ASB checks the tunnel again and requests a fresh link if the pairing launch failed.
- If OpenClaw asks you to pair, press lowercase `o` or run `asb oc ui NAME --pair` for a fresh pairing link. You may need a new link after switching browser profiles or ports, clearing site data, revoking the device or changing the dashboard path. ASB sends the link directly to the browser and leaves credentials out of the displayed URL.
- Closing a browser tab keeps the tunnel open. Press Ctrl+C to stop forwarding and return to the calling terminal or menu. The machine and gateway keep running. Your browser can retain administrator access through its pairing even after the tunnel closes.

## Automatic Codex connection

On Docker and Hetzner, the second setup step [connects OpenClaw to the machine’s Codex sign-in](adr/0004-reuse-machine-codex-sign-in.md).

| First step | When ASB checks for a model |
| --- | --- |
| Sign in to Codex with ChatGPT | After OpenClaw installation finishes and ASB verifies the gateway |
| Install OpenClaw | After Codex device sign-in succeeds on the same machine |

If either prerequisite is missing, the requested task finishes independently. If the default agent already has a primary model, ASB keeps the model and credentials, including any local starter model selection. Opening the terminal or web UI uses the gateway’s existing configuration. For older machines, see [retrying setup](../README.md#if-openclaw-says-no-model-is-configured).

ASB installs or enables the official Codex plugin and explains that OpenClaw shares the machine account’s Codex login, settings, plugins and conversations. Credentials stay on the machine. ASB selects the first recommended OpenAI model available through the Codex runtime and checks the selection without sending a prompt. It never switches to API billing as a fallback.

Connection problems are reported separately from gateway health and sign-in. Scripts keep the original command’s stdout and exit status. Check stderr for setup progress and the result.

## Optional starter model

Choose **Set up a local model** on the gateway success screen to use the machine you just configured. To do this later, run `asb oc`, choose the same action and pick a machine if prompted. Both Docker and Hetzner run inference on the gateway machine without a provider login.

1. Review the machine and the download size. The experimental LFM2.5 1.2B Instruct Q4_K_M model needs 731 MB plus the llama.cpp CPU runtime. Press Enter on **Cancel** to skip the download and leave the gateway running.
2. Choose **Set up model** to continue. ASB rechecks the machine and gateway, respects any model you already chose and checks free space before downloading. Allow 4 GB of RAM and 2 GiB of swap on smaller machines. ASB accounts for Docker memory limits and leaves machine size and swap unchanged.
3. Wait for ASB to verify the service and check that a short request through the gateway returns text from the local model without a fallback. This check leaves your first conversation to you. Open the terminal or web UI when you’re ready to chat.

The default agent keeps its workspace, skills and tools. These can make a conversation much slower than the routing check. In two fresh sessions on a 4 GB Hetzner server, first replies took over ten minutes. Follow-ups took 34–58 seconds. Both sessions lost track of a correction.

### Operating the starter model

| Command | Action |
| --- | --- |
| `asb openclaw local-model install [NAME_OR_ID]` | Install the starter model, finish interrupted setup or repair its service |
| `asb openclaw local-model logs [NAME_OR_ID]` | Read inference service logs or add `--follow` to watch for new entries |
| `asb openclaw local-model remove [NAME_OR_ID]` | Stop the service and remove the managed installation |

Use `asb oc -p PATH` to select a project. Scripts must supply a machine name or ID. After an interruption, wait for remote work to finish and repeat the install command to reuse verified files. Gateway recovery runs independently.

Check `asb machine status NAME_OR_ID` for installation, service health and whether the default agent uses the model. Switching providers leaves the service and files in place. Explicit removal frees those resources and preserves a replacement model, credentials and conversations. Removing the active starter model leaves the gateway running without a configured model.
