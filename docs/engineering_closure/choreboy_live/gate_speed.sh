#!/bin/sh
# usage: gate_speed.sh TREE SAMPLES WARMUP TAG   (the production gate runs the speed harness with samples=5 warmup=1)
T=$1; S=$2; WU=$3; TAG=$4
B=/home/default/FreeCAD/ratio; mkdir -p $B/gate
cd $B/$T
s=$(date +%s)
QT_QPA_PLATFORM=offscreen /opt/freecad/AppRun -c "import os,sys,runpy; sys.path.insert(0,'$B/$T'); sys.argv=['form_builder_speed.py','--profile','choreboy','--samples','$S','--warmup','$WU','--json','$B/gate/${T}_$TAG.json']; runpy.run_path('$B/$T/tools/form_builder_speed.py', run_name='__main__')" </dev/null > $B/gate/${T}_$TAG.txt 2>&1
echo "$T $TAG rc=$? secs=$(( $(date +%s) - s ))"
grep -E "open / raw Qt build|raw Qt build and show|^Realizer.build|edit / raw" $B/gate/${T}_$TAG.txt | cut -c1-230
