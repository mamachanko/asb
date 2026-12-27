# asb

`asb` is short for **agent sandboxes**. Use it to create and return to an Ubuntu machine on Hetzner Cloud or Docker.

Run `uv run asb` in a terminal to choose a task. **Home** offers shell access, creation, setup resume, machine management, OpenClaw installation and recovery, gateway logs, Codex sign-in and deletion review. To open the dashboard directly, use `uv run asb machine`. For help, run `uv run asb --help`.

ASB opens below the shell prompt. The selected task’s shortcut stays in scrollback alongside reports and results. By default, your terminal handles scrolling and text selection. To use the mouse shortcuts described below, set `ASB_MOUSE=1` in a terminal that supports cursor position reports.

Choose a row with the arrow keys and Enter, or enter its number in a text terminal. Where space permits, each row shows the [command shortcut](#command-shortcuts). Esc clears a filter, backs up one choice or exits at Home. After reading a result, press Enter to return to Home or Esc to exit. Direct commands return to the calling terminal.

Home uses the nearest inventory. Opening or leaving Home creates no files. Deleting a machine through Home always opens a review with Cancel selected. Each Hetzner purchase needs fresh confirmation.

| To do this in a terminal | Run |
| --- | --- |
| Continue unfinished machine setup | `asb resume` |
| Recover an interrupted OpenClaw installation or unhealthy gateway | `asb oc install -r` |
| Chat through a machine’s OpenClaw gateway | `asb oc tui` |
| Open the OpenClaw Control UI in your browser | `asb oc ui` |
| Review a machine before deleting it | `asb rm` |
| Choose a machine and authorize deletion in one step | `asb rm -y` |

With `asb rm -y`, choosing a machine authorizes permanent deletion. See [interactive controls](docs/interactive-cli.md) and [command shortcuts](#command-shortcuts) for more options.

## Try ASB offline

From a checkout, run `uv sync --locked` once to install the dependencies. Then run `./scripts/demo` in a terminal to open Home, or `./scripts/demo create` to go straight to setup.

Try **Create a machine**. Choose Docker or Hetzner, edit the name with Esc, and confirm the review. Offers, SSH keys, location and setup checks are simulated. No charges apply. At the ready screen, press Enter to try `whoami`, `pwd`, `hostname` and `exit` in the simulated shell, or Esc to finish. From Home, choose **Manage machines** to revisit a machine.

Open **Manage machines** or run `./scripts/demo m` to explore four examples.

| Machine | Try this |
| --- | --- |
| `workbench` | Check the status of a ready Docker machine, then install OpenClaw and choose a release. |
| `sleepy` | Open an agent shell. Decline the start prompt, then try again and approve it. |
| `unfinished` | Resume Docker setup from the dashboard or run `./scripts/demo resume` in a fresh session. |
| `lab` | Read the Hetzner machine’s gateway logs, restore the gateway at its installed release and check the logs again. |

On `lab`, choose **Run doctor** to see a failed gateway check and a routine update. Press Enter to return to the dashboard, then choose **Review findings** to explore the saved report. The demo uses simulated findings and runs no scanner.

You can also review and confirm deletion. Changes affect only the temporary inventory. Exit and restart the demo to reset all four examples.

The demo ignores your credentials. Codex sign-in, external apps, downloads and network requests are disabled. The displayed `asb` shortcuts are examples. Running them in your own shell operates on real machines.

## Create and enter a machine

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run these commands from the checkout. The examples use a machine named `sandbox`. For Docker, start a Linux Docker engine first.

```sh
uv sync --locked
uv run asb machine create
uv run asb machine ls
uv run asb machine status sandbox
uv run asb machine shell sandbox
uv run asb machine doctor sandbox
```

At **Where should this machine run?**, Enter selects Hetzner Cloud. Select Docker to use a container. Pass `--backend docker` or `--backend hetzner` to skip runtime selection.

At **Machine name**, press Enter to accept the highlighted suggestion. Type or paste to replace it, or use the arrow keys and Backspace to edit it in place. Pass `--name` to skip this prompt.

Before setup starts, press **Esc** to go back one prompt. ASB skips choices supplied by flags and exits at the first prompt. It remembers your confirmed name and backend during this session. Choose **Cancel** or press **Ctrl+C** to leave the guide. Text terminals show the available shortcuts at each step. At the name prompt, type `:back` or `:cancel` so you can still name a machine `back` or `cancel`.

The Docker guide previews the engine, inventory, and Ubuntu baseline before it changes Docker state. Confirm to install package updates, Codex, Claude Code, T3 Code, and Vim. When you enter a new machine, the non-root shell runs as `agent` and starts in `/home/agent`. The first setup needs access to the Ubuntu and npm package registries, Anthropic's Claude Code release downloads, and GitHub Releases.

On new Docker and Hetzner machines, the agent can run `claude` and `t3` from its shell. ASB checks their pinned versions during setup. Sign in to providers and start services when you need them. Readiness and resume use each machine's recorded baseline.

Use the name shown by create, or the stable ID shown by `machine ls --ids`. Bare `shell` uses the sole eligible machine or offers a picker in a terminal. For a stopped machine, confirm before starting it or pass `--start` explicitly. Exiting the shell leaves the machine running. Files inside the container survive a stop and are removed with the container.

`ls` shows live provider state and the last recorded readiness result. [Machine doctor](docs/machine-doctor-cli.md) checks readiness, security, hardening, available updates and OpenClaw when installed. It keeps the latest redacted diagnosis in the local inventory. It never repairs the machine.

```sh
asb machine doctor sandbox
asb machine doctor sandbox --last --review
asb machine doctor sandbox --last --json
```

On Hetzner, Doctor automatically fetches and unpacks a temporary copy of OpenSCAP when the scanner is missing. It removes the temporary files after the scan. Failed checks and incomplete diagnoses exit with `1`. Advice alone exits with `0`. Use **Review findings** on the dashboard to reopen the saved report.

## Create a Hetzner Cloud machine

In the Hetzner Console, open the target project and create a read-write token under **Security → API Tokens**. Set `HCLOUD_TOKEN` to that token in your shell. Hetzner bills the project that issued `HCLOUD_TOKEN`. Use `asb machine --project PATH` to choose a local ASB inventory.

The interactive guide checks for the Hetzner token and OpenTofu when you choose Hetzner. If the token is missing, ASB exits. Set it in the shell that will launch ASB and run the suggested retry command. On a Mac with Homebrew, install OpenTofu with `brew install opentofu`. ASB also needs OpenSSH. Put `tofu`, `ssh`, `ssh-add`, `ssh-keyscan`, and `ssh-keygen` on your `PATH`.

ASB uses the `IdentityAgent` that OpenSSH resolves for the machine name, including a configured 1Password SSH agent. If OpenSSH leaves `IdentityAgent` unset, ASB uses the current `SSH_AUTH_SOCK`. When the agent offers several keys, use the arrow keys and Enter or click a row to select one by its label and fingerprint. If no agent key is available, ASB uses `~/.ssh/id_ed25519.pub`. Pass `--ssh-key PATH` to use a specific public key file with its matching private key beside it or loaded in your default SSH agent.

In a terminal, choose Hetzner in the create guide or run `asb machine create --backend hetzner --name sandbox`. Press Enter for the recommended offer, or browse with the arrow keys. Press **A** for all offers, **S** to cycle the sort and **R** to refresh. Capacity bars use a logarithmic scale across visible offers. The review shows the name, Ubuntu image, capacity, SSH key fingerprint, and monthly estimate with applicable VAT. Public IPv4 and IPv6 are enabled by default. Use `--no-public-ipv4` or `--no-public-ipv6` to omit one family. The firewall opens TCP port 22 on the selected families.

The runtime and name stay above the offer list. Choosing an offer for review adds the server type and location. **Esc** removes the choice you’re revisiting. After confirmation, setup keeps the accepted choices and verified steps in scrollback. Resuming shows the saved server type and location again.

On **Review machine**, check the estimate and choose **Create machine** to authorize the charge. Press **Esc** to revisit the SSH key picker, or the offer if the key was supplied or there was only one. Choose **Change offer** to go straight to offers. ASB keeps an available offer highlighted and remembers the chosen agent key for the same machine name. Changing backends clears the Hetzner choices. Release Enter and wait for a fresh confirmation after each review or resize. If the offer changes, select and review the current offer. Redirected input or output gives a read-only preview. For a preview, supply `--backend hetzner --name sandbox` and set `HCLOUD_TOKEN`. A read-only token is sufficient.

**Change offer** and **Refresh** keep your sort, catalog view, and selected offer while it remains available. If an offer becomes unavailable, ASB explains the change and asks you to review another offer. Press **L** in the picker to opt in to an approximate IP location or press it again to hide the location, including while a lookup is pending. The estimate stays in memory for this create session and starts off each time.

New Hetzner machines reserve 2 GiB of disk space for swap on first boot and set `vm.swappiness=10`. ASB preserves existing swap if it is active or listed in `/etc/fstab`. Resuming an existing machine or installing OpenClaw does not change its swap settings.

After you choose **Create machine**, ASB checks the Hetzner allocation, then records the first Ed25519 SSH host key before it signs in to verify cloud-init and furnish the agent environment. ASB stops if the host key changes. Create and resume show verified milestones beside the current operation. Once ASB verifies the host and agent environment, press **Enter** to open the agent shell, **L** to [link Signal](#link-a-machine-to-signal) or **Esc** to finish. You can also click an action. In a text-only terminal, ASB prints both commands and exits. For an agent key, ASB saves the selected public key after confirmation. Keep that key available in your configured agent for resume and shell access. The SSH agent stays on your computer. [Verify the Ubuntu guest](docs/hetzner-guest.md) and [see the agent environment](docs/hetzner-agent-environment.md).

If OpenTofu fails, ASB shows the first error summary and the first line of detail when available. Run `asb machine status NAME_OR_ID` to see the saved failure in the same project. The JSON field `setup_detail` contains a shortened version. ASB filters credentials and URLs and omits configuration snippets. A failed apply can still leave a billable server. Check the original Hetzner project before starting another purchase.

During setup, ASB restarts the server if Ubuntu requires it after updates or system package installation. ASB waits for a new boot, checks the saved SSH identity and verifies that the restart cleared the requirement before offering a shell. A running server can still be waiting for this check.

Press Ctrl+C to pause setup. The exit summary reports the last verified step and whether ASB recorded a billable allocation. Cloud-init and first-boot updates run independently on the guest. Resume to continue agent furnishing and checks. Run `asb machine create --resume NAME_OR_ID` in the same project directory with a token for the original Hetzner project. If the purchase response was lost, ASB can reconcile the recorded purchase with a valid token for the original project after verifying the owned resources and OpenTofu binding. If the offer can be reviewed and retried, ASB requires the token bound to the pending purchase and a new confirmation. After the host key is pinned, resume uses the saved key and checks the guest before continuing. If furnishing fails, use the printed resume command to retry on the same host.

## Install the OpenClaw gateway

Run `asb openclaw` (or `asb oc`) in a terminal to choose **Install OpenClaw**, **Recover OpenClaw**, **View gateway logs**, **Open terminal UI**, **Open web UI** or **Set up a local model**. To use a different local inventory, run `asb openclaw --project PATH`. Use the arrow keys and Enter, click a task or choose its number in a text terminal.

Esc clears the filter, goes back one choice or exits at the menu. After reading a result, press Enter to return to the menu or Esc to exit. Exiting chat or stopping browser forwarding with Ctrl+C returns you to the menu with the same task selected. Direct commands return to your prompt. Use `asb openclaw --help` for the command list.

Run these commands from the project directory. Replace `sandbox` with the machine name or ID. Older Docker machines without runit require a new machine. ASB leaves the old container intact.

```sh
asb openclaw install sandbox --version 2026.11.12
asb machine status sandbox
asb openclaw logs sandbox --follow
```

Look for a healthy gateway in the status report. Press Ctrl+C to stop following the logs. Omit `--follow` to read recent entries or diagnose a startup failure.

For a fresh scripted install, supply both the machine and `--version`. Use an exact npm release to bypass registry lookup on your workstation. To follow a release channel, pass `--version latest` or `--version beta`. ASB looks up the tag on npm and shows the exact release before installation.

In a terminal, omit the machine or version to start the guide. ASB skips choices it can resolve, such as a sole eligible machine or an installed release. After verifying the gateway, the guide shows the machine, release, account, loopback port and boot status. Once the result appears, press Enter to **Open terminal UI** and chat with an agent. You can also choose **Open web UI**, **Open agent shell**, **View logs** or [**Set up a local model**](docs/interactive-cli.md#optional-starter-model). Press Esc to **Finish** with a summary. Supplying both inputs or using a text-only terminal leaves the summary inline.

If you already know which interface you want, run `asb oc tui sandbox` or `asb oc ui sandbox`. Both commands check the live gateway independently of the last machine readiness check.

- If OpenClaw is missing, choose **Install and connect** and select a release.
- If installation was interrupted, choose **Resume installation** to retry the saved release. Before runtime verification, **Change release** lets you correct it. ASB asks you to choose a release if none was saved.
- If the gateway is unhealthy, **Restore gateway** keeps the installed version, configuration and credentials. To investigate first, choose **View gateway logs** and press Enter to return. You still need to choose **Restore gateway** to authorize recovery.
- If installation is running or ASB cannot verify the guest, wait for the work to finish or resolve the reported problem, then choose **Recheck**.

After installation or recovery, ASB checks the same machine and gateway again and opens the requested interface directly. Cancelling leaves the interface closed.

In a terminal, `asb openclaw install` and `asb openclaw logs` check which machines are accessible. Type to filter, press A to see unavailable machines and R to retry checks. If any check fails, choose explicitly even if only one machine is available. Press Esc at the release choice to return to the filtered list when you picked a machine. In a text terminal, use the numbered choices.

For a stopped machine, confirm startup or pass `--start` (`-s`) to install or logs. For example, `asb openclaw logs sandbox --start --follow` starts sandbox if needed and streams gateway logs. Cancelling after startup leaves the machine running. Scripts must name a machine and authorize any startup.

For installation, ASB inspects the guest before looking up a tag. It saves the exact release, runs the checksum-verified installer on the machine and checks the executable’s reported version.

If you interrupt installation, remote work may continue. Wait for it to finish, then run `asb openclaw install --resume sandbox` (or `asb openclaw install sandbox -r`). Scripts must supply the machine name or ID. Recovery checks the guest and stops if OpenClaw is absent, busy or unverifiable. A stopped guest still requires startup consent or `--start`.

In a terminal, run `asb openclaw install --resume` (or `asb oc install -r`) to find work across machines. ASB checks running guests in parallel. You can choose a result while other checks are pending. It waits for your choice even for a single result.

- Press **Enter** on **Resume installation** to retry the saved release. Before runtime verification, use **Tab** to select **Change release**. Older installations without a saved release prompt you to choose one.
- Press **Enter** on **Restore gateway** to repair the gateway at the displayed installed release.
- Choose **Start and inspect** for a stopped guest. ASB asks before starting it unless you passed `--start`, then returns to the list. Cancelling leaves the guest running.

Type to filter. Press **A** to see healthy, absent, busy and unavailable guests. Press **R** to retry checks. A failed check leaves that guest’s state unknown. **Esc** clears a filter or goes back. Text-only terminals show numbered actions and **0** to cancel. ASB rechecks the selection before acting. If another terminal finished recovery or changed the release, choose again from the refreshed list.

ASB retries the saved release directly. Passing a tag during an incomplete install also resumes the saved release, even if the tag has moved. To correct a failed initial choice, pass a different exact `--version` before the runtime is verified. For older incomplete installs without a saved choice, ASB offers a release menu in a terminal and requires `--version` in scripts.

Once the runtime is verified, use the same recovery command even if the gateway never started. ASB preserves the installed release, configuration and credentials. Omit `--version` to restore the installed release without contacting npm. A healthy gateway needs no changes.

If you supply `--version` for a verified runtime, the release must match. ASB resolves `latest` or `beta` once per picker refresh for machines that need a lookup. Press **A** to see why a conflicting machine is unavailable. Direct commands explain the conflict and stop. ASB rechecks the machine and runtime after a lookup or release choice before acting or reporting a healthy gateway.

The official installer supplies OpenClaw and its private Node.js runtime. The gateway starts at boot under runit on Docker or systemd on Hetzner. It listens only on the machine's loopback interface on port 18789. The configuration and gateway token stay in `~/.openclaw/openclaw.json` on the machine.

### Set up the optional local model

On a machine with a healthy OpenClaw gateway, you can chat without signing in to a model provider. In this example the machine is called `sandbox`.

```sh
asb oc local-model install sandbox
asb machine status sandbox
asb oc tui sandbox
```

You can also choose **Set up a local model** after guided installation or from the `asb oc` menu. Check the target and download size, then choose **Set up model**. The default is **Cancel**. Installing or recovering the gateway and opening either chat interface never download a model.

**Expect a slow first reply.** In two fresh sessions on a 4 GB Hetzner server with two shared CPUs, first replies took over ten minutes. Follow-ups took 34 to 58 seconds. The experimental model sometimes forgot corrections or tried unnecessary tools.

| Before you install | What to expect |
| --- | --- |
| Download | 731 MB for LFM2.5 1.2B Instruct Q4_K_M, plus the llama.cpp b13435 CPU runtime for Ubuntu x86-64 or ARM64 |
| Memory | ASB recommends 4 GB of RAM and 2 GiB of swap on smaller machines. It reports guest memory and swap, including Docker limits, without changing either. |
| Existing model | ASB checks the default agent’s model choice before downloading. If you already chose a model, setup stops and keeps your choice. |
| Machine selection | Omit the target in a terminal to use the picker. Use `asb oc -p PATH local-model install` for another project. Scripts require a name or ID. Pass `--start` to allow starting a stopped machine. |

ASB checks free space and verifies downloads against pinned SHA-256 digests. It stores the model, runtime and any required private OpenMP library under `~/.local/share/asb/openclaw/local-model` on the machine.

The inference service runs as `agent` and listens only on `127.0.0.1:8081` inside the guest. Docker uses runit. On Hetzner, ASB verifies the saved SSH host key and enables the systemd user unit `asb-local-model.service`. The service survives logout and starts at boot. The firewall stays unchanged.

ASB verifies the loaded model and configures `asb-local/lfm1200` with a 32,768-token window for the default agent. It preserves other agents, workspace settings, tools, skills, credentials and conversations. A short request through the gateway confirms that the local model returned text without a fallback. Your first chat includes the agent’s workspace and tools, which the routing check skips.

#### Resume or repair setup

If your connection drops, wait for the guest to finish any work in progress. Repeat `asb oc local-model install sandbox` to reuse verified files and restart a stopped service. ASB leaves healthy processes running and preserves the installed OpenClaw release.

If activation fails, ASB reverses only its own unchanged edits, checks gateway health and keeps verified files for retry. Use the printed log and retry commands for the original machine. If ASB cannot verify ownership or match an interrupted setup to the current configuration, review the agent and provider settings before retrying.

If you switch providers or clear the primary later, the local service stays available. Repeating installation checks the service and keeps your current selection.

### Remove the starter model

Run `asb oc local-model remove sandbox` to stop the service, disable startup and reclaim the runtime, weights and partial downloads. Omit the target in a terminal to pick a machine. In scripts supply a name or ID and use `--start` to allow starting a stopped machine.

ASB clears its unchanged primary and provider, then checks the running gateway’s agent list before stopping the service. It preserves a replacement model, credentials, agents and conversations. If you disabled gateway configuration reload, enable it before removal. If another agent uses the local provider or ASB finds changed files, review the conflict before retrying.

After an interruption, wait for guest work to finish and repeat the printed removal command. Removing an already absent starter model succeeds.

### Read local model logs

Use `asb oc local-model logs sandbox` for the starter model’s last 100 service entries, even if startup or activation failed. For gateway output, use `asb oc logs sandbox`.

Run `asb openclaw --project PATH local-model logs --follow` in a terminal to choose a machine and watch for new entries. Press Ctrl+C to stop following. Scripts must supply a name or ID. Pass `--start` to allow starting a stopped machine.

ASB checks the managed runit service on Docker or systemd user unit on Hetzner before reading logs. If setup stopped before the service was created, there are no service logs yet.

### Chat in the terminal

Run `asb openclaw tui sandbox` (or `asb oc tui sandbox`) in an interactive terminal. Use a recorded name or machine ID. To choose a machine in another project, run `asb oc -p PATH tui`. If the inventory has one verified machine, ASB selects it directly.

Confirm startup for a stopped machine or pass `--start`. If you accept a suggested correction to a name, ASB asks again before starting that machine. Once the gateway is healthy, ASB runs [OpenClaw’s native TUI](https://docs.openclaw.ai/cli/tui) as `agent` on Docker or Hetzner. OpenClaw handles agent selection, sessions and onboarding. You can connect before signing in to a model provider. Exit the TUI to return to your prompt and leave the gateway running.

On a running, verified Hetzner machine, ASB checks the pinned SSH host key, agent account, managed listener and gateway readiness. It starts a fresh TUI over that same SSH connection. No Hetzner token is needed for a healthy connection to a named or sole machine. This skips live cloud ownership and firewall checks. Run `asb machine status NAME` to check the current allocation and network. Starting a stopped machine or running diagnostics still requires `HCLOUD_TOKEN`.

Use `asb oc tui sandbox --verbose` to see how long ASB spends checking the machine and gateway. Timings go to stderr and end when ASB hands the terminal to OpenClaw.

To check the gateway without a model or provider login, open `asb machine shell sandbox`. Run `openclaw gateway health` and `openclaw logs --limit 3 --plain` as `agent`.

### Open the Control UI

In an interactive terminal, run `asb openclaw ui sandbox` (or `asb oc ui` to choose a machine). Use a name or ID, put `--project PATH` before `ui` to choose another inventory, and confirm startup or pass `--start` for a stopped machine.

The first time you open a machine’s Control UI, ASB sends a one-time pairing link to your default browser. After a successful pairing launch, ASB remembers only the dashboard path locally. ASB cannot tell whether the browser redeemed the link. Run the same command next time to reuse the browser’s saved access.

The terminal shows the machine and address, normally `http://127.0.0.1:18789/`. ASB chooses another local port if that one is busy. Changing the browser profile or local port, clearing site data or revoking a device can require a new pairing. If OpenClaw asks you to pair again, press **o** in the terminal or start with `asb oc ui sandbox --pair`. Use `--no-pair` to skip pairing on launch.

Use `asb oc ui sandbox -v` or `--verbose` to time the tunnel checks, pairing when requested, and browser launch. These timings go to stderr and exclude page rendering and authenticated WebSocket setup.

On Docker, ASB forwards through the recorded container without publishing a port. On Hetzner, ASB connects as `agent` to the recorded IP over a private SSH tunnel and verifies the pinned host key. Returning to a healthy UI skips cloud ownership and firewall checks. Pairing, startup and diagnostics need `HCLOUD_TOKEN`. If the token is absent on first use, ASB tries existing browser access and leaves pairing for the next run with the token. SSH agent forwarding stays off. The gateway stays on guest loopback and no firewall changes are needed.

Closing the tab leaves forwarding active. Press lowercase **r** to reopen the Control UI or retry a failed browser launch. Retrying a failed pairing launch requests a fresh link. No Enter is needed. Press **Ctrl+C** to stop forwarding and leave the gateway running. A one-time pairing link can grant your browser lasting administrator access. Stopping forwarding does not revoke that pairing.

If your scripts used `asb openclaw status`, switch to `asb machine status sandbox --json` and read the `openclaw` object.

## Link a machine to Signal

Choose **Link Signal** after guided setup or on the machine dashboard. In a private terminal, run `asb machine signal-link` to choose a machine or `asb m signal-link sandbox` to target one by name or ID.

ASB opens a temporary QR page in your browser. If it cannot open the page, the same QR appears in the terminal. With the dedicated bot phone, open **Signal → Settings → Linked devices → Link a new device**. Scan the QR and approve the device name. That machine can now send and receive messages as the bot.

The guest agent needs a working `signal-cli` with JSON-RPC support. New Hetzner machines include it. ASB verifies the [device association](docs/signal-linking.md) on subsequent runs and leaves manual links alone. Add `--start` to authorize startup of a stopped machine.

## Sign in to Codex on a machine

Run `asb machine codex-login` in a terminal to choose a machine that has finished setup. ASB shows the guest and account before Codex prints the URL and device code. Complete sign-in in your browser. Codex stores the login in the guest account.

To select a machine directly, run `asb machine codex-login sandbox`. Scripts must supply a name or ID. Add `--start` (`-s`) to authorize starting a stopped guest.

### Use Codex with OpenClaw

Sign in to Codex with ChatGPT and install OpenClaw on the same machine. **Either order works.** If the default agent has no primary model, ASB installs or enables the [official Codex plugin](https://docs.openclaw.ai/plugins/codex-harness) and selects the first recommended model available through Codex. An existing model, including the local starter model, stays selected.

OpenClaw [shares the machine account’s Codex home](https://docs.openclaw.ai/plugins/codex-harness/native-features), including the login, settings, plugins and thread history. Codex handles refresh. Signing out can leave the model unavailable. ASB checks availability without sending a prompt.

### If OpenClaw says no model is configured

If you completed both steps before enabling this feature, run `asb openclaw install sandbox` again. ASB keeps the installed release and checks for a usable sign-in. Opening chat and recovering a healthy gateway leave the configuration alone.

For more detail, run `asb machine shell sandbox` and check `codex login status`, `openclaw models status` and `openclaw plugins inspect codex`. If your release cannot use the shared login or the gateway recommends no available model, use OpenClaw’s **Models** settings. A healthy gateway alone cannot confirm that an agent can reply.

## Open a machine shell

Run `asb machine shell NAME_OR_ID` for the agent shell. In a terminal, omit the
selector to choose a machine. Type `exit` or press Ctrl+D to leave the shell.

Shell, Codex login and Signal linking use the sole eligible guest when all checks finish.
If a check fails, you can still select a verified guest. Type to filter, press
**A** to see unavailable machines and **R** to retry. In a text-only terminal,
enter a number or **0** to cancel.

Selecting a stopped guest prompts before startup unless you pass `--start`
(`-s`). Cancel to leave it stopped. Exiting a shell or the device flow leaves
a started guest running.

Run `asb machine shell NAME_OR_ID --admin` for administrative access.
On Hetzner this opens a login shell as `admin`. Run `sudo -i` inside that
shell if you need root. On Docker this opens a shell as `root` in `/root`
inside the selected container. Its access is scoped to the container.

## Inspect a machine

Run `asb machine` or `asb m` in a terminal. Type to filter by name, backend, Docker context or location. Select a machine with ↑ or ↓ and use Tab and Enter to run an action. With `ASB_MOUSE=1`, you can also click a row or action. Esc clears the filter first, then closes the dashboard. In a text-only terminal, choose a machine and action by number. Enter `0` to go back.

For example, select an unfinished machine and choose **Resume setup**. When the dashboard shows the machine is ready, open an agent or admin shell. Exiting returns you to the same machine and filter. Choose **Status** to inspect the machine, **Run doctor** to run diagnostics, **Sign in to Codex** or **Link Signal** on a furnished machine.

Status, Doctor reports and requested gateway logs stay in terminal scrollback. Press Enter to return to the same machine and filter, or Esc to exit to the shell even when you started from Home. Direct commands such as `asb machine shell NAME_OR_ID` still exit to your prompt.

ASB rechecks the selected machine before acting. Starting a stopped machine needs separate consent. **Review deletion** always opens the ordinary review with Cancel selected. After deletion ASB refreshes the list, clears a filter with no remaining matches and exits when the inventory is empty.

The dashboard checks OpenClaw only on the selected machine. Choose **Open terminal UI** for chat or **Open web UI** for the Control UI. ASB uses that machine without another picker. Exit chat or press Ctrl+C to stop forwarding and return to the refreshed dashboard with your filter and machine selection intact.

Choose **Install OpenClaw** when it’s absent. For an interrupted installation, **Resume installation** retries the requested version and **Change release** lets you correct it. If there’s no saved release, ASB asks you to choose one. **Restore gateway** repairs an unhealthy gateway while keeping its installed version, configuration and credentials. Use **View gateway logs** to read recent entries. Press Enter after a result to refresh health on the same machine.

On a stopped machine, **Start and inspect** asks before starting. Cancelling later leaves the machine running. Reading logs also asks before starting a stopped machine. If the gateway check fails, resolve the reported problem and choose **Refresh** before installing or recovering.

For Hetzner, the dashboard shows live provider power, SSH and guest checks, recorded setup progress and the last successful guest check. Use **Refresh** or uppercase **R** to refresh. Dashboard and direct shells use the saved host key.

When SSH is unreachable, the dashboard keeps the last successful check and shows any unfinished guest checks as unknown. Use **Retry SSH** to check connectivity and guest health again. If it still times out, check your network path or inspect the VPS in the Hetzner Console. When access returns, **Open agent shell** becomes available again.

`asb machine status NAME_OR_ID` shows the recorded identity, live provider state, setup progress, and last readiness result. The command checks the recorded resource against the provider. A stopped container can still show a passed last readiness check.

In a terminal, omit the name or ID from `asb machine status` or `asb machine doctor` to choose from the local inventory. Both commands include unfinished setups. A single machine is selected automatically when every record can be read. If a record is unreadable, choose a readable machine or retry.

Type to filter by name, backend, location, Docker context or recorded state. Backspace edits the filter. Uppercase **A** shows unavailable entries and their reasons. Uppercase **R** reloads the inventory. Use ↑ or ↓ and Enter, or click a row. Tab moves between actions. Esc clears the filter first, then cancels. Ctrl+C cancels immediately. In text-only terminals, enter a choice number or `0` to cancel.

Outside a terminal, provide a name or ID for status. For `asb machine status --json`, interactive choices appear on stderr when it is a terminal. Only the JSON result goes to stdout.

The terminal report shows relative check times. Use `asb machine status sandbox --details` for the full machine and provider IDs, recorded infrastructure and local timestamps with a time zone. Redirecting the default report keeps the full IDs and original timestamps.

Use `asb machine ls --ids` for names and stable IDs without contacting either provider.

`asb machine ls` shows saved setup progress separately from the last readiness check without opening an SSH connection. A later failed check leaves completed setup intact. On a running machine, `asb machine status` checks the gateway over verified SSH or Docker exec. Both commands leave the inventory unchanged and never start a machine.

Status suggests a machine check or recovery before optional OpenClaw work. If the machine is stopped or unreachable, status explains why gateway health is unknown. If machine checks pass but the installed gateway fails, `doctor` still exits with `1`. The machine keeps its successful readiness result.

After switching providers, use `asb machine status sandbox` to see whether the starter model is still running. For example, a healthy local service can remain available while the default agent uses another model.

```text
   Local model   asb-local/lfm1200 · installed · service healthy · not selected
```

Status and doctor check the owned listener, the service health endpoint and the loaded model. They never start the machine or send a prompt. Installation checks the gateway route with a short inference request. Only an actual conversation exercises the agent’s workspace and tools.

After machine and gateway checks pass, `asb machine doctor sandbox` skips an absent, unselected model and passes a healthy installation. It exits with `1` for a selected model that is missing or broken, or if it cannot verify model state. An incomplete or broken installation that the default agent no longer selects produces a warning and allows exit `0` when the remaining checks succeed. Use the printed command to repair it or remove an unused installation. The model check never changes saved setup or the last machine readiness result.

A running server can still be waiting for its first SSH connection. After setup observes the guest, status can show the last observed first-boot progress, an SSH interruption, or a saved setup failure. The terminal shows the last successful guest check separately when it differs from the last readiness check.

If ASB recorded a pending reboot on a previously completed machine, run `asb machine doctor NAME_OR_ID` or choose **Refresh** on the dashboard. These checks never restart a running machine. If the guest still requires a reboot, restart it when safe from Hetzner Console and repeat the check. ASB offers the shell again once it verifies the host and agent environment. A saved `setup_step` of `ready` can therefore show pending reboot details and `unknown` readiness.

### Resume machine setup

In a terminal, run `asb machine create --resume` or `asb resume` to choose an unfinished setup. ASB lists the backend, location or Docker context and last verified step from the local inventory. It waits for your choice even when only one setup is unfinished. Opening the list never starts a container or purchases a server. Press **Esc** to cancel, or choose **0** in a text-only terminal.

Use `asb machine -p PATH create -r -v` for verbose output in a specific project. Keep `-r` and `-v` separate. Resume uses the saved name, backend, SSH key and public networking settings. For Hetzner, you can still provide `--host-key-console PATH` to verify the host key against console evidence.

In scripts, supply a target with `asb machine create --resume NAME_OR_ID` or `asb resume NAME_OR_ID`. Explicit targets also let you recheck completed setups. Use the command shown by status to resume an incomplete machine. The suggested command includes the original inventory path and both stable IDs. If ASB cannot verify ownership or the SSH identity, follow the diagnostic for the original project or key.

For Docker, `baseline` means the software is installed and needs a fresh readiness check, even if an older check passed. Run `asb machine doctor NAME_OR_ID` on a running container to finish setup. On the dashboard, **Run doctor** runs that check. For a stopped container or an earlier checkpoint, choose **Resume setup** to continue on the same machine. Choose **Status** for a copyable recovery command.

For Hetzner, `baseline` means host access is verified and agent furnishing is pending. The agent shell is available from the verified host unless a reboot needs verification. Resume setup to finish furnishing or verify a reboot during initial setup. After setup, the dashboard and `doctor` record the result of host and agent checks. An SSH timeout leaves the last recorded result in place.

### Machine status as JSON

Use `--json` for a single JSON object on stdout. Interactive prompts and guidance go to stderr.

```sh
asb machine status sandbox --json
asb machine --project /path/to/project status sandbox --json
```

| Field | Meaning |
| --- | --- |
| `name` | Recorded ASB machine name. |
| `id` | Stable ASB machine ID. |
| `backend` | `docker` or `hetzner`. |
| `context` | Recorded Docker context, `hetzner` for current Hetzner records, or a historical label for older Hetzner records. |
| `provider_id` | Full container ID or Hetzner server ID. `null` for pending Hetzner allocation. |
| `state` | Live provider status. Text output calls Docker's `exited` state "Stopped". |
| `setup_step` | Saved checkpoint: `intent`, `allocated`, `packages`, `baseline`, or `ready`. |
| `setup_detail` | Recorded setup progress or the last issue. Docker returns `null` at both `baseline` and `ready`. Use `setup_step` to distinguish them. |
| `readiness` | Last check result: `ready`, `failed`, or `unknown`. Independent of live provider state and later setup errors. |
| `openclaw` | `installed` is true, false for confirmed absence, or null if unknown. `version` is the installed release or null. `gateway` is `healthy`, `unhealthy`, or `unknown`. `detail` explains the result. |
| `local_model.id` | The managed OpenClaw model ID, `asb-local/lfm1200`, even when absent. |
| `local_model.installation` | `installed`, `partial` for incomplete files or activation, `absent` or `unknown`. |
| `local_model.service` | `healthy`, `unhealthy`, `absent` or `unknown`. |
| `local_model.selected` | Whether the default agent selects this model, including an agent override. Boolean or `null` if unknown. |
| `local_model.detail` | Explains an unverified check. Empty for known states. |
| `checked_at` | ISO timestamp of the last readiness check. `null` means no check has run and `readiness` is `unknown`. |

Status exits with `0` on success, including stopped containers, incomplete setup, and failed last checks. Unknown or unmanaged selectors, missing containers, ownership mismatches, and other machine errors exit with `1`. Errors go to stderr and leave stdout empty, including with `--json`. Command usage errors exit with `2`.

### Running a recovery command

When ASB suggests a command for a selected machine, it includes the absolute directory containing `.asb` and the exact target `INVENTORY_ID:MACHINE_ID`. Copy the whole command, including both IDs. For example, a reboot check can look like this.

```sh
asb machine --project '/work/my demo' doctor 7cf93d2fa06e4cabb78fd7285c926184:df499f16a62f441b926badf06112f896
```

`--project` locates the local inventory even if you change directories. The Hetzner project still comes from `HCLOUD_TOKEN`. ASB checks both IDs before contacting the provider. If you replace the inventory or reuse the machine name, the old command cannot act on the replacement. Repeating deletion succeeds when the original inventory still exists and the machine is already absent.

You can still type a name or ID yourself. For setup, `machine create --resume-id ID` matches only a machine ID, even when another machine has that ID as its name.

## Create from a script

Hetzner setup keeps verified steps on screen and shows the current operation with its elapsed time. The activity feed adds filtered package and tool updates as they arrive. Press Ctrl+C to pause. On failure, ASB prints the error and recovery action. CI and redirected output receive one progress line per operation on stderr. Add `--verbose` for more activity in a tall terminal or to stream details to stderr in text mode.

Specify the Docker backend and name to create without prompts.

```sh
uv run asb machine create --backend docker --name sandbox
printf 'whoami\nexit\n' | uv run asb machine shell sandbox
```

If setup fails after the operation is recorded, ASB prints a resume command. Run that command to continue setup on the same engine and resource.

```sh
uv run asb machine create --resume sandbox
```

ASB keeps the inventory in `.asb/` in the project directory. Later commands find the nearest ancestor that contains an inventory. To select the project explicitly, put `--project PATH` before the machine subcommand. Keep the inventory with the project so ASB can find the original Docker engine and container.

## Delete a machine

Run `uv run asb machine delete` in a terminal to choose a machine from the current project. With one machine, ASB goes straight to the review. Check the machine name and what ASB will erase or keep. Press **D** to inspect the inventory and provider IDs. Esc returns to the picker if you used one. Otherwise, it cancels.

**Cancel** starts selected. Press Tab, wait for **Delete** to be selected, then press Enter. With `ASB_MOUSE=1`, you can also click Delete twice. ASB discards queued input when Delete gains focus. Resizing or opening Details resets focus to Cancel. If the effects cannot fit, enlarge the terminal or press Esc. The result stays in scrollback.

You can also preview or delete a specific machine by name or ID.

```sh
uv run asb machine delete sandbox --plan
uv run asb machine delete sandbox
```

To skip the separate review, run `uv run asb machine delete --yes` or `uv run asb rm -y` in a terminal. The **Delete permanently** picker starts with nothing selected, even for one machine. Move with ↑ or ↓ and press Enter, or click the same machine twice. Filtering, refreshing or resizing clears the selection. In a text-only terminal, enter a machine number to delete it or 0 to cancel. Use `--plan` separately for a read-only preview.

Approval covers the displayed machine ID, its inventory and the resources ASB verified. ASB checks them again before cleanup, even with an explicit ID and `--yes`.

- If a stopped machine starts, ASB leaves it running. The permanent picker refreshes with no selection. In a script or after ordinary review, run the command again to approve the change.
- If a recorded container disappears, review the remaining inventory cleanup separately.
- If a machine stops on its own or only its readiness result changes, approval still holds.
- If the inventory changes during cleanup, ASB stops and preserves the replacement inventory. Provider operations that already completed still take effect.

Docker deletion permanently removes the container's writable layer, including files in the agent home directory. A running container gets 10 seconds to stop gracefully before Docker terminates it. Attached volumes and host bind-mounted files remain.

For Hetzner, set `HCLOUD_TOKEN` to a token from the original project. Deletion requires read-write access. Details and `--plan` show the verified server, SSH firewall, and Primary IP IDs. ASB checks its OpenTofu plan against the live resources before applying it. Hetzner erases the server disk and its backups on deletion. ASB rechecks firewall attachment and Primary IP assignment before apply. Changes made concurrently in the Hetzner Console or through the API can race these checks.

ASB removes the machine record and its managed OpenTofu state after verifying cleanup. If a Primary IP remains, ASB reports its ID and keeps the local record. Review the IP in the original project's Hetzner Console, resolve the retained IP, and retry deletion. After an interrupted deletion, run the same command with the original project token. If both resources are already missing from an older allocation without a verified token on file, ASB preserves the record because it cannot confirm the project.

For scripts, use the stable ASB ID from `machine ls --ids` or the preview and pass `--yes`. Names cannot be used with `--yes` because they can be reused for another machine.

```sh
uv run asb machine delete ASB_ID --yes
```

Each invocation resolves its target afresh. `--plan` shows the target at the time you run it. After confirmation, ASB rechecks the recorded inventory, Docker engine, full container ID, and ownership labels. Docker receives the full ID shown in the prompt. External edits to Docker contexts or containers can race these checks.

ASB removes the inventory record after verifying the container is absent. If the recorded container is already gone, the prompt offers to remove its record. Repeat deletion by stable ASB ID succeeds when the record is already absent. An unknown name or an ownership mismatch fails with guidance.

When Docker or ownership checks are uncertain, ASB preserves the record and reports the failure. If interrupted creation left an intent without a known container, use the printed `create --resume` command to recover it before retrying deletion.

## Command shortcuts

Use `m` for `machine` and `oc` for `openclaw`. For example, `asb m -p ~/work/demo st sandbox -j` runs `asb machine --project ~/work/demo status sandbox --json`. Keep the project option before the subcommand. Top-level shortcuts use the nearest inventory.

| Canonical command | Group shortcut | Top-level shortcut |
| --- | --- | --- |
| `machine shell` | `m sh` | `sh` |
| `machine ls` | `m ls` | `ls` |
| `machine status` | `m st` | `st` |
| `machine delete` | `m rm` | `rm` |
| `machine create` | `m create` | `create` |
| `machine create --resume [NAME_OR_ID]` | `m create -r [NAME_OR_ID]` | `resume [NAME_OR_ID]` |
| `machine codex-login` | `m login` | — |
| `machine signal-link` | `m signal-link` | — |

Use `-h` on any command to see its short flags. `asb -V` prints the ASB version. `asb openclaw install -V RELEASE` selects an OpenClaw release. Scripted deletion with `-y` still requires a stable ASB ID.

Shell completion offers commands, aliases and machine names and IDs from the local inventory. It works offline and respects `--project`. The `--resume-id` option completes only stable IDs.

### Correcting a machine name

In a terminal, `asb st sandobx` can offer `sandbox` and other close names from the local inventory. Check the action, backend and Docker context or Hetzner location. Choose a machine with Enter or a click, even for one suggestion. Press Esc to cancel. In a text terminal, enter a number or 0 to cancel.

Corrections work for machine and OpenClaw commands, including resume. Choosing a correction discards `--start`, so ASB asks again before starting a stopped guest. A corrected `asb rm -y sandobx` opens the ordinary deletion review with Cancel selected. A correctly spelled name still cannot authorize `-y`. Scripts, stable IDs, ambiguous selectors and `--resume-id` never use spelling suggestions.

## Install as a command

From the repository root, install asb into an isolated uv tool environment.

```sh
uv tool install .
asb
asb --help
asb --install-completion
```

On macOS, use zsh or Bash 4.4 or newer for shell completion. Set `NO_COLOR=1` to disable terminal colors. Existing scripts can use `asb doctor --json` for CLI runtime metadata.

See [CONTRIBUTING.md](CONTRIBUTING.md) for checks, commit conventions, and repository setup.
