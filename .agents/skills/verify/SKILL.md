---
name: verify
description: Drive the installed asb CLI and verify help, runtime diagnostics, JSON output, and Docker machine creation after CLI or packaging changes.
---

# Verify asb

## Launch

From the repository root, run `uv sync --locked`. Each `uv run --locked asb` invocation starts and exits on its own.

## Doctor

Run `uv run --locked asb --version`. Expect `asb` followed by the version in `pyproject.toml`.

## Drive

Follow the [CLI feature map](features/README.md) for command behavior. Run `./scripts/verify` to check the source and exercise an installed wheel. Set `UV_PYTHON=3.12` for the minimum supported Python version.

## Evidence

Capture the command, its exit status, and stdout or stderr. For JSON output, parse the whole stdout stream and check its contents. Store any captured transcript outside the checkout.

## Cleanup

The verification script removes its temporary build and install directory on exit. Keep any transcript you collected.
