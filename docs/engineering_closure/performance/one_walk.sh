#!/bin/bash
export BENCH_ROOT="$1" BENCH_OUT="$2" QT_QPA_PLATFORM=offscreen PYTHONPATH="$1"
exec /Users/local/opt/freecad/AppRun -c "import runpy;runpy.run_path('"$(cd "$(dirname "$0")" && pwd)"/walk_bench.py',run_name='__main__')"
