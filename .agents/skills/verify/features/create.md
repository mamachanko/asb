# Create and resume a sandbox

Create provisions an Ubuntu Docker sandbox, checks its baseline, and prints the command to enter it. Resume continues setup on the recorded engine after a failure.

## Sub-features

- Preview and confirm guided setup or cancel before allocation.
- Create with explicit choices in a script.
- Resume incomplete setup by name or ID.

## How to get to it (user POV)

- Run `asb machine create` in a terminal.
- Run `asb machine create --backend docker --name sandbox` from a script.
- Run the printed `asb machine create --resume` command after a setup failure.

## Driving it with the CLI and a PTY

Use a fresh project and pass the Docker check. Run guided and scripted creation in different fresh projects, or use different names in the same disposable inventory.

- **Decline.** Run `"$ASB_BIN" machine --project "$ASB_PROJECT" create` in a terminal. At the runtime picker, choose Docker. At **Machine name**, enter `sandbox`. Check the preview for the Docker context, Ubuntu 24.04, Codex, Claude Code, T3 Code, Vim, `agent` in `/home/agent`, and the disposable inventory path. At **Review Docker machine**, select **Cancel**. Expect exit 0, `Cancelled.`, and no `$ASB_PROJECT/.asb`.
- **Confirm.** Repeat the Docker selection and select **Create sandbox**. Check the spinner, active operation, and elapsed time during setup. Expect `sandbox is ready.`, the inventory record, and an entry command. Run the printed arguments through `"$ASB_BIN"` and verify the [shell baseline](shell.md).
- **Script.** Run `"$ASB_BIN" machine --project "$ASB_PROJECT" create </dev/null`. Expect exit 2 and a create example. Then run `"$ASB_BIN" machine --project "$ASB_PROJECT" create --backend docker --name sandbox </dev/null` in an inventory without that name. Expect exit 0 and `sandbox is ready.`. Run `"$ASB_BIN" machine --project "$ASB_PROJECT" ls` and check for the new stable ID, `Running`, and `Passed`.
- **Resume.** If setup leaves a recovery command, record the machine ID and original Docker context. Restore the failed prerequisite, then run `"$ASB_BIN" machine --project "$ASB_PROJECT" create --resume sandbox` or use the printed ID. Check that the stable ID stays the same and any previously allocated container is reused. If the run has no interrupted record, record that missing precondition for the real recovery journey.

## Verify the Hetzner guide

Run `uv run --locked pytest tests/test_create_runtime.py tests/test_hetzner_picker.py` for the runtime, prerequisites, and offer screens. The fixtures simulate Hetzner and Homebrew.

Run `uv run --locked pytest tests/test_hetzner_cli.py -k 'noninteractive_hetzner_preview or billing_guidance or legacy_pending_purchase'` to check read-only previews, the token billing notice, and legacy purchase recovery with the simulated provider.

## Verify Hetzner SSH key selection

Run the CLI subprocess tests with a simulated provider and SSH agent.

```sh
uv run --locked pytest -q tests/test_hetzner_cli.py \
  -k 'agent_key_is_chosen or agent_defaults'
```

The terminal tests cancel before allocation, then select the second key by keyboard or mouse. Fresh CLI processes resume and open a shell using the recorded key after the configured socket changes. The final login attempt fails with the selected fingerprint after that key is removed.

## Gotchas

- On Linux with util-linux, record the guide in a PTY with `script -eq -c '"$ASB_BIN" machine --project "$ASB_PROJECT" create' "$ASB_EVIDENCE/guided-create.tty"`. Use a distinct transcript for each run.
- The Docker test seeds an interrupted inventory record to exercise resume against the same real container. Use it for that recovery case. An actual setup failure and its printed recovery command require a separate run.
- A failed provision can leave a container. Run Cleanup on failed attempts as well as successful ones.
