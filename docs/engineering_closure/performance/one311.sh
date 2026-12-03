#!/bin/bash
# one311.sh ROOT OUT_JSON [code_refresh 0|1]  (speed gate runtime: FreeCAD 1.1 python 3.11)
export BENCH_ROOT="$1"
export BENCH_OUT="$2"
export BENCH_CODE_REFRESH="${3:-0}"
export QT_QPA_PLATFORM=offscreen
export PYTHONPATH="$1"
exec /Applications/FreeCAD.app/Contents/Resources/bin/python $(dirname "$0")/bench_rows.py
