set -Eeuo pipefail
umask 022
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
    local launcher="$entrypoint"
    if [[ "$tool" == t3 ]]; then
        launcher=.asb-launch-t3
    fi
    phase="Install $tool $version"
    printf 'Installing %s %s.\n' "$tool" "$version"
    if [[ ! -x "$destination/$entrypoint" || ! -x "$destination/$launcher" ]]; then
        local asset="$scratch/release" stage="$scratch/$tool"
        local download_timeout=180
        if [[ "$tool" == claude || "$tool" == t3 ]]; then
            download_timeout=600
        fi
        mkdir "$stage"
        curl --fail --silent --show-error --location --retry 2 --connect-timeout 15 \
            --max-time "$download_timeout" \
            --proto '=https' --proto-redir '=https' "$url" -o "$asset"
        echo "$digest  $asset" | sha256sum --check --status || {
            echo "$tool release checksum mismatch." >&2
            return 1
        }
        case "$url" in
            */nvim-*.tar.gz|*/worktrunk-*.tar.xz|*/t3-*.tar.gz)
                tar -xf "$asset" --no-same-owner --no-same-permissions \
                    --strip-components=1 -C "$stage" ;;
            */codex-package-*.tar.gz)
                tar -xzf "$asset" -C "$stage" ;;
            */tree-sitter-*.gz|*/signal-cli*_ubuntu2004_*.gz)
                gzip -dc "$asset" >"$stage/$entrypoint"
                chmod 0755 "$stage/$entrypoint" ;;
            */yq_*|*/claude)
                install -m 0755 "$asset" "$stage/$entrypoint" ;;
        esac
        test -x "$stage/$entrypoint"
        if [[ "$launcher" != "$entrypoint" ]]; then
            # T3's bundled Cursor SDK looks for helpers beside argv[0].
            printf '#!/bin/bash\nexec %q "$@"\n' "$destination/$entrypoint" >"$stage/$launcher"
            chmod 0755 "$stage/$launcher"
        fi
        if [[ -e "$destination" ]]; then
            echo "Incomplete release already exists at $destination." >&2
            return 1
        fi
        mv -T "$stage" "$destination"
        rm "$asset"
    fi
    link_tool "$tool" "$destination/$launcher"
    if [[ "$tool" == wt ]]; then
        link_tool git-wt "$destination/git-wt"
    fi
    printf '%s %s installed.\n' "$tool" "$version"
}
