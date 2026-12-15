#!/bin/bash
# One official, camera-enabled general_pickup client. Only simulation components use conda.
set -eo pipefail
umask 077
cd "$(dirname "$0")/.."
export SKY_ROOT="$PWD"
export ROBODOJO_ROOT="$PWD/runtime/RoboDojo"
export ROBODOJO_RUN_ID="${1:?expected a run ID}"
[[ "$1" =~ ^real_[0-9a-zA-Z_]+$ ]]
out="$SKY_ROOT/results/$1"
mkdir -p "$out"
export SKY_OUT="$out"
conda_base="${ROBODOJO_CONDA_BASE:-}"
if [[ -z "$conda_base" ]]; then
    if [[ -x "${CONDA_EXE:-}" ]]; then
        conda_base="$("$CONDA_EXE" info --base)"
    elif command -v conda >/dev/null; then
        conda_base="$(conda info --base)"
    else
        conda_base="$HOME/miniconda3"
    fi
fi
if [[ ! -r "$conda_base/etc/profile.d/conda.sh" ]]; then
    echo "Conda not found. Set ROBODOJO_CONDA_BASE to the output of conda info --base." >&2
    exit 1
fi
policy_python="${ROBODOJO_POLICY_PYTHON:-$conda_base/envs/RoboDojoDemo/bin/python}"
if [[ ! -x "$policy_python" || "$policy_python" != /* ]]; then
    echo "Set ROBODOJO_POLICY_PYTHON to the absolute path of the XPolicyLab environment's Python." >&2
    exit 1
fi
source "$conda_base/etc/profile.d/conda.sh"
conda activate "${ROBODOJO_CONDA_ENV:-RoboDojo}"
cd "$ROBODOJO_ROOT"
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PWD:$PWD/XPolicyLab:$SKY_ROOT"
export OMNI_KIT_DISABLE_TELEMETRY=1 OMNI_KIT_ACCEPT_EULA=YES
export NO_PROXY="localhost,127.0.0.1,${NO_PROXY:-}" no_proxy="localhost,127.0.0.1,${no_proxy:-}"
export EVAL_ENV_TYPE=sim EVAL_NUM=1 ROBODOJO_ACTION_TYPE=joint ROBODOJO_MAX_BASH_RETRIES=1
port="$(python -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1])')"
"$policy_python" -u XPolicyLab/setup_policy_server.py \
    --config_path XPolicyLab/policy/skydive_bridge/deploy.yml --host 127.0.0.1 --port "$port" \
    --overrides task_name=general_pickup bench_name=RoboDojo env_cfg_type=arx_x5 seed=0 action_type=joint \
    >"$out/policy.log" 2>&1 &
policy_pid=$!
trap 'kill "$policy_pid" 2>/dev/null || true; wait "$policy_pid" 2>/dev/null || true' EXIT
sleep 2
kill -0 "$policy_pid"
bash scripts/eval_policy.sh --task_name general_pickup --env_cfg_type arx_x5 --device_id 0 \
    --policy_name skydive_bridge --host 127.0.0.1 --port "$port" --protocol ws \
    --eval_batch false --root_dir "$PWD" --additional_info ckpt_name=web,action_type=joint --seed 0
