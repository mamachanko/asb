set -eo pipefail
fail() { printf '%s\n' "$1" >&2; return 1; }
test "$(id -un)" = agent && test "$HOME" = /home/agent || fail 'Unexpected login.'
test "$(type -t wt)" = function || fail 'Worktrunk Bash function is missing.'
complete -p wt >/dev/null || fail 'Worktrunk Bash completion is missing.'
wt --version | grep -Fxq 'wt v0.83.0' || fail 'Worktrunk pin differs.'
declare -p PROMPT_COMMAND | grep -q _direnv_hook || fail 'direnv Bash hook is missing.'
declare -F _completion_loader >/dev/null || fail 'Bash completion is missing.'
infocmp xterm-kitty >/dev/null || fail 'kitty terminfo is missing.'
rg --version >/dev/null || fail 'ripgrep is missing.'
fd --version >/dev/null || fail 'fd is missing.'
jq --version >/dev/null || fail 'jq is missing.'
yq --version | grep -Fq ' version v4.55.1' || fail 'yq pin differs.'
git --version >/dev/null || fail 'Git is missing.'
gh --version >/dev/null || fail 'GitHub CLI is missing.'
delta --version >/dev/null || fail 'delta is missing.'
tree-sitter --version | grep -Fq 'tree-sitter 0.26.9' || fail 'Tree-sitter pin differs.'
cc --version >/dev/null || fail 'C compiler is missing.'
codex --version | grep -Fxq 'codex-cli 0.172.0' || fail 'Codex pin differs.'
if [[ -n "$2" ]]; then
    signal_cli_version=$(signal-cli --version) || fail 'signal-cli could not start.'
    test "${signal_cli_version%% (*}" = "signal-cli $2" || fail 'signal-cli pin differs.'
fi

config="$HOME/.config/nvim"
printf '%s  %s\n' "$1" "$config/lazy-lock.json" | sha256sum --status -c \
    || fail 'AstroNvim lockfile differs from the reviewed configuration.'
while read -r name pin; do
    test "$(git -C "$HOME/.local/share/nvim/lazy/$name" rev-parse HEAD 2>/dev/null)" = "$pin" \
        || fail "AstroNvim plugin $name is missing or differs from its pin."
done < <(jq -r 'to_entries[] | "\(.key) \(.value.commit)"' "$config/lazy-lock.json")

scratch=$(mktemp -d)
trap 'tmux -S "$scratch/tmux" kill-server 2>/dev/null || :; rm -rf "$scratch"' EXIT
tmux -S "$scratch/tmux" new-session -d 'sleep 15' || fail 'tmux could not start.'
test "$(tmux -S "$scratch/tmux" show -gv mouse)" = on || fail 'tmux config not loaded.'
printf 'int main(void) { return 0; }\n' | cc -x c - -o "$scratch/compiler" \
    && "$scratch/compiler" || fail 'C compiler could not build and run a test program.'

test "$(alias vim)" = "alias vim='nvim'" || fail 'vim alias is missing.'
nvim --version | sed -n '1p' | grep -Fxq 'NVIM v0.12.6' || fail 'Neovim pin differs.'
editor=$(git var GIT_EDITOR) || fail 'Git editor is missing.'
test "$editor" = nvim || fail 'Git editor differs from nvim.'
test "$(git config --get interactive.diffFilter)" = 'delta --color-only' \
    || fail 'Git delta integration is missing.'

cat >"$scratch/check.lua" <<'LUA'
local home = vim.env.HOME
local expected = vim.g.asb_astro_config
  and vim.env.MYVIMRC == home .. "/.config/nvim/init.lua"
  and vim.o.wrap and vim.o.number and not vim.o.relativenumber
  and vim.g.colors_name == "catppuccin" and vim.v.errmsg == ""

if not expected then vim.cmd.cquit() end
local lock = vim.json.decode(table.concat(vim.fn.readfile(vim.fn.stdpath("config") .. "/lazy-lock.json"), "\n"))
for name, plugin in pairs(require("lazy.core.config").plugins) do
  if plugin.url and not lock[name] then
    vim.api.nvim_err_writeln("Plugin " .. name .. " is absent from the AstroNvim lockfile.")
    vim.cmd.cquit()
  end
end
if #vim.treesitter.get_string_parser("return 1", "lua"):parse() ~= 1 then
  vim.cmd.cquit()
end
LUA
vim --headless "+luafile $scratch/check.lua" '+qa' \
    || fail 'vim could not open the expected AstroNvim configuration.'
"$editor" --headless "+luafile $scratch/check.lua" '+qa' \
    || fail 'Git editor could not open the expected configuration.'
