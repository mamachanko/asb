set -Eeuo pipefail
umask 022
if [[ $(id -un) != agent || $HOME != /home/agent ]]; then
    echo "Expected the agent account and home." >&2
    exit 1
fi

export PATH="$HOME/.local/bin:$PATH"
export GIT_TERMINAL_PROMPT=0
bin="$HOME/.local/bin"
opt="$HOME/.local/opt/asb"
mkdir -p "$bin" "$opt"
exec 9>"$opt/.lock"
flock -w 30 9 || { echo "Agent environment installation is already running." >&2; exit 1; }
scratch=$(mktemp -d "$opt/.install.XXXXXXXX")
trap 'rm -rf -- "$scratch"' EXIT
phase="Agent environment"
trap 'printf "%s failed (exit %s).\n" "$phase" "$?" >&2' ERR

link_tool() {
    local tool=$1 target=$2
    if [[ -e "$bin/$tool" || -L "$bin/$tool" ]]; then
        local current
        current=$(readlink "$bin/$tool" || :)
        case "$current" in
            "$opt/"*|/usr/bin/fdfind) ;;
            *) echo "Existing $bin/$tool is outside ASB management." >&2; return 1 ;;
        esac
    fi
    ln -sfnT "$target" "$bin/$tool"
}

install_tool() {
    local tool=$1 version=$2 url=$3 digest=$4 entrypoint=$5
    local destination="$opt/$tool-$version"
    phase="Install $tool $version"
    printf 'Installing %s %s.\n' "$tool" "$version"
    if [[ ! -x "$destination/$entrypoint" ]]; then
        local asset="$scratch/release" stage="$scratch/$tool"
        mkdir "$stage"
        curl --fail --silent --show-error --location --retry 2 --connect-timeout 15 \
            --max-time 180 --proto '=https' --proto-redir '=https' "$url" -o "$asset"
        echo "$digest  $asset" | sha256sum --check --status || {
            echo "$tool release checksum mismatch." >&2
            return 1
        }
        case "$url" in
            */nvim-*.tar.gz|*/worktrunk-*.tar.xz)
                tar -xf "$asset" --strip-components=1 -C "$stage" ;;
            */codex-package-*.tar.gz)
                tar -xzf "$asset" -C "$stage" ;;
            */tree-sitter-*.gz|*/signal-cli*_ubuntu2004_*.gz)
                gzip -dc "$asset" >"$stage/$entrypoint"
                chmod 0755 "$stage/$entrypoint" ;;
            */yq_*)
                install -m 0755 "$asset" "$stage/$entrypoint" ;;
        esac
        test -x "$stage/$entrypoint"
        if [[ -e "$destination" ]]; then
            echo "Incomplete release already exists at $destination." >&2
            return 1
        fi
        mv -T "$stage" "$destination"
        rm "$asset"
    fi
    link_tool "$tool" "$destination/$entrypoint"
    if [[ "$tool" == wt ]]; then
        link_tool git-wt "$destination/git-wt"
    fi
    printf '%s %s installed.\n' "$tool" "$version"
}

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
