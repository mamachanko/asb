# Interactive CLI design

[Issue #96](https://github.com/mamachanko/asb/issues/96) tracks these agreed changes for a future release. The [README](../README.md) describes the current CLI.

## Starting a task

In a terminal, bare `asb` will offer tasks. Operators can open a shell, create a machine, resume setup, manage machines, install or recover OpenClaw, read gateway logs, sign in to Codex or review deletion. Bare `asb openclaw` will offer installation, recovery and logs. Where space permits, show the shortest equivalent command beside each menu action. Explicit help stays available through `-h` and `--help`.

Bare `asb machine` will keep the dashboard. Actions will run against the selected machine, including resuming setup directly. Offer agent and admin shells, status, readiness checks, Codex sign-in, OpenClaw installation or recovery, gateway logs and deletion review where applicable.

After a task launched from the root menu or dashboard finishes, return to that menu with fresh state. A direct command returns to the calling terminal.

## Choosing a machine

Pickers and shell completion use the local inventory. By default ASB searches the current directory and its parents for the nearest inventory. Keep `-p PATH` and `--project PATH` at the existing group option position, as in `asb m -p ~/work/demo ls`. Carry that inventory through the entire task. `HCLOUD_TOKEN` determines access to Hetzner resources independently. There is no project picker or token manager.

A matching name or ID skips machine selection. For a mistyped name in a terminal, suggest close matches and require a deliberate choice even for a single suggestion. Correcting a deletion target discards `-y` and requires the normal review. Scripts never guess a replacement.

When the target is omitted, use the only eligible machine for ordinary tasks, including `machine codex-login`, once every candidate has been checked. If some checks fail, keep verified choices available and require explicit selection. Require a deliberate selection even for one candidate when resuming work or [deleting with --yes](adr/0003-deletion-by-picked-machine-id.md). Ordinary deletion still includes a review.

Show the machine name, backend, location or Docker context and the information needed for the action. Show eligible choices by default. Keep the selection tied to its machine ID as results arrive. Before acting, check that the machine, eligibility and relevant state still match the selection. If they changed, refresh and explain why. Authorization never transfers to another machine.

If no machine qualifies, offer relevant alternatives. If checks failed, identify the affected machines and offer Retry. Preserve existing behavior for scripts and JSON output.

Remember selections only during the interactive session. Destructive pickers always start with no selection.

## Navigation

Follow the [terminal conventions](terminal-style.md) for arrows, Enter, Tab and mouse selection. In machine pickers, typing lowercase text filters immediately. Backspace edits the filter. Uppercase **A** toggles all machines, including unavailable ones with a reason. Uppercase **R** refreshes.

Esc clears an active filter first. Otherwise, go back one choice, preserving previous selections and filters. Skip choices supplied by flags. Esc at the entry point exits. Ctrl+C cancels the operation, preserving the existing interruption and recovery behavior during setup and installation.

In text-only terminals, offer numbered choices with explicit cancellation. Keep redirected input and output compatible with existing scripts.

## Resuming work

| Entry point | Choices |
| --- | --- |
| `machine create --resume` | Unfinished machine setups with the last verified step |
| `openclaw install --resume` | Interrupted installations with the requested release when known, and unhealthy gateways with the installed release |

Open the OpenClaw picker immediately and check running machines in parallel. Update the results as checks finish. Allow the operator to start a stopped machine explicitly for inspection. Discovery alone must never start it. Healthy gateways, absent installations and installations still running are ineligible for recovery.

Distinguish **Resume installation** from **Restore gateway** and follow the [release selection decision](adr/0002-openclaw-release-selection.md). Enter retries the displayed saved release directly. Offer **Change release** separately while the runtime is unverified. Recovery must never silently begin a fresh installation.

Both commands accept a bare `-r` or `--resume` in a terminal. Scripts must specify a target for resume. For machine setup, keep `--resume NAME_OR_ID` and `--resume-id ID`. Use `-r -v` for verbose guided resume and reject ambiguous `-rv`. For OpenClaw, `install -r sandbox` and `install sandbox -r` both request recovery on the named machine.

An explicit machine resume can recheck a completed setup. Reject creation-only options such as name, backend, SSH key and public networking flags during resume. Keep verbose output and Hetzner host key evidence available.

Explicit OpenClaw recovery on a healthy gateway reports success without changing it. An exact release can correct a pending request before runtime verification.

## Shorthands

Show aliases in help and shell completion. Complete machine names and IDs from local records across commands, aliases, shortcuts and resume arguments without contacting providers. Keep full commands in documentation, errors and recovery instructions. Use `m` for `machine` and `oc` for `openclaw`.

| Canonical command | Group shorthand | Top-level shortcut |
| --- | --- | --- |
| `machine shell` | `m sh` | `sh` |
| `machine ls` | `m ls` | `ls` |
| `machine status` | `m st` | `st` |
| `machine delete` | `m rm` | `rm` |
| `machine create` | `m create` | `create` |
| `machine create --resume` | `m create -r` | `resume` |
| `machine codex-login` | `m login` | — |

| Short | Long | Short | Long |
| --- | --- | --- | --- |
| `-p` | `--project` | `-n` | `--name` |
| `-b` | `--backend` | `-r` | `--resume` |
| `-y` | `--yes` | `-v` | `--verbose` |
| `-V` | `--version` | `-f` | `--follow` |
| `-j` | `--json` | `-d` | `--details` |
| `-i` | `--ids` | `-s` | `--start` |
| `-a` | `--admin` | `-h` | `--help` |

Only deletion accepts `-y`. For shell access, Codex login, OpenClaw installation and gateway logs, ask before starting a stopped machine unless the operator supplied `--start`. Inventory and diagnostic commands never start machines. A billable Hetzner purchase always requires fresh confirmation.
