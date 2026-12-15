#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ ! -e .venv ]]; then
    uv venv --python 3.11 .venv
fi
.venv/bin/python -I -c 'import sys; assert sys.version_info[:2] == (3, 11), "Expected a Python 3.11 project venv"'
uv pip install --python .venv/bin/python -r requirements.txt
uv pip check --python .venv/bin/python
