# asb verification map

Start with [Verify asb](../SKILL.md) to launch the CLI, record evidence, and clean up.

## Baseline preconditions

- Start with the empty `$ASB_PROJECT` from Launch. Run fresh-inventory checks before setup or use a new run directory.
- For Docker journeys, pass the Linux engine check in Doctor. For shell and readiness checks, provision the required machines in the disposable inventory.
- Run interactive commands in a terminal or PTY. Redirect stdin for scripts.

## Features

- [Command discovery and runtime diagnostics](cli.md) covers help, usage errors, version, and JSON.
- [Create and resume a sandbox](create.md) covers guided and scripted setup, cancellation, and recovery.
- [List and locate sandboxes](inventory.md) covers project discovery and live state.
- [Open a sandbox shell](shell.md) covers selectors, restart consent, and file persistence.
- [Check sandbox readiness](readiness.md) covers checks and incomplete setup.
