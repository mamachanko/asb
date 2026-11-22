# asb

`asb` is short for **agent sandboxes**. The first version reports the runtime behind the CLI on Linux and macOS.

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

See [CONTRIBUTING.md](CONTRIBUTING.md) for checks, commit conventions, and repository setup.
