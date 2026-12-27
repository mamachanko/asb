# Open a sandbox shell

Shell uses the sandbox account by default. A user can enter by name or ID, select a sandbox in a terminal, and decide whether to start a stopped machine. The explicit `--admin` option uses the backend’s administrative account.

## Sub-features

- Open a sandbox explicitly or select one when the selector is omitted.
- Decline or confirm a restart in a terminal.
- Start a stopped sandbox from a script and verify its files persist.

## How to get to it (user POV)

- Run `asb machine shell sandbox`, `asb machine shell <id>`, or bare `asb machine shell`.
- Run `asb machine shell <id> --start` to start a stopped sandbox explicitly.
- Run `asb machine shell <id> --admin` for Docker container root or the Hetzner `admin` login.

## Driving it with the CLI and a PTY

Create `sandbox`. Read the new record at `$ASB_PROJECT/.asb/machines/<id>.json`. Set `machine_id` from the `id` field, `container_id` from `provider_id`, and `context` from `context`.

- **Baseline.** Pipe `printf 'whoami\npwd\nid -u\ncommand -v codex\ncommand -v vim\nclaude --version\nNO_COLOR=1 t3 --version\necho asb-retained > "$HOME/asb-probe-marker"\nexit\n'` into `"$ASB_BIN" machine --project "$ASB_PROJECT" shell sandbox`. Expect exit 0, `agent`, `/home/agent`, a nonzero UID, and paths for Codex and Vim. Expect `2.1.352 (Claude Code)` and `t3 v0.1.18` from the version commands. In a terminal, enter by ID and check that the shell accepts the same commands.
- **Admin.** Pipe `printf 'whoami\npwd\nid -u\nexit\n'` into `"$ASB_BIN" machine --project "$ASB_PROJECT" shell "$machine_id" --admin`. Expect exit 0 and `root`, `/root`, and `0` on stdout. Open the default shell again and confirm it still runs as the sandbox user.
- **Selection.** With one eligible sandbox, run bare `"$ASB_BIN" machine --project "$ASB_PROJECT" shell` in a terminal and check the login identity. With two eligible sandboxes, run it again, choose the numbered entry for `sandbox` at `Machine`, and read `$HOME/asb-probe-marker` to confirm the selected machine. In a script with two eligible sandboxes, run the bare command with `</dev/null` and expect exit 2 and a selector example.
- **Restart.** Use `docker --context "$context" container stop --time 1 "$container_id"`. Check `Stopped` through `machine ls`. Run `"$ASB_BIN" machine --project "$ASB_PROJECT" shell sandbox` in a terminal. Enter `n` at `Start sandbox and open a shell?` and confirm it stays stopped. Run the same command with `</dev/null` and expect exit 1 and the `--start` hint. Try again in the terminal with `y`, read the marker, exit, and confirm `Running` through `machine ls`.
- **Scripted restart.** Stop the same container again. Pipe `printf 'cat "$HOME/asb-probe-marker"\nexit\n'` into `"$ASB_BIN" machine --project "$ASB_PROJECT" shell "$machine_id" --start`. Expect exit 0 and `asb-retained`. Confirm the same ID is `Running` in `machine ls`.

## Gotchas

- Get the Docker ID and context from this run's inventory before stopping anything.
- The login identity above is for newly created sandboxes. The legacy baseline uses `operator` in `/home/operator`.
