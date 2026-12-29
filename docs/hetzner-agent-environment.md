# Hetzner agent environment

ASB furnishes the Ubuntu 24.04 guest after checking host identity, SSH access and first-boot updates. Furnishing has a separate readiness result. Use `asb machine create --resume <name-or-id>` to retry an incomplete environment on the recorded guest. An SSH failure leaves the current result unknown.

The admin connection installs Ubuntu packages through APT. The agent connection installs release archives and applies the login configuration under `/home/agent`. ASB checks the SHA-256 of each release download before extracting it. It reuses completed releases and plugin checkouts on retry. If a custom file or plugin conflicts with the reviewed configuration, the error identifies the path or plugin. Save your changes before restoring the reviewed baseline.

Choose **Open agent shell** after successful interactive setup, or run `asb machine shell <name-or-id>` later. Run `codex login` when you are ready to authenticate.

On new Hetzner machines, the agent can run `signal-cli` from its shell. Link a Signal account or start a daemon yourself when you need one. ASB uses the recorded baseline when checking or resuming a machine.

The latest baseline also installs `claude` and `t3` in the agent's `~/.local/bin`. ASB verifies their versions in a fresh agent login. Sign in to your providers and start T3 services when you need them.

## Configuration sources

The Bash aliases, direnv and Worktrunk hooks, and tmux defaults are maintained in ASB. The Neovim baseline adapts the MIT-licensed AstroNvim 6 configuration at [mamachanko/osx-home revision 7c3a935](https://github.com/mamachanko/osx-home/tree/7c3a935/dotfiles/config/nvim). It retains the Catppuccin theme, editor defaults, buffer shortcuts, and Snacks search behavior. The distribution includes the source license and the relevant plugin pins from that revision. Language-specific community packs and runtime installation are outside this baseline.

| Release | Version |
| --- | --- |
| [Neovim](https://github.com/neovim/neovim/releases/tag/v0.12.6) | 0.12.6 |
| [Tree-sitter CLI](https://github.com/tree-sitter/tree-sitter/releases/tag/v0.26.9) | 0.26.9 |
| [Mike Farah's yq](https://github.com/mikefarah/yq/releases/tag/v4.55.1) | 4.55.1 |
| [Worktrunk](https://github.com/max-sixty/worktrunk/releases/tag/v0.83.0) | 0.83.0 |
| [Codex standalone](https://github.com/openai/codex/releases/tag/rust-v0.172.0) | 0.172.0 |
| [Claude Code native](https://downloads.claude.ai/claude-code-releases/2.1.352/manifest.json) | 2.1.352 |
| [T3 Code CLI](https://github.com/pingdotgg/t3code/releases/tag/v0.1.18) | 0.1.18 |
| [signal-cli native community build](https://github.com/AsamK/signal-cli/wiki/Binary-distributions#standalone-signal-cli-binaries-for-aarch64arm64-x86_64amd64-devices) | 0.14.11+2 |

The manifest covers Ubuntu ARM64 and x86-64. The Ubuntu archives supply Bash completion, the C compiler, direnv, kitty terminfo, tmux, Git, GitHub CLI, delta, rg, fd, and jq.
