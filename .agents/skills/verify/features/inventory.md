# List and locate sandboxes

The inventory lists machines with stable IDs, live Docker state, and their last recorded readiness result. Commands find the nearest ancestor inventory or accept an explicit project.

## Sub-features

- List an empty or populated inventory.
- Find an inventory from a child directory or through `--project`.
- Distinguish live state from the last readiness result.

## How to get to it (user POV)

- Run `asb machine ls` from a project or one of its subdirectories.
- Run `asb machine --project PATH ls` from another directory.

## Driving it with the CLI

Start with a fresh project. Provision a sandbox after the empty check.

- Run `(cd "$ASB_PROJECT" && "$ASB_BIN" machine ls)`. Expect `No sandboxes in` with the project's `.asb` path and a create example. Check that `.asb` remains absent.
- After creation, run `"$ASB_BIN" machine --project "$ASB_PROJECT" ls`. Expect a row with `sandbox`, its machine ID, `Docker`, `Running`, and `Passed`. Compare the ID with the inventory record.
- Run `mkdir -p "$ASB_PROJECT/nested" "$ASB_PROJECT/../unrelated"` and `(cd "$ASB_PROJECT/nested" && "$ASB_BIN" machine ls)`. Expect the same row. Run `(cd "$ASB_PROJECT/../unrelated" && "$ASB_BIN" machine ls)` and expect an empty inventory. From that directory, pass `--project "$ASB_PROJECT"` before `ls` and expect the original row.
- Stop the owned container using the [shell recipe](shell.md). Run the same explicit list command. Expect `Stopped` with the same ID and `Passed`.

## Gotchas

- Put `--project` before `ls`.
- A stopped sandbox retains its last readiness result. Check both columns.
