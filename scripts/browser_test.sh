#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
tools="$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/node"
if [[ -x "$tools/bin/node" && -d "$tools/node_modules/playwright" ]]; then
    export NODE_PATH="$tools/node_modules"
    exec "$tools/bin/node" tests/browser.cjs "$@"
fi
exec node tests/browser.cjs "$@"
