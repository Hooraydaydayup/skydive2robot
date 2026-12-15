#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
src="${ROBODOJO_SOURCE:-/home/ubuntu/benchmark/RoboDojo}"
dest="$PWD/runtime/RoboDojo"
mkdir -p "$dest"
[[ -d "$src/Assets" && -d "$src/XPolicyLab" && -d "$src/third_party/curobo/curobo" ]]
for p in env env_cfg task scripts src utils XPolicyLab; do
    mkdir -p "$dest/$p"
    rsync -a --exclude=.git --exclude=__pycache__ --exclude=.venv --exclude=/policy/skydive_bridge/ "$src/$p/" "$dest/$p/"
done
for p in Assets third_party; do
    ln -sfn "$src/$p" "$dest/$p"
done
ln -sfn "$PWD/adapter/skydive_bridge" "$dest/XPolicyLab/policy/skydive_bridge"
