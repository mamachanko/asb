---
name: verify
description: Drive the asb CLI against a disposable project and verify Docker sandbox creation, inventory, shell access, readiness, and installed CLI behavior.
---

# Verify asb

## Launch

Run these commands from the repository root in a POSIX shell. Keep this shell open for the run. Set `UV_PYTHON=3.12` before launch to exercise the minimum supported Python version.

```sh
ASB_RUN=$(mktemp -d "${TMPDIR:-/tmp}/asb-verify.XXXXXX")
export ASB_EVIDENCE="$ASB_RUN/evidence" ASB_PROJECT="$ASB_RUN/work/project"
export UV_PROJECT_ENVIRONMENT="$ASB_RUN/work/venv" NO_COLOR=1 COLUMNS=160
mkdir -p "$ASB_EVIDENCE" "$ASB_PROJECT"
uv sync --locked
export ASB_BIN="$UV_PROJECT_ENVIRONMENT/bin/asb"
```

Each `asb` command starts and exits on its own. The project starts empty. `machine create` initializes its inventory after confirmation and installs the sandbox baseline. Wait for `sandbox is ready.` before using a provisioned sandbox.

Use a fresh run directory for each session. On a shared Docker engine, the inventory and container labels identify each run's machines. For Docker journeys, use a Linux engine where you may create and remove disposable containers. Setup needs access to the Ubuntu and npm registries, Anthropic's Claude Code release downloads, and GitHub Releases.

## Doctor

Run `"$ASB_BIN" doctor --json`. Check that the `asb` field matches the version in `pyproject.toml` and that the remaining fields describe the selected runtime. Using the executable from the fresh environment identifies the checkout even when several builds share a version.

For Docker journeys, record the context and check the engine that ASB will use for a new sandbox. ASB uses a nonempty `DOCKER_CONTEXT` or falls back to the current Docker context. If `DOCKER_HOST` is nonempty, select a context with `DOCKER_CONTEXT`.

```sh
(
	if [ -n "${DOCKER_HOST-}" ] && [ -z "${DOCKER_CONTEXT-}" ]; then
		printf '%s\n' 'Select a Docker context instead of an unrecorded DOCKER_HOST.' >&2
		exit 1
	fi
	context=${DOCKER_CONTEXT-}
	unset DOCKER_HOST DOCKER_CONTEXT DOCKER_TLS_VERIFY DOCKER_CERT_PATH
	if [ -z "$context" ]; then
		context=$(docker context show) || exit 1
	fi
	printf '%s\n' "$context"
	docker context inspect "$context" --format '{{.Endpoints.docker.Host}}' || exit 1
	docker --context "$context" info --format '{{.ID}} {{.OSType}}'
)
```

Expect a context name, an endpoint, and an engine ID followed by `linux`. If any command fails or the output differs, record the Docker journey as blocked and run any applicable CLI-only checks.

## Drive

Choose the affected entry points in the [feature map](features/README.md). Use the real CLI process. Run interactive prompts in a terminal or PTY, and pipe input for scripted shell access.

Run the existing installed-wheel Docker test for the scripted lifecycle. It provisions a separate inventory under its temporary directory and cleans up its containers on exit.

```sh
ASB_TEST_DOCKER=1 uv run --locked pytest -q -s \
  --basetemp "$ASB_RUN/work/docker-test" tests/test_machine_docker.py \
  >"$ASB_EVIDENCE/docker-workflow.log" 2>&1
```

Record the command's exit status and check that `test_installed_machine_workflow` passed. Run `./scripts/verify` for the repository's lint, test, build, and installed CLI checks.

## Evidence

For each action, record the feature and entry point, command and input, stdout, stderr, and exit status under `$ASB_EVIDENCE`. For a prompt, capture the terminal transcript with the answers and resulting state. For JSON, parse the complete stdout stream and check the fields. For a mutation, confirm the result through a second observation such as `machine ls`, Docker inspection, or a fresh shell that reads a file written earlier.

Use the real engine for Docker proof. For cancellation, inspect the inventory after declining. On a dedicated engine, also compare container IDs before and after cancellation. Report missing prerequisites with the attempted entry point and the observed error.

## Cleanup

Exit shells opened by this run. For a machine created manually through the feature map, use the ownership checks from the Docker test. They match the recorded daemon and both container labels before removing each matching container, including one allocated before its ID was saved. Run this from the repository root with the run's environment still active.

```sh
uv run --locked python -c '
import runpy
import sys
from pathlib import Path

cleanup = runpy.run_path("tests/test_machine_docker.py")["cleanup_owned_machines"]
cleanup(Path(sys.argv[1]))
' "$ASB_PROJECT"
```

If the installed-wheel test was interrupted before its cleanup ran, confirm the test has exited. In `docker-workflow.log`, find the working directory on the `machine create --backend docker --name sandbox` line. Check that its `.asb/machines` directory is under `$ASB_RUN/work/docker-test`. Run the cleanup command with that working directory in place of `"$ASB_PROJECT"` before retrying. Pytest clears `$ASB_RUN/work/docker-test` when it starts a new run with that `--basetemp`.

When cleanup succeeds, remove the scratch directory and confirm the evidence is still readable. If container cleanup fails, keep the scratch directory and record the error so cleanup can be retried with the original context.

```sh
rm -R -- "${ASB_RUN:?}/work"
ls "$ASB_EVIDENCE"
```
