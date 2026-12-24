#!/bin/sh
set -eu

dashboard_dir=$(CDPATH= cd -P -- "$(dirname -- "$0")" && pwd -P)
if ! command -v python3 >/dev/null 2>&1; then
    printf '%s\n' 'Vector Terminal needs Python 3. Put python3 on PATH and try again.' >&2
    exit 127
fi
exec python3 -B "$dashboard_dir/serve_dashboard.py"
