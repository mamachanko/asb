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

- Run `"$ASB_BIN"` with stdin and stdout attached to a terminal in the empty project. At 80 × 18, Home shows nine tasks with shortcuts, from `asb sh` to `asb rm`. Choose **Create a machine**. Press Esc at the backend choice to return to Home. Press Esc again and expect exit 0, restored terminal settings and no `.asb` directory.
- Repeat with `TERM=dumb "$ASB_BIN"`. Choose **Resume machine setup** by number. Check for the empty setup message, choose 1 to return to Home, then 0 to exit. Expect no terminal control sequences.
- Run `"$ASB_BIN" -h`. Expect root help on stdout with `asb machine` and `asb machine create` before the global options.
- Redirect either stdin or stdout and run `"$ASB_BIN"` again. Expect exit 2, empty stdout, and `Usage:` with a create example on stderr.
- Run `"$ASB_BIN" machine` in a supported terminal to open the dashboard or see guidance for an empty inventory.
- Run `"$ASB_BIN" --help` and `"$ASB_BIN" machine --help`. Each exits 0 and shows usage on stdout. Machine help lists `create`, `ls`, `shell`, and `doctor`.
- Check that root help, missing-command output, and shell completion list `machine` and `openclaw`.
- Run `"$ASB_BIN" openclaw --help`. Expect exit 0 and both `install` and `logs` on stdout. Gateway health appears under `machine status`.
- Run `"$ASB_BIN" --version`. Expect exit 0 and `asb` followed by the version in `pyproject.toml`.
- Run `"$ASB_BIN" doctor`. Expect exit 0 and a table with `asb`, `Python`, `OS`, and `Architecture`.
- Run `"$ASB_BIN" doctor --json`. Expect exit 0, empty stderr, and one JSON object on stdout with nonempty string fields `asb`, `python`, `os`, and `arch`. Compare the values with the text output.

## Gotchas

- Top-level `asb doctor` is hidden from help. It reports host runtime facts. Use `asb machine doctor` for a sandbox.
- Check narrow and wide help. At 20 columns, `--install-completion` fits on one line and its description wraps below it.
