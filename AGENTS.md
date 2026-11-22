# Working on asb

- Run `uv sync --locked` to set up the checkout. Keep `uv.lock` with dependency changes.
- Run `./scripts/verify` before handing off a change. It runs Ruff and pytest, builds both distributions, and runs the installed wheel.
- Read [.agents/skills/verify/SKILL.md](.agents/skills/verify/SKILL.md) when changing CLI behavior.
- Keep Typer argument parsing and Rich output at the CLI boundary. Put platform probes and future sandbox operations in modules with plain Python inputs and results.
- Exercise commands through `asb` or Typer's `CliRunner` in tests. Preserve documented JSON fields and stdout behavior for scripts.
- Use [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) for commit subjects and pull request titles.
