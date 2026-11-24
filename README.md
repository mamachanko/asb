# asb

`asb` is short for **agent sandboxes**. Use it to create disposable Docker machines and inspect the CLI runtime on Linux and macOS.

## Run from a checkout

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then run these commands in the repository.

```sh
uv sync --locked
uv run asb --help
uv run asb doctor
uv run asb doctor --json
```

Use `asb doctor --json` in scripts. It writes one JSON object to standard output with four string fields.

| Field | Value |
| --- | --- |
| `asb` | Installed asb version |
| `python` | Python version running asb |
| `os` | Operating system name |
| `arch` | Machine architecture |

Use `uv run asb --install-completion` to enable shell completion. On macOS, use zsh or Bash 4.4 or newer. Set `NO_COLOR=1` to disable terminal colors.

## Install as a command

From the repository root, install asb into an isolated uv tool environment.

```sh
uv tool install .
asb --version
```

## Create a Docker machine

Start Docker with Linux containers enabled. From an interactive terminal, run `asb machine create` to choose a name and preview the machine before creating it. Run `asb machine` to see the available commands.

If you already have a unique name in mind, pass it on the command line. Docker is the default backend.

```sh
asb machine create --name demo
docker exec -it demo bash
```

The machine uses a pinned Ubuntu 24.04 image. Repeating create with the same name reuses the same container and starts it if it has stopped. If another container uses the name, choose a new one.

Use `--json` in scripts to get the machine's `name`, `backend`, `state`, and full Docker `id`. When you finish with the example machine, inspect and remove it by that ID.

```sh
machine=$(asb machine create --name demo --backend docker --json) &&
  id=$(printf '%s\n' "$machine" | python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])') &&
  docker container inspect --format '{{.State.Status}}' "$id" &&
  docker container rm --force "$id"
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for checks, commit conventions, and repository setup.
