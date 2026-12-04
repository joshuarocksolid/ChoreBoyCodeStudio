#!/bin/bash
# one_bd.sh ROOT OUT_JSON [ignored]  -- per-phase open breakdown under AppRun 3.9
export BENCH_ROOT="$1"
export BENCH_OUT="$2"
export QT_QPA_PLATFORM=offscreen
export PYTHONPATH="$1"
exec /Users/local/opt/freecad/AppRun -c "import runpy;runpy.run_path('"$(cd "$(dirname "$0")" && pwd)"/breakdown.py',run_name='__main__')"
