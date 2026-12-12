# Command discovery and runtime diagnostics

The CLI shows available commands, provides a next step when a command is missing, and exposes runtime facts for scripts.

## Sub-features

- Discover commands through help and missing-command output.
- Check the CLI version and read runtime diagnostics as text or JSON.

## How to get to it (user POV)

- Run `asb` or `asb machine` with no subcommand or with `--help`.
- Run `asb --version`, `asb doctor`, or `asb doctor --json`.

## Driving it with the CLI

Use the executable from Launch. These commands require no engine or sandbox.

- Run `"$ASB_BIN"` and `"$ASB_BIN" machine`. Each exits 2, shows `Usage:`, and prints a create example on stderr.
- Run `"$ASB_BIN" --help` and `"$ASB_BIN" machine --help`. Each exits 0 and shows usage on stdout. Machine help lists `create`, `ls`, `shell`, and `doctor`.
- Check that root help and missing-command output list `machine` and omit `openclaw`. Root shell completion also omits `openclaw`.
- Run `"$ASB_BIN" openclaw --help`. Expect exit 0 and the `install` and `status` commands on stdout.
- Run `"$ASB_BIN" --version`. Expect exit 0 and `asb` followed by the version in `pyproject.toml`.
- Run `"$ASB_BIN" doctor`. Expect exit 0 and a table with `asb`, `Python`, `OS`, and `Architecture`.
- Run `"$ASB_BIN" doctor --json`. Expect exit 0, empty stderr, and one JSON object on stdout with nonempty string fields `asb`, `python`, `os`, and `arch`. Compare the values with the text output.

## Gotchas

- Top-level `asb doctor` is hidden from help. It reports host runtime facts. Use `asb machine doctor` for a sandbox.
- Help formatting depends on terminal width. Match the command names and usage text.
