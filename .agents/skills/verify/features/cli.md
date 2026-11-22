# CLI and runtime diagnostics

## Sub-features

Discover commands and flags, read the installed version, and inspect the current runtime.

## How to get to it (user POV)

Run `asb --help` from a shell. The `doctor` command lists the asb version, Python version, operating system, and architecture.

## Driving it with uv

- Run `uv run --locked asb` and `uv run --locked asb --help`. Both should exit successfully and display `doctor`.
- Run `NO_COLOR=1 uv run --locked asb doctor`. Expect the four runtime values with no terminal color escapes.
- Run `uv run --locked asb doctor --json | python3 -m json.tool`. Expect one object with `asb`, `python`, `os`, and `arch` string fields.
- Run `uv run --locked asb doctor --bad-option`. Expect a nonzero status and an error on stderr.

## Gotchas

Run the JSON pipeline with pipefail enabled, or capture the command output before parsing it, to observe both exit statuses.
