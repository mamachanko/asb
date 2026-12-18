# asb

`asb` is short for **agent sandboxes**. Use it to create and return to an Ubuntu machine on Hetzner Cloud or Docker.

Run `uv run asb` in a terminal for help. Use `uv run asb machine` to return to a machine. See the [terminal style guide](docs/terminal-style.md) for screen examples and controls.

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

At **Machine name**, press Enter to accept the highlighted suggestion. Type or paste to replace it, or use the arrow keys and Backspace to edit it in place. Press Esc to go back. Pass `--name` to skip this prompt.

The Docker guide previews the engine, inventory, and Ubuntu baseline before it changes Docker state. Confirm to install package updates, Codex, and Vim. When you enter a new machine, the non-root shell runs as `agent` and starts in `/home/agent`. The first setup needs access to the Ubuntu and npm package registries.

Use the name shown by create, or the stable ID shown by `machine ls --ids`. Bare `shell` uses the sole eligible machine or offers a picker in a terminal. For a stopped machine, confirm before starting it or pass `--start` explicitly. Exiting the shell leaves the machine running. Files inside the container survive a stop and are removed with the container.

`ls` shows live provider state and the last recorded readiness result. Run `doctor` to check a Docker machine again.

## Create a Hetzner Cloud machine

In the Hetzner Console, open the target project and create a read-write token under **Security → API Tokens**. Set `HCLOUD_TOKEN` to that token in your shell. Hetzner bills the project that issued `HCLOUD_TOKEN`. Use `asb machine --project PATH` to choose a local ASB inventory.

The interactive guide checks for the Hetzner token and OpenTofu when you choose Hetzner. If the token is missing, ASB exits. Set it in the shell that will launch ASB and run the suggested retry command. On a Mac with Homebrew, install OpenTofu with `brew install opentofu`. ASB also needs OpenSSH. Put `tofu`, `ssh`, `ssh-add`, `ssh-keyscan`, and `ssh-keygen` on your `PATH`.

ASB uses the `IdentityAgent` that OpenSSH resolves for the machine name, including a configured 1Password SSH agent. If OpenSSH leaves `IdentityAgent` unset, ASB uses the current `SSH_AUTH_SOCK`. When the agent offers several keys, use the arrow keys and Enter or click a row to select one by its label and fingerprint. If no agent key is available, ASB uses `~/.ssh/id_ed25519.pub`. Pass `--ssh-key PATH` to use a specific public key file with its matching private key beside it or loaded in your default SSH agent.

In a terminal, choose Hetzner in the create guide or run `asb machine create --backend hetzner --name sandbox`. Press Enter for the recommended offer, or browse with the arrow keys. Press **A** for all offers, **S** to cycle the sort and **R** to refresh. Capacity bars use a logarithmic scale across visible offers. The review shows the name, Ubuntu image, capacity, SSH key fingerprint, and monthly estimate with applicable VAT. Public IPv4 and IPv6 are enabled by default. Use `--no-public-ipv4` or `--no-public-ipv6` to omit one family. The firewall opens TCP port 22 on the selected families.

On **Review machine**, check the estimate and choose **Create machine** to authorize the charge. Release Enter and wait for the review to accept a fresh confirmation. If the offer changes, select and review the current offer. Redirected input or output gives a read-only preview. For a preview, supply `--backend hetzner --name sandbox` and set `HCLOUD_TOKEN`. A read-only token is sufficient.

**Change offer** and **Refresh** keep your sort, catalog view, and selected offer while it remains available. If an offer becomes unavailable, ASB explains the change and asks you to review another offer. Press **L** in the picker to opt in to an approximate IP location or press it again to hide the location, including while a lookup is pending. The estimate stays in memory for this create session and starts off each time.

New Hetzner machines reserve 2 GiB of disk space for swap on first boot and set `vm.swappiness=10`. ASB preserves existing swap if it is active or listed in `/etc/fstab`. Resuming an existing machine or installing OpenClaw does not change its swap settings.

After you choose **Create machine**, ASB checks the Hetzner allocation, then records the first Ed25519 SSH host key before it signs in to verify cloud-init and furnish the agent environment. ASB stops if the host key changes. Create and resume show verified milestones beside the current operation. Once ASB verifies the host and agent environment, press **Enter** to open the agent shell or **Esc** to finish without connecting. You can also click either action. In a text-only terminal, ASB prints the `asb machine shell` command and exits. For an agent key, ASB saves the selected public key after confirmation. Keep that key available in your configured agent for resume and shell access. The SSH agent stays on your computer. [Verify the Ubuntu guest](docs/hetzner-guest.md) and [see the agent environment](docs/hetzner-agent-environment.md).

If OpenTofu fails, ASB shows the first error summary and the first line of detail when available. Run `asb machine status NAME_OR_ID` to see the saved failure in the same project. The JSON field `setup_detail` contains a shortened version. ASB filters credentials and URLs and omits configuration snippets. A failed apply can still leave a billable server. Check the original Hetzner project before starting another purchase.

During setup, ASB restarts the server if Ubuntu requires it after updates or system package installation. ASB waits for a new boot, checks the saved SSH identity and verifies that the restart cleared the requirement before offering a shell. A running server can still be waiting for this check.

Press Ctrl+C to pause setup. The exit summary reports the last verified step and whether ASB recorded a billable allocation. Cloud-init and first-boot updates run independently on the guest. Resume to continue agent furnishing and checks. Run `asb machine create --resume NAME_OR_ID` in the same project directory with a token for the original Hetzner project. If the purchase response was lost, ASB can reconcile the recorded purchase with a valid token for the original project after verifying the owned resources and OpenTofu binding. If the offer can be reviewed and retried, ASB requires the token bound to the pending purchase and a new confirmation. After the host key is pinned, resume uses the saved key and checks the guest before continuing. If furnishing fails, use the printed resume command to retry on the same host.

## Install the OpenClaw gateway

Run these commands from the project directory. Replace `sandbox` with the machine name or ID. Older Docker machines without runit require a new machine. ASB leaves the old container intact.

```sh
asb openclaw install sandbox --version 2026.11.12
asb machine status sandbox
asb openclaw logs sandbox --follow
```

Look for a healthy gateway in the status report. Press Ctrl+C to stop following the logs. Omit `--follow` to read recent entries or diagnose a startup failure.

For a fresh scripted install, supply both the machine and `--version`. Use an exact npm release to bypass registry lookup on your workstation. To follow a release channel, pass `--version latest` or `--version beta`. ASB looks up the tag on npm and shows the exact release before installation.

In a terminal, omit the machine or version to start the guide. ASB skips choices it can resolve, such as a sole eligible machine or an installed release. After verifying the gateway, the guide shows the machine, release, account, loopback port and boot status. Press Enter to **Open agent shell**, choose **View logs** for recent entries, or press Esc to **Finish** with a summary. Exiting the shell or reading the logs returns you to your prompt. Supplying both inputs or using a text-only terminal leaves the summary inline.

If the machine is stopped, confirm the start when prompted or pass `--start` to the install command. ASB inspects the guest before looking up a tag. It saves the exact release, runs the checksum-verified installer on the machine and checks the executable’s reported version.

If you interrupt installation, remote work may continue. Wait for it to finish, then run `asb openclaw install sandbox` to retry the saved release. Passing a tag during an incomplete install also resumes the saved release, even if the tag has moved. To correct a failed initial choice, pass a different exact `--version` before the runtime is verified. Older incomplete installs without a saved choice also need a version in scripts.

Once the runtime is verified, use the same recovery command even if the gateway never started. ASB preserves the installed release, configuration and credentials, leaves a healthy process running and declines version changes.

The official installer supplies OpenClaw and its private Node.js runtime. The gateway starts at boot under runit on Docker or systemd on Hetzner. It listens only on the machine's loopback interface on port 18789. The configuration and gateway token stay in `~/.openclaw/openclaw.json` on the machine.

To check the gateway without a model or provider login, open `asb machine shell sandbox`. Run `openclaw gateway health` and `openclaw logs --limit 3 --plain` as `agent`.

If your scripts used `asb openclaw status`, switch to `asb machine status sandbox --json` and read the `openclaw` object.

## Sign in to Codex on a machine

After furnishing, run `uv run asb machine codex-login sandbox`. Follow the URL and device code printed by Codex and complete sign-in in your browser. The guest runs Codex under its agent account and stores the login there.

## Open a machine shell

Run `asb machine shell NAME_OR_ID` for the agent shell. In a terminal, omit the
selector to choose a machine. Type `exit` or press Ctrl+D to leave the shell.

Run `asb machine shell NAME_OR_ID --admin` for administrative access.
On Hetzner this opens a login shell as `admin`. Run `sudo -i` inside that
shell if you need root. On Docker this opens a shell as `root` in `/root`
inside the selected container. Its access is scoped to the container.

## Inspect a machine

Run `asb machine` in a terminal from the project directory to return to a recorded machine. Select it with ↑ or ↓, or click its row. Press Enter to choose the highlighted action, Tab to focus another action, or Esc to close. When the shell exits, ASB returns to the dashboard.

For Hetzner, the dashboard shows the live provider power state, current SSH and guest checks, recorded setup progress, and the time of the last successful guest check. Choose **Resume setup** to print the command for continuing an incomplete allocation. Use **Check again** to refresh. You can also use `asb machine shell NAME_OR_ID` directly. Both entry points use the saved host key and open a login as `agent` in `/home/agent`.

When SSH is unreachable, the dashboard keeps the last successful check and shows any unfinished guest checks as unknown. Use **Retry SSH** to check connectivity and guest health again. If it still times out, check your network path or inspect the VPS in the Hetzner Console. When access returns, **Open agent shell** becomes available again.

`asb machine status NAME_OR_ID` shows the recorded identity, live provider state, setup progress, and last readiness result. The command checks the recorded resource against the provider. A stopped container can still show a passed last readiness check.

In a terminal, run `asb machine status` to inspect the only recorded machine or pick from the inventory. Use ↑ or ↓ and Enter, or click a row. Press Esc to cancel. Provide a name or ID when running without a terminal. When using `--json` without a selector in a terminal, the picker for multiple machines requires stderr to be attached to a terminal. The result is written to stdout.

The terminal report shows relative check times. Use `asb machine status sandbox --details` for the full machine and provider IDs, recorded infrastructure and local timestamps with a time zone. Redirecting the default report keeps the full IDs and original timestamps.

Use `asb machine ls --ids` for names and stable IDs without contacting either provider.

`asb machine ls` shows saved setup progress separately from the last readiness check without opening an SSH connection. A later failed check leaves completed setup intact. On a running machine, `asb machine status` checks the gateway over verified SSH or Docker exec. Both commands leave the inventory unchanged and never start a machine.

Status suggests a machine check or recovery before optional OpenClaw work. If the machine is stopped or unreachable, status explains why gateway health is unknown. If machine checks pass but the installed gateway fails, `doctor` still exits with `1`. The machine keeps its successful readiness result.

A running server can still be waiting for its first SSH connection. After setup observes the guest, status can show the last observed first-boot progress, an SSH interruption, or a saved setup failure. The terminal shows the last successful guest check separately when it differs from the last readiness check.

If ASB recorded a pending reboot on a previously completed machine, run `asb machine doctor NAME_OR_ID` or choose **Check again** on the dashboard. These checks never restart a running machine. If the guest still requires a reboot, restart it when safe from Hetzner Console and repeat the check. ASB offers the shell again once it verifies the host and agent environment. A saved `setup_step` of `ready` can therefore show pending reboot details and `unknown` readiness.

Use the command shown by status to resume an incomplete machine. If ASB cannot verify ownership or the SSH identity, follow the diagnostic for the original Hetzner project or key.

For Docker, `baseline` means the software is installed and needs a fresh readiness check, even if an older check passed. Run `asb machine doctor NAME_OR_ID` on a running container to finish setup. On the dashboard, **Check readiness** prints that command. For a stopped container or an earlier checkpoint, **Resume setup** prints the command to continue setup on the same machine.

For Hetzner, `baseline` means host access is verified and agent furnishing is pending. The agent shell is available from the verified host unless a reboot needs verification. Resume setup to finish furnishing or verify a reboot during initial setup. After setup, the dashboard and `doctor` record the result of host and agent checks. An SSH timeout leaves the last recorded result in place.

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

Run `uv run asb machine delete` in a terminal to choose a machine from the current project. With one machine, ASB goes straight to its deletion preview. Cancel starts selected to protect against accidental deletion. Use **D** for details. Tab to Delete and press Enter, or click Delete twice. Esc cancels. You can also preview or delete a specific machine by name or ID.

```sh
uv run asb machine delete sandbox --plan
uv run asb machine delete sandbox
```

Deletion in a terminal asks for confirmation and defaults to no. It permanently removes the container's writable layer, including files in the agent home directory. A running container gets 10 seconds to stop gracefully before Docker terminates it. Attached volumes and host bind-mounted files remain.

For Hetzner, set `HCLOUD_TOKEN` to a token from the original project. Deletion requires read-write access. Details and `--plan` show the verified server, SSH firewall, and Primary IP IDs. ASB checks its OpenTofu plan against the live resources before applying it. Hetzner erases the server disk and its backups on deletion. ASB rechecks firewall attachment and Primary IP assignment before apply. Changes made concurrently in the Hetzner Console or through the API can race these checks.

ASB removes the machine record and its managed OpenTofu state after verifying cleanup. If a Primary IP remains, ASB reports its ID and keeps the local record. Review the IP in the original project's Hetzner Console, resolve the retained IP, and retry deletion. After an interrupted deletion, run the same command with the original project token. If both resources are already missing from an older allocation without a verified token on file, ASB preserves the record because it cannot confirm the project.

For scripts, use the stable ASB ID from `machine ls --ids` or the preview and pass `--yes`. Names cannot be used with `--yes` because they can be reused for another machine.

```sh
uv run asb machine delete ASB_ID --yes
```

Each invocation resolves its target afresh. `--plan` shows the target at the time you run it. After confirmation, ASB rechecks the recorded inventory, Docker engine, full container ID, and ownership labels. Docker receives the full ID shown in the prompt. External edits to Docker contexts or containers can race these checks.

ASB removes the inventory record after verifying the container is absent. If the recorded container is already gone, the prompt offers to remove its record. Repeat deletion by stable ASB ID succeeds when the record is already absent. An unknown name or an ownership mismatch fails with guidance.

When Docker or ownership checks are uncertain, ASB preserves the record and reports the failure. If interrupted creation left an intent without a known container, use the printed `create --resume` command to recover it before retrying deletion.

## Install as a command

From the repository root, install asb into an isolated uv tool environment.

```sh
uv tool install .
asb --help
asb --install-completion
```

On macOS, use zsh or Bash 4.4 or newer for shell completion. Set `NO_COLOR=1` to disable terminal colors. Existing scripts can use `asb doctor --json` for CLI runtime metadata.

See [CONTRIBUTING.md](CONTRIBUTING.md) for checks, commit conventions, and repository setup.
