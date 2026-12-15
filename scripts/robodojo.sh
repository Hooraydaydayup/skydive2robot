#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname -- "$0")/.."
# The project Python build omits Linux pidfds. Use Ubuntu's stdlib only
# for the process-identity-checked stop operation.
if [[ "${1:-}" == --stop ]]; then
    exec /usr/bin/python3 -I -B -u scripts/robodojo.py "$@"
fi
exec .venv/bin/python -I -B -u scripts/robodojo.py "$@"
