# Contribute to asb

## Check a change

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run `./scripts/verify` from the repository root. The checkout defaults to Python 3.14. Set `UV_PYTHON=3.12` to verify the minimum supported version.

Format Python files with `uv run --locked ruff format`. Run `uv lock` after you edit dependencies.

## Open a pull request

Use Conventional Commits for each commit subject and the pull request title. For example, use `feat(cli): add runtime diagnostics`. GitHub's **Required checks** job reports the result of CLI verification and commit checks.

## Configure GitHub

### Protect main

Use only rebase merges to preserve the conventional commit subjects. Enable auto-merge and automatic deletion of merged branches in the repository settings.

Import [the main ruleset](.github/rulesets/main.json) under **Settings → Rules → Rulesets**. The ruleset requires pull requests, resolved review conversations, and **Required checks**. It also blocks force pushes and branch deletion. A private personal repository needs [GitHub Pro](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/about-rulesets) to enforce the ruleset.

### Run Renovate

The **Renovate** workflow runs daily and can be dispatched from Actions. It checks Python dependencies, the uv lockfile, and pinned GitHub Actions dependencies.

Set a repository Actions secret named `RENOVATE_TOKEN` for unattended pull requests and updates to workflow files. Use a token scoped to this repository with the [permissions Renovate documents](https://docs.renovatebot.com/modules/platform/github/#running-using-a-fine-grained-token).

Without that secret, the workflow uses GitHub's built-in token. Enable **Allow GitHub Actions to create and approve pull requests** in the repository's Actions settings for that fallback. Approve the resulting pending CI runs from the pull request. Workflow file updates require the dedicated token.
