#!/bin/bash
# one.sh ROOT OUT_JSON [code_refresh 0|1]
export BENCH_ROOT="$1"
export BENCH_OUT="$2"
export BENCH_CODE_REFRESH="${3:-0}"
export QT_QPA_PLATFORM=offscreen
export PYTHONPATH="$1"
exec /Users/local/opt/freecad/AppRun -c "import runpy;runpy.run_path('"$(cd "$(dirname "$0")" && pwd)"/bench_rows.py',run_name='__main__')"
