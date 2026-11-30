# asb

`asb` is short for **agent sandboxes**. Use it to create and return to a furnished Ubuntu sandbox on Docker.

## Create and enter a sandbox

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and start a Linux Docker engine. From the checkout, run:

```sh
uv sync --locked
uv run asb machine create
uv run asb machine ls
uv run asb machine shell sandbox
uv run asb machine doctor sandbox
```

The create guide previews the engine, inventory, and Ubuntu baseline before it changes Docker state. Confirm to install package updates, Codex, and Vim. When you enter a new sandbox, the non-root shell runs as `agent` and starts in `/home/agent`. The first setup needs access to the Ubuntu and npm package registries.

Use the name shown by create, or the stable ID shown by `ls`. Bare `shell` uses the sole eligible sandbox or offers a picker in a terminal. For a stopped sandbox, confirm before starting it or pass `--start` explicitly. Exiting the shell leaves the sandbox running. Files inside the container survive a stop and are removed with the container.

`ls` shows live Docker state and the last recorded readiness result. Run `doctor` to check a sandbox again.

## Create from a script

Specify the backend and name to create without prompts.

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

Preview the exact Docker engine and full container ID before deleting a sandbox.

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
