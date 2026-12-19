# Reuse the machine’s Codex sign-in for an unconfigured OpenClaw agent

Accepted 2026-12-19 · [Issue #144](https://github.com/mamachanko/asb/issues/144)

Operators expect to sign in once on a machine and start chatting. When the machine’s agent account is signed in to Codex with ChatGPT and OpenClaw has no primary model, ASB connects them automatically during setup. An existing primary model takes precedence.

OpenClaw normally isolates each agent’s Codex state. We chose to [share the machine account’s Codex home](https://docs.openclaw.ai/plugins/codex-harness/native-features) so Codex keeps control of the login and token refresh. A separate OpenClaw login would keep conversations isolated but require a second sign-in.

Sharing also makes the account’s Codex settings, plugins and thread history available to OpenClaw on that machine. Signing out of Codex can leave the selected model without a usable login.

For now the gateway’s recommendations determine which available subscription model to select. Future ASB configuration can supply that preference.
