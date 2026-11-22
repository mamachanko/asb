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

Start Docker with Linux containers enabled. Choose a unique name for your machine.

```sh
id=$(asb machine create demo --backend docker)
docker container inspect --format '{{.State.Status}}' "$id"
```

The command starts a container from a pinned Ubuntu 24.04 image and prints its full Docker ID. Run the same command again to get the same ID. If the machine has stopped, the command starts it again. If another container already uses the name, choose a new name.

When you finish with the example machine, remove it by its ID.

```sh
docker container rm --force "$id"
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for checks, commit conventions, and repository setup.
