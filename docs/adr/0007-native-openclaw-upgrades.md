# Give OpenClaw control of the interactive upgrade

Proposed

ASB confirms the machine and exact release, then hands the terminal to the installed OpenClaw updater with `--tag <version>`. In the [interactive Docker trial](../../experiments/openclaw-upgrade/terminal.md), the plain command and wizard refused under runit. The exact release command started without asking.

OpenClaw owns progress, any further prompts and the normal gateway restart. The operator sees different output across releases, but ASB can support changes in the updater without reproducing each release’s workflow.

Keep the native preview optional. In the [Docker trial](../../experiments/openclaw-upgrade/README.md), two updaters refused the same live gateway check during preview. Only the older updater also refused the actual upgrade.

Both updates left ASB’s version record stale. ASB must verify the managed service and the [installed and running versions](../../GLOSSARY.md) before recording the upgrade as complete.
