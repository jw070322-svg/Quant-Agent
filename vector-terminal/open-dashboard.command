#!/bin/bash
dashboard_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)" || exit 1
exec python3 -B "$dashboard_dir/serve_dashboard.py"
