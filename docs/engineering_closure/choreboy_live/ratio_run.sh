#!/bin/sh
# usage: ratio_run.sh TREE(dplus|baseC) ROUND PAIRS WARMUP
T=$1; R=$2; P=${3:-40}; WU=${4:-8}
B=/home/default/FreeCAD/ratio
D=/mnt/cbprobe/incoming/dplus
mkdir -p $B/out
if [ ! -d $B/$T ]; then mkdir -p $B/$T && tar -xzf $D/src_$T.tar.gz -C $B/$T; fi
cp $D/open_ratio_probe.py $B/
echo "load_before=$(cut -d' ' -f1-3 /proc/loadavg 2>/dev/null)"
QT_QPA_PLATFORM=offscreen /opt/freecad/AppRun -c "import sys,runpy; sys.argv=['p','--root','$B/$T','--out','$B/out/${T}_r$R.json','--pairs','$P','--warmup','$WU','--label','${T}_r$R']; runpy.run_path('$B/open_ratio_probe.py', run_name='__main__')" 2>&1 | grep -v "propagateSizeHints\|^DEBUG" | cut -c1-2500 | tail -12
echo "load_after=$(cut -d' ' -f1-3 /proc/loadavg 2>/dev/null)"
