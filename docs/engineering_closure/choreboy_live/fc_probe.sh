#!/bin/sh
# Cold fontconfig probe orchestrator. Run on a freshly leased/reset ChoreBoy EXP as the default user.
# usage: fc_probe.sh /mnt/cbprobe/incoming/dplus
D=${1:-/mnt/cbprobe/incoming/dplus}
W=/home/default/FreeCAD/fcprobe
mkdir -p $W
cp $D/fc_first_paint.py $W/
export DISPLAY=${DISPLAY:-:0}
export XAUTHORITY=${XAUTHORITY:-/home/default/.Xauthority}
now() { date +%s.%N; }
run() { # name  [ENV=VAL ...]
  name=$1; shift
  s=$(now)
  out=$(env "$@" /opt/freecad/AppRun -c "import runpy; runpy.run_path('$W/fc_first_paint.py', run_name='__main__')" 2>$W/$name.err)
  rc=$?
  e=$(now)
  echo "RUN $name rc=$rc wall_s=$(echo "$e $s" | awk '{printf "%.3f",$1-$2}') $(echo "$out" | grep FCJSON)"
}
snap() { echo "SNAP $1: user_cache=$(ls /home/default/.cache/fontconfig 2>/dev/null | wc -l) xdgFC=$(ls /home/default/.cache/FreeCAD/fontconfig 2>/dev/null | wc -l) var=$(ls /var/cache/fontconfig | wc -l)"; }
echo "== state"; snap start
echo "fc lib: $(ls /opt/freecad/usr/lib/libfontconfig.so.1.* )  system fc-list: $(fc-list --version 2>&1 | head -1)"
echo "fonts.conf cachedirs: $(grep -h cachedir /etc/fonts/fonts.conf | tr -d '\t' | tr '\n' ' ')"
echo "== 1 default: three consecutive launches (cache unwritable under AppArmor?)"
run default_1; snap after1
run default_2; run default_3; snap after3
echo "== 2 FC_DEBUG=16 (cache) default"
run default_fcdebug FC_DEBUG=16
echo "fc_debug lines: $(wc -l < $W/default_fcdebug.err)"; grep -i -E "cache|deni|fail|scan" $W/default_fcdebug.err | cut -c1-160 | sort | uniq -c | sort -rn | head -14
echo "fc_debug summary: valid=$(grep -c -i 'FcCacheOpen\|Cache Load\|load' $W/default_fcdebug.err) invalid=$(grep -c -i 'invalid\|mismatch\|version' $W/default_fcdebug.err)"
echo "== 3 XDG_CACHE_HOME=/home/default/.cache/FreeCAD (writable path under AppArmor)"
rm -rf /home/default/.cache/FreeCAD/fontconfig
run xdg_cold XDG_CACHE_HOME=/home/default/.cache/FreeCAD; snap xdg_cold
run xdg_warm_1 XDG_CACHE_HOME=/home/default/.cache/FreeCAD; run xdg_warm_2 XDG_CACHE_HOME=/home/default/.cache/FreeCAD
run xdg_warm_fcdebug XDG_CACHE_HOME=/home/default/.cache/FreeCAD FC_DEBUG=16
echo "xdg warm fc_debug: $(grep -i -c 'cache' $W/xdg_warm_fcdebug.err) cache lines"; head -5 $W/xdg_warm_fcdebug.err | cut -c1-200
echo "== 4 app-owned fonts.conf (include system conf + writable cachedir under /home/default/FreeCAD)"
mkdir -p $W/cache
cat > $W/fonts_include.conf <<XML
<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<fontconfig>
  <cachedir>$W/cache</cachedir>
  <include ignore_missing="yes">/etc/fonts/fonts.conf</include>
</fontconfig>
XML
rm -rf $W/cache/*
run conf_cold FONTCONFIG_FILE=$W/fonts_include.conf; echo "cache files: $(ls $W/cache | wc -l)"
run conf_warm_1 FONTCONFIG_FILE=$W/fonts_include.conf; run conf_warm_2 FONTCONFIG_FILE=$W/fonts_include.conf
echo "== 5 minimal conf (only /usr/share/fonts/truetype/dejavu + liberation, own cachedir) lower bound"
mkdir -p $W/cache_min
cat > $W/fonts_min.conf <<XML
<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<fontconfig>
  <dir>/usr/share/fonts/truetype/dejavu</dir>
  <dir>/usr/share/fonts/truetype/liberation</dir>
  <cachedir>$W/cache_min</cachedir>
</fontconfig>
XML
rm -rf $W/cache_min/*
run min_cold FONTCONFIG_FILE=$W/fonts_min.conf; run min_warm FONTCONFIG_FILE=$W/fonts_min.conf; echo "cache files: $(ls $W/cache_min | wc -l)"
echo "== 6 copy warm cache to a read-only dir and use it with write path unavailable"
mkdir -p $W/cache_ro; cp $W/cache/* $W/cache_ro/ 2>/dev/null; chmod -R a-w $W/cache_ro
cat > $W/fonts_ro.conf <<XML
<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<fontconfig>
  <cachedir>$W/cache_ro</cachedir>
  <include ignore_missing="yes">/etc/fonts/fonts.conf</include>
</fontconfig>
XML
run ro_prebuilt_1 FONTCONFIG_FILE=$W/fonts_ro.conf; run ro_prebuilt_2 FONTCONFIG_FILE=$W/fonts_ro.conf
echo "== 7 system fc-cache-built user cache (unconfined, cache-N of system lib) then confined launch"
snap end
echo "files in conf cache: $(ls $W/cache | head -3 | tr '\n' ' ')"
echo "DONE"
