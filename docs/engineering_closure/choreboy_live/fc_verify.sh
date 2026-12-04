#!/bin/sh
# usage: fc_verify.sh ROOT_OF_PUSHED_TREE   (default user, X on :0)
R=${1:-/home/default/FreeCAD/ratio/dplus}
O=/home/default/FreeCAD/fcverify; rm -rf $O; mkdir -p $O
cp /mnt/cbprobe/incoming/dplus/fc_verify.py $O/
export DISPLAY=:0 XAUTHORITY=/home/default/.Xauthority
rm -rf /home/default/.cache/FreeCAD/fontconfig
touch $O/marker; sleep 1
now() { date +%s.%N; }
run() { n=$1; m=$2; s=$(now)
  o=$(/opt/freecad/AppRun -c "import sys,runpy; sys.argv=['v','$R','$m','$O/$n']; runpy.run_path('$O/fc_verify.py', run_name='__main__')" 2>$O/$n.err | grep FCV)
  e=$(now); echo "$n wall_s=$(echo "$e $s" | awk '{printf "%.3f",$1-$2}') ${o#FCV }"; }
echo "== BEFORE (stock: no redirect), 3 launches"
run before_1 before; run before_2 before; run before_3 before
echo "after-before-state: fcdir=$(ls /home/default/.cache/FreeCAD/fontconfig 2>/dev/null | wc -l)"
echo "== AFTER cold (cache dir removed), then warm x3"
run after_cold after; run after_warm_1 after; run after_warm_2 after; run after_warm_3 after
echo "== families identical?"
python3 - <<PY
import json
b=json.load(open("$O/before_1.families.json")); 
for n in ("before_2","before_3","after_cold","after_warm_1","after_warm_2","after_warm_3"):
    a=json.load(open("$O/%s.families.json" % n)); print(n, "identical" if a==b else "DIFF", len(a))
PY
echo "== files written since marker (home, tmp, var/cache, dev/shm)"
find /home/default /tmp /var/cache /dev/shm -newer $O/marker -type f 2>/dev/null | grep -v "^/home/default/FreeCAD/fcverify" | grep -v "cbprobe_\|cbapp_runner\|\.nfs\|/home/default/.cache/mesa" | sed 's#\(/home/default/.cache/FreeCAD/fontconfig/\).*#\1*#' | sort | uniq -c
ls -la /home/default/.cache/FreeCAD/fontconfig | head -4; du -sh /home/default/.cache/FreeCAD/fontconfig; cat /home/default/.cache/FreeCAD/fontconfig/fonts.conf
echo "== AppArmor denials since boot (any source readable as default user)"
(dmesg 2>&1 | grep -i -E "apparmor.*(DENIED|denied)" | tail -5) ; echo "dmesg_rc=$?"
(journalctl -k --no-pager 2>&1 | grep -i "apparmor" | tail -5); (grep -i "apparmor=\"DENIED\"" /var/log/kern.log /var/log/audit/audit.log /var/log/syslog 2>&1 | tail -5)
echo "== stderr of launches"; cat $O/after_cold.err | grep -v "^DEBUG\|propagateSize" | head -5
echo DONE
