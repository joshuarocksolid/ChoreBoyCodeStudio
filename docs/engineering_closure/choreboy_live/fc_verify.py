"""Before/after check for app.bootstrap.fontconfig_cache on a ChoreBoy (AppRun, xcb).

argv: root mode(before|after) outfile.  mode=after calls activate() exactly as run_editor does.
"""
import json, os, sys, time
t0 = time.perf_counter()
root, mode, out = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, root)
outcome = None
if mode == "after":
    from app.bootstrap import fontconfig_cache
    outcome = fontconfig_cache.activate()
env_file = os.environ.get("FONTCONFIG_FILE")
from PySide6 import QtGui, QtWidgets
t1 = time.perf_counter()
app = QtWidgets.QApplication([])
t2 = time.perf_counter()
fams = sorted(QtGui.QFontDatabase.families())
t3 = time.perf_counter()
w = QtWidgets.QLabel("The quick brown fox"); w.show(); app.processEvents(); w.grab()
t4 = time.perf_counter()
json.dump(fams, open(out + ".families.json", "w"))
print("FCV " + json.dumps({"mode": mode, "outcome": outcome, "fontconfig_file": env_file,
      "pre_qt_s": round(t1 - t0, 3), "qapp_s": round(t2 - t1, 3), "families_s": round(t3 - t2, 3),
      "first_paint_s": round(t4 - t3, 3), "n_families": len(fams)}))
sys.stdout.flush(); os._exit(0)
