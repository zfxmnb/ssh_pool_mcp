#!/usr/bin/env bash
set -euo pipefail

install_ssh_pool() {
    local source_file=${BASH_SOURCE[0]:-}
    local python=${PYTHON:-python3}
    "$python" -I -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || {
        echo 'Python 3.11+ is required. Set PYTHON to select the interpreter.' >&2
        return 1
    }
    # Source mode reuses the local checkout; piped mode clones into a temp dir.
    if [[ -n "$source_file" ]]; then
        source_dir=$(cd "$(dirname "$source_file")" && pwd -P)
    else
        for arg in "$@"; do
            if [[ "$arg" == "--source" ]]; then
                echo 'Source mode requires a local source directory. Download it and run bash install.sh --source.' >&2
                return 1
            fi
        done
        command -v git >/dev/null || { echo 'Online installation requires Git.' >&2; return 1; }
        source_dir=$(mktemp -d)
        trap 'rm -rf -- "$source_dir"' EXIT
        git -C "$source_dir" clone --quiet --depth 1 https://github.com/zfxmnb/ssh_pool_mcp.git .
    fi
    "$python" -E -s -B "$source_dir/install.py" "$@"
}

install_ssh_pool "$@"
