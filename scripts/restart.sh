#!/usr/bin/env bash
exec /usr/bin/python3 -I -B "$(dirname -- "$0")/control.py" restart "$@"
