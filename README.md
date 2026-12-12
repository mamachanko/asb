# asb

`asb` is short for **agent sandboxes**. Use it to create and return to a furnished Ubuntu sandbox on Docker.

## Create and enter a sandbox

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and start a Linux Docker engine. From the checkout, run:

```sh
uv sync --locked
uv run asb machine create
uv run asb machine ls
uv run asb machine status sandbox
uv run asb machine shell sandbox
uv run asb machine doctor sandbox
```

At **Where should this machine run?**, press Enter to choose Docker. Pass `--backend docker` to skip this prompt. If you already passed `--name`, the guide uses that name.

The Docker guide previews the engine, inventory, and Ubuntu baseline before it changes Docker state. Confirm to install package updates, Codex, and Vim. When you enter a new sandbox, the non-root shell runs as `agent` and starts in `/home/agent`. The first setup needs access to the Ubuntu and npm package registries.

Use the name shown by create, or the stable ID shown by `ls`. Bare `shell` uses the sole eligible sandbox or offers a picker in a terminal. For a stopped sandbox, confirm before starting it or pass `--start` explicitly. Exiting the shell leaves the sandbox running. Files inside the container survive a stop and are removed with the container.

`ls` shows live Docker state and the last recorded readiness result. Run `doctor` to check a sandbox again.

## Preview a Hetzner Cloud offer

In the Hetzner Console, open the target project and create a read-only token under **Security → API Tokens**. Set `HCLOUD_TOKEN` to that token in your shell.

Choose `hetzner` in the create guide or run `asb machine create --backend hetzner --name sandbox`. When prompted, enter the project name from the Console. You can also set `HCLOUD_PROJECT` in your shell. For redirected input or output, supply both flags and both environment variables.

Hetzner prices and capacity come from the project scoped to the token. Check that the project name you entered matches the project that issued the token. The read-only preview shows an available offer and the estimated monthly total with public IPv4, IPv6, and applicable VAT. Press Enter to close the preview.

## Inspect a sandbox

`asb machine status NAME_OR_ID` shows the recorded identity, live Docker state, setup progress, and last readiness result. The command reads the inventory and verifies the recorded Docker engine and container ownership. A stopped container can still show a passed last readiness check.

Incomplete setup shows its stage or the saved failure and a command to resume setup. The `baseline` checkpoint means setup completed, even if readiness verification failed afterward.

Use `--json` for a single JSON object on stdout.

```sh
asb machine status sandbox --json
asb machine --project /path/to/project status sandbox --json
```

| Field | Meaning |
| --- | --- |
| `name` | Recorded ASB machine name. |
| `id` | Stable ASB machine ID. |
| `backend` | `docker`. |
| `context` | Recorded Docker context. |
| `provider_id` | Full container ID reported by Docker. |
| `state` | Raw Docker status, such as `running`, `exited`, or `paused`. Text output calls `exited` "Stopped". |
| `setup_step` | Saved checkpoint: `intent`, `allocated`, `packages`, `baseline`, or `ready`. |
| `setup_detail` | Saved failure detail or pending setup stage. `null` when setup completed. |
| `readiness` | Last check result: `ready`, `failed`, or `unknown`. Independent of live Docker state and later setup errors. |
| `checked_at` | ISO timestamp of the last readiness check. `null` means no check has run and `readiness` is `unknown`. |

Status exits with `0` on success, including stopped containers, incomplete setup, and failed last checks. Unknown or unmanaged selectors, missing containers, ownership mismatches, and other machine errors exit with `1`. Errors go to stderr and leave stdout empty, including with `--json`. Command usage errors exit with `2`.

## Create from a script

In guided creation, press Enter to accept the preview. Create and resume show a spinner, elapsed time, and the last four output lines under the active operation. After 30 seconds of command silence, the terminal shows how long the command has been quiet. Completed operations collapse to their names and durations. On failure, the terminal keeps the tail and prints the error and resume command. CI and redirected output receive one progress line per operation on stderr. Add `--verbose` to stream the full setup output.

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

## Delete a sandbox

Run `uv run asb machine delete` in a terminal to choose from the current project’s sandboxes. With one sandbox, ASB goes straight to its deletion preview. Enter at the confirmation prompt cancels. You can also preview or delete a specific sandbox by name or ID.

```sh
uv run asb machine delete sandbox --plan
uv run asb machine delete sandbox
```

Deletion in a terminal asks for confirmation and defaults to no. It permanently removes the container's writable layer, including files in the sandbox home. A running container gets 10 seconds to stop gracefully before Docker terminates it. Attached volumes and host bind-mounted files remain.

For scripts, use the stable ASB ID from `ls` or the preview and pass `--yes`. Names cannot be used with `--yes` because they can be reused for another sandbox.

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
