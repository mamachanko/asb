# Check sandbox readiness

Machine doctor runs readiness checks against a recorded sandbox and updates the result shown in the inventory.

## Sub-features

- Check a sandbox by name or ID, or select it in a terminal.
- Show failed or skipped checks with a nonzero exit.
- Record the latest result for `machine ls`.

## How to get to it (user POV)

- Run `asb machine doctor sandbox`, `asb machine doctor <id>`, or bare `asb machine doctor`.

## Driving it with the CLI and a PTY

Use the disposable inventory. Check the empty case before provisioning, then create `sandbox`.

- Run `"$ASB_BIN" machine --project "$ASB_PROJECT" doctor` in the empty project. Expect exit 1 and a create hint.
- Run `"$ASB_BIN" machine --project "$ASB_PROJECT" doctor sandbox` against the running sandbox. Expect exit 0, `PASS` lines including `Operator shell`, and `sandbox is ready.` Run the same command with the recorded ID and then without a selector while it is the sole record. Check that `machine ls` shows `Passed`.
- With multiple records, run bare doctor in a terminal and choose `sandbox` at `Machine`. Expect `Readiness checks for sandbox`. Run bare doctor with `</dev/null` and expect exit 2 and a selector example.
- Stop the container using the [shell recipe](shell.md). Run doctor by name and expect exit 1 and `FAIL  running`. Check that `machine ls` shows `Stopped` and `Failed`. Start the sandbox through `shell --start`, then rerun doctor and confirm `Passed`.
- If real setup stops before the baseline is ready, run doctor by name. When the original engine and container identity are still valid, expect exit 1, a failed setup-stage check, `SKIP  Operator shell, Codex, Vim`, and the resume command. An allocation failure can leave a record without a container. Record the missing precondition if there is no incomplete record.

## Gotchas

- Doctor writes the readiness result. Use the top-level `asb doctor --json` for a read-only CLI runtime probe.
- A sandbox that fails its checks can still appear in `machine ls`. Record both its live state and readiness result.
