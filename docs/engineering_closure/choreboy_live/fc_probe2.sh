#!/bin/sh
# Part 2: in-process env (AppRun forces FONTCONFIG_FILE=/etc/fonts/fonts.conf for the child).
W=/home/default/FreeCAD/fcprobe
export DISPLAY=${DISPLAY:-:0}; export XAUTHORITY=${XAUTHORITY:-/home/default/.Xauthority}
now() { date +%s.%N; }
cat > $W/wrap.py <<PY
import os, runpy, sys
for kv in os.environ.get("FCPROBE_SET", "").split(";"):
    if kv:
        k, v = kv.split("=", 1)
        os.environ[k] = v
runpy.run_path("$W/fc_first_paint.py", run_name="__main__")
PY
run() { name=$1; setv=$2
  s=$(now); out=$(FCPROBE_SET="$setv" /opt/freecad/AppRun -c "import runpy; runpy.run_path('$W/wrap.py', run_name='__main__')" 2>$W/$name.err); e=$(now)
  echo "RUN $name wall_s=$(echo "$e $s" | awk '{printf "%.3f",$1-$2}') $(echo "$out" | grep FCJSON | cut -c1-200)"; }
rm -rf $W/cache $W/cache_min $W/cache_ro; mkdir -p $W/cache $W/cache_min
echo "== A in-process FONTCONFIG_FILE (include + writable cachedir)"
run inproc_conf_cold "FONTCONFIG_FILE=$W/fonts_include.conf"; echo "cache files: $(ls $W/cache | wc -l)"
run inproc_conf_warm "FONTCONFIG_FILE=$W/fonts_include.conf"
echo "== B in-process minimal conf"
run inproc_min_cold "FONTCONFIG_FILE=$W/fonts_min.conf"; run inproc_min_warm "FONTCONFIG_FILE=$W/fonts_min.conf"; echo "cache files: $(ls $W/cache_min | wc -l)"
echo "== C in-process XDG_CACHE_HOME"
rm -rf /home/default/.cache/FreeCAD/fontconfig
run inproc_xdg_cold "XDG_CACHE_HOME=/home/default/.cache/FreeCAD"; run inproc_xdg_warm "XDG_CACHE_HOME=/home/default/.cache/FreeCAD"
echo "== D read-only prebuilt cache dir (copy of B/A warm cache, dir made read-only, no write path elsewhere)"
mkdir -p $W/cache_ro; cp $W/cache/* $W/cache_ro/; chmod -R a-w $W/cache_ro
cat > $W/fonts_ro.conf <<XML
<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<fontconfig>
  <cachedir>$W/cache_ro</cachedir>
  <include ignore_missing="yes">/etc/fonts/fonts.conf</include>
</fontconfig>
XML
run inproc_ro_1 "FONTCONFIG_FILE=$W/fonts_ro.conf"; run inproc_ro_2 "FONTCONFIG_FILE=$W/fonts_ro.conf"
echo "== E stale test: touch a font dir's parent? (skip: needs root). Check cache-key: mtime of /usr/share/fonts dirs"
stat -c '%y %n' /usr/share/fonts /usr/share/fonts/truetype /usr/share/fonts/truetype/dejavu | cut -c1-80
echo "== F cleanup state"; rm -rf /home/default/.cache/FreeCAD/fontconfig; chmod -R u+w $W/cache_ro 2>/dev/null; rm -rf $W/cache_ro
echo DONE
