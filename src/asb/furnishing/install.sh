set -Eeuo pipefail
if [[ $(id -un) != agent || $HOME != /home/agent ]]; then
    echo "Expected the agent account and home." >&2
    exit 1
fi

export PATH="$HOME/.local/bin:$PATH"
export GIT_TERMINAL_PROMPT=0
bin="$HOME/.local/bin"
opt="$HOME/.local/opt/asb"

write_config() {
    local target=$1 staged
    mkdir -p "$(dirname "$target")"
    staged=$(mktemp "$scratch/config.XXXXXXXX")
    cat >"$staged"
    if [[ -e "$target" || -L "$target" ]]; then
        if ! cmp -s "$staged" "$target"; then
            echo "Existing $target differs from the reviewed ASB configuration." >&2
            return 1
        fi
    else
        chmod 0644 "$staged"
        ln "$staged" "$target"
    fi
}

enable_config() {
    phase="Enable agent configuration"
    local startup=~/.bashrc
    local source='source "$HOME/.config/asb/bashrc"'
    if ! grep -Fxq "$source" "$startup" 2>/dev/null; then
        printf '\n%s\n' "$source" >>"$startup"
    fi
    git config --global --get core.editor >/dev/null ||
        git config --global core.editor nvim
    git config --global --get init.defaultBranch >/dev/null ||
        git config --global init.defaultBranch main
    git config --global --get interactive.diffFilter >/dev/null ||
        git config --global interactive.diffFilter 'delta --color-only'
    link_tool fd /usr/bin/fdfind
}

install_plugin() {
    local name=$1 repository=$2 pin=$3
    local plugins="$HOME/.local/share/nvim/lazy"
    local destination="$plugins/$name"
    local staging="$scratch/plugin-$name"
    phase="Restore locked plugin $name"
    printf 'Restoring locked plugin %s.\n' "$name"
    mkdir -p "$plugins"
    if [[ -d "$destination/.git" ]]; then
        if [[ $(git -C "$destination" rev-parse HEAD) != "$pin" ]]; then
            echo "Plugin $name differs from the reviewed AstroNvim lockfile." >&2
            return 1
        fi
        return
    fi
    git init -q "$staging"
    git -C "$staging" remote add origin "https://github.com/$repository.git"
    git -C "$staging" fetch -q --depth=1 origin "$pin"
    git -C "$staging" checkout -q --detach FETCH_HEAD
    test "$(git -C "$staging" rev-parse HEAD)" = "$pin"
    mv -T "$staging" "$destination"
}
