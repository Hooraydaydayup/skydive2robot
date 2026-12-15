#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
src="${ROBODOJO_SOURCE:-$HOME/benchmark/RoboDojo}"
dest="$PWD/runtime/RoboDojo"
if [[ ! -d "$src" ]]; then
    echo "RoboDojo not found at $src. Set ROBODOJO_SOURCE to the prepared checkout." >&2
    exit 1
fi
src="$(realpath -e -- "$src")"
if [[ "$src" == "$(realpath -m -- "$dest")" ]]; then
    echo "ROBODOJO_SOURCE must point to a separate RoboDojo checkout." >&2
    exit 1
fi
for component in Assets/{Robots,Object,Material,Eval_Layout} third_party/curobo/curobo \
    XPolicyLab/setup_policy_server.py XPolicyLab/policy/GPT_6_Astra_Direct_EEF/{pose.py,inspect/model.py}; do
    if [[ ! -e "$src/$component" ]]; then
        echo "Missing $src/$component. Check RoboDojo submodules and assets (see control.md)." >&2
        exit 1
    fi
done
mkdir -p "$dest"
for p in env env_cfg task scripts src utils XPolicyLab; do
    mkdir -p "$dest/$p"
    rsync -a --exclude=.git --exclude=__pycache__ --exclude=.venv --exclude=/policy/skydive_bridge/ "$src/$p/" "$dest/$p/"
done
for p in Assets third_party; do
    ln -sfn "$src/$p" "$dest/$p"
done
ln -sfn "$PWD/adapter/skydive_bridge" "$dest/XPolicyLab/policy/skydive_bridge"
