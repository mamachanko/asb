# Contribute to asb

## Check a change

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run `./scripts/verify` from the repository root. The checkout defaults to Python 3.14. Set `UV_PYTHON=3.12` to verify the minimum supported version.

| Command | Checks |
| --- | --- |
| `./scripts/verify` | Run unit checks and Docker integration tests. Start a Linux Docker daemon first. |
| `./scripts/verify unit` | Guest pins, Ruff, tests including simulated Hetzner, distribution builds and installed CLI smoke tests. No running infrastructure required. |
| `./scripts/verify integration` | Test the installed CLI in disposable Docker containers. Allow access to the Ubuntu and npm registries. |
| `./scripts/verify smoke` | Build and install the wheel, then check the CLI version, help, and JSON diagnostics. |

These commands ignore `HCLOUD_TOKEN`. They never provision cloud servers.

CI runs two jobs in parallel for each Python version. `./scripts/verify unit slow` runs the files listed in [scripts/verify](scripts/verify), which account for about half the test time. `./scripts/verify unit rest` runs all other tests, including new files, and the remaining unit checks.

Full CI runs integration tests once on a Docker host. CI always checks the PR title and commit subjects.

When you edit a PR description or title, CI can reuse a successful full run for the same PR commit and identical files. After a matching merge, CI runs `./scripts/verify smoke` on `main`. If you change the target branch or GitHub cannot confirm a match, CI runs the full suite.

Format Python files with `uv run --locked ruff format`. Run `uv lock` after you edit dependencies.

## Open a pull request

Use Conventional Commits for each commit subject and the pull request title. For example, use `feat(cli): add runtime diagnostics`. GitHub's **Required checks** job reports the result of CLI verification and commit checks.

## Configure GitHub

### Protect main

Use only rebase merges to preserve the conventional commit subjects. Enable auto-merge and automatic deletion of merged branches in the repository settings.

Import [the main ruleset](.github/rulesets/main.json) under **Settings → Rules → Rulesets**. The ruleset requires pull requests, resolved review conversations, and **Required checks**. It also blocks force pushes and branch deletion. A private personal repository needs [GitHub Pro](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/about-rulesets) to enforce the ruleset.

### Run Renovate

The **Renovate** workflow runs daily and can be dispatched from Actions. It checks Python dependencies, the uv lockfile, GitHub Actions, and the versions and digests pinned in machine provisioning and guest setup. The workflow refreshes guest asset checksums and the Neovim lockfile when their pins change.

The workflow uses GitHub's built-in token and opens pull requests as `github-actions[bot]`. Enable **Allow GitHub Actions to create and approve pull requests** in the repository's Actions settings, then approve pending CI runs from bot pull requests. Apply workflow-file updates with an account that can edit workflows.

## Test on a live Hetzner server

**This test incurs charges.** It accepts the recommended server offer with public IPv4 and IPv6 addresses without asking for confirmation. Charges can continue until you delete the resources.

1. Choose a disposable Hetzner project. Set `HCLOUD_TOKEN` to a token with read and write access to that project.
2. [Set up OpenTofu and OpenSSH](README.md#create-a-hetzner-cloud-machine).
3. Start Docker. Run `./scripts/verify integration --hetzner` locally. CI rejects this flag.

The command runs the Docker tests, then creates a Hetzner machine with a temporary inventory and SSH key. It installs OpenClaw, reboots the server, interrupts the gateway, and verifies recovery. It also installs the experimental starter model (731 MB plus runtime), checks the agent’s systemd service after logout and another reboot, then verifies a short inference through the gateway. Both checks run before the next agent login.

For the 1 GB CPX02 memory test, run the following command instead. This test skips the starter model on Hetzner. It stops before purchase if the recommended offer is a different server type or capacity.

```sh
ASB_TEST_CPX02_SWAP=1 ./scripts/verify integration --hetzner
```

The CPX02 test checks that first boot created a root-only 2 GiB swap file and set `vm.swappiness=10`. It checks both again after reboot. The sampler records memory and swap usage, pressure, OOM counts and listener cgroups every five seconds. The test prints the samples at teardown.

The test prints its private project directory under `${XDG_STATE_HOME:-$HOME/.local/state}/asb/integration/` before it creates the server. It attempts cleanup even if a test fails or you press Ctrl+C. If OpenTofu loses the creation response, the test verifies the purchase token and resource ownership before recovering the missing state and running `asb machine delete`. Successful cleanup removes the directory and SSH key.

If cleanup fails, the directory survives later pytest runs. Keep it private and run the printed retry command from this checkout with the original token. After a forced exit, check the Hetzner project for the server, firewall and Primary IPs. Remove the saved directory only after confirming the resources are gone.
